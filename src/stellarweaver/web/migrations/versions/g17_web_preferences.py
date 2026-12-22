"""Account-scoped preferences and encrypted credentials. Runs only store public snapshots."""

from alembic import op

revision = "g17_web_preferences"
down_revision = "g16_run_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE sw.memberships
          ADD COLUMN web_preferences jsonb NOT NULL DEFAULT '{}',
          ADD COLUMN web_secrets jsonb NOT NULL DEFAULT '{}',
          ADD COLUMN web_probe jsonb,
          ADD COLUMN web_revision bigint NOT NULL DEFAULT 0
    """)
    op.execute("ALTER TABLE sw.runs ADD COLUMN web_snapshot jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE sw.runs DROP COLUMN web_snapshot")
    op.execute("""
        ALTER TABLE sw.memberships DROP COLUMN web_preferences, DROP COLUMN web_secrets,
          DROP COLUMN web_probe, DROP COLUMN web_revision
    """)
