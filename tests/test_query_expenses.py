import pytest
from sqlalchemy import text


def submit(company, external_id, **overrides):
    expense = {
        "external_id": external_id,
        "merchant": "Comercio",
        "amount": "10.00",
        "date": "2026-12-01",
    } | overrides
    response = company.client.post("/v1/expenses", json=expense)
    assert response.status_code == 201
    return response.json()


def list_ids(company, **params):
    response = company.client.get("/v1/expenses", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    return [expense["external_id"] for expense in body["data"]], body["next_cursor"]


def test_read_own_expense(acme):
    expense = submit(acme, "A")
    assert acme.client.get(f"/v1/expenses/{expense['id']}").json() == expense


def test_other_company_expense_looks_like_it_does_not_exist(acme, globex):
    expense = submit(acme, "A")
    foreign = globex.client.get(f"/v1/expenses/{expense['id']}")
    missing = globex.client.get("/v1/expenses/00000000-0000-0000-0000-000000000000")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_list_only_shows_own_expenses(acme, globex):
    submit(acme, "A")
    submit(globex, "G")
    assert list_ids(acme) == (["A"], None)
    assert list_ids(acme, external_id="G") == ([], None)


def test_filters(acme):
    submit(acme, "old", date="2026-11-01")
    submit(acme, "new", date="2026-12-15")
    assert list_ids(acme, date_from="2026-12-01")[0] == ["new"]
    assert list_ids(acme, date_to="2026-11-01")[0] == ["old"]
    assert list_ids(acme, external_id="old")[0] == ["old"]
    assert list_ids(acme, status="received")[0] == ["new", "old"]
    assert list_ids(acme, status="invoiced")[0] == []


def test_pages_do_not_repeat_rows_when_new_expenses_arrive(acme):
    for number in range(5):
        submit(acme, str(number))
    first, cursor = list_ids(acme, limit=2)
    submit(acme, "late")
    second, cursor = list_ids(acme, limit=2, cursor=cursor)
    third, cursor = list_ids(acme, limit=2, cursor=cursor)
    assert (first, second, third, cursor) == (["4", "3"], ["2", "1"], ["0"], None)


def test_reconciliation_includes_rows_that_change_while_paging(acme, owner_db):
    created = [submit(acme, str(number)) for number in range(4)]
    since = created[0]["updated_at"]
    first, cursor = list_ids(acme, updated_since=since, limit=2)
    with owner_db.transaction() as session:
        session.execute(
            text("UPDATE expenses SET updated_at = clock_timestamp() WHERE external_id = '2'")
        )
    second, cursor = list_ids(acme, updated_since=since, limit=2, cursor=cursor)
    assert (first, second, cursor) == (["0", "1"], ["3", "2"], None)


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"status": "paid"},
        {"stauts": "received"},
        {"cursor": "nope"},
        {"cursor": "bnVsbA=="},
        {"updated_since": "2026-12-01T00:00:00"},
    ],
)
def test_invalid_parameters_are_rejected(acme, params):
    assert acme.client.get("/v1/expenses", params=params).status_code == 422


def test_cursor_cannot_be_reused_with_another_order(acme):
    submit(acme, "A")
    submit(acme, "B")
    _, cursor = list_ids(acme, limit=1)
    params = {"cursor": cursor, "updated_since": "2026-01-01T00:00:00Z"}
    assert acme.client.get("/v1/expenses", params=params).status_code == 422
