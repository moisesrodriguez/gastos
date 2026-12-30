import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from expense_intake import companies


def test_api_key_identifies_its_company(acme, globex):
    assert acme.client.get("/v1/company").json()["id"] == str(acme.id)
    assert globex.client.get("/v1/company").json()["id"] == str(globex.id)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer zk_nope"}])
def test_missing_or_unknown_key_is_rejected(public_app, headers):
    response = TestClient(public_app).get("/v1/company", headers=headers)
    assert response.status_code == 401


def test_revoked_key_stops_working_and_others_keep_working(acme, owner_db, public_app):
    with owner_db.transaction() as session:
        new_key = companies.issue_api_key(session, acme.id)
        companies.revoke_api_key(session, "_".join(acme.api_key.split("_")[:2]))

    assert acme.client.get("/v1/company").status_code == 401
    client = TestClient(public_app, headers={"Authorization": f"Bearer {new_key}"})
    assert client.get("/v1/company").status_code == 200


def test_key_is_not_stored_in_clear_text(acme, owner_db):
    with owner_db.transaction() as session:
        stored = session.execute(text("SELECT * FROM api_keys")).one()
    assert acme.api_key not in [str(value) for value in stored]


def test_public_role_cannot_read_api_keys(acme, public_db):
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        public_db.company_transaction(acme.id) as session,
    ):
        session.execute(text("SELECT * FROM api_keys"))
