"""Token bucket of each company."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.execute("""
        -- Unlogged: one cheap write per request. A crash empties it, which only
        -- gives every company a full bucket again.
        CREATE UNLOGGED TABLE rate_limits (
            company_id uuid PRIMARY KEY REFERENCES companies (id),
            tokens double precision NOT NULL,
            refilled_at timestamptz NOT NULL
        ) WITH (fillfactor = 50);

        ALTER TABLE rate_limits ENABLE ROW LEVEL SECURITY;
        ALTER TABLE rate_limits FORCE ROW LEVEL SECURITY;
        CREATE POLICY own_bucket ON rate_limits FOR ALL TO app_public
            USING (company_id = current_company_id())
            WITH CHECK (company_id = current_company_id());
        GRANT SELECT, INSERT, UPDATE ON rate_limits TO app_public;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE rate_limits")
