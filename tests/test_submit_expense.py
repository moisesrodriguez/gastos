import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import text

from expense_intake.expenses import schemas

EXPENSE = {
    "external_id": "GTO-1",
    "merchant": "Restaurante El Centro",
    "amount": "458.50",
    "date": "2026-12-01",
}


def count_expenses(database) -> int:
    with database.transaction() as session:
        return session.scalar(text("SELECT count(*) FROM expenses"))


@pytest.fixture
def frozen_now(monkeypatch):
    """23:30 on Dec 30 in Mexico City, already Dec 31 in Cancún."""

    class FrozenDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 30, 23, 30, tzinfo=schemas.BUSINESS_TIMEZONE).astimezone(tz)

    monkeypatch.setattr(schemas.dt, "datetime", FrozenDatetime)


def test_new_expense_is_received(acme):
    response = acme.client.post("/v1/expenses", json=EXPENSE)
    assert response.status_code == 201
    body = response.json()
    assert body | EXPENSE == body
    assert (body["status"], body["version"], body["currency"]) == ("received", 1, "MXN")


@pytest.mark.parametrize(
    "variation",
    [
        {},
        {"amount": "458.5"},
        {"currency": "MXN"},
        {"currency": "mxn"},
        {"merchant": "  Restaurante El Centro "},
    ],
)
def test_resending_the_same_expense_returns_the_original(acme, owner_db, variation):
    original = acme.client.post("/v1/expenses", json=EXPENSE).json()
    response = acme.client.post("/v1/expenses", json=EXPENSE | variation)
    assert (response.status_code, response.json()) == (200, original)
    assert count_expenses(owner_db) == 1


@pytest.mark.parametrize(
    "change",
    [{"amount": "458.51"}, {"merchant": "Otro"}, {"currency": "USD"}, {"date": "2026-12-02"}],
)
def test_same_external_id_with_other_data_is_a_conflict(acme, owner_db, change):
    acme.client.post("/v1/expenses", json=EXPENSE)
    response = acme.client.post("/v1/expenses", json=EXPENSE | change)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "external_id_conflict"
    with owner_db.transaction() as session:
        assert session.scalar(text("SELECT amount FROM expenses")) == Decimal("458.50")


def test_merchant_accepts_accents_and_special_spaces(acme):
    merchant = "Café\u00a0Ñandú & Cía."
    response = acme.client.post("/v1/expenses", json=EXPENSE | {"merchant": merchant})
    assert (response.status_code, response.json()["merchant"]) == (201, merchant)


def test_simultaneous_submissions_create_one_expense(acme, owner_db):
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(
            pool.map(lambda _: acme.client.post("/v1/expenses", json=EXPENSE), range(20))
        )
    assert sorted(response.status_code for response in responses) == [200] * 19 + [201]
    assert len({response.json()["id"] for response in responses}) == 1
    assert count_expenses(owner_db) == 1


def test_identical_purchases_with_different_ids_are_both_kept(acme, owner_db):
    for external_id in ("GTO-1", "GTO-2"):
        response = acme.client.post("/v1/expenses", json=EXPENSE | {"external_id": external_id})
        assert response.status_code == 201
    assert count_expenses(owner_db) == 2


def test_two_companies_can_use_the_same_external_id(acme, globex):
    first = acme.client.post("/v1/expenses", json=EXPENSE)
    second = globex.client.post("/v1/expenses", json=EXPENSE | {"amount": "1.00"})
    assert (first.status_code, second.status_code) == (201, 201)


@pytest.mark.parametrize(
    "change",
    [
        {"amount": 458.5},
        {"amount": "0"},
        {"amount": "-1"},
        {"amount": "1.001"},
        {"amount": "NaN"},
        {"merchant": "   "},
        {"merchant": "a\u0000b"},
        {"external_id": ""},
        {"currency": "PESOS"},
        {"date": "2026-02-30"},
        {"date": 0},
        {"date": "2999-01-01"},
        {"company_id": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_invalid_expense_is_rejected(acme, owner_db, change):
    assert acme.client.post("/v1/expenses", json=EXPENSE | change).status_code == 422
    assert count_expenses(owner_db) == 0


@pytest.mark.parametrize(("date", "status"), [("2026-12-31", 201), ("2027-01-01", 422)])
def test_date_tolerates_timezones_ahead(acme, frozen_now, date, status):
    response = acme.client.post("/v1/expenses", json=EXPENSE | {"date": date})
    assert response.status_code == status
