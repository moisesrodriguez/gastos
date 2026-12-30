"""Status changes, corrections and the outbox of webhook events."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE webhook_events (
            id uuid PRIMARY KEY,
            company_id uuid NOT NULL,
            expense_id uuid NOT NULL,
            type text NOT NULL,
            payload jsonb NOT NULL,
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'delivered', 'failed', 'skipped')),
            attempts integer NOT NULL DEFAULT 0,
            next_attempt_at timestamptz NOT NULL DEFAULT now(),
            locked_until timestamptz,
            last_status_code integer,
            last_error text,
            created_at timestamptz NOT NULL DEFAULT now(),
            delivered_at timestamptz,
            -- An event can never point to an expense of another company.
            FOREIGN KEY (company_id, expense_id) REFERENCES expenses (company_id, id)
        );
        CREATE INDEX webhook_events_pending_idx ON webhook_events (company_id, next_attempt_at)
            WHERE status = 'pending';
        CREATE INDEX webhook_events_created_idx ON webhook_events (company_id, created_at, id);
        CREATE INDEX webhook_events_expense_idx ON webhook_events (company_id, expense_id);
        CREATE INDEX expenses_status_idx ON expenses (status, created_at, id);

        ALTER TABLE webhook_events ENABLE ROW LEVEL SECURITY;
        ALTER TABLE webhook_events FORCE ROW LEVEL SECURITY;

        -- Invoicing works across companies, but can only touch the status fields.
        CREATE POLICY invoicing_reads ON expenses FOR SELECT TO app_internal USING (true);
        CREATE POLICY invoicing_updates ON expenses FOR UPDATE TO app_internal USING (true);
        GRANT SELECT ON expenses TO app_internal;
        GRANT UPDATE (status, version, invoice_id, error_code, error_message, updated_at)
            ON expenses TO app_internal;
        CREATE POLICY invoicing_records ON webhook_events FOR INSERT TO app_internal
            WITH CHECK (true);
        GRANT INSERT ON webhook_events TO app_internal;

        -- A company can only send an expense back to 'received', never mark it as invoiced.
        CREATE POLICY company_corrects ON expenses FOR UPDATE TO app_public
            USING (company_id = current_company_id())
            WITH CHECK (company_id = current_company_id() AND status = 'received');
        GRANT UPDATE (merchant, amount, currency, date, status, version,
                      error_code, error_message, updated_at)
            ON expenses TO app_public;
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE webhook_events;
        DROP INDEX expenses_status_idx;
        DROP POLICY company_corrects ON expenses;
        DROP POLICY invoicing_updates ON expenses;
        DROP POLICY invoicing_reads ON expenses;
        REVOKE ALL ON expenses FROM app_internal;
        REVOKE UPDATE ON expenses FROM app_public;
        REVOKE UPDATE (merchant, amount, currency, date, status, version,
                       error_code, error_message, updated_at)
            ON expenses FROM app_public;
        REVOKE UPDATE (status, version, invoice_id, error_code, error_message, updated_at)
            ON expenses FROM app_internal;
    """)
