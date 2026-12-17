"""Persist selected model ID and thinking level on Web runs."""

from alembic import op

revision = "g16_run_model"
down_revision = "g15_run_inputs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sw.runs ADD COLUMN model text, ADD COLUMN reasoning_effort text")


def downgrade() -> None:
    op.execute("ALTER TABLE sw.runs DROP COLUMN reasoning_effort, DROP COLUMN model")
