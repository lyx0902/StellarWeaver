"""Store Web workspace snapshots and historical fork requests."""

from alembic import op

revision = "g13_history"
down_revision = "g12_thread_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sw.runs ADD COLUMN workspace_snapshot jsonb, ADD COLUMN fork jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE sw.runs DROP COLUMN fork, DROP COLUMN workspace_snapshot")
