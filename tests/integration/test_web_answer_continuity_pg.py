"""End-to-end PostgreSQL regressions for Web primary answer continuity, legacy recovery, export, and continuation (P0.2 / P0.3)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import Message  # noqa: E402
from stellarweaver.providers.base import ProviderError  # noqa: E402
from stellarweaver.web import db, run_export  # noqa: E402
from stellarweaver.web.identity import Access, Member  # noqa: E402
from stellarweaver.web.journal import PgJournal  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def pg_workbench():
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    engine = db.engine_for(dsn)
    tenant_id, owner_id, other_tenant_id = uuid4(), uuid4(), uuid4()
    tenant, owner, workspace = str(tenant_id), str(owner_id), str(uuid4())
    db.register(engine, tenant, {workspace: "Continuity fixture"})
    db.register_member(
        engine,
        Member(id=owner_id, tenant=tenant_id, name="Owner", role="admin", workspace_indexes=(0,)),
        [workspace],
    )
    try:
        yield engine, tenant, owner, workspace, str(other_tenant_id)
    finally:
        engine.dispose()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_model_retry_stop_is_persisted_and_exported_separately(pg_workbench, tmp_path):
    engine, tenant, owner, workspace, _ = pg_workbench
    ids, _ = db.submit(engine, tenant, workspace, str(uuid4()), "继续", "fake", member=owner)
    journal = PgJournal(engine, tenant, ids["session_id"], ids["run_id"], tmp_path, tmp_path / "state")
    from stellarweaver.policy import PolicyEngine
    from stellarweaver.providers.fake import FakeModel
    from stellarweaver.runtime.loop import Agent
    from stellarweaver.tools.registry import ToolRegistry

    def unavailable(_request):
        raise ProviderError("private", retryable=True, status_code=429)

    model = FakeModel(callback=unavailable)
    agent = Agent(
        model,
        ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path)),
        store=journal,
        max_retries=8,
        retry_base_seconds=0,
    )
    outcome = await agent.run("继续")
    assert outcome.run_status == "failed" and len(model.requests) == 5
    snap = db.snapshot(engine, tenant, ids["run_id"], Access((workspace,), owner, owner))
    assert snap and snap["status"] == "failed" and not snap["final_text"]
    assert snap["outcome"]["error_code"] == "MODEL_RETRY_LIMIT"
    assert "模型请求未完成" in snap["outcome"]["local_report"]
    with db.scoped(engine, tenant) as conn:
        bundle = run_export.build(conn, snap)
        retries = conn.execute(text("""
            SELECT count(*) FROM sw.events WHERE run_id=:id AND event->>'type'='model.retry_scheduled'
        """), {"id": ids["run_id"]}).scalar_one()
    assert retries == 4
    markdown = run_export.render(bundle, "markdown")
    assert "任务未完成" in markdown and "模型请求未完成" in markdown and "private" not in markdown


def test_legacy_sample_a_to_blocked_runs_to_sample_b_continuity_and_immutability(
    pg_workbench, tmp_path: Path
) -> None:
    engine, tenant, owner, workspace, other_tenant = pg_workbench
    access = Access((workspace,), owner, owner)

    # 1. Create legacy run A where outcome.final_text stored the 436-char path clarification,
    #    while events hold the 4083-char review before requirement_gate.reminded.
    review_text = ("# Task2_v2.py 代码审查与优化报告\n\n" + "优化点详情：修复 Alpha-Beta 等值剪枝与置换表命中。\n" * 120)
    clarification_text = (
        "`R1` 中提到的路径并不是磁盘上的文件名，在当前工作区文件列表中不存在，无需创建或修改。"
    )
    ids_a, _ = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "请你读取我的Task2_v2.py，看看哪里还能优化提升",
        "fake",
        member=owner,
    )
    session_id = ids_a["session_id"]
    run_a = ids_a["run_id"]
    journal_a = PgJournal(engine, tenant, session_id, run_a, tmp_path, tmp_path / "state")
    journal_a.append_message(Message("assistant", review_text))
    journal_a.append_event("assistant.completed", {"content": review_text, "tool_calls": []})
    journal_a.append_event(
        "requirement_gate.reminded",
        {"gap_count": 1, "gap_codes": ["UNVERIFIED_DELIVERABLE_PATH"]},
    )
    journal_a.append_event(
        "tool.completed",
        {"operation_id": "op-ls-1", "tool_name": "list_files", "status": "ok", "content": "Task2_v2.py", "data": {}},
    )
    journal_a.append_message(Message("assistant", clarification_text))
    journal_a.append_event("assistant.completed", {"content": clarification_text, "tool_calls": []})
    journal_a.finish_run(
        {"run_status": "completed", "final_text": clarification_text, "reason": "model finished"},
        "run.completed",
    )

    # Record raw persisted outcome digest before any read (must stay immutable!).
    with db.scoped(engine, tenant) as conn:
        raw_before = conn.execute(
            text("SELECT outcome::text FROM sw.runs WHERE id = :id"),
            {"id": run_a},
        ).scalar_one()

    # 2. Insert three intermediate blocked runs (simulating the historical recall_evidence deadlocks).
    for idx in range(3):
        ids_blk, _ = db.submit(
            engine,
            tenant,
            workspace,
            str(uuid4()),
            f"blocked attempt {idx}",
            "fake",
            member=owner,
            session_id=session_id,
            continuation="history",
        )
        j_blk = PgJournal(engine, tenant, session_id, ids_blk["run_id"], tmp_path, tmp_path / "state")
        j_blk.finish_run(
            {"run_status": "blocked", "final_text": "", "reason": "OPERATION_UNSUPPORTED"},
            "run.blocked",
        )

    # 3. Verify all 4 consumers recover the exact same review_text for run A.
    snap = db.snapshot(engine, tenant, run_a, access)
    assert snap is not None
    assert _sha(snap["final_text"]) == _sha(review_text)
    assert snap["answer_selection"]["source"] == "legacy_events"
    assert snap["answer_selection"]["mode"] == "preserved_primary"
    assert snap["system_supplements"][0]["content"] == clarification_text

    # Non-focused history listing (no events passed) returns identical primary answer + supplement.
    history_rows = db.recent(engine, tenant, session_id, access)
    row_a = next(r for r in history_rows if r["run_id"] == run_a)
    assert _sha(row_a["final_text"]) == _sha(review_text)
    assert row_a["system_supplements"][0]["content"] == clarification_text

    # Export JSON & Markdown recover the same primary answer + separated supplement.
    with db.scoped(engine, tenant) as conn:
        bundle = run_export.build(conn, snap)
    assert _sha(bundle["answer"]["final_text"]) == _sha(review_text)
    assert _sha(bundle["run"]["outcome"]["final_text"]) == _sha(review_text)
    assert bundle["answer"]["system_supplements"][0]["content"] == clarification_text
    md_out = run_export.render(bundle, "markdown")
    assert "Task2_v2.py 代码审查与优化报告" in md_out
    assert "系统验收补充" in md_out

    # 4. Run B continuation via PgJournal.prior_turns() receives full review_text (excludes blocked runs & clarification).
    ids_b, _ = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "可以，就按照你给的几个优化方向来，直接开始修改 Task2_v2.py",
        "fake",
        member=owner,
        session_id=session_id,
        continuation="history",
    )
    journal_b = PgJournal(engine, tenant, session_id, ids_b["run_id"], tmp_path, tmp_path / "state")
    prior = journal_b.prior_turns()
    assistant_msgs = [m for m in prior if m.role == "assistant"]
    assert len(assistant_msgs) == 1
    assert _sha(assistant_msgs[0].content) == _sha(review_text[:12000])
    assert clarification_text not in assistant_msgs[0].content

    # Complete run B and verify A's recovery does not corrupt B's own final answer.
    b_answer = "已完成 Task2_v2.py 全部优化并验证通过。"
    journal_b.append_message(Message("assistant", b_answer))
    journal_b.finish_run({"run_status": "completed", "final_text": b_answer}, "run.completed")
    snap_b = db.snapshot(engine, tenant, ids_b["run_id"], access)
    assert snap_b is not None and snap_b["final_text"] == b_answer

    # 5. Context reset clears old turns (legacy recovery must NOT resurrect cleared history).
    ids_reset, _ = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "新起点",
        "fake",
        member=owner,
        session_id=session_id,
        continuation="reset",
    )
    j_reset = PgJournal(engine, tenant, session_id, ids_reset["run_id"], tmp_path, tmp_path / "state")
    j_reset.finish_run({"run_status": "completed", "final_text": "已重置"}, "run.completed")
    ids_after, _ = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "重置后的追问",
        "fake",
        member=owner,
        session_id=session_id,
        continuation="history",
    )
    j_after = PgJournal(engine, tenant, session_id, ids_after["run_id"], tmp_path, tmp_path / "state")
    after_prior = j_after.prior_turns()
    assert all(review_text[:40] not in m.content for m in after_prior)

    # 6. Cross-tenant isolation: another tenant cannot read run A.
    assert db.snapshot(engine, other_tenant, run_a, None) is None

    # 7. Verify raw sw.runs.outcome in DB was NEVER mutated on read.
    with db.scoped(engine, tenant) as conn:
        raw_after = conn.execute(
            text("SELECT outcome::text FROM sw.runs WHERE id = :id"),
            {"id": run_a},
        ).scalar_one()
    assert _sha(raw_before) == _sha(raw_after)
    assert json.loads(raw_after)["final_text"] == clarification_text
