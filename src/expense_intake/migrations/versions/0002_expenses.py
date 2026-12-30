"""Expenses, unique per company and external_id."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE expenses (
            id uuid PRIMARY KEY,
            company_id uuid NOT NULL REFERENCES companies (id),
            external_id text NOT NULL,
            merchant text NOT NULL,
            amount numeric(14, 2) NOT NULL CHECK (amount > 0),
            currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
            date date NOT NULL,
            status text NOT NULL
                CHECK (status IN ('received', 'processing', 'invoiced', 'error')),
            version integer NOT NULL,
            invoice_id text,
            error_code text,
            error_message text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            -- A resent expense is caught here, even with simultaneous requests.
            CONSTRAINT expenses_external_id_key UNIQUE (company_id, external_id),
            -- Target of composite foreign keys that must stay within one company.
            CONSTRAINT expenses_company_key UNIQUE (company_id, id),
            CHECK ((status = 'invoiced') = (invoice_id IS NOT NULL)),
            CHECK ((status = 'error') = (error_code IS NOT NULL))
        );
        CREATE INDEX expenses_created_idx ON expenses (company_id, created_at, id);
        CREATE INDEX expenses_updated_idx ON expenses (company_id, updated_at, id);

        ALTER TABLE expenses ENABLE ROW LEVEL SECURITY;
        ALTER TABLE expenses FORCE ROW LEVEL SECURITY;
        CREATE POLICY company_reads ON expenses FOR SELECT TO app_public
            USING (company_id = current_company_id());
        CREATE POLICY company_submits ON expenses FOR INSERT TO app_public
            WITH CHECK (company_id = current_company_id() AND status = 'received');
        GRANT SELECT, INSERT ON expenses TO app_public;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE expenses")
