"""Web project overrides and local delivery requests."""

from alembic import op

revision = "g18_project_settings"
down_revision = "g17_web_preferences"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sw.memberships ADD COLUMN web_projects jsonb NOT NULL DEFAULT '{}'")
    op.execute("ALTER TABLE sw.runs ADD COLUMN writeback jsonb")
    op.execute("CREATE INDEX writeback_queue ON sw.runs(tenant_id,created_at) WHERE writeback->>'status'='queued'")


def downgrade() -> None:
    op.execute("DROP INDEX sw.writeback_queue")
    op.execute("ALTER TABLE sw.runs DROP COLUMN writeback")
    op.execute("ALTER TABLE sw.memberships DROP COLUMN web_projects")
