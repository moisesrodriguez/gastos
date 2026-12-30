"""Database access. Company data is only reachable inside `company_transaction`."""

import datetime as dt
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import URL, DateTime, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

CONNECT_TIMEOUT_SECONDS = 5
STATEMENT_TIMEOUT_MS = 10_000


class Base(DeclarativeBase):
    """Models map columns only. Keys, checks and permissions live in the migrations."""

    type_annotation_map = {dt.datetime: DateTime(timezone=True)}


def set_company(session: Session, company_id: UUID) -> None:
    """Expose one company to row-level security.

    The setting is local to the transaction, so a pooled connection never
    carries it over to the next request.
    """
    session.execute(
        text("SELECT set_config('app.company_id', :company_id, true)"),
        {"company_id": str(company_id)},
    )


class Database:
    def __init__(self, url: URL) -> None:
        self._engine = create_engine(
            url,
            pool_pre_ping=True,
            # Failed statements would otherwise print fiscal data in the logs.
            hide_parameters=True,
            connect_args={
                "connect_timeout": CONNECT_TIMEOUT_SECONDS,
                "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
            },
        )
        self._sessions = sessionmaker(self._engine, expire_on_commit=False)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Commit on success, roll back on error."""
        with self._sessions.begin() as session:
            yield session

    @contextmanager
    def company_transaction(self, company_id: UUID) -> Iterator[Session]:
        """Open a transaction where row-level security only exposes one company."""
        with self.transaction() as session:
            set_company(session, company_id)
            yield session

    def dispose(self) -> None:
        self._engine.dispose()
