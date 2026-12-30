import pytest
from helpers import FAILED, INVOICED, finish, submit
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

URL = "http://127.0.0.1:9/hook"


def test_secret_is_only_shown_when_created(acme, owner_db):
    created = acme.client.put("/v1/webhook", json={"url": URL})
    assert created.status_code == 201
    secret = created.json()["secret"]
    assert secret.startswith("whsec_")

    updated = acme.client.put("/v1/webhook", json={"url": URL + "2"})
    assert (updated.status_code, updated.json()["secret"]) == (200, None)
    current = acme.client.get("/v1/webhook").json()
    assert current["url"] == URL + "2"
    assert "secret" not in current
    with owner_db.transaction() as session:
        stored = session.scalar(text("SELECT secret_encrypted FROM webhook_endpoints"))
    assert secret not in stored


def test_webhook_belongs_to_one_company(acme, globex):
    acme.client.put("/v1/webhook", json={"url": URL})
    assert globex.client.get("/v1/webhook").status_code == 404


@pytest.mark.parametrize("url", ["ftp://127.0.0.1/", "http://does-not-exist.invalid/"])
def test_invalid_url_is_rejected(acme, url):
    assert acme.client.put("/v1/webhook", json={"url": url}).status_code == 422


def test_events_are_only_visible_to_their_company(acme, globex, invoicing):
    finish(invoicing, submit(acme), INVOICED)
    [event] = acme.client.get("/v1/webhook-events").json()["data"]
    assert (event["type"], event["status"], event["attempts"]) == ("expense.invoiced", "pending", 0)
    assert globex.client.get("/v1/webhook-events").json()["data"] == []
    globex.client.put("/v1/webhook", json={"url": URL})
    assert globex.client.post(f"/v1/webhook-events/{event['id']}/resend").status_code == 404


def test_events_can_be_filtered_by_status(acme, invoicing):
    finish(invoicing, submit(acme), FAILED)
    params = {"status": "failed"}
    assert acme.client.get("/v1/webhook-events", params=params).json()["data"] == []


def test_resending_requires_a_webhook(acme, invoicing):
    finish(invoicing, submit(acme), INVOICED)
    [event] = acme.client.get("/v1/webhook-events").json()["data"]
    assert acme.client.post(f"/v1/webhook-events/{event['id']}/resend").status_code == 409


def test_worker_role_cannot_read_expenses(acme, worker_db):
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        worker_db.transaction() as session,
    ):
        session.execute(text("SELECT * FROM expenses"))
