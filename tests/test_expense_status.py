from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from helpers import EXPENSE, FAILED, INVOICED, change_status, finish, submit
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from expense_intake.expenses import service


def stored_events(database) -> list[dict]:
    with database.transaction() as session:
        return session.scalars(text("SELECT payload FROM webhook_events ORDER BY created_at")).all()


def test_internal_api_requires_its_token(invoicing, acme):
    client = TestClient(invoicing.app)
    assert client.get("/internal/expenses").status_code == 401
    headers = {"Authorization": f"Bearer {acme.api_key}"}
    assert client.get("/internal/expenses", headers=headers).status_code == 401


def test_invoiced_expense_is_visible_and_announced_once(acme, invoicing, owner_db):
    expense = submit(acme)
    finish(invoicing, expense, INVOICED)

    current = acme.client.get(f"/v1/expenses/{expense['id']}").json()
    assert (current["status"], current["version"], current["invoice_id"]) == ("invoiced", 3, "F-1")
    [event] = stored_events(owner_db)
    assert set(event) == {
        "event_id", "type", "occurred_at", "expense_id", "external_id", "status", "version",
    }  # fmt: skip
    assert (event["type"], event["external_id"], event["version"]) == (
        "expense.invoiced",
        "GTO-1",
        3,
    )


def test_failed_expense_shows_the_reason(acme, invoicing, owner_db):
    expense = submit(acme)
    finish(invoicing, expense, FAILED)
    current = acme.client.get(f"/v1/expenses/{expense['id']}").json()
    assert (current["error_code"], current["error_message"]) == ("merchant_not_found", "No existe")
    assert [event["type"] for event in stored_events(owner_db)] == ["expense.failed"]


def test_only_one_process_can_take_an_expense(acme, invoicing):
    expense = submit(acme)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(
            pool.map(lambda _: change_status(invoicing, expense, status="processing"), range(8))
        )
    assert sorted(response.status_code for response in responses) == [200] + [409] * 7


@pytest.mark.parametrize("change", [INVOICED, FAILED, {"status": "received"}])
def test_received_expense_must_be_processed_first(acme, invoicing, owner_db, change):
    response = change_status(invoicing, submit(acme), **change)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_transition"
    assert stored_events(owner_db) == []


def test_invoiced_is_final(acme, invoicing):
    invoiced = finish(invoicing, submit(acme), INVOICED)
    for change in ({"status": "processing"}, {"status": "received"}, FAILED):
        assert change_status(invoicing, invoiced, **change).status_code == 409


def test_stuck_expense_can_be_released(acme, invoicing, owner_db):
    taken = change_status(invoicing, submit(acme), status="processing").json()
    released = change_status(invoicing, taken, status="received").json()
    assert (released["status"], released["version"]) == ("received", 3)
    assert stored_events(owner_db) == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": "invoiced"},
        {"status": "error"},
        {"status": "processing", "invoice_id": "F-1"},
        {"status": "processing", "error_message": "x"},
    ],
)
def test_details_must_match_the_status(acme, invoicing, change):
    assert change_status(invoicing, submit(acme), **change).status_code == 422


def test_status_does_not_change_if_the_event_cannot_be_saved(
    acme, invoicing, owner_db, monkeypatch
):
    taken = change_status(invoicing, submit(acme), status="processing").json()

    def explode(*_):
        raise RuntimeError("outbox")

    monkeypatch.setattr(service, "record_status_event", explode)
    with pytest.raises(RuntimeError):
        change_status(invoicing, taken, **INVOICED)
    assert acme.client.get(f"/v1/expenses/{taken['id']}").json()["status"] == "processing"
    assert stored_events(owner_db) == []


def test_invoicing_lists_pending_expenses_of_every_company(acme, globex, invoicing):
    submit(acme)
    submit(globex)
    data = invoicing.get("/internal/expenses").json()["data"]
    assert [expense["company_id"] for expense in data] == [str(acme.id), str(globex.id)]


class TestCorrection:
    @pytest.fixture
    def failed(self, acme, invoicing) -> dict:
        return finish(invoicing, submit(acme), FAILED)

    def correct(self, company, expense, **changes):
        return company.client.patch(f"/v1/expenses/{expense['id']}", json=changes)

    def test_corrected_expense_is_processed_again(self, acme, invoicing, failed, owner_db):
        response = self.correct(acme, failed, merchant="Otro")
        assert response.status_code == 200
        body = response.json()
        assert (body["status"], body["merchant"], body["error_code"]) == ("received", "Otro", None)
        assert (body["amount"], body["version"]) == ("458.50", 4)

        finish(invoicing, body, INVOICED)
        events = [(event["type"], event["version"]) for event in stored_events(owner_db)]
        assert events == [("expense.failed", 3), ("expense.invoiced", 6)]

    def test_resending_the_correction_changes_nothing(self, acme, failed):
        first = self.correct(acme, failed, merchant="Otro")
        second = self.correct(acme, failed, merchant="Otro")
        assert (second.status_code, second.json()) == (200, first.json())

    def test_submitting_again_compares_with_the_corrected_data(self, acme, failed):
        self.correct(acme, failed, merchant="Otro")
        corrected = acme.client.post("/v1/expenses", json=EXPENSE | {"merchant": "Otro"})
        outdated = acme.client.post("/v1/expenses", json=EXPENSE)
        assert (corrected.status_code, outdated.status_code) == (200, 409)

    def test_only_failed_expenses_can_be_corrected(self, acme):
        assert self.correct(acme, submit(acme), merchant="Otro").status_code == 409

    def test_other_company_cannot_correct_it(self, globex, failed):
        assert self.correct(globex, failed, merchant="Otro").status_code == 404

    @pytest.mark.parametrize(
        "changes", [{}, {"merchant": None}, {"amount": "0"}, {"status": "invoiced"}]
    )
    def test_invalid_correction_is_rejected(self, acme, failed, changes):
        assert self.correct(acme, failed, **changes).status_code == 422


def test_company_role_can_never_mark_an_expense_as_invoiced(acme, public_db):
    submit(acme)
    with (
        pytest.raises(ProgrammingError, match="row-level security"),
        public_db.company_transaction(acme.id) as session,
    ):
        session.execute(text("UPDATE expenses SET status = 'invoiced'"))


def test_event_cannot_point_to_another_company_expense(acme, globex, owner_db):
    expense = submit(acme)
    with pytest.raises(Exception, match="foreign key"), owner_db.transaction() as session:
        session.execute(
            text("""
                INSERT INTO webhook_events (id, company_id, expense_id, type, payload)
                VALUES (gen_random_uuid(), :company_id, :expense_id, 'expense.invoiced', '{}')
            """),
            {"company_id": globex.id, "expense_id": expense["id"]},
        )
