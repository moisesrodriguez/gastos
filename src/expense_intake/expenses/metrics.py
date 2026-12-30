"""How long expenses have been waiting for the invoicing process."""

from collections.abc import Iterator

from prometheus_client.metrics_core import GaugeMetricFamily, Metric
from sqlalchemy import text
from sqlalchemy.orm import Session

WAITING_EXPENSES = text("""
    SELECT waiting.status, count(expense.status) AS total,
           coalesce(extract(epoch FROM now() - min(expense.updated_at)), 0) AS oldest_age
    FROM (VALUES ('received'), ('processing')) AS waiting (status)
    LEFT JOIN expenses expense
        ON expense.status = waiting.status AND expense.status IN ('received', 'processing')
    GROUP BY waiting.status
""")


def measure_expenses(session: Session) -> Iterator[Metric]:
    total = GaugeMetricFamily(
        "intake_expenses_waiting", "Expenses not finished yet", labels=["status"]
    )
    oldest = GaugeMetricFamily(
        "intake_expenses_oldest_age_seconds",
        "Time since the expense that has waited longest changed",
        labels=["status"],
    )
    for row in session.execute(WAITING_EXPENSES):
        total.add_metric([row.status], row.total)
        oldest.add_metric([row.status], max(float(row.oldest_age), 0))
    yield total
    yield oldest
