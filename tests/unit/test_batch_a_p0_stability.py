"""Regression tests for Batch A P0 stability fixes (P0.1, P0.2, P0.3)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from stellarweaver import cli
from stellarweaver.changes import ChangesManager
from stellarweaver.config import HarnessConfig
from stellarweaver.domain import AssistantReply, ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.loop import Agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.lsp_diagnostics import LspDiagnosticManager
from stellarweaver.tools.registry import PreparedTool, ToolRegistry
from stellarweaver.tools.staging import register_apply_patch
from stellarweaver.tools.workspace import ToolError
from stellarweaver.ui.steering import CliSteeringInbox
from stellarweaver.web import execution as web_execution
from stellarweaver.web.isolation import Isolation


def _git(repo: Path, *args: str) -> None:
    git_bin = "git"
    if Path(r"D:\Git\cmd\git.exe").exists():
        git_bin = r"D:\Git\cmd\git.exe"
    subprocess.run(
        [git_bin, *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


class _BlockingLsp:
    """Fake LSP manager that blocks until cancelled, simulating slow diagnostics."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.cancelled = False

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
        self.entered.set()
        try:
            await asyncio.Future[None]()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return {}

    async def aclose(self) -> None:
        return None


async def test_p01_lsp_cancel_preserves_edit_receipt_undo_and_cancels_agent(
    tmp_path: Path,
) -> None:
    """Cancelling during LSP diagnostics must keep the written file's ok receipt & undoability,
    skip subsequent tools, pause follow-up queue, and finish the run as cancelled."""
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "app.py"
    target.write_text("original = 1\n", encoding="utf-8", newline="\n")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    blocking_lsp = _BlockingLsp()
    calls = (
        ToolCall(
            "c1",
            "edit_file",
            json.dumps(
                {
                    "path": "app.py",
                    "expected_sha256": before_hash,
                    "old_text": "original = 1",
                    "new_text": "updated = 2",
                }
            ),
        ),
        ToolCall(
            "c2",
            "create_file",
            json.dumps({"path": "should_not_exist.py", "content": "x = 1\n"}),
        ),
    )
    model = FakeModel([AssistantReply(tool_calls=calls, stop_reason="tool_calls")])
    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)

    with SessionStore(repo, data_dir=tmp_path / "state") as store:
        inbox = CliSteeringInbox(store)
        inbox.submit_follow_up("follow-up should pause on cancel")
        engine = PolicyEngine("auto", workspace=repo)
        registry = ToolRegistry(repo, engine, artifacts_dir=store.artifacts_dir, harness=harness)
        registry.lsp_diagnostics = blocking_lsp  # type: ignore[assignment]
        agent = Agent(model, registry, store=store, harness_config=harness)
        agent.steering = inbox

        run_task = asyncio.create_task(agent.run("update app.py then create another file"))
        await asyncio.wait_for(blocking_lsp.entered.wait(), timeout=3)
        run_task.cancel()
        outcome = await asyncio.wait_for(run_task, timeout=5)

        if outcome.run_status != "completed":
            inbox.pause_queue(f"run_{outcome.run_status}")

        assert outcome.run_status == "cancelled"
        assert blocking_lsp.cancelled is True
        # File on disk was updated and second tool was skipped.
        assert target.read_text(encoding="utf-8") == "updated = 2\n"
        assert not (repo / "should_not_exist.py").exists()
        # First tool kept status='ok' with full SHA-256 receipt and backup artifact.
        assert len(agent.results) == 2
        edit_result, skipped_result = agent.results
        assert edit_result.status == "ok"
        assert edit_result.data["before_sha256"] == before_hash
        assert edit_result.data["after_sha256"] == hashlib.sha256(b"updated = 2\n").hexdigest()
        assert edit_result.data["lsp_meta"]["status"] == "cancelled"
        assert len(edit_result.artifact_ids) >= 2
        assert skipped_result.status == "cancelled"
        # Follow-up queue paused.
        assert inbox.list_queue() == []
        # Persisted receipt allows real undo back to original content.
        changes = ChangesManager(registry.workspace, store, engine)
        undo_report = await changes.undo()
        assert undo_report["status"] == "ok"
        assert target.read_text(encoding="utf-8") == "original = 1\n"


async def test_p01_lsp_cancel_preserves_create_file_and_apply_patch_receipts(
    tmp_path: Path,
) -> None:
    """Both create_file and apply_patch must preserve ok receipts when cancelled in LSP."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    tracked = repo / "mod.py"
    tracked.write_text("value = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "init")

    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(
        repo,
        PolicyEngine("auto", workspace=repo),
        artifacts_dir=tmp_path / "artifacts",
        harness=harness,
    )

    # 1) create_file cancelled during LSP
    lsp1 = _BlockingLsp()
    registry.lsp_diagnostics = lsp1  # type: ignore[assignment]
    create_task = asyncio.create_task(
        registry.dispatch(
            ToolCall("cr1", "create_file", json.dumps({"path": "new.py", "content": "a = 1\n"})),
            operation_id="op-cr1",
        )
    )
    await asyncio.wait_for(lsp1.entered.wait(), timeout=3)
    create_task.cancel()
    create_res = await asyncio.wait_for(create_task, timeout=3)
    assert create_res.status == "ok"
    assert (repo / "new.py").read_text(encoding="utf-8") == "a = 1\n"
    assert create_res.data["after_sha256"] == hashlib.sha256(b"a = 1\n").hexdigest()
    assert create_res.data["lsp_meta"]["status"] == "cancelled"
    assert len(create_res.artifact_ids) == 1

    # 2) apply_patch cancelled during LSP
    register_apply_patch(registry)
    lsp2 = _BlockingLsp()
    registry.lsp_diagnostics = lsp2  # type: ignore[assignment]
    tracked_hash = hashlib.sha256(tracked.read_bytes()).hexdigest()
    patch_task = asyncio.create_task(
        registry.dispatch(
            ToolCall(
                "ap1",
                "apply_patch",
                json.dumps(
                    {
                        "changes": [
                            {
                                "path": "mod.py",
                                "expected_sha256": tracked_hash,
                                "content": "value = 9\n",
                            }
                        ]
                    }
                ),
            ),
            operation_id="op-ap1",
        )
    )
    await asyncio.wait_for(lsp2.entered.wait(), timeout=3)
    patch_task.cancel()
    patch_res = await asyncio.wait_for(patch_task, timeout=3)
    assert patch_res.status == "ok"
    assert tracked.read_text(encoding="utf-8") == "value = 9\n"
    assert patch_res.data["workspace_applied"] is True
    assert patch_res.data["lsp_meta"]["status"] == "cancelled"
    assert len(patch_res.artifact_ids) >= 2


async def test_p01_lsp_manager_distinguishes_timeout_and_server_error(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    py_file = repo / "slow.py"
    py_file.write_text("x = 1\n", encoding="utf-8", newline="\n")

    slow_server = tmp_path / "slow_lsp.py"
    slow_server.write_text("import time; time.sleep(30)\n", encoding="utf-8")
    mgr_timeout = LspDiagnosticManager(
        repo,
        timeout_seconds=0.5,
        server_commands={"python": (sys.executable, str(slow_server))},
    )
    try:
        res_timeout = await mgr_timeout.diagnose_edit(
            py_file, "slow.py", before_bytes=None, after_bytes=b"x = 1\n", after_sha256="abc"
        )
    finally:
        await mgr_timeout.aclose()
    assert res_timeout["lsp_meta"]["status"] == "timed_out"

    mgr_crash = LspDiagnosticManager(
        repo,
        timeout_seconds=1.0,
        server_commands={"python": (sys.executable, "-c", "import sys; sys.exit(2)")},
    )
    try:
        res_err = await mgr_crash.diagnose_edit(
            py_file, "slow.py", before_bytes=None, after_bytes=b"x = 1\n", after_sha256="abc"
        )
    finally:
        await mgr_crash.aclose()
    assert res_err["lsp_meta"]["status"] == "server_error"


class _DummyJournal:
    def __init__(self, *, cancel: bool = False) -> None:
        self.delivery = None
        self.claim = object() if cancel else None
        self.connection_interrupted = False
        self.metered = False
        self.member_id = None
        self.chat = False
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._cancel = cancel

    def cancellation_requested(self) -> bool:
        return self._cancel

    def append_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append((kind, payload))


async def test_p02_web_execution_cleanup_handles_uninitialized_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Undo, review, pre-start cancellation, and build_agent failure must never raise UnboundLocalError."""
    # 1) Pre-start cancellation preserves CancelledError.
    stop_now = Event()
    stop_now.set()
    with pytest.raises(asyncio.CancelledError):
        await web_execution.run(
            _DummyJournal(),  # type: ignore[arg-type]
            "hi",
            stop_now,
            "fake",
            None,
            30.0,
            None,
            None,
            None,
        )

    # 2) Undo branch exits cleanly without UnboundLocalError.
    undo_called: list[dict[str, Any]] = []
    monkeypatch.setattr(web_execution, "undo_edit", lambda j, u: undo_called.append(u))
    await web_execution.run(
        _DummyJournal(),  # type: ignore[arg-type]
        "undo",
        Event(),
        "fake",
        None,
        30.0,
        None,
        None,
        None,
        undo={"operation_id": "op-1"},
    )
    assert undo_called == [{"operation_id": "op-1"}]

    # 3) Review (selective re-verification) branch exits cleanly without UnboundLocalError.
    review_called: list[dict[str, Any]] = []

    async def _fake_verify(j: Any, r: Any, rev: dict[str, Any]) -> None:
        del j, r
        review_called.append(rev)

    class _DummyRunner:
        isolation = Isolation(
            image="python:3.12@sha256:" + "0" * 64,
            namespace="test",
            commands=(("pytest",),),
            development=False,
            allow_argv=False,
        )
        pipeline_metrics = False
        incremental_snapshots = False

    monkeypatch.setattr(web_execution, "verify_selection", _fake_verify)
    await web_execution.run(
        _DummyJournal(),  # type: ignore[arg-type]
        "reverify",
        Event(),
        "fake",
        None,
        30.0,
        _DummyRunner(),  # type: ignore[arg-type]
        None,
        {"run_id": "r1"},
    )
    assert review_called == [{"run_id": "r1"}]

    # 4) Undo error preserves original ToolError instead of masking with UnboundLocalError.
    def _boom_undo(j: Any, u: Any) -> None:
        raise ToolError("UNDO_CONFLICT", "conflict")

    monkeypatch.setattr(web_execution, "undo_edit", _boom_undo)
    with pytest.raises(ToolError) as undo_exc:
        await web_execution.run(
            _DummyJournal(),  # type: ignore[arg-type]
            "undo",
            Event(),
            "fake",
            None,
            30.0,
            None,
            None,
            None,
            undo={"operation_id": "op-2"},
        )
    assert undo_exc.value.code == "UNDO_CONFLICT"

    # 5) build_agent failure preserves original exception.
    def _boom_agent(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("agent init failed")

    monkeypatch.setattr(web_execution, "build_agent", _boom_agent)
    with pytest.raises(RuntimeError, match="agent init failed"):
        await web_execution.run(
            _DummyJournal(),  # type: ignore[arg-type]
            "hello",
            Event(),
            "fake",
            None,
            30.0,
            None,
            None,
            None,
        )


async def test_p02_cli_execute_task_closes_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps([{"text": "done"}]), encoding="utf-8")

    closed = False
    original_aclose = ToolRegistry.aclose

    async def _track_aclose(self: ToolRegistry) -> None:
        nonlocal closed
        closed = True
        await original_aclose(self)

    monkeypatch.setattr(ToolRegistry, "aclose", _track_aclose)
    rc = await cli.execute_task(
        task="say done",
        workspace=repo,
        config_path=None,
        provider="fake",
        script=script_path,
        policy="read-only",
        policy_file=None,
        json_output=True,
        interactive=False,
        data_dir=tmp_path / "state",
        fail_on_verification_error=False,
    )
    assert rc == 0
    assert closed is True


async def test_p03_cli_steering_blocks_tool_when_submitted_during_async_recheck(
    tmp_path: Path,
) -> None:
    """A steer arriving after authorization and during async revalidate/recheck must block
    tool.started and prevent the file from being created."""
    repo = tmp_path / "repo"
    repo.mkdir()
    inbox = CliSteeringInbox()
    recheck_calls = 0

    calls = (
        ToolCall("c1", "create_file", json.dumps({"path": "blocked.txt", "content": "nope"})),
    )
    model = FakeModel(
        [
            AssistantReply(tool_calls=calls, stop_reason="tool_calls"),
            AssistantReply("stopped before writing"),
        ]
    )

    with SessionStore(repo, data_dir=tmp_path / "state") as store:
        inbox.store = store
        registry = ToolRegistry(
            repo,
            PolicyEngine("auto", workspace=repo),
            artifacts_dir=store.artifacts_dir,
        )
        original_prepare = registry._tools["create_file"].prepare

        async def _prepare_with_recheck_race(args: Any, ctx: Any) -> PreparedTool:
            prepared = await original_prepare(args, ctx)

            async def _racy_recheck() -> None:
                nonlocal recheck_calls
                recheck_calls += 1
                if recheck_calls == 1:
                    # Simulate steer arriving during first async revalidate(), after after_authorize.
                    await asyncio.sleep(0)
                    inbox.submit_steer("do not create blocked.txt")
                if prepared.recheck is not None:
                    await prepared.recheck()

            return PreparedTool(prepared.invocation, prepared.execute, _racy_recheck)

        registry._tools["create_file"] = replace(
            registry._tools["create_file"], prepare=_prepare_with_recheck_race
        )
        agent = Agent(model, registry, store=store)
        agent.steering = inbox

        outcome = await agent.run("create blocked.txt")
        events = [event.type for event in store.load_events()]

    assert outcome.run_status == "completed"
    assert outcome.final_text == "stopped before writing"
    assert not (repo / "blocked.txt").exists()
    assert recheck_calls == 1
    assert "tool.started" not in events
    assert "input.injected" in events
    assert agent.results[0].status == "error"
    assert agent.results[0].data.get("code") == "SUPERSEDED_BY_USER_INPUT"
