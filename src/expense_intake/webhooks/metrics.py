"""State of the webhook queue, by company."""

from collections.abc import Iterator

from prometheus_client.metrics_core import GaugeMetricFamily, Metric
from sqlalchemy import text
from sqlalchemy.orm import Session

# The delay counts from when an event was due. Its age would be misleading: an event
# waiting for its next retry is old on purpose.
PENDING_EVENTS = text("""
    SELECT company_id, count(*) AS total,
           extract(epoch FROM now() - min(next_attempt_at)) AS delay
    FROM webhook_events WHERE status = 'pending' GROUP BY company_id
""")
# Limited to a week, so an event that nobody resends does not alert forever.
FAILED_EVENTS = text("""
    SELECT company_id, count(*) AS total FROM webhook_events
    WHERE status = 'failed' AND created_at > now() - interval '7 days' GROUP BY company_id
""")
ENDPOINTS = text("SELECT company_id, consecutive_failures FROM webhook_endpoints")


def _by_company(name: str, documentation: str) -> GaugeMetricFamily:
    return GaugeMetricFamily(name, documentation, labels=["company_id"])


def measure_webhooks(session: Session) -> Iterator[Metric]:
    pending = _by_company("intake_webhook_events_pending", "Events not delivered yet")
    delay = _by_company("intake_webhook_delay_seconds", "How late the most overdue event is")
    for row in session.execute(PENDING_EVENTS):
        pending.add_metric([str(row.company_id)], row.total)
        delay.add_metric([str(row.company_id)], max(float(row.delay), 0))

    failed = _by_company(
        "intake_webhook_events_failed", "Events of the last 7 days that ran out of attempts"
    )
    for row in session.execute(FAILED_EVENTS):
        failed.add_metric([str(row.company_id)], row.total)

    failures = _by_company(
        "intake_webhook_consecutive_failures", "Failed deliveries since the last success"
    )
    for row in session.execute(ENDPOINTS):
        failures.add_metric([str(row.company_id)], row.consecutive_failures)
    yield from (pending, delay, failed, failures)
