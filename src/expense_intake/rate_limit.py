"""Token bucket per company, kept in Postgres so every API instance shares it."""

import math
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from expense_intake.errors import RateLimitedError

# Refills by elapsed time and takes one token. Returns no row when the bucket is empty.
TAKE_TOKEN = text("""
    INSERT INTO rate_limits AS bucket (company_id, tokens, refilled_at)
    VALUES (:company_id, CAST(:burst AS double precision) - 1, clock_timestamp())
    ON CONFLICT (company_id) DO UPDATE
    SET tokens = LEAST(
            CAST(:burst AS double precision),
            bucket.tokens + CAST(:per_second AS double precision)
                * EXTRACT(epoch FROM clock_timestamp() - bucket.refilled_at)
        ) - 1,
        refilled_at = clock_timestamp()
    WHERE LEAST(
            CAST(:burst AS double precision),
            bucket.tokens + CAST(:per_second AS double precision)
                * EXTRACT(epoch FROM clock_timestamp() - bucket.refilled_at)
        ) >= 1
    RETURNING tokens
""")


class RateLimit(NamedTuple):
    per_second: float
    burst: int


def take_token(session: Session, company_id: UUID, limit: RateLimit) -> None:
    taken = session.execute(TAKE_TOKEN, {"company_id": company_id, **limit._asdict()}).first()
    if taken is None:
        raise RateLimitedError(retry_after_seconds=math.ceil(1 / limit.per_second))
