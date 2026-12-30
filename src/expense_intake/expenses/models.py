import datetime as dt
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from expense_intake.db import Base

INITIAL_VERSION = 1


class ExpenseStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    INVOICED = "invoiced"
    ERROR = "error"


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    company_id: Mapped[UUID]
    external_id: Mapped[str]
    merchant: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str]
    date: Mapped[dt.date]
    status: Mapped[str] = mapped_column(String, default=ExpenseStatus.RECEIVED)
    version: Mapped[int] = mapped_column(default=INITIAL_VERSION)
    invoice_id: Mapped[str | None]
    error_code: Mapped[str | None]
    error_message: Mapped[str | None]
    created_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=func.now())
