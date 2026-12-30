import datetime as dt
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from expense_intake.pagination import PageParams
from expense_intake.webhooks.models import EventStatus


class WebhookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str


class WebhookOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    url: str
    created_at: dt.datetime
    updated_at: dt.datetime


class ConfiguredWebhookOut(WebhookOut):
    secret: str | None = None


class WebhookEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    expense_id: UUID
    type: str
    status: EventStatus
    attempts: int
    next_attempt_at: dt.datetime | None
    last_status_code: int | None
    last_error: str | None
    created_at: dt.datetime
    delivered_at: dt.datetime | None
    payload: dict


class WebhookEventPage(BaseModel):
    data: list[WebhookEventOut]
    next_cursor: str | None


class WebhookEventFilters(PageParams):
    status: EventStatus | None = None
