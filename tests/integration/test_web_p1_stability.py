"""Group 4 PostgreSQL + isolated Git worktree integration tests (P1.2-4)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import AssistantReply, Message, ToolCall, ToolResult  # noqa: E402
from stellarweaver.providers.fake import FakeModel  # noqa: E402
from stellarweaver.session.store import SessionError  # noqa: E402
from stellarweaver.web import db, execution, inputs  # noqa: E402
from stellarweaver.web.app import Principal, create_app  # noqa: E402
from stellarweaver.web.approval import VERIFY_ARGV  # noqa: E402
from stellarweaver.web.isolation import Isolation, saved_worktree, task_worktree  # noqa: E402
from stellarweaver.web.journal import PgJournal  # noqa: E402
from stellarweaver.web.worker import _execute_claimed  # noqa: E402

pytestmark = pytest.mark.postgres


def _git(repo: Path, *args: str) -> None:
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)


def _init_git_project(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "first.py").write_bytes(b"value = 1\n")
    (root / "second.py").write_bytes(b"keep = 1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")


@pytest.fixture
def isolated_site(tmp_path: Path):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    engine = db.engine_for(dsn)
    root = (tmp_path / "project").resolve()
    _init_git_project(root)
    token = uuid4().hex
    actor = Principal(uuid4(), (root,))
    workspace = next(iter(actor.workspace_map()))
    state = (tmp_path / "state").resolve()
    try:
        app = create_app(
            engine,
            {token: actor},
            state,
            queued=True,
            enable_repair=True,
            isolated=True,
        )
        with TestClient(
            app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}
        ) as api:
            yield engine, str(actor.tenant), api, workspace, root, state
    finally:
        engine.dispose()


def _run_worker_job(isolated_site: Any, *, isolation: Isolation | None = None) -> dict[str, Any]:
    engine, tenant, _, workspace, root, state = isolated_site
    owner = str(uuid4())
    job = db.claim(engine, tenant, owner)
    assert job is not None
    iso = isolation or Isolation("unused", (tuple(VERIFY_ARGV),), "p1-stability-fixture")
    _execute_claimed(
        engine, tenant, {workspace: root}, state, "fake", None, True, Event(), iso, owner, job
    )
    return job


@pytest.mark.parametrize("kind", ["edit_file", "apply_patch"])
def test_p124_web_isolated_cancel_during_lsp_preserves_receipt_pauses_queue_and_real_web_undo_restores(
    isolated_site: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Real PostgreSQL + isolated worktree + Worker + API cancel during LSP + real Web Undo."""
    engine, tenant, api, workspace, root, state = isolated_site
    monkeypatch.setenv("SW_WEB_POST_EDIT_LSP_DIAGNOSTICS", "1")
    monkeypatch.setenv("SW_WEB_POST_EDIT_SYNTAX_HOOK", "1")
    if kind == "apply_patch":
        monkeypatch.setenv("SW_WEB_MULTI_FILE_APPLY", "1")

    first_sha = hashlib.sha256((root / "first.py").read_bytes()).hexdigest()
    second_sha = hashlib.sha256((root / "second.py").read_bytes()).hexdigest()

    entered_lsp = threading.Event()
    lsp_cancelled = threading.Event()

    class _BlockingLsp:
        timeout_seconds = 5.0

        def supports_path(self, path: Path) -> bool:
            return path.suffix == ".py"

        async def diagnose_edit(
            self,
            path: Path,
            relative: str,
            *,
            before_bytes: bytes | None,
            after_bytes: bytes,
            after_sha256: str | None = None,
            budget_seconds: float | None = None,
            max_items: int | None = None,
        ) -> dict[str, Any]:
            del path, relative, before_bytes, after_bytes, after_sha256, budget_seconds, max_items
            entered_lsp.set()
            try:
                await asyncio.Future[None]()
            except asyncio.CancelledError:
                lsp_cancelled.set()
                raise
            return {}

        async def aclose(self) -> None:
            return None

    real_build_agent = execution.build_agent

    def _patched_build_agent(*args: Any, **kwargs: Any) -> Any:
        agent = real_build_agent(*args, **kwargs)
        agent.registry.lsp_diagnostics = _BlockingLsp()  # type: ignore[assignment]
        return agent

    monkeypatch.setattr(execution, "build_agent", _patched_build_agent)

    if kind == "edit_file":
        write_call = ToolCall(
            "w1",
            "edit_file",
            json.dumps(
                {
                    "path": "first.py",
                    "expected_sha256": first_sha,
                    "old_text": "value = 1",
                    "new_text": "value = 42",
                }
            ),
        )
    else:
        write_call = ToolCall(
            "w1",
            "apply_patch",
            json.dumps(
                {
                    "changes": [
                        {"path": "first.py", "expected_sha256": first_sha, "content": "value = 42\n"},
                        {"path": "second.py", "expected_sha256": second_sha, "content": None},
                        {"path": "created.py", "expected_sha256": None, "content": "new = 1\n"},
                    ]
                }
            ),
        )

    calls = (
        write_call,
        ToolCall("w2", "create_file", json.dumps({"path": "must_not_exist.py", "content": "bad = 1\n"})),
    )
    model = FakeModel([AssistantReply(tool_calls=calls, stop_reason="tool_calls")])
    monkeypatch.setattr(execution, "offline_repair_model", lambda commands: model)

    res = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "apply edit",
            "mode": "auto",
            "request_id": str(uuid4()),
        },
    )
    assert res.status_code == 202, res.text
    ids = res.json()
    run_id = ids["run_id"]
    session_id = ids["session_id"]

    # Enqueue a follow-up before cancellation.
    fu = api.post(
        f"/api/v1/runs/{run_id}/inputs",
        json={"kind": "follow_up", "content": "should pause on cancel", "client_message_id": str(uuid4())},
    )
    assert fu.status_code == 202, fu.text

    with ThreadPoolExecutor(1) as pool:
        worker_future = pool.submit(_run_worker_job, isolated_site)
        assert entered_lsp.wait(timeout=15), "worker did not enter LSP diagnostic barrier"
        cancel_res = api.post(f"/api/v1/runs/{run_id}/cancel")
        assert cancel_res.status_code == 204, cancel_res.text
        worker_future.result(timeout=20)

    assert lsp_cancelled.is_set()
    inspected = api.get(f"/api/v1/runs/{run_id}").json()
    assert inspected["status"] == "cancelled"
    assert [i["state"] for i in inspected["inputs"]] == ["paused"]
    # No successor child job should exist.
    assert db.claim(engine, tenant, str(uuid4())) is None

    # Verify DB operation state is 'ok' with valid receipt & backup, and worktree was edited.
    with db.scoped(engine, tenant) as conn:
        ops = (
            conn.execute(
                text(
                    "SELECT tool_name, state, result FROM sw.operations "
                    "WHERE run_id=:run ORDER BY call_id"
                ),
                {"run": run_id},
            )
            .mappings()
            .all()
        )
    assert ops[0]["tool_name"] == kind
    assert ops[0]["state"] == "ok"
    assert ops[0]["result"]["data"]["lsp_meta"]["status"] == "cancelled"
    assert ops[1]["state"] == "cancelled"

    work = saved_worktree(state, tenant, session_id)
    assert (work / "first.py").read_bytes() == b"value = 42\n"
    assert not (work / "must_not_exist.py").exists()
    if kind == "apply_patch":
        assert not (work / "second.py").exists()
        assert (work / "created.py").read_bytes() == b"new = 1\n"

    # Now invoke the REAL Web Undo endpoint and execute the undo worker job!
    undo_info = api.get(f"/api/v1/runs/{run_id}/undo").json()
    target = undo_info["target"]
    assert target is not None
    assert target["tool_name"] == kind
    undo_post = api.post(
        f"/api/v1/runs/{run_id}/undo",
        json={"operation_id": target["operation_id"], "request_id": str(uuid4())},
    )
    assert undo_post.status_code == 202, undo_post.text
    undo_run_id = undo_post.json()["run_id"]
    _run_worker_job(isolated_site)

    undo_status = api.get(f"/api/v1/runs/{undo_run_id}").json()
    assert undo_status["status"] == "completed"
    # Worktree restored byte-for-byte!
    assert (work / "first.py").read_bytes() == b"value = 1\n"
    assert (work / "second.py").read_bytes() == b"keep = 1\n"
    assert not (work / "created.py").exists()
    # Original host project untouched.
    assert (root / "first.py").read_bytes() == b"value = 1\n"


def _create_isolated_journal(
    isolated_site: Any, *, required_commands: tuple[tuple[str, ...], ...] = (("pytest",),)
) -> tuple[PgJournal, Path]:
    engine, tenant, api, workspace, root, state = isolated_site
    res = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "isolated check",
            "mode": "repair",
            "request_id": str(uuid4()),
        },
    )
    assert res.status_code == 202, res.text
    ids = res.json()
    work = task_worktree(state, tenant, ids["session_id"], root)
    journal = PgJournal(
        engine,
        tenant,
        ids["session_id"],
        ids["run_id"],
        work,
        state,
        repair=True,
        isolated=True,
    )
    assert journal.isolated is True
    assert journal.delivery is not None and journal.delivery.isolated is True
    journal.delivery.required_commands = required_commands
    journal.delivery.begin()
    return journal, work


def _rt(
    op_id: str,
    *,
    framework: str = "pytest",
    target: str = "tests",
    selector: str | None = None,
    keyword: str | None = None,
    exit_code: int = 0,
    status: str = "ok",
    stdout: str = "",
    stderr: str = "",
) -> ToolResult:
    diag: dict[str, Any] = {"action": "run_tests", "target": target, "framework": framework, "exit_code": exit_code}
    if selector is not None:
        diag["selector"] = selector
    if keyword is not None:
        diag["keyword"] = keyword
    return ToolResult(
        op_id,
        op_id,
        "run_tests",
        status,  # type: ignore[arg-type]
        stdout or stderr,
        {
            "diagnostic": diag,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "process_management": {"cleanup_confirmed": True},
        },
    )


def test_p124_web_isolated_worktree_follow_up_decisions_matrix(
    isolated_site: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify P1.0-1 & P1.1-3 inside real PostgreSQL with journal.isolated=True & delivery.isolated=True."""
    engine, tenant, api, workspace, root, state = isolated_site

    def _assert_paused(journal: PgJournal, *, expect_reason: str = "run_not_successful") -> None:
        with journal.execution_scope() as conn:
            items = inputs.listing(conn, journal.run_id, owner=True)
            assert len(items) == 1
            assert items[0]["state"] == "paused"
            assert items[0]["reason"] == expect_reason
            assert items[0]["next_run_id"] is None

    # 1) pytest fails -> edit file -> finish without rerun -> follow-up MUST pause.
    j1, w1 = _create_isolated_journal(isolated_site)
    assert j1.delivery is not None
    j1.delivery.started({"operation_id": "t1", "tool": "run_tests"})
    j1.delivery.result(_rt("t1", framework="pytest", exit_code=1, status="error"))
    (w1 / "first.py").write_bytes(b"value = 2\n")
    j1.delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "first.py", "diff": "+value = 2"}))
    inputs.submit(j1, str(uuid4()), "follow_up", "pause after stale failure")
    j1.finish_run({"run_status": "completed"}, "run.completed")
    _assert_paused(j1)

    # 2) pytest fails -> unittest passes on same dir -> follow-up MUST pause.
    j2, _ = _create_isolated_journal(isolated_site)
    assert j2.delivery is not None
    j2.delivery.started({"operation_id": "t1", "tool": "run_tests"})
    j2.delivery.result(_rt("t1", framework="pytest", exit_code=1, status="error"))
    j2.delivery.started({"operation_id": "t2", "tool": "run_tests"})
    j2.delivery.result(_rt("t2", framework="unittest", exit_code=0, stderr="Ran 2 tests in 0.01s\n"))
    inputs.submit(j2, str(uuid4()), "follow_up", "pause across frameworks")
    j2.finish_run({"run_status": "completed"}, "run.completed")
    _assert_paused(j2)

    # 2b) pytest fails -> same framework with different selector/keyword passes -> MUST pause.
    j2b, _ = _create_isolated_journal(isolated_site)
    assert j2b.delivery is not None
    j2b.delivery.started({"operation_id": "t1", "tool": "run_tests"})
    j2b.delivery.result(_rt("t1", framework="pytest", target="tests", selector="tests/a.py", exit_code=1, status="error"))
    j2b.delivery.started({"operation_id": "t2", "tool": "run_tests"})
    j2b.delivery.result(_rt("t2", framework="pytest", target="tests", selector="tests/b.py", exit_code=0, stdout="1 passed\n"))
    inputs.submit(j2b, str(uuid4()), "follow_up", "pause across selectors")
    j2b.finish_run({"run_status": "completed"}, "run.completed")
    _assert_paused(j2b)

    # 2c) pytest fails -> 0-test rerun -> MUST pause.
    j2c, _ = _create_isolated_journal(isolated_site)
    assert j2c.delivery is not None
    j2c.delivery.started({"operation_id": "t1", "tool": "run_tests"})
    j2c.delivery.result(_rt("t1", framework="pytest", target="tests", exit_code=1, status="error"))
    j2c.delivery.started({"operation_id": "t2", "tool": "run_tests"})
    j2c.delivery.result(_rt("t2", framework="pytest", target="tests", exit_code=0, stdout="collected 0 items\nRan 0 tests\n"))
    inputs.submit(j2c, str(uuid4()), "follow_up", "pause after zero tests")
    j2c.finish_run({"run_status": "completed"}, "run.completed")
    _assert_paused(j2c)

    # 2d) A and B fail -> only A passes -> B still blocks.
    j2d, _ = _create_isolated_journal(isolated_site)
    assert j2d.delivery is not None
    j2d.delivery.started({"operation_id": "ta1", "tool": "run_tests"})
    j2d.delivery.result(_rt("ta1", framework="pytest", target="tests/a.py", exit_code=1, status="error"))
    j2d.delivery.started({"operation_id": "tb1", "tool": "run_tests"})
    j2d.delivery.result(_rt("tb1", framework="pytest", target="tests/b.py", exit_code=1, status="error"))
    j2d.delivery.started({"operation_id": "ta2", "tool": "run_tests"})
    j2d.delivery.result(_rt("ta2", framework="pytest", target="tests/a.py", exit_code=0, stdout="1 passed\n"))
    inputs.submit(j2d, str(uuid4()), "follow_up", "pause while B unresolved")
    j2d.finish_run({"run_status": "completed"}, "run.completed")
    _assert_paused(j2d)

    # A successful exit with no passing tests cannot release queued work.
    for framework, summary in (
        ("pytest", "1 skipped, 1 xfailed in 0.02s\n"),
        ("unittest", "Ran 2 tests in 0.01s\n\nOK (skipped=1, expected failures=1)\n"),
    ):
        skipped, _ = _create_isolated_journal(isolated_site)
        assert skipped.delivery is not None
        skipped.delivery.started({"operation_id": "first", "tool": "run_tests"})
        skipped.delivery.result(_rt("first", framework=framework, exit_code=1, status="error"))
        skipped.delivery.started({"operation_id": "again", "tool": "run_tests"})
        skipped.delivery.result(_rt("again", framework=framework, exit_code=0, stdout=summary))
        inputs.submit(skipped, str(uuid4()), "follow_up", "pause after all skipped")
        skipped.finish_run({"run_status": "completed"}, "run.completed")
        _assert_paused(skipped)

    # 3) Formal required run_command passes, BUT supplemental run_tests failed -> pause!
    j3, _ = _create_isolated_journal(isolated_site, required_commands=(("pytest",),))
    assert j3.delivery is not None
    j3.delivery.started({"operation_id": "sup1", "tool": "run_tests"})
    j3.delivery.result(_rt("sup1", framework="pytest", target="tests/extra.py", exit_code=1, status="error"))
    j3.delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    j3.delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {"argv": ["pytest"], "exit_code": 0, "stdout": "3 passed in 0.01s\n", "process_management": {"cleanup_confirmed": True}},
        )
    )
    inputs.submit(j3, str(uuid4()), "follow_up", "pause on supplemental failure")
    j3.finish_run({"run_status": "completed"}, "run.completed")
    with j3.execution_scope() as conn:
        row3 = conn.execute(
            text("SELECT report, outcome FROM sw.runs WHERE id=:run"), {"run": j3.run_id}
        ).mappings().one()
        assert row3["report"]["verification"] == "passed"
        assert row3["report"]["proof"]["covered_checks"] == 1
        assert row3["report"]["proof"]["snapshot_sha256"]
        assert row3["report"]["verification_summary"]["has_unresolved_failure"] is True
        assert row3["report"]["verification_summary"]["safe_to_continue"] is False
    _assert_paused(j3)

    # 3b) Only supplemental check passes (no required command) -> partial & schedules 1 successor.
    j3b, _ = _create_isolated_journal(isolated_site, required_commands=())
    assert j3b.delivery is not None
    j3b.delivery.started({"operation_id": "sup1", "tool": "run_tests"})
    j3b.delivery.result(_rt("sup1", framework="pytest", target="tests", exit_code=0, stdout="2 passed\n"))
    inputs.submit(j3b, str(uuid4()), "follow_up", "continue after partial")
    j3b.finish_run({"run_status": "completed"}, "run.completed")
    with j3b.execution_scope() as conn:
        row3b = conn.execute(text("SELECT report FROM sw.runs WHERE id=:run"), {"run": j3b.run_id}).mappings().one()
        assert row3b["report"]["verification_summary"]["live_state"] == "partial"
        assert row3b["report"]["verification_summary"]["safe_to_continue"] is True
        assert inputs.listing(conn, j3b.run_id, owner=True)[0]["state"] == "scheduled"

    # 3c) Plain conversation (no delivery report) -> schedules follow-up cleanly.
    res_plain = api.post(
        "/api/v1/runs",
        json={"workspace_id": workspace, "prompt": "plain question", "mode": "read-only", "request_id": str(uuid4())},
    )
    assert res_plain.status_code == 202
    ids_plain = res_plain.json()
    j_plain = PgJournal(engine, tenant, ids_plain["session_id"], ids_plain["run_id"], root, state, repair=False, isolated=False)
    inputs.submit(j_plain, str(uuid4()), "follow_up", "next question")
    j_plain.finish_run({"run_status": "completed"}, "run.completed")
    with j_plain.execution_scope() as conn:
        assert inputs.listing(conn, j_plain.run_id, owner=True)[0]["state"] == "scheduled"

    # 4) Failure -> edit -> valid same-framework/target rerun passes -> schedules EXACTLY ONE successor,
    #    and duplicate submit (same client_message_id) + repeated finish_run do NOT duplicate scheduling.
    j4, w4 = _create_isolated_journal(isolated_site, required_commands=(("pytest",),))
    assert j4.delivery is not None
    j4.delivery.started({"operation_id": "t1", "tool": "run_tests"})
    j4.delivery.result(_rt("t1", framework="pytest", target="tests", exit_code=1, status="error"))
    (w4 / "first.py").write_bytes(b"value = 3\n")
    j4.delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "first.py", "diff": "+value = 3"}))
    j4.delivery.started({"operation_id": "t2", "tool": "run_tests"})
    j4.delivery.result(_rt("t2", framework="pytest", target="tests", exit_code=0, stdout="2 passed in 0.01s\n"))
    j4.delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    j4.delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {"argv": ["pytest"], "exit_code": 0, "stdout": "2 passed in 0.01s\n", "process_management": {"cleanup_confirmed": True}},
        )
    )
    dedup_key = str(uuid4())
    item_a = inputs.submit(j4, dedup_key, "follow_up", "child one")
    item_b = inputs.submit(j4, dedup_key, "follow_up", "child one")
    assert item_a["id"] == item_b["id"]
    inputs.submit(j4, str(uuid4()), "follow_up", "child two")
    j4.finish_run({"run_status": "completed"}, "run.completed")
    # Repeated finish_run / concurrent finalize must be rejected and never create a second child run.
    with pytest.raises(SessionError, match="Run is no longer active"):
        j4.finish_run({"run_status": "completed"}, "run.completed")
    with j4.execution_scope() as conn:
        row4 = conn.execute(
            text("SELECT report, outcome FROM sw.runs WHERE id=:run"), {"run": j4.run_id}
        ).mappings().one()
        rep4 = row4["report"]
        assert rep4["verification"] == rep4["proof"]["state"] == rep4["verification_summary"]["state"] == row4["outcome"]["verification_status"] == "passed"
        listed = inputs.listing(conn, j4.run_id, owner=True)
        assert len(listed) == 1 and listed[0]["state"] == "scheduled"
        child_id = listed[0]["next_run_id"]
        assert child_id is not None
        child_count = conn.execute(
            text("SELECT COUNT(*) FROM sw.runs WHERE session_id=:sess"), {"sess": j4.session_id}
        ).scalar_one()
        assert child_count == 2  # parent + exactly one successor
        child_waiters = inputs.listing(conn, child_id, owner=True)
        assert len(child_waiters) == 1 and child_waiters[0]["content"] == "child two"

    # 5) Late cancellation inside finish_in_transaction keeps DB, API, terminal event & queue consistent.
    j5, w5 = _create_isolated_journal(isolated_site, required_commands=(("pytest",),))
    assert j5.delivery is not None
    (w5 / "first.py").write_bytes(b"value = 4\n")
    j5.delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "first.py", "diff": "+value = 4"}))
    j5.delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    j5.delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {"argv": ["pytest"], "exit_code": 0, "stdout": "2 passed in 0.01s\n", "process_management": {"cleanup_confirmed": True}},
        )
    )
    inputs.submit(j5, str(uuid4()), "follow_up", "pause on late cancel")
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("UPDATE sw.runs SET cancel_requested=true WHERE id=:run"), {"run": j5.run_id})
    j5.finish_run({"run_status": "completed"}, "run.completed")
    api_j5 = api.get(f"/api/v1/runs/{j5.run_id}").json()
    rep5 = api.get(f"/api/v1/runs/{j5.run_id}/report").json()
    assert api_j5["status"] == "cancelled"
    assert rep5["verification"] == rep5["proof"]["state"] == rep5["verification_summary"]["state"] == api_j5["outcome"]["verification_status"] == "stale"
    assert rep5["verification_summary"]["safe_to_continue"] is False
    assert rep5["proof"]["snapshot_sha256"] is None
    assert rep5["proof"]["covered_checks"] == 0
    assert rep5["proof"]["reason"] == "run_cancelled"
    assert rep5["checks"][0]["state"] == "passed"
    assert api_j5["has_workspace_snapshot"] is False
    assert api_j5["can_fork"] is False
    assert rep5["run_status"] == api_j5["outcome"]["run_status"] == "cancelled"
    terminal = j5.load_events()[-1]
    assert terminal.type == "run.cancelled"
    assert terminal.payload["verification_status"] == "stale"
    with j5.execution_scope() as conn:
        term_types = [
            r["event_type"]
            for r in conn.execute(
                text("SELECT event->>'type' AS event_type FROM sw.events WHERE run_id=:run ORDER BY seq"),
                {"run": j5.run_id},
            ).mappings()
        ]
        assert "run.cancelled" in term_types and "run.completed" not in term_types
    _assert_paused(j5)

    # 6) Candidate mutated between report() and attach_candidate_proof() -> stale + API + event + paused queue.
    j6, w6 = _create_isolated_journal(isolated_site, required_commands=(("pytest",),))
    assert j6.delivery is not None
    (w6 / "first.py").write_bytes(b"value = 5\n")
    j6.delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "first.py", "diff": "+value = 5"}))
    j6.delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    j6.delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {"argv": ["pytest"], "exit_code": 0, "stdout": "2 passed in 0.01s\n", "process_management": {"cleanup_confirmed": True}},
        )
    )
    inputs.submit(j6, str(uuid4()), "follow_up", "pause on post-report candidate mutation")
    orig_report = j6.delivery.report

    def _mutate_after_report(run_id: str, outcome: dict[str, Any]) -> dict[str, Any]:
        rep = orig_report(run_id, outcome)
        (w6 / "first.py").write_bytes(b"value = 999\n")
        return rep

    monkeypatch.setattr(j6.delivery, "report", _mutate_after_report)
    j6.finish_run({"run_status": "completed"}, "run.completed")
    api_j6 = api.get(f"/api/v1/runs/{j6.run_id}").json()
    rep6 = api.get(f"/api/v1/runs/{j6.run_id}/report").json()
    assert rep6["verification"] == rep6["proof"]["state"] == rep6["verification_summary"]["state"] == api_j6["outcome"]["verification_status"] == "stale"
    assert rep6["proof"]["reason"] == "candidate_snapshot_changed"
    assert rep6["proof"]["snapshot_sha256"] is None
    assert rep6["proof"]["covered_checks"] == 0
    assert rep6["verification_summary"]["safe_to_continue"] is False
    _assert_paused(j6)

    # 7) Unconfirmable final snapshot during attach_candidate_proof() -> unconfirmed + paused queue.
    j7, w7 = _create_isolated_journal(isolated_site, required_commands=(("pytest",),))
    assert j7.delivery is not None
    (w7 / "first.py").write_bytes(b"value = 6\n")
    j7.delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "first.py", "diff": "+value = 6"}))
    j7.delivery.started({"operation_id": "req1", "tool": "run_command", "argv": ["pytest"]})
    j7.delivery.result(
        ToolResult(
            "req1",
            "req1",
            "run_command",
            "ok",
            "ok",
            {"argv": ["pytest"], "exit_code": 0, "stdout": "2 passed in 0.01s\n", "process_management": {"cleanup_confirmed": True}},
        )
    )
    inputs.submit(j7, str(uuid4()), "follow_up", "pause on unconfirmable snapshot")
    real_snap = j7.delivery.snapshot
    calls_snap = 0

    def _drop_second_snapshot() -> Any:
        nonlocal calls_snap
        calls_snap += 1
        return real_snap() if calls_snap == 1 else None

    monkeypatch.setattr(j7.delivery, "snapshot", _drop_second_snapshot)
    j7.finish_run({"run_status": "completed"}, "run.completed")
    api_j7 = api.get(f"/api/v1/runs/{j7.run_id}").json()
    rep7 = api.get(f"/api/v1/runs/{j7.run_id}/report").json()
    assert rep7["verification"] == rep7["proof"]["state"] == rep7["verification_summary"]["state"] == api_j7["outcome"]["verification_status"] == "unconfirmed"
    assert rep7["proof"]["reason"] == "check_evidence_incomplete"
    assert rep7["proof"]["snapshot_sha256"] is None
    assert rep7["verification_summary"]["safe_to_continue"] is False
    _assert_paused(j7)


@pytest.mark.parametrize(("check", "late", "expected"), [
    ("failed", True, "failed"),
    ("not_run", True, "not_run"),
    ("unfinished", True, "unconfirmed"),
    ("passed", False, "stale"),
])
def test_cancel_unbinds_proof_and_preserves_checks(
    isolated_site: Any, check: str, late: bool, expected: str,
) -> None:
    _, _, api, *_ = isolated_site
    journal, _ = _create_isolated_journal(isolated_site)
    delivery = journal.delivery
    assert delivery is not None
    if check != "not_run":
        delivery.started({"operation_id": "t1", "tool": "run_command", "argv": ["pytest"]})
    if check in {"failed", "passed"}:
        failed = check == "failed"
        delivery.result(ToolResult(
            "t1", "t1", "run_command", "error" if failed else "ok", check,
            {"argv": ["pytest"], "exit_code": int(failed), "stdout": f"1 {check}\n",
             "process_management": {"cleanup_confirmed": True}},
        ))
    inputs.submit(journal, str(uuid4()), "follow_up", "hold after cancellation")
    if late:
        with journal.execution_scope() as conn:
            conn.execute(text("UPDATE sw.runs SET cancel_requested=true WHERE id=:id"),
                         {"id": journal.run_id})
    status = "completed" if late else "cancelled"
    event = journal.finish_run({"run_status": status}, f"run.{status}")
    assert event.type == "run.cancelled"
    assert event.payload["verification_status"] == expected
    report = api.get(f"/api/v1/runs/{journal.run_id}/report").json()
    assert report["verification"] == report["proof"]["state"] == expected
    assert report["proof"]["snapshot_sha256"] is None
    assert report["proof"]["covered_checks"] == 0
    assert not report["verification_summary"]["safe_to_continue"]
    assert len(report["checks"]) == int(check != "not_run")
    with journal.execution_scope() as conn:
        row = conn.execute(text("SELECT status,report,workspace_snapshot FROM sw.runs WHERE id=:id"),
                           {"id": journal.run_id}).mappings().one()
        assert row["status"] == "cancelled" and row["workspace_snapshot"] is None
        assert row["report"]["proof"] == report["proof"]
        assert inputs.listing(conn, journal.run_id, owner=True)[0]["state"] == "paused"


def test_diff_recovery_to_zero_is_published_without_edits(
    isolated_site: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stellarweaver.web import delivery

    journal, _ = _create_isolated_journal(isolated_site)
    def sample(call: str) -> None:
        assistant = journal.record_assistant(
            Message("assistant", tool_calls=(ToolCall(call, "run_tests", "{}"),))
        )
        operation = journal.operation_id_for(assistant, call)
        journal.record_result(assistant, ToolResult(call, operation, "run_tests", "error", "fixture"))

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise OSError("temporary Git failure")

    with monkeypatch.context() as mp:
        mp.setattr(delivery, "git_bounded", unavailable)
        sample("first")
    sample("second")
    sample("unchanged")
    snapshots = [ev.payload for ev in journal.load_events() if ev.type == "diff.updated"]
    assert [item["diff_status"] for item in snapshots] == ["unavailable", "complete"]
    assert snapshots[-1]["total_files"] == snapshots[-1]["edits"] == 0
    journal.finish_run({"run_status": "completed"}, "run.completed")
