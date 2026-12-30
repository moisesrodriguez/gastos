"""Webhook configuration and the permissions of the delivery worker."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE webhook_endpoints (
            company_id uuid PRIMARY KEY REFERENCES companies (id),
            url text NOT NULL,
            secret_encrypted text NOT NULL,
            consecutive_failures integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE webhook_endpoints ENABLE ROW LEVEL SECURITY;
        ALTER TABLE webhook_endpoints FORCE ROW LEVEL SECURITY;

        CREATE POLICY company_configures ON webhook_endpoints FOR ALL TO app_public
            USING (company_id = current_company_id())
            WITH CHECK (company_id = current_company_id());
        GRANT SELECT, INSERT ON webhook_endpoints TO app_public;
        GRANT UPDATE (url, consecutive_failures, updated_at) ON webhook_endpoints TO app_public;

        CREATE POLICY company_reads ON webhook_events FOR SELECT TO app_public
            USING (company_id = current_company_id());
        CREATE POLICY company_resends ON webhook_events FOR UPDATE TO app_public
            USING (company_id = current_company_id())
            WITH CHECK (company_id = current_company_id() AND status = 'pending');
        GRANT SELECT ON webhook_events TO app_public;
        GRANT UPDATE (status, attempts, next_attempt_at, locked_until, delivered_at)
            ON webhook_events TO app_public;

        -- The worker serves every company, but has no access to expenses.
        CREATE POLICY worker_reads ON webhook_endpoints FOR SELECT TO app_worker USING (true);
        CREATE POLICY worker_updates ON webhook_endpoints FOR UPDATE TO app_worker USING (true);
        GRANT SELECT, UPDATE (consecutive_failures) ON webhook_endpoints TO app_worker;
        CREATE POLICY worker_reads ON webhook_events FOR SELECT TO app_worker USING (true);
        CREATE POLICY worker_updates ON webhook_events FOR UPDATE TO app_worker USING (true);
        GRANT SELECT ON webhook_events TO app_worker;
        GRANT UPDATE (status, attempts, next_attempt_at, locked_until,
                      last_status_code, last_error, delivered_at)
            ON webhook_events TO app_worker;
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE webhook_endpoints;
        DROP POLICY worker_updates ON webhook_events;
        DROP POLICY worker_reads ON webhook_events;
        DROP POLICY company_resends ON webhook_events;
        DROP POLICY company_reads ON webhook_events;
        REVOKE ALL ON webhook_events FROM app_worker, app_public;
        REVOKE UPDATE (status, attempts, next_attempt_at, locked_until,
                       last_status_code, last_error, delivered_at)
            ON webhook_events FROM app_worker, app_public;
    """)
