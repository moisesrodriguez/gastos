"""What a company can do with its webhook."""

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from expense_intake.errors import ConflictError, NotFoundError
from expense_intake.pagination import Page, paginate
from expense_intake.webhooks.models import EventStatus, WebhookEndpoint, WebhookEvent
from expense_intake.webhooks.schemas import WebhookEventFilters
from expense_intake.webhooks.security import SecretCipher, generate_secret


class Configuration(NamedTuple):
    endpoint: WebhookEndpoint
    new_secret: str | None


def _find_webhook(session: Session, company_id: UUID) -> WebhookEndpoint | None:
    return session.scalars(
        select(WebhookEndpoint).where(WebhookEndpoint.company_id == company_id)
    ).one_or_none()


def configure_webhook(
    session: Session, company_id: UUID, url: str, cipher: SecretCipher
) -> Configuration:
    """Create the webhook, or change its URL and keep the secret."""
    secret = generate_secret()
    created = session.scalars(
        insert(WebhookEndpoint)
        .values(company_id=company_id, url=url, secret_encrypted=cipher.encrypt(secret))
        .on_conflict_do_nothing(index_elements=[WebhookEndpoint.company_id])
        .returning(WebhookEndpoint)
    ).one_or_none()
    if created is not None:
        return Configuration(created, secret)

    endpoint = get_webhook(session, company_id)
    endpoint.url = url
    endpoint.consecutive_failures = 0
    endpoint.updated_at = func.now()
    session.flush()
    session.refresh(endpoint)
    return Configuration(endpoint, None)


def get_webhook(session: Session, company_id: UUID) -> WebhookEndpoint:
    endpoint = _find_webhook(session, company_id)
    if endpoint is None:
        raise NotFoundError("webhook_not_configured", "Todavía no hay un webhook configurado.")
    return endpoint


def list_events(
    session: Session, company_id: UUID, filters: WebhookEventFilters
) -> Page[WebhookEvent]:
    statement = select(WebhookEvent).where(WebhookEvent.company_id == company_id)
    if filters.status is not None:
        statement = statement.where(WebhookEvent.status == filters.status)
    return paginate(
        session,
        statement,
        filters,
        sort_by=WebhookEvent.created_at,
        id_column=WebhookEvent.id,
        descending=True,
    )


def resend_event(session: Session, company_id: UUID, event_id: UUID) -> WebhookEvent:
    """Queue a finished event again with a full set of attempts."""
    event = session.scalars(
        select(WebhookEvent)
        .where(WebhookEvent.company_id == company_id, WebhookEvent.id == event_id)
        .with_for_update()
    ).one_or_none()
    if event is None:
        raise NotFoundError("event_not_found", "El aviso no existe.")
    if _find_webhook(session, company_id) is None:
        raise ConflictError("webhook_not_configured", "Configura un webhook antes de reenviar.")
    if event.status != EventStatus.PENDING:
        event.status = EventStatus.PENDING
        event.attempts = 0
        event.next_attempt_at = func.now()
        event.locked_until = None
        event.delivered_at = None
        session.flush()
        session.refresh(event)
    return event
