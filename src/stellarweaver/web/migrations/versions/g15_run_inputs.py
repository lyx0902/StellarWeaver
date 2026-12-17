"""Durable Web steering and follow-up queues."""

from alembic import op

revision = "g15_run_inputs"
down_revision = "g14_thread_title"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sw.runs ADD COLUMN inputs_closed boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE sw.approvals ADD COLUMN superseded boolean NOT NULL DEFAULT false")
    op.execute("""
        CREATE TABLE sw.run_inputs (
            tenant_id uuid, id uuid, session_id uuid NOT NULL, run_id uuid NOT NULL,
            waiting_on uuid NOT NULL, actor_id uuid, client_id uuid NOT NULL,
            position bigint GENERATED ALWAYS AS IDENTITY,
            kind text NOT NULL CHECK (kind IN ('steer','follow_up')),
            content text NOT NULL CHECK (length(content) BETWEEN 1 AND 8000),
            digest text NOT NULL, version integer NOT NULL DEFAULT 1,
            state text NOT NULL DEFAULT 'pending' CHECK (state IN
                ('pending','withdrawn','injected','requested','scheduled','paused','expired')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            injected_at timestamptz, message_id uuid, next_run_id uuid, reason text,
            PRIMARY KEY (tenant_id,id), UNIQUE (tenant_id,run_id,client_id),
            FOREIGN KEY (tenant_id,run_id,session_id) REFERENCES sw.runs(tenant_id,id,session_id),
            FOREIGN KEY (tenant_id,waiting_on,session_id) REFERENCES sw.runs(tenant_id,id,session_id),
            FOREIGN KEY (tenant_id,next_run_id,session_id) REFERENCES sw.runs(tenant_id,id,session_id),
            FOREIGN KEY (tenant_id,run_id,message_id) REFERENCES sw.messages
        )
    """)
    op.execute("ALTER TABLE sw.run_inputs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE sw.run_inputs FORCE ROW LEVEL SECURITY")
    check = "tenant_id = NULLIF(current_setting('sw.tenant_id', true), '')::uuid"
    op.execute(f"CREATE POLICY tenant_scope ON sw.run_inputs USING ({check}) WITH CHECK ({check})")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON sw.run_inputs TO stellarweaver_app")
    op.execute(
        "CREATE INDEX inputs_queue ON sw.run_inputs (tenant_id, waiting_on, state, position)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE sw.run_inputs")
    op.execute("ALTER TABLE sw.approvals DROP COLUMN superseded")
    op.execute("ALTER TABLE sw.runs DROP COLUMN inputs_closed")
