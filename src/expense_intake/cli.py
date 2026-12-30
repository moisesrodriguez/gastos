"""Administrative commands. They run with the database owner, never inside an API."""

import argparse
import secrets
import sys
from pathlib import Path
from uuid import UUID

from cryptography.fernet import Fernet

from expense_intake import companies
from expense_intake.config import AdminSettings
from expense_intake.db import Database
from expense_intake.errors import DomainError
from expense_intake.migrate import migrate

ENV_PATH = Path(".env")
PASSWORD_BYTES = 24
TOKEN_BYTES = 32
# Seconds instead of hours, to watch the retries happen.
LOCAL_RETRY_DELAYS = "[2,5,15,30,60,120,300,600]"
SHOWN_ONCE_NOTICE = "Guarda la API key: no se vuelve a mostrar."


def _local_env() -> str:
    values = {
        "POSTGRES_HOST": "localhost",
        "POSTGRES_PORT": "5433",
        "POSTGRES_DB": "expense_intake",
        "OWNER_DB_PASSWORD": secrets.token_urlsafe(PASSWORD_BYTES),
        "PUBLIC_DB_PASSWORD": secrets.token_urlsafe(PASSWORD_BYTES),
        "INTERNAL_DB_PASSWORD": secrets.token_urlsafe(PASSWORD_BYTES),
        "WORKER_DB_PASSWORD": secrets.token_urlsafe(PASSWORD_BYTES),
        "INTERNAL_API_TOKEN": secrets.token_urlsafe(TOKEN_BYTES),
        "WEBHOOK_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "ALLOW_INSECURE_WEBHOOK_URLS": "true",
        "WEBHOOK_RETRY_DELAYS_SECONDS": LOCAL_RETRY_DELAYS,
    }
    return "".join(f"{name}={value}\n" for name, value in values.items())


def _init_env() -> None:
    try:
        with ENV_PATH.open("x", encoding="utf-8") as env_file:
            env_file.write(_local_env())
    except FileExistsError:
        sys.exit(f"{ENV_PATH} ya existe; no se modificó.")
    print(f"{ENV_PATH} creado con secretos aleatorios.")


def _create_company(database: Database, name: str) -> None:
    with database.transaction() as session:
        company = companies.create_company(session, name)
        api_key = companies.issue_api_key(session, company.id)
    print(f"company_id: {company.id}\napi_key: {api_key}\n{SHOWN_ONCE_NOTICE}")


def _issue_key(database: Database, company_id: UUID) -> None:
    with database.transaction() as session:
        api_key = companies.issue_api_key(session, company_id)
    print(f"api_key: {api_key}\n{SHOWN_ONCE_NOTICE}")


def _revoke_key(database: Database, prefix: str) -> None:
    with database.transaction() as session:
        companies.revoke_api_key(session, prefix)
    print(f"API key {prefix} revocada.")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="expense-intake")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-env", help="crear .env con secretos aleatorios")
    commands.add_parser("migrate", help="crear roles y aplicar migraciones")
    commands.add_parser("create-company", help="crear empresa y API key").add_argument("name")
    commands.add_parser("issue-key", help="emitir otra API key").add_argument(
        "company_id", type=UUID
    )
    commands.add_parser("revoke-key", help="revocar una API key").add_argument(
        "prefix", help="primera parte de la key, por ejemplo zk_a1b2c3d4e5f6"
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.command == "init-env":
        _init_env()
        return
    settings = AdminSettings()
    if args.command == "migrate":
        migrate(settings)
        print("Base de datos al día.")
        return
    database = Database(settings.url)
    try:
        match args.command:
            case "create-company":
                _create_company(database, args.name)
            case "issue-key":
                _issue_key(database, args.company_id)
            case "revoke-key":
                _revoke_key(database, args.prefix)
    except DomainError as error:
        sys.exit(error.message)
    finally:
        database.dispose()
