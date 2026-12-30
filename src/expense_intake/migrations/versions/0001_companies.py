"""Companies, API keys and the base of row-level security."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE companies (
            id uuid PRIMARY KEY,
            name text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE api_keys (
            id uuid PRIMARY KEY,
            company_id uuid NOT NULL REFERENCES companies (id),
            prefix text NOT NULL UNIQUE,
            key_hash text NOT NULL UNIQUE,
            created_at timestamptz NOT NULL DEFAULT now(),
            revoked_at timestamptz
        );

        -- NULL when no company is set, so policies match no rows.
        CREATE FUNCTION current_company_id() RETURNS uuid
        LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('app.company_id', true), '')::uuid $$;

        ALTER TABLE companies ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_company ON companies FOR SELECT TO app_public
            USING (id = current_company_id());
        GRANT SELECT ON companies TO app_public;

        -- No policy and no grants: applications can never read the keys.
        ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY;

        CREATE FUNCTION authenticate_api_key(candidate_hash text) RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
            SELECT company_id FROM public.api_keys
            WHERE key_hash = candidate_hash AND revoked_at IS NULL
        $$;
        REVOKE EXECUTE ON FUNCTION authenticate_api_key(text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION authenticate_api_key(text) TO app_public;
    """)


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION authenticate_api_key(text);
        DROP TABLE api_keys;
        DROP TABLE companies;
        DROP FUNCTION current_company_id();
    """)
