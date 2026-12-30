"""Isolation enforced by Postgres itself, using queries that forget to filter."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

UNPROTECTED_TABLES = """
    SELECT relation.relname
    FROM pg_class relation
    JOIN pg_attribute attribute ON attribute.attrelid = relation.oid
    WHERE relation.relnamespace = 'public'::regnamespace
      AND relation.relkind IN ('r', 'p')
      AND attribute.attname = 'company_id'
      AND NOT relation.relrowsecurity
"""


def test_every_table_with_company_id_has_row_level_security(owner_db):
    with owner_db.transaction() as session:
        assert session.scalars(text(UNPROTECTED_TABLES)).all() == []


def test_application_roles_cannot_bypass_row_level_security(owner_db):
    with owner_db.transaction() as session:
        roles = session.execute(
            text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname ~ '^app_'")
        ).all()
    assert len(roles) == 3
    assert not any(role.rolsuper or role.rolbypassrls for role in roles)


def test_unfiltered_query_only_returns_own_company(acme, globex, public_db):
    with public_db.company_transaction(acme.id) as session:
        assert session.scalars(text("SELECT id FROM companies")).all() == [acme.id]


def test_without_company_there_are_no_rows(acme, public_db):
    with public_db.transaction() as session:
        assert session.scalars(text("SELECT id FROM companies")).all() == []


def test_company_does_not_leak_to_the_next_transaction(acme, public_db):
    with public_db.company_transaction(acme.id) as session:
        first = session.scalar(text("SELECT pg_backend_pid()"))
    with public_db.transaction() as session:
        assert session.scalar(text("SELECT pg_backend_pid()")) == first
        assert session.scalars(text("SELECT id FROM companies")).all() == []


def insert_expense(session, company_id, status="received"):
    session.execute(
        text("""
            INSERT INTO expenses
                (id, company_id, external_id, merchant, amount, currency, date, status, version)
            VALUES (gen_random_uuid(), :company_id, 'X', 'M', 1, 'MXN', '2026-12-01', :status, 1)
        """),
        {"company_id": company_id, "status": status},
    )


def test_unfiltered_expense_query_only_returns_own_rows(acme, globex, public_db):
    for company in (acme, globex):
        with public_db.company_transaction(company.id) as session:
            insert_expense(session, company.id)
    with public_db.company_transaction(acme.id) as session:
        assert session.scalars(text("SELECT company_id FROM expenses")).all() == [acme.id]
    with public_db.transaction() as session:
        assert session.scalar(text("SELECT count(*) FROM expenses")) == 0


def test_cannot_insert_for_another_company(acme, globex, public_db):
    with (
        pytest.raises(ProgrammingError, match="row-level security"),
        public_db.company_transaction(acme.id) as session,
    ):
        insert_expense(session, globex.id)
