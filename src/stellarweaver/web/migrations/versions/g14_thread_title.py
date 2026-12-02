"""Persist the generated Web conversation title."""

from alembic import op

revision = "g14_thread_title"
down_revision = "g13_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sw.sessions ADD COLUMN title varchar(32)")


def downgrade() -> None:
    op.execute("ALTER TABLE sw.sessions DROP COLUMN title")
