"""Public contract of an expense: what is accepted and how it is normalized."""

import datetime as dt
import re
import unicodedata
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from expense_intake.expenses.models import ExpenseStatus
from expense_intake.pagination import PageParams

DEFAULT_CURRENCY = "MXN"
BUSINESS_TIMEZONE = ZoneInfo("America/Mexico_City")
# Places ahead of Mexico City, such as Cancún, may already be on the next day.
FUTURE_TOLERANCE = dt.timedelta(days=1)

AMOUNT_PATTERN = re.compile(r"[0-9]{1,12}(\.[0-9]{1,2})?")
# Control characters and lone surrogates, which Postgres cannot store as text.
FORBIDDEN_CATEGORIES = {"Cc", "Cs"}
DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _require_amount_text(value: object) -> object:
    # A JSON number may already have lost cents before reaching us.
    if not isinstance(value, str) or not AMOUNT_PATTERN.fullmatch(value):
        raise ValueError('debe ser texto con máximo 2 decimales, por ejemplo "458.50"')
    return value


def _require_date_text(value: object) -> object:
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        raise ValueError("debe tener el formato AAAA-MM-DD")
    return value


def _reject_future(value: dt.date) -> dt.date:
    if value > dt.datetime.now(BUSINESS_TIMEZONE).date() + FUTURE_TOLERANCE:
        raise ValueError("no puede ser una fecha futura")
    return value


def _reject_control_characters(value: str) -> str:
    if any(unicodedata.category(character) in FORBIDDEN_CATEGORIES for character in value):
        raise ValueError("contiene caracteres no permitidos")
    return value


def _uppercase(value: object) -> object:
    return value.upper() if isinstance(value, str) else value


ExternalId = Annotated[
    str,
    Field(min_length=1, max_length=100, description="Identificador del gasto en tu sistema"),
    AfterValidator(_reject_control_characters),
]
Merchant = Annotated[
    str, Field(min_length=1, max_length=200), AfterValidator(_reject_control_characters)
]
Amount = Annotated[
    Decimal, Field(gt=0, examples=["458.50"]), BeforeValidator(_require_amount_text, str)
]
Currency = Annotated[str, Field(pattern="^[A-Z]{3}$"), BeforeValidator(_uppercase, str)]
ExpenseDate = Annotated[
    dt.date, BeforeValidator(_require_date_text, str), AfterValidator(_reject_future)
]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ExpenseIn(StrictInput):
    external_id: ExternalId
    merchant: Merchant
    amount: Amount
    currency: Currency = DEFAULT_CURRENCY
    date: ExpenseDate


class ExpenseCorrection(StrictInput):
    """Fields to fix. Omitted ones stay the same; null is not accepted."""

    merchant: Merchant = None
    amount: Amount = None
    currency: Currency = None
    date: ExpenseDate = None

    @model_validator(mode="after")
    def _require_a_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("incluye al menos un campo por corregir")
        return self


class StatusChangeIn(StrictInput):
    status: ExpenseStatus
    expected_version: Annotated[int, Field(description="Versión que se leyó del gasto")]
    invoice_id: Annotated[str | None, Field(min_length=1, max_length=100)] = None
    error_code: Annotated[str | None, Field(pattern="^[a-z0-9_]{1,64}$")] = None
    error_message: Annotated[str | None, Field(max_length=500)] = None

    @model_validator(mode="after")
    def _match_details_with_status(self) -> Self:
        if (self.status == ExpenseStatus.INVOICED) != (self.invoice_id is not None):
            raise ValueError("invoice_id es obligatorio en invoiced y solo se acepta ahí")
        if (self.status == ExpenseStatus.ERROR) != (self.error_code is not None):
            raise ValueError("error_code es obligatorio en error y solo se acepta ahí")
        if self.error_message is not None and self.error_code is None:
            raise ValueError("error_message solo se acepta en error")
        return self


class ExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    external_id: str
    merchant: str
    amount: Decimal
    currency: str
    date: dt.date
    status: ExpenseStatus
    version: int
    invoice_id: str | None
    error_code: str | None
    error_message: str | None
    created_at: dt.datetime
    updated_at: dt.datetime


class ExpensePage(BaseModel):
    data: list[ExpenseOut]
    next_cursor: str | None


class ExpenseFilters(PageParams):
    status: ExpenseStatus | None = None
    external_id: ExternalId | None = None
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    updated_since: Annotated[
        AwareDatetime | None,
        Field(description="Solo gastos que cambiaron desde ese momento, del más antiguo al nuevo"),
    ] = None
