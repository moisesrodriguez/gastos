"""Tests run against a disposable Postgres, using the same roles as production."""

import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text
from testcontainers.community.postgres import PostgresContainer

from expense_intake import companies, internal_api, public_api
from expense_intake.config import (
    OWNER_ROLE,
    AdminSettings,
    InternalApiSettings,
    PublicApiSettings,
    WorkerSettings,
)
from expense_intake.db import Database
from expense_intake.migrate import migrate

POSTGRES_IMAGE = "postgres:17-alpine"


@dataclass(frozen=True)
class CompanyAccess:
    id: UUID
    api_key: str
    client: TestClient


@pytest.fixture(scope="session")
def settings_values() -> Iterator[dict]:
    values = {
        "postgres_db": "expense_intake_test",
        "owner_db_password": secrets.token_urlsafe(),
        "public_db_password": secrets.token_urlsafe(),
        "internal_db_password": secrets.token_urlsafe(),
        "worker_db_password": secrets.token_urlsafe(),
        "internal_api_token": secrets.token_urlsafe(),
        "webhook_encryption_key": Fernet.generate_key().decode(),
        "allow_insecure_webhook_urls": True,
        # High enough to stay out of the way; its own tests lower it.
        "rate_limit_per_second": 10_000,
        "rate_limit_burst": 10_000,
    }
    container = PostgresContainer(
        POSTGRES_IMAGE,
        username=OWNER_ROLE,
        password=values["owner_db_password"],
        dbname=values["postgres_db"],
    )
    with container as postgres:
        values["postgres_host"] = postgres.get_container_host_ip()
        values["postgres_port"] = int(postgres.get_exposed_port(5432))
        migrate(AdminSettings(_env_file=None, **values))
        yield values


@pytest.fixture(scope="session")
def owner_db(settings_values: dict) -> Iterator[Database]:
    database = Database(AdminSettings(_env_file=None, **settings_values).url)
    yield database
    database.dispose()


@pytest.fixture(scope="session")
def public_settings(settings_values: dict) -> PublicApiSettings:
    return PublicApiSettings(_env_file=None, **settings_values)


@pytest.fixture(scope="session")
def public_db(public_settings: PublicApiSettings) -> Iterator[Database]:
    database = Database(public_settings.url)
    yield database
    database.dispose()


@pytest.fixture(scope="session")
def public_app(public_settings: PublicApiSettings):
    app = public_api.create_app(public_settings)
    yield app
    app.state.database.dispose()


@pytest.fixture(scope="session")
def invoicing(settings_values: dict) -> Iterator[TestClient]:
    """Client of the internal API, playing the invoicing process."""
    app = internal_api.create_app(InternalApiSettings(_env_file=None, **settings_values))
    token = settings_values["internal_api_token"]
    yield TestClient(app, headers={"Authorization": f"Bearer {token}"})
    app.state.database.dispose()


@pytest.fixture(scope="session")
def worker_db(settings_values: dict) -> Iterator[Database]:
    database = Database(WorkerSettings(_env_file=None, **settings_values).url)
    yield database
    database.dispose()


@dataclass
class Receiver:
    """A client's server whose behavior each test can change."""

    status: int = 200
    delay: float = 0
    requests: list[tuple[dict, bytes]] = field(default_factory=list)
    active: int = 0
    max_active: int = 0
    url: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture
def make_receiver() -> Iterator[Callable[[], Receiver]]:
    servers = []

    def make() -> Receiver:
        receiver = Receiver()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                with receiver.lock:
                    receiver.requests.append((dict(self.headers), body))
                    receiver.active += 1
                    receiver.max_active = max(receiver.max_active, receiver.active)
                time.sleep(receiver.delay)
                with receiver.lock:
                    receiver.active -= 1
                try:
                    self.send_response(receiver.status)
                    self.send_header("Location", receiver.url)
                    self.end_headers()
                except ConnectionError:
                    pass  # The sender gave up waiting.

            def log_message(self, *_: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        receiver.url = f"http://127.0.0.1:{server.server_port}/hook"
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return receiver

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def clean_database(owner_db: Database) -> Iterator[None]:
    yield
    with owner_db.transaction() as session:
        session.execute(text("TRUNCATE companies CASCADE"))


@pytest.fixture
def make_company(owner_db: Database, public_app) -> Callable[[str], CompanyAccess]:
    def make(name: str) -> CompanyAccess:
        with owner_db.transaction() as session:
            company = companies.create_company(session, name)
            api_key = companies.issue_api_key(session, company.id)
        client = TestClient(public_app, headers={"Authorization": f"Bearer {api_key}"})
        return CompanyAccess(company.id, api_key, client)

    return make


@pytest.fixture
def acme(make_company) -> CompanyAccess:
    return make_company("Acme")


@pytest.fixture
def globex(make_company) -> CompanyAccess:
    return make_company("Globex")
