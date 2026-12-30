"""HTTP plumbing shared by the public and internal APIs."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from expense_intake.db import Database
from expense_intake.errors import (
    ConflictError,
    DomainError,
    InvalidInputError,
    NotFoundError,
    RateLimitedError,
    UnauthorizedError,
)
from expense_intake.metrics import HttpMetricsMiddleware, serve_metrics

logger = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = "5"
STATUS_BY_ERROR: dict[type[DomainError], int] = {
    UnauthorizedError: 401,
    NotFoundError: 404,
    ConflictError: 409,
    InvalidInputError: 422,
    RateLimitedError: 429,
}


def _error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _error_headers(error: DomainError) -> dict[str, str]:
    match error:
        case UnauthorizedError():
            return {"WWW-Authenticate": "Bearer"}
        case RateLimitedError():
            return {"Retry-After": str(error.retry_after_seconds)}
        case _:
            return {}


def _handle_domain_error(_: Request, error: DomainError) -> JSONResponse:
    status = STATUS_BY_ERROR[type(error)]
    return JSONResponse(_error_body(error.code, error.message), status, _error_headers(error))


def _handle_database_unavailable(_: Request, error: Exception) -> JSONResponse:
    logger.error("database unavailable: %s", type(error).__name__)
    return JSONResponse(
        _error_body("unavailable", "Servicio no disponible. Intenta de nuevo."),
        503,
        {"Retry-After": RETRY_AFTER_SECONDS},
    )


def create_base_app(title: str, database: Database, metrics_port: int) -> FastAPI:
    registry = CollectorRegistry()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        with serve_metrics(registry, metrics_port):
            yield
        database.dispose()

    app = FastAPI(title=title, version="1.0.0", lifespan=lifespan)
    app.state.database = database
    app.state.registry = registry
    app.add_middleware(HttpMetricsMiddleware, registry=registry)
    app.add_exception_handler(DomainError, _handle_domain_error)
    app.add_exception_handler(OperationalError, _handle_database_unavailable)
    app.add_exception_handler(PoolTimeoutError, _handle_database_unavailable)

    @app.get("/health", tags=["operación"], summary="Revisar que el proceso responde")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def get_database(request: Request) -> Database:
    return request.app.state.database
