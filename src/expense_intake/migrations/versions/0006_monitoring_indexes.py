"""Small partial indexes for the queries that monitoring repeats all day."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.execute("""
        CREATE INDEX expenses_waiting_idx ON expenses (status, updated_at)
            WHERE status IN ('received', 'processing');
        CREATE INDEX webhook_events_failed_idx ON webhook_events (company_id, created_at)
            WHERE status = 'failed';
    """)


def downgrade() -> None:
    op.execute("DROP INDEX webhook_events_failed_idx; DROP INDEX expenses_waiting_idx;")
