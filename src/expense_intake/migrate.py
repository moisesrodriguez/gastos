"""Create the application roles and bring the schema up to date."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Connection, create_engine

from expense_intake.config import AdminSettings

MIGRATIONS_PATH = Path(__file__).parent / "migrations"


def _ensure_roles(connection: Connection, settings: AdminSettings) -> None:
    driver = connection.connection.driver_connection
    for role, password in settings.app_role_passwords.items():
        exists = driver.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        statement = "ALTER ROLE {} {}" if exists else "CREATE ROLE {} {}"
        attributes = sql.SQL("LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
            sql.Literal(password.get_secret_value())
        )
        driver.execute(sql.SQL(statement).format(sql.Identifier(role), attributes))


def migrate(settings: AdminSettings) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_PATH))
    engine = create_engine(settings.url)
    try:
        with engine.begin() as connection:
            _ensure_roles(connection, settings)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()
