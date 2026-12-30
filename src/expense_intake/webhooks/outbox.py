"""Events are stored in the same transaction as the change they announce."""

import datetime as dt
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.orm import Session

from expense_intake.expenses.models import Expense, ExpenseStatus
from expense_intake.webhooks.models import WebhookEvent

EVENT_TYPE_BY_STATUS = {
    ExpenseStatus.INVOICED: "expense.invoiced",
    ExpenseStatus.ERROR: "expense.failed",
}


def record_status_event(session: Session, expense: Expense) -> None:
    """Announce the current status, if it is one the company must hear about."""
    event_type = EVENT_TYPE_BY_STATUS.get(ExpenseStatus(expense.status))
    if event_type is None:
        return
    event_id = uuid4()
    # Identifiers and status only: fiscal data is read through the API.
    payload = {
        "event_id": str(event_id),
        "type": event_type,
        "occurred_at": dt.datetime.now(dt.UTC).isoformat(),
        "expense_id": str(expense.id),
        "external_id": expense.external_id,
        "status": expense.status,
        "version": expense.version,
    }
    session.execute(
        insert(WebhookEvent).values(
            id=event_id,
            company_id=expense.company_id,
            expense_id=expense.id,
            type=event_type,
            payload=payload,
        )
    )
