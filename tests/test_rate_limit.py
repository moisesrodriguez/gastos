from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from expense_intake import companies, public_api

BURST = 5


@pytest.fixture
def limited_client(public_settings):
    """Give a company a client of an API with a small limit."""
    apps = []

    def make(company, per_second: float) -> TestClient:
        limits = {"rate_limit_per_second": per_second, "rate_limit_burst": BURST}
        app = public_api.create_app(public_settings.model_copy(update=limits))
        apps.append(app)
        return TestClient(app, headers=company.client.headers)

    yield make
    for app in apps:
        app.state.database.dispose()


def statuses(client, count):
    return [client.get("/v1/company").status_code for _ in range(count)]


def test_burst_is_allowed_and_then_limited(acme, limited_client):
    client = limited_client(acme, per_second=0.1)
    assert statuses(client, BURST + 2) == [200] * BURST + [429] * 2
    response = client.get("/v1/company")
    assert response.headers["Retry-After"] == "10"
    assert response.json()["error"]["code"] == "rate_limited"


def test_waiting_restores_requests_at_the_given_rate(acme, limited_client, owner_db):
    client = limited_client(acme, per_second=1)
    statuses(client, BURST + 1)
    with owner_db.transaction() as session:
        session.execute(text("UPDATE rate_limits SET refilled_at = now() - interval '2 seconds'"))
    assert statuses(client, 3) == [200, 200, 429]


def test_bucket_never_holds_more_than_the_burst(acme, limited_client, owner_db):
    client = limited_client(acme, per_second=0.01)
    statuses(client, 1)
    with owner_db.transaction() as session:
        session.execute(text("UPDATE rate_limits SET refilled_at = now() - interval '1 day'"))
    assert statuses(client, BURST + 1) == [200] * BURST + [429]


def test_simultaneous_requests_cannot_exceed_the_limit(acme, limited_client):
    client = limited_client(acme, per_second=0.01)
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda _: client.get("/v1/company").status_code, range(20)))
    assert codes.count(200) == BURST


def test_limit_is_shared_by_the_keys_and_instances_of_a_company(acme, limited_client, owner_db):
    with owner_db.transaction() as session:
        other_key = companies.issue_api_key(session, acme.id)
    statuses(limited_client(acme, per_second=0.01), BURST)
    other_instance = limited_client(acme, per_second=0.01)
    other_instance.headers["Authorization"] = f"Bearer {other_key}"
    assert statuses(other_instance, 1) == [429]


def test_one_company_does_not_use_the_limit_of_another(acme, globex, limited_client):
    statuses(limited_client(acme, per_second=0.01), BURST + 1)
    assert statuses(limited_client(globex, per_second=0.01), 1) == [200]


def test_limited_request_does_not_store_the_expense(acme, limited_client, owner_db):
    client = limited_client(acme, per_second=0.01)
    statuses(client, BURST)
    expense = {"external_id": "A", "merchant": "M", "amount": "1.00", "date": "2026-12-01"}
    assert client.post("/v1/expenses", json=expense).status_code == 429
    with owner_db.transaction() as session:
        assert session.scalar(text("SELECT count(*) FROM expenses")) == 0
