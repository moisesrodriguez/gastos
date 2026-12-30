"""API for the invoicing process. It sees every company, so it is never public."""

import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from expense_intake.config import InternalApiSettings
from expense_intake.db import Database
from expense_intake.errors import UnauthorizedError
from expense_intake.expenses import service as expense_service
from expense_intake.expenses.metrics import measure_expenses
from expense_intake.expenses.models import ExpenseStatus
from expense_intake.expenses.schemas import ExpenseOut, StatusChangeIn
from expense_intake.http import create_base_app, get_database
from expense_intake.metrics import DatabaseCollector
from expense_intake.pagination import PageParams

bearer = HTTPBearer(auto_error=False, description="Token interno")
DatabaseDep = Annotated[Database, Depends(get_database)]


def require_internal_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    received = credentials.credentials if credentials else ""
    expected = request.app.state.settings.internal_api_token.get_secret_value()
    if not hmac.compare_digest(received.encode(), expected.encode()):
        raise UnauthorizedError("invalid_token", "Token interno inválido.")


class InternalExpenseOut(ExpenseOut):
    company_id: UUID


class InternalExpensePage(BaseModel):
    data: list[InternalExpenseOut]
    next_cursor: str | None


class InternalExpenseFilters(PageParams):
    status: ExpenseStatus = ExpenseStatus.RECEIVED


router = APIRouter(
    prefix="/internal", tags=["facturación"], dependencies=[Depends(require_internal_token)]
)


@router.get("/expenses", summary="Listar gastos por estado, del más antiguo al más nuevo")
def list_expenses(
    filters: Annotated[InternalExpenseFilters, Query()], database: DatabaseDep
) -> InternalExpensePage:
    with database.transaction() as session:
        page = expense_service.list_by_status(session, filters.status, filters)
    return InternalExpensePage(
        data=[InternalExpenseOut.model_validate(expense) for expense in page.items],
        next_cursor=page.next_cursor,
    )


@router.get("/expenses/{expense_id}", summary="Consultar un gasto")
def read_expense(expense_id: UUID, database: DatabaseDep) -> InternalExpenseOut:
    with database.transaction() as session:
        return InternalExpenseOut.model_validate(
            expense_service.get_any_expense(session, expense_id)
        )


@router.post(
    "/expenses/{expense_id}/status",
    summary="Cambiar el estado de un gasto",
    responses={409: {"description": "Versión desactualizada o transición inválida"}},
)
def change_status(
    expense_id: UUID, change: StatusChangeIn, database: DatabaseDep
) -> InternalExpenseOut:
    with database.transaction() as session:
        expense = expense_service.change_status(session, expense_id, change)
    return InternalExpenseOut.model_validate(expense)


def create_app(settings: InternalApiSettings | None = None) -> FastAPI:
    settings = settings or InternalApiSettings()
    app = create_base_app(
        "Zumma · API interna de facturación", Database(settings.url), settings.metrics_port
    )
    app.state.registry.register(DatabaseCollector(app.state.database, measure_expenses))
    app.state.settings = settings
    app.include_router(router)
    return app
