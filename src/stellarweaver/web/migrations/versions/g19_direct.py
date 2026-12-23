"""Web settings history and opt-in local editing."""

from alembic import op

revision = "g19_direct"
down_revision = "g18_project_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE sw.memberships ADD COLUMN web_history jsonb NOT NULL DEFAULT '[]', ADD COLUMN web_health jsonb NOT NULL DEFAULT '{}'"
    )
    op.execute("ALTER TABLE sw.sessions ADD COLUMN direct_edit boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE sw.operations ADD COLUMN direct_request jsonb")
    op.execute(
        "CREATE INDEX direct_queue ON sw.operations(tenant_id,run_id) WHERE direct_request->>'status'='pending'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX sw.direct_queue")
    op.execute("ALTER TABLE sw.operations DROP COLUMN direct_request")
    op.execute("ALTER TABLE sw.sessions DROP COLUMN direct_edit")
    op.execute("ALTER TABLE sw.memberships DROP COLUMN web_history, DROP COLUMN web_health")
