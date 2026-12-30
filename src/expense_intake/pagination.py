"""Cursor pagination over (timestamp, id). Stays fast and stable on deep pages."""

import base64
import datetime as dt
import json
from typing import Annotated, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, tuple_
from sqlalchemy.orm import InstrumentedAttribute, Session

from expense_intake.errors import InvalidInputError

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


class PageParams(BaseModel):
    # A misspelled filter must fail instead of silently returning everything.
    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int, Field(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE
    cursor: Annotated[
        str | None, Field(description="Valor de next_cursor de la página anterior")
    ] = None


class Page[Row](NamedTuple):
    items: list[Row]
    next_cursor: str | None


def _encode_cursor(sort_key: str, timestamp: dt.datetime, row_id: UUID) -> str:
    content = json.dumps([sort_key, timestamp.isoformat(), str(row_id)])
    return base64.urlsafe_b64encode(content.encode()).decode()


def _decode_cursor(cursor: str, sort_key: str) -> tuple[dt.datetime, UUID]:
    try:
        cursor_key, timestamp, row_id = json.loads(base64.urlsafe_b64decode(cursor))
        position = dt.datetime.fromisoformat(timestamp), UUID(row_id)
    except (ValueError, TypeError, AttributeError) as error:
        raise InvalidInputError("invalid_cursor", "El cursor no es válido.") from error
    if cursor_key != sort_key:
        raise InvalidInputError("invalid_cursor", "El cursor pertenece a otra consulta.")
    return position


def paginate[Row](
    session: Session,
    statement: Select[tuple[Row]],
    params: PageParams,
    *,
    sort_by: InstrumentedAttribute[dt.datetime],
    id_column: InstrumentedAttribute[UUID],
    descending: bool,
) -> Page[Row]:
    position = tuple_(sort_by, id_column)
    if params.cursor is not None:
        after = _decode_cursor(params.cursor, sort_by.key)
        statement = statement.where(position < after if descending else position > after)
    order = [column.desc() if descending else column.asc() for column in (sort_by, id_column)]

    # One extra row tells whether there is another page without counting.
    rows = list(session.scalars(statement.order_by(*order).limit(params.limit + 1)))
    items = rows[: params.limit]
    if len(rows) <= params.limit:
        return Page(items, None)
    last = items[-1]
    return Page(
        items,
        _encode_cursor(sort_by.key, getattr(last, sort_by.key), getattr(last, id_column.key)),
    )
