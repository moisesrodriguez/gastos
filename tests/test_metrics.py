import socket
import urllib.request

import pytest
from fastapi.testclient import TestClient
from helpers import INVOICED, change_status, finish, submit
from prometheus_client import CollectorRegistry, generate_latest
from sqlalchemy import URL, text

from expense_intake import public_api
from expense_intake.db import Database
from expense_intake.metrics import DatabaseCollector
from expense_intake.webhooks.metrics import measure_webhooks


@pytest.fixture
def api(public_settings):
    """A public API of its own, so counters start at zero."""
    app = public_api.create_app(public_settings.model_copy(update={"rate_limit_burst": 3}))
    yield app
    app.state.database.dispose()


@pytest.fixture
def queue_metrics(worker_db) -> CollectorRegistry:
    registry = CollectorRegistry()
    registry.register(DatabaseCollector(worker_db, measure_webhooks))
    return registry


def execute(database, statement):
    with database.transaction() as session:
        session.execute(text(statement))


def test_requests_are_counted_by_route_template(api, acme):
    client = TestClient(api, headers=acme.client.headers)
    missing = "/v1/expenses/00000000-0000-0000-0000-000000000000"
    client.get(missing)
    client.get("/does/not/exist")
    client.request("INVENTED", "/health")

    def count(method, route, status):
        labels = {"method": method, "route": route, "status": status}
        return api.state.registry.get_sample_value("intake_http_requests_total", labels)

    assert count("GET", "/v1/expenses/{expense_id}", "404") == 1
    assert count("GET", "unmatched", "404") == 1
    assert count("OTHER", "/health", "405") == 1
    assert missing.encode() not in generate_latest(api.state.registry)


def test_unexpected_errors_are_counted(api, acme, monkeypatch):
    def explode(*_):
        raise RuntimeError

    monkeypatch.setattr(public_api.companies, "get_company", explode)
    client = TestClient(api, headers=acme.client.headers, raise_server_exceptions=False)
    assert client.get("/v1/company").status_code == 500
    labels = {"method": "GET", "route": "/v1/company", "status": "500"}
    assert api.state.registry.get_sample_value("intake_http_requests_total", labels) == 1


def test_limited_requests_are_counted_by_company(api, acme):
    client = TestClient(api, headers=acme.client.headers)
    api.state.rate_limit = api.state.rate_limit._replace(per_second=0.01)
    for _ in range(5):
        client.get("/v1/company")
    labels = {"company_id": str(acme.id)}
    assert api.state.registry.get_sample_value("intake_rate_limited_requests_total", labels) == 2


def test_metrics_are_only_served_on_their_own_port(public_settings, unused_port, monkeypatch):
    # The standard library server looks up its own name, which takes seconds on macOS.
    monkeypatch.setattr(socket, "getfqdn", lambda name: name)
    app = public_api.create_app(public_settings.model_copy(update={"metrics_port": unused_port}))
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 404
        with urllib.request.urlopen(f"http://127.0.0.1:{unused_port}/metrics") as response:
            assert b"intake_http_requests_total" in response.read()


def test_waiting_expenses(acme, invoicing, owner_db):
    def value(name, status):
        return invoicing.app.state.registry.get_sample_value(name, {"status": status})

    submit(acme, external_id="A")
    change_status(invoicing, submit(acme, external_id="B"), status="processing")
    finish(invoicing, submit(acme, external_id="C"), INVOICED)
    execute(owner_db, "UPDATE expenses SET updated_at = now() - interval '1 hour'")
    execute(owner_db, "UPDATE expenses SET updated_at = now() WHERE status = 'processing'")

    assert value("intake_expenses_waiting", "received") == 1
    assert value("intake_expenses_waiting", "processing") == 1
    assert value("intake_expenses_oldest_age_seconds", "received") == pytest.approx(3600, abs=30)
    assert value("intake_expenses_oldest_age_seconds", "processing") < 30


def test_event_waiting_for_its_retry_is_not_late(acme, invoicing, owner_db, queue_metrics):
    def value(name):
        return queue_metrics.get_sample_value(name, {"company_id": str(acme.id)})

    finish(invoicing, submit(acme), INVOICED)
    execute(
        owner_db,
        """UPDATE webhook_events
           SET created_at = now() - interval '2 days',
               next_attempt_at = now() + interval '1 day'""",
    )
    assert value("intake_webhook_events_pending") == 1
    assert value("intake_webhook_delay_seconds") == 0

    execute(owner_db, "UPDATE webhook_events SET next_attempt_at = now() - interval '10 minutes'")
    assert value("intake_webhook_delay_seconds") == pytest.approx(600, abs=30)


def test_failed_events_stop_counting_after_a_week(acme, invoicing, owner_db, queue_metrics):
    labels = {"company_id": str(acme.id)}
    finish(invoicing, submit(acme), INVOICED)
    execute(owner_db, "UPDATE webhook_events SET status = 'failed'")
    assert queue_metrics.get_sample_value("intake_webhook_events_failed", labels) == 1
    execute(owner_db, "UPDATE webhook_events SET created_at = now() - interval '8 days'")
    assert queue_metrics.get_sample_value("intake_webhook_events_failed", labels) is None


def test_unreachable_database_is_reported(queue_metrics):
    assert queue_metrics.get_sample_value("intake_database_up") == 1
    url = URL.create("postgresql+psycopg", host="127.0.0.1", port=1, database="none")
    registry = CollectorRegistry()
    registry.register(DatabaseCollector(Database(url), measure_webhooks))
    assert registry.get_sample_value("intake_database_up") == 0
