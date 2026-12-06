"""Web checkpoint and writer-fence recovery against a dedicated PostgreSQL fixture."""

import hashlib
import os
import stat
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import Message, ToolCall, ToolResult  # noqa: E402
from stellarweaver.web import db  # noqa: E402
from stellarweaver.web.app import public_event  # noqa: E402
from stellarweaver.web.approval import DecisionConflict, decide  # noqa: E402
from stellarweaver.web.journal import JobOwnershipLost, PgJournal  # noqa: E402
from stellarweaver.web.worker import recover_interrupted  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def journal(tmp_path: Path):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated isolated PostgreSQL test database")
    engine = db.engine_for(dsn)
    tenant, workspace, owner = (str(uuid4()) for _ in range(3))
    db.register(engine, tenant, {workspace: "Fixture"})
    ids, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "Test recovery", "fake",
        enqueue=True, isolated=True,
    )
    job = db.claim(engine, tenant, owner)
    assert job is not None and job["run_id"] == ids["run_id"]
    state = tmp_path / "state"
    root = state / "g4" / tenant / ids["session_id"]
    work = root / "work"
    work.mkdir(parents=True)
    (root / "ready").touch()
    try:
        yield PgJournal(
            engine, tenant, ids["session_id"], ids["run_id"], work, state, isolated=True,
            claim=(owner, job["attempt"]), snapshot_enabled=True,
        )
    finally:
        engine.dispose()


def _approve(journal: PgJournal, tool: str) -> tuple[str, str, dict[str, str]]:
    assistant = journal.record_assistant(Message("assistant", tool_calls=(ToolCall("call", tool, "{}"),)))
    operation = journal.operation_id_for(assistant, "call")
    decision = {"operation_id": operation, "call_id": "call", "tool": tool, "decision": "allow"}
    journal.record_approved(assistant, decision)
    return assistant, operation, decision


@pytest.mark.parametrize(
    "stage,kind,observed,classification",
    [
        ("approved", "edit_file", b"before\n", "not_entered_execution"),
        ("started", "edit_file", b"before\n", "matches_precondition"),
        ("started", "edit_file", b"after\n", "matches_expected_result"),
        ("started", "edit_file", b"drift\n", "conflict"),
        ("started", "edit_file", None, "unknown"),
        ("started", "run_command", b"before\n", "unknown"),
    ],
)
def test_web_classifies_interruption_and_retires_old_approval(
    journal: PgJournal, stage: str, kind: str, observed: bytes | None, classification: str
) -> None:
    value = journal.workspace / "value.txt"
    before, after = b"before\n", b"after\n"
    value.write_bytes(before)
    assistant, operation, decision = _approve(journal, kind)
    with journal.execution_scope() as conn:
        conn.execute(
            text("""
                INSERT INTO sw.approvals (tenant_id,run_id,id,state,expires_at,preview,fingerprint)
                VALUES (:tenant,:run,:id,:state,now()+interval '5 minutes','{}'::jsonb,'fixture')
            """),
            {
                "tenant": journal.tenant,
                "run": journal.run_id,
                "id": operation,
                "state": "approved" if stage == "approved" else "pending",
            },
        )
    if stage == "started":
        journal.record_intent(
            assistant,
            {
                **decision,
                "path": value.name,
                "before_sha256": hashlib.sha256(before).hexdigest(),
                "after_sha256": hashlib.sha256(after).hexdigest(),
                "mode": stat.S_IMODE(value.stat().st_mode),
            } if kind == "edit_file" else {**decision, "argv": ["offline-fixture"]},
        )
    if observed is None:
        value.unlink()
    else:
        value.write_bytes(observed)
    state = journal.artifacts_dir.parent.parent
    recover_interrupted(journal.engine, journal.tenant, include_claimed=True, state_dir=state)
    run = db.snapshot(journal.engine, journal.tenant, journal.run_id)
    assert run is not None and run["status"] == "interrupted"
    recovery = run["outcome"]["recovery"]
    assert recovery["cancelled_approvals"] == 1
    assert recovery["requires_attention"] is (classification in {"unknown", "conflict"})
    assert recovery["operations"][0]["recovery_classification"] == classification
    public = public_event({"type": "run.end", "payload": run["outcome"]})["payload"]
    assert public["recovery"] == recovery
    with db.scoped(journal.engine, journal.tenant) as conn:
        state_and_result = conn.execute(
            text("SELECT state,result FROM sw.operations WHERE run_id=:run AND id=:id"),
            {"run": journal.run_id, "id": operation},
        ).one()
        assert state_and_result == (stage, None)
        assert conn.execute(
            text("SELECT state FROM sw.approvals WHERE run_id=:run AND id=:id"),
            {"run": journal.run_id, "id": operation},
        ).scalar_one() == "cancelled"
    with pytest.raises(DecisionConflict):
        decide(journal, operation, "approve")
    assert (value.read_bytes() if value.exists() else None) == observed


def test_old_worker_cannot_write_result_or_snapshot(journal: PgJournal, monkeypatch) -> None:
    assistant, operation, decision = _approve(journal, "read_file")
    journal.record_intent(assistant, decision)
    # Transfer the ownership tuple before the original participant can publish.
    with db.scoped(journal.engine, journal.tenant) as conn:
        conn.execute(
            text("UPDATE sw.run_jobs SET owner=:owner,attempt=attempt+1 WHERE run_id=:run"),
            {"owner": str(uuid4()), "run": journal.run_id},
        )
    captured = []
    monkeypatch.setattr(
        "stellarweaver.web.journal.capture_workspace",
        lambda *args, **kwargs: captured.append((args, kwargs)),
    )
    result = ToolResult("call", operation, "read_file", "ok", "synthetic result")
    initial_events = journal.load_events()
    with pytest.raises(JobOwnershipLost):
        journal.record_result(assistant, result)
    with pytest.raises(JobOwnershipLost):
        journal.finish_run({"run_status": "completed"}, "run.completed")
    assert journal.load_events() == initial_events and captured == []
    with db.scoped(journal.engine, journal.tenant) as conn:
        assert conn.execute(
            text("SELECT result FROM sw.operations WHERE run_id=:run AND id=:id"),
            {"run": journal.run_id, "id": operation},
        ).scalar_one() is None
    assert not journal.artifacts_dir.exists()
