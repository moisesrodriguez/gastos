"""Outbox as a queue. A claimed event is leased: if the worker dies, it becomes due again."""

import datetime as dt
import random
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from expense_intake.db import Database
from expense_intake.webhooks.models import EventStatus, WebhookEndpoint, WebhookEvent
from expense_intake.webhooks.sender import DeliveryResult

LEASE_SECONDS = 60
MAX_CONCURRENT_PER_COMPANY = 5
# Failures in a row before a success is taken as the server being back.
RECOVERY_THRESHOLD = 10
RETRY_JITTER = 0.2

SKIP_UNCONFIGURED = text("""
    UPDATE webhook_events event SET status = 'skipped'
    WHERE event.status = 'pending' AND NOT EXISTS (
        SELECT 1 FROM webhook_endpoints endpoint WHERE endpoint.company_id = event.company_id
    )
""")

# Each company contributes only up to its free slots, and the least busy go first,
# so a slow server cannot take over the worker.
CLAIM = text("""
    WITH in_flight AS (
        SELECT company_id, count(*) AS total FROM webhook_events
        WHERE status = 'pending' AND locked_until > now()
        GROUP BY company_id
    ), due AS (
        SELECT candidate.id
        FROM webhook_endpoints endpoint
        LEFT JOIN in_flight ON in_flight.company_id = endpoint.company_id
        CROSS JOIN LATERAL (
            SELECT event.id, event.next_attempt_at
            FROM webhook_events event
            WHERE event.company_id = endpoint.company_id
              AND event.status = 'pending'
              AND event.next_attempt_at <= now()
              AND (event.locked_until IS NULL OR event.locked_until <= now())
            ORDER BY event.next_attempt_at
            LIMIT greatest(:per_company - coalesce(in_flight.total, 0), 0)
            FOR UPDATE SKIP LOCKED
        ) candidate
        ORDER BY coalesce(in_flight.total, 0), candidate.next_attempt_at
        LIMIT :free_slots
    )
    UPDATE webhook_events event
    SET attempts = event.attempts + 1,
        locked_until = now() + make_interval(secs => :lease_seconds)
    FROM due, webhook_endpoints endpoint
    WHERE event.id = due.id AND endpoint.company_id = event.company_id
    RETURNING event.id AS event_id, event.company_id, event.payload, event.attempts AS attempt,
              event.locked_until AS lease, endpoint.url, endpoint.secret_encrypted
""")


@dataclass(frozen=True)
class Claim:
    event_id: UUID
    company_id: UUID
    payload: dict
    attempt: int
    lease: dt.datetime
    url: str
    secret_encrypted: str


class WebhookQueue:
    def __init__(self, database: Database, retry_delays: Sequence[int]) -> None:
        self._database = database
        self._retry_delays = retry_delays

    def claim(self, free_slots: int) -> list[Claim]:
        with self._database.transaction() as session:
            session.execute(SKIP_UNCONFIGURED)
            rows = session.execute(
                CLAIM,
                {
                    "per_company": MAX_CONCURRENT_PER_COMPANY,
                    "free_slots": free_slots,
                    "lease_seconds": LEASE_SECONDS,
                },
            )
            return [Claim(**row) for row in rows.mappings()]

    def record(self, claim: Claim, result: DeliveryResult) -> EventStatus | None:
        """Save the outcome and return the new status, or None if the lease was lost."""
        with self._database.transaction() as session:
            # Always lock the endpoint before its events, so results cannot deadlock.
            endpoint = session.scalars(
                select(WebhookEndpoint)
                .where(WebhookEndpoint.company_id == claim.company_id)
                .with_for_update()
            ).one()
            values = self._delivered() if result.delivered else self._failed(claim.attempt)
            if not self._save(session, claim, result, values):
                return None
            if not result.delivered:
                endpoint.consecutive_failures += 1
            else:
                if endpoint.consecutive_failures >= RECOVERY_THRESHOLD:
                    self._bring_forward(session, claim.company_id)
                endpoint.consecutive_failures = 0
            return values["status"]

    def _delivered(self) -> dict:
        return {"status": EventStatus.DELIVERED, "delivered_at": func.now()}

    def _failed(self, attempt: int) -> dict:
        if attempt > len(self._retry_delays):
            return {"status": EventStatus.FAILED}
        jitter = random.uniform(1 - RETRY_JITTER, 1 + RETRY_JITTER)
        delay = dt.timedelta(seconds=self._retry_delays[attempt - 1] * jitter)
        return {"status": EventStatus.PENDING, "next_attempt_at": func.now() + delay}

    def _save(self, session: Session, claim: Claim, result: DeliveryResult, values: dict) -> bool:
        saved = session.execute(
            update(WebhookEvent)
            .where(
                WebhookEvent.id == claim.event_id,
                WebhookEvent.status == EventStatus.PENDING,
                # Someone else owns the event if the lease changed.
                WebhookEvent.locked_until == claim.lease,
            )
            .values(
                **values,
                locked_until=None,
                last_status_code=result.status_code,
                last_error=result.error,
            )
            .execution_options(synchronize_session=False)
        )
        return saved.rowcount == 1

    def _bring_forward(self, session: Session, company_id: UUID) -> None:
        session.execute(
            update(WebhookEvent)
            .where(
                WebhookEvent.company_id == company_id,
                WebhookEvent.status == EventStatus.PENDING,
                WebhookEvent.next_attempt_at > func.now(),
            )
            .values(next_attempt_at=func.now())
            .execution_options(synchronize_session=False)
        )
