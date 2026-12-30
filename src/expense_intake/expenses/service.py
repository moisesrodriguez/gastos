"""Expense rules. Queries filter by company explicitly, on top of row-level security."""

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from expense_intake.errors import ConflictError, NotFoundError
from expense_intake.expenses.models import Expense, ExpenseStatus
from expense_intake.expenses.schemas import (
    ExpenseCorrection,
    ExpenseFilters,
    ExpenseIn,
    StatusChangeIn,
)
from expense_intake.pagination import Page, PageParams, paginate
from expense_intake.webhooks.outbox import record_status_event

# What the invoicing process may do. A company's correction (error -> received)
# is separate, because it also changes the expense data.
INVOICING_TRANSITIONS: dict[ExpenseStatus, set[ExpenseStatus]] = {
    ExpenseStatus.RECEIVED: {ExpenseStatus.PROCESSING},
    ExpenseStatus.PROCESSING: {
        ExpenseStatus.INVOICED,
        ExpenseStatus.ERROR,
        ExpenseStatus.RECEIVED,  # Manual release of a stuck expense.
    },
    ExpenseStatus.ERROR: {ExpenseStatus.PROCESSING},
    ExpenseStatus.INVOICED: set(),
}


class Submission(NamedTuple):
    expense: Expense
    created: bool


def _differs(expense: Expense, details: dict) -> bool:
    return any(getattr(expense, field) != value for field, value in details.items())


def submit_expense(session: Session, company_id: UUID, data: ExpenseIn) -> Submission:
    """Store an expense once, no matter how many times it is sent."""
    details = data.model_dump()
    created = session.scalars(
        insert(Expense)
        .values(company_id=company_id, **details)
        .on_conflict_do_nothing(index_elements=[Expense.company_id, Expense.external_id])
        .returning(Expense)
    ).one_or_none()
    if created is not None:
        return Submission(created, created=True)

    existing = session.scalars(
        select(Expense).where(
            Expense.company_id == company_id, Expense.external_id == data.external_id
        )
    ).one()
    if _differs(existing, details):
        raise ConflictError(
            "external_id_conflict", "Ya existe un gasto con ese external_id y otros datos."
        )
    return Submission(existing, created=False)


def _one_expense(session: Session, statement: Select[tuple[Expense]]) -> Expense:
    expense = session.scalars(statement).one_or_none()
    if expense is None:
        raise NotFoundError("expense_not_found", "El gasto no existe.")
    return expense


def _own_expense(company_id: UUID, expense_id: UUID) -> Select[tuple[Expense]]:
    return select(Expense).where(Expense.company_id == company_id, Expense.id == expense_id)


def _any_expense(expense_id: UUID) -> Select[tuple[Expense]]:
    return select(Expense).where(Expense.id == expense_id)


def _save_new_version(session: Session, expense: Expense) -> None:
    expense.version += 1
    # now() is when the transaction started, which may be before waiting for the lock.
    expense.updated_at = func.clock_timestamp()
    session.flush()
    session.refresh(expense)


def get_expense(session: Session, company_id: UUID, expense_id: UUID) -> Expense:
    return _one_expense(session, _own_expense(company_id, expense_id))


def correct_expense(
    session: Session, company_id: UUID, expense_id: UUID, correction: ExpenseCorrection
) -> Expense:
    """Fix a failed expense and queue it again. Safe to resend."""
    expense = _one_expense(session, _own_expense(company_id, expense_id).with_for_update())
    changes = correction.model_dump(exclude_unset=True)
    if expense.status != ExpenseStatus.ERROR:
        if _differs(expense, changes):
            raise ConflictError(
                "expense_not_correctable", "Solo se puede corregir un gasto con error."
            )
        return expense

    for field, value in changes.items():
        setattr(expense, field, value)
    expense.status = ExpenseStatus.RECEIVED
    expense.error_code = None
    expense.error_message = None
    _save_new_version(session, expense)
    return expense


def get_any_expense(session: Session, expense_id: UUID) -> Expense:
    """Internal use: does not filter by company."""
    return _one_expense(session, _any_expense(expense_id))


def list_by_status(session: Session, status: ExpenseStatus, params: PageParams) -> Page[Expense]:
    """Internal use: oldest first, across every company."""
    return paginate(
        session,
        select(Expense).where(Expense.status == status),
        params,
        sort_by=Expense.created_at,
        id_column=Expense.id,
        descending=False,
    )


def change_status(session: Session, expense_id: UUID, change: StatusChangeIn) -> Expense:
    """Move an expense forward and record its event in the same transaction."""
    expense = _one_expense(session, _any_expense(expense_id).with_for_update())
    # Without this check, two processes could take the same expense and invoice it twice.
    if expense.version != change.expected_version:
        raise ConflictError("version_conflict", "El gasto cambió desde que se leyó.")
    if change.status not in INVOICING_TRANSITIONS[ExpenseStatus(expense.status)]:
        raise ConflictError(
            "invalid_transition", f"No se puede pasar de {expense.status} a {change.status}."
        )
    expense.status = change.status
    expense.invoice_id = change.invoice_id
    expense.error_code = change.error_code
    expense.error_message = change.error_message
    _save_new_version(session, expense)
    record_status_event(session, expense)
    return expense


def list_expenses(session: Session, company_id: UUID, filters: ExpenseFilters) -> Page[Expense]:
    statement = select(Expense).where(Expense.company_id == company_id)
    if filters.status is not None:
        statement = statement.where(Expense.status == filters.status)
    if filters.external_id is not None:
        statement = statement.where(Expense.external_id == filters.external_id)
    if filters.date_from is not None:
        statement = statement.where(Expense.date >= filters.date_from)
    if filters.date_to is not None:
        statement = statement.where(Expense.date <= filters.date_to)

    # Reconciling goes oldest first: an expense that changes while the client is
    # paging moves to the end of the list instead of being missed.
    reconciling = filters.updated_since is not None
    if reconciling:
        statement = statement.where(Expense.updated_at >= filters.updated_since)
    return paginate(
        session,
        statement,
        filters,
        sort_by=Expense.updated_at if reconciling else Expense.created_at,
        id_column=Expense.id,
        descending=not reconciling,
    )
