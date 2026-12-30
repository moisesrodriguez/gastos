"""Companies and their API keys."""

import datetime as dt
import hashlib
import secrets
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from expense_intake.db import Base
from expense_intake.errors import NotFoundError, UnauthorizedError

API_KEY_LABEL = "zk"
PREFIX_BYTES = 6
SECRET_BYTES = 32


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str]
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID]
    prefix: Mapped[str]
    key_hash: Mapped[str]
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[dt.datetime | None]


def _hash_api_key(api_key: str) -> str:
    # A plain hash is enough: the key is 256 random bits, not a guessable password.
    return hashlib.sha256(api_key.encode()).hexdigest()


def create_company(session: Session, name: str) -> Company:
    company = Company(name=name)
    session.add(company)
    session.flush()
    return company


def issue_api_key(session: Session, company_id: UUID) -> str:
    """Return the key in clear text. Only its hash is stored, so it is shown once."""
    if session.get(Company, company_id) is None:
        raise NotFoundError("company_not_found", "La empresa no existe.")
    prefix = f"{API_KEY_LABEL}_{secrets.token_hex(PREFIX_BYTES)}"
    api_key = f"{prefix}_{secrets.token_urlsafe(SECRET_BYTES)}"
    session.add(ApiKey(company_id=company_id, prefix=prefix, key_hash=_hash_api_key(api_key)))
    session.flush()
    return api_key


def revoke_api_key(session: Session, prefix: str) -> None:
    revoked = session.execute(
        update(ApiKey)
        .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(ApiKey.id)
    ).first()
    if revoked is None:
        raise NotFoundError("api_key_not_found", "No hay una API key activa con ese prefijo.")


def authenticate(session: Session, api_key: str) -> UUID:
    company_id = session.scalar(
        text("SELECT authenticate_api_key(:key_hash)"), {"key_hash": _hash_api_key(api_key)}
    )
    if company_id is None:
        raise UnauthorizedError("invalid_api_key", "API key inválida o revocada.")
    return company_id


def get_company(session: Session, company_id: UUID) -> Company:
    return session.scalars(select(Company).where(Company.id == company_id)).one()
