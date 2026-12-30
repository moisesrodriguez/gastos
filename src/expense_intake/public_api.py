"""API used by the companies. The company always comes from the API key."""

import datetime as dt
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict

from expense_intake import companies
from expense_intake.config import PublicApiSettings
from expense_intake.db import Database, set_company
from expense_intake.errors import RateLimitedError, UnauthorizedError
from expense_intake.expenses import service as expense_service
from expense_intake.expenses.schemas import (
    ExpenseCorrection,
    ExpenseFilters,
    ExpenseIn,
    ExpenseOut,
    ExpensePage,
)
from expense_intake.http import create_base_app, get_database
from expense_intake.rate_limit import RateLimit, take_token
from expense_intake.webhooks import service as webhook_service
from expense_intake.webhooks.schemas import (
    ConfiguredWebhookOut,
    WebhookEventFilters,
    WebhookEventOut,
    WebhookEventPage,
    WebhookIn,
    WebhookOut,
)
from expense_intake.webhooks.security import SecretCipher
from expense_intake.webhooks.targets import resolve_target

bearer = HTTPBearer(auto_error=False, description="API key de la empresa")
DatabaseDep = Annotated[Database, Depends(get_database)]


def get_company_id(
    request: Request,
    database: DatabaseDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> UUID:
    if credentials is None:
        raise UnauthorizedError("missing_api_key", "Falta el header Authorization: Bearer.")
    with database.transaction() as session:
        company_id = companies.authenticate(session, credentials.credentials)
        set_company(session, company_id)
        try:
            take_token(session, company_id, request.app.state.rate_limit)
        except RateLimitedError:
            request.app.state.rate_limited.labels(str(company_id)).inc()
            raise
    return company_id


CompanyIdDep = Annotated[UUID, Depends(get_company_id)]
router = APIRouter(
    prefix="/v1",
    responses={
        401: {"description": "API key ausente, inválida o revocada"},
        429: {"description": "Límite de peticiones; espera lo que indica Retry-After"},
    },
)


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    created_at: dt.datetime


@router.get("/company", tags=["empresa"], summary="Verificar la API key")
def read_company(database: DatabaseDep, company_id: CompanyIdDep) -> CompanyOut:
    with database.company_transaction(company_id) as session:
        return CompanyOut.model_validate(companies.get_company(session, company_id))


@router.post(
    "/expenses",
    tags=["gastos"],
    summary="Enviar un gasto",
    status_code=201,
    responses={
        200: {"model": ExpenseOut, "description": "El gasto ya se había recibido"},
        409: {"description": "Mismo external_id con otros datos"},
    },
)
def submit_expense(
    data: ExpenseIn, response: Response, database: DatabaseDep, company_id: CompanyIdDep
) -> ExpenseOut:
    with database.company_transaction(company_id) as session:
        expense, created = expense_service.submit_expense(session, company_id, data)
    if not created:
        response.status_code = 200
    return ExpenseOut.model_validate(expense)


@router.get("/expenses", tags=["gastos"], summary="Listar gastos")
def list_expenses(
    filters: Annotated[ExpenseFilters, Query()], database: DatabaseDep, company_id: CompanyIdDep
) -> ExpensePage:
    with database.company_transaction(company_id) as session:
        page = expense_service.list_expenses(session, company_id, filters)
    return ExpensePage(
        data=[ExpenseOut.model_validate(expense) for expense in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/expenses/{expense_id}",
    tags=["gastos"],
    summary="Consultar un gasto",
    responses={404: {"description": "No existe o es de otra empresa"}},
)
def read_expense(expense_id: UUID, database: DatabaseDep, company_id: CompanyIdDep) -> ExpenseOut:
    with database.company_transaction(company_id) as session:
        return ExpenseOut.model_validate(
            expense_service.get_expense(session, company_id, expense_id)
        )


@router.patch(
    "/expenses/{expense_id}",
    tags=["gastos"],
    summary="Corregir un gasto con error",
    responses={
        404: {"description": "No existe o es de otra empresa"},
        409: {"description": "El gasto no está en error"},
    },
)
def correct_expense(
    expense_id: UUID,
    correction: ExpenseCorrection,
    database: DatabaseDep,
    company_id: CompanyIdDep,
) -> ExpenseOut:
    with database.company_transaction(company_id) as session:
        expense = expense_service.correct_expense(session, company_id, expense_id, correction)
    return ExpenseOut.model_validate(expense)


@router.put(
    "/webhook",
    tags=["webhooks"],
    summary="Registrar o cambiar la URL de avisos",
    description="El secreto para verificar las firmas solo se muestra al crear el webhook.",
    responses={201: {"model": ConfiguredWebhookOut, "description": "Webhook creado"}},
)
def configure_webhook(
    data: WebhookIn,
    request: Request,
    response: Response,
    database: DatabaseDep,
    company_id: CompanyIdDep,
) -> ConfiguredWebhookOut:
    state = request.app.state
    resolve_target(data.url, allow_insecure=state.settings.allow_insecure_webhook_urls)
    with database.company_transaction(company_id) as session:
        endpoint, secret = webhook_service.configure_webhook(
            session, company_id, data.url, state.cipher
        )
    if secret is not None:
        response.status_code = 201
    configured = WebhookOut.model_validate(endpoint)
    return ConfiguredWebhookOut(**configured.model_dump(), secret=secret)


@router.get("/webhook", tags=["webhooks"], summary="Ver la configuración")
def read_webhook(database: DatabaseDep, company_id: CompanyIdDep) -> WebhookOut:
    with database.company_transaction(company_id) as session:
        return WebhookOut.model_validate(webhook_service.get_webhook(session, company_id))


@router.get("/webhook-events", tags=["webhooks"], summary="Listar avisos y su entrega")
def list_webhook_events(
    filters: Annotated[WebhookEventFilters, Query()],
    database: DatabaseDep,
    company_id: CompanyIdDep,
) -> WebhookEventPage:
    with database.company_transaction(company_id) as session:
        page = webhook_service.list_events(session, company_id, filters)
    return WebhookEventPage(
        data=[WebhookEventOut.model_validate(event) for event in page.items],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/webhook-events/{event_id}/resend",
    tags=["webhooks"],
    summary="Reenviar un aviso",
    status_code=202,
)
def resend_webhook_event(
    event_id: UUID, database: DatabaseDep, company_id: CompanyIdDep
) -> WebhookEventOut:
    with database.company_transaction(company_id) as session:
        event = webhook_service.resend_event(session, company_id, event_id)
    return WebhookEventOut.model_validate(event)


def create_app(settings: PublicApiSettings | None = None) -> FastAPI:
    settings = settings or PublicApiSettings()
    app = create_base_app(
        "Zumma · Recepción de gastos", Database(settings.url), settings.metrics_port
    )
    app.state.rate_limited = Counter(
        "intake_rate_limited_requests",
        "Requests rejected by the rate limit",
        ["company_id"],
        registry=app.state.registry,
    )
    app.state.settings = settings
    app.state.rate_limit = RateLimit(settings.rate_limit_per_second, settings.rate_limit_burst)
    app.state.cipher = SecretCipher(settings.webhook_encryption_key)
    app.include_router(router)
    return app
