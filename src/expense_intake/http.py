"""HTTP plumbing shared by the public and internal APIs."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from expense_intake.db import Database
from expense_intake.errors import (
    ConflictError,
    DomainError,
    InvalidInputError,
    NotFoundError,
    UnauthorizedError,
)

logger = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = "5"
STATUS_BY_ERROR: dict[type[DomainError], int] = {
    UnauthorizedError: 401,
    NotFoundError: 404,
    ConflictError: 409,
    InvalidInputError: 422,
}


def _error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _handle_domain_error(_: Request, error: DomainError) -> JSONResponse:
    status = STATUS_BY_ERROR[type(error)]
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(_error_body(error.code, error.message), status, headers)


def _handle_database_unavailable(_: Request, error: Exception) -> JSONResponse:
    logger.error("database unavailable: %s", type(error).__name__)
    return JSONResponse(
        _error_body("unavailable", "Servicio no disponible. Intenta de nuevo."),
        503,
        {"Retry-After": RETRY_AFTER_SECONDS},
    )


def create_base_app(title: str, database: Database) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        database.dispose()

    app = FastAPI(title=title, version="1.0.0", lifespan=lifespan)
    app.state.database = database
    app.add_exception_handler(DomainError, _handle_domain_error)
    app.add_exception_handler(OperationalError, _handle_database_unavailable)
    app.add_exception_handler(PoolTimeoutError, _handle_database_unavailable)

    @app.get("/health", tags=["operación"], summary="Revisar que el proceso responde")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def get_database(request: Request) -> Database:
    return request.app.state.database
