"""Unit tests for CLI P1.1 async steering, follow-up queue, SQLite persistence, and approval focus."""

from __future__ import annotations

import asyncio
import io
import sqlite3
from pathlib import Path

import pytest
from rich.console import Console

from stellarweaver.domain import AssistantReply, ModelRequest, RunOutcome, ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.loop import Agent
from stellarweaver.session.store import SCHEMA_VERSION, SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.workspace import ToolError
from stellarweaver.ui.chat import ChatLoop
from stellarweaver.ui.console import TerminalUI
from stellarweaver.ui.steering import CliSteeringInbox, TerminalFocusController


def _quiet_ui() -> tuple[TerminalUI, io.StringIO]:
    output = io.StringIO()
    ui = TerminalUI()
    ui.console = Console(file=output, force_terminal=False, width=200)
    return ui, output


def test_sqlite_v2_migrates_to_v3_and_persists_run_inputs(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    data_dir = tmp_path / "state"
    with SessionStore(workspace, data_dir=data_dir) as store:
        session_path = store.path
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        # Downgrade to v2 layout to test live migration path.
        with store.connection:
            store.connection.execute("DROP TABLE run_inputs")
            store.connection.execute("UPDATE sessions SET schema_version=2")
            store.connection.execute("PRAGMA user_version=2")

    with SessionStore.open(session_path, workspace=workspace) as reopened:
        assert reopened.connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        inbox = CliSteeringInbox(reopened)
        steer = inbox.submit_steer("keep schema unchanged")
        follow = inbox.submit_follow_up("write summary")
        assert inbox.pending() is True
        messages = inbox.drain()
        assert [m.content for m in messages] == ["keep schema unchanged"]
        assert inbox.pending() is False
        assert [item["id"] for item in inbox.list_queue()] == [follow["id"]]
        assert steer["kind"] == "steer"

    snapshot = SessionStore.inspect(session_path, workspace=workspace)
    assert snapshot.schema_version == SCHEMA_VERSION
    assert [(item["kind"], item["state"], item["content"]) for item in snapshot.run_inputs] == [
        ("steer", "injected", "keep schema unchanged"),
        ("follow_up", "pending", "write summary"),
    ]


async def test_cli_concurrent_steering_and_follow_up_queue(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    requests: list[list[str]] = []

    async def callback(request: ModelRequest) -> AssistantReply:
        users = [m.content for m in request.messages if m.role == "user"]
        requests.append(users)
        if len(requests) == 1:
            first_started.set()
            await asyncio.wait_for(release_first.wait(), timeout=3)
            return AssistantReply("initial draft")
        if len(requests) == 2:
            return AssistantReply("steered answer")
        return AssistantReply("follow-up answer")

    model = FakeModel(callback=callback)
    ui, output = _quiet_ui()
    with SessionStore(workspace, data_dir=tmp_path / "state") as store:
        inbox = CliSteeringInbox(store)
        registry = ToolRegistry(
            workspace,
            PolicyEngine("read-only", workspace=workspace),
            artifacts_dir=store.artifacts_dir,
        )
        agent = Agent(model, registry, store=store, on_event=ui.event)
        agent.steering = inbox

        async def run(task: str, continued: bool) -> RunOutcome:
            del continued
            inbox.reset_for_run()
            return await agent.continue_run(task) if agent.messages else await agent.run(task)

        active_queue: asyncio.Queue[str] = asyncio.Queue()
        idle_inputs = iter(["refactor db", "/exit"])

        async def reader(prompt: str) -> str:
            if prompt.startswith("[active]"):
                return await active_queue.get()
            return next(idle_inputs)

        loop = ChatLoop(
            reader,
            run,
            ui,
            lambda: "ok",
            install_signal_handler=False,
            steering=inbox,
            concurrent_input=True,
        )
        chat_task = asyncio.create_task(loop.run())
        await asyncio.wait_for(first_started.wait(), timeout=3)
        await active_queue.put("/steer do not change schema")
        await active_queue.put("/queue add unit tests")
        await active_queue.put("/queue discard me")
        await active_queue.put("/unqueue 2")
        # Let the active pump process the 4 lines before releasing the model call.
        for _ in range(30):
            if inbox.pending() and len(inbox.list_queue()) == 1:
                break
            await asyncio.sleep(0.02)
        assert inbox.pending()
        release_first.set()
        assert await asyncio.wait_for(chat_task, timeout=5) == 0

    assert requests[0] == ["refactor db"]
    assert requests[1] == ["refactor db", "do not change schema"]
    assert requests[2] == ["refactor db", "do not change schema", "add unit tests"]
    assert "Starting queued follow-up: add unit tests" in output.getvalue()


async def test_cli_follow_up_queue_pauses_on_cancel() -> None:
    started = asyncio.Event()
    inbox = CliSteeringInbox()
    inbox.submit_follow_up("should pause")
    ran: list[str] = []

    async def run(task: str, continued: bool) -> RunOutcome:
        del continued
        ran.append(task)
        started.set()
        try:
            await asyncio.Future[None]()
        except asyncio.CancelledError:
            return RunOutcome("cancelled", "unknown", "not_run", reason="cancelled")
        raise AssertionError("unreachable")

    active_queue: asyncio.Queue[str] = asyncio.Queue()
    idle_inputs = iter(["long task", "/exit"])

    async def reader(prompt: str) -> str:
        if prompt.startswith("[active]"):
            return await active_queue.get()
        return next(idle_inputs)

    ui, output = _quiet_ui()
    loop = ChatLoop(
        reader,
        run,
        ui,
        lambda: "ok",
        install_signal_handler=False,
        steering=inbox,
        concurrent_input=True,
    )
    chat_task = asyncio.create_task(loop.run())
    await asyncio.wait_for(started.wait(), timeout=3)
    await active_queue.put("/cancel")
    assert await asyncio.wait_for(chat_task, timeout=5) == 0
    assert ran == ["long task"]
    assert inbox.list_queue() == []
    assert "Paused 1 queued follow-up(s)" in output.getvalue()


async def test_terminal_focus_controller_pauses_reader_and_supersedes_on_steer() -> None:
    inbox = CliSteeringInbox()
    paused = asyncio.Event()
    approval_started = asyncio.Event()
    release_approval = asyncio.Event()

    async def base_approve(invocation: dict[str, object]) -> str:
        del invocation
        approval_started.set()
        await release_approval.wait()
        return "once"

    focus = TerminalFocusController(inbox, base_approve)

    async def pause_reader() -> None:
        paused.set()

    focus.bind_reader_pause(pause_reader)
    approval_task = asyncio.create_task(focus.approve({"tool": "edit_file"}))
    await asyncio.wait_for(approval_started.wait(), timeout=2)
    assert paused.is_set()
    assert focus.approval_active is True
    inbox.submit_steer("do not edit")
    with pytest.raises(ToolError) as exc_info:
        await asyncio.wait_for(approval_task, timeout=2)
    assert exc_info.value.code == "SUPERSEDED_BY_USER_INPUT"
    assert focus.approval_active is False


async def test_cli_steering_supersedes_unstarted_tools_without_repair_failure(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello\n", encoding="utf-8")
    inbox = CliSteeringInbox()
    approval_reached = asyncio.Event()

    async def slow_approve(invocation: dict[str, object]) -> str:
        del invocation
        approval_reached.set()
        await asyncio.Future[None]()
        return "deny"

    focus = TerminalFocusController(inbox, slow_approve)
    calls = (
        ToolCall("c1", "create_file", '{"path":"b.txt","content":"1"}'),
        ToolCall("c2", "list_files", '{"path":"."}'),
    )
    model = FakeModel(
        [
            AssistantReply(tool_calls=calls, stop_reason="tool_calls"),
            AssistantReply("kept workspace unchanged"),
        ]
    )
    with SessionStore(workspace, data_dir=tmp_path / "state") as store:
        registry = ToolRegistry(
            workspace,
            PolicyEngine("ask", workspace=workspace, interactive=True, approval=focus.approve),
            artifacts_dir=store.artifacts_dir,
        )
        agent = Agent(model, registry, store=store)
        agent.steering = inbox
        task = asyncio.create_task(agent.run("create b.txt"))
        await asyncio.wait_for(approval_reached.wait(), timeout=3)
        inbox.submit_steer("actually do not create files")
        outcome = await asyncio.wait_for(task, timeout=5)
    assert outcome.run_status == "completed"
    assert outcome.final_text == "kept workspace unchanged"
    assert not (workspace / "b.txt").exists()
    last_messages = model.requests[-1].messages
    steer_idx = next(i for i, m in enumerate(last_messages) if m.content == "actually do not create files")
    assert [m.tool_call_id for m in last_messages[steer_idx - 2 : steer_idx]] == ["c1", "c2"]
    assert all("SUPERSEDED_BY_USER_INPUT" in m.content for m in last_messages[steer_idx - 2 : steer_idx])
    # Verify sqlite connection is closed cleanly.
    with pytest.raises(sqlite3.ProgrammingError):
        store.connection.execute("SELECT 1")


async def test_real_chatloop_auto_pauses_queue_on_cancel_during_lsp_without_manual_call(
    tmp_path: Path,
) -> None:
    """Real ChatLoop + SQLite + Agent + blocking LSP: /cancel must automatically pause
    the follow-up queue (test never calls inbox.pause_queue) while preserving the edit receipt."""
    import hashlib
    import json

    from stellarweaver.changes import ChangesManager
    from stellarweaver.config import HarnessConfig

    workspace = tmp_path / "repo"
    workspace.mkdir()
    target = workspace / "app.py"
    target.write_text("value = 1\n", encoding="utf-8", newline="\n")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    entered_lsp = asyncio.Event()

    class _BarrierLsp:
        timeout_seconds = 5.0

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
        ) -> dict[str, object]:
            del path, relative, before_bytes, after_bytes, after_sha256, budget_seconds, max_items
            entered_lsp.set()
            await asyncio.Future[None]()
            return {}

        async def aclose(self) -> None:
            return None

    calls = (
        ToolCall(
            "e1",
            "edit_file",
            json.dumps(
                {
                    "path": "app.py",
                    "expected_sha256": before_hash,
                    "old_text": "value = 1",
                    "new_text": "value = 2",
                }
            ),
        ),
        ToolCall("c2", "create_file", json.dumps({"path": "never.py", "content": "x = 1\n"})),
    )
    model = FakeModel([AssistantReply(tool_calls=calls, stop_reason="tool_calls")])
    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    ui, output = _quiet_ui()
    active_queue: asyncio.Queue[str] = asyncio.Queue()
    idle_inputs = iter(["edit app.py", "/exit"])

    async def reader(prompt: str) -> str:
        if prompt.startswith("[active]"):
            return await active_queue.get()
        return next(idle_inputs)

    with SessionStore(workspace, data_dir=tmp_path / "state") as store:
        inbox = CliSteeringInbox(store)
        engine = PolicyEngine("auto", workspace=workspace)
        registry = ToolRegistry(
            workspace, engine, artifacts_dir=store.artifacts_dir, harness=harness
        )
        registry.lsp_diagnostics = _BarrierLsp()  # type: ignore[assignment]
        agent = Agent(model, registry, store=store, on_event=ui.event, harness_config=harness)
        agent.steering = inbox

        async def run(task: str, continued: bool) -> RunOutcome:
            del continued
            inbox.reset_for_run()
            return await agent.continue_run(task) if agent.messages else await agent.run(task)

        chat = ChatLoop(
            reader,
            run,
            ui,
            lambda: "ok",
            install_signal_handler=False,
            steering=inbox,
            concurrent_input=True,
        )
        chat_task = asyncio.create_task(chat.run())
        await asyncio.wait_for(entered_lsp.wait(), timeout=5)
        await active_queue.put("/queue follow-up must pause automatically")
        for _ in range(40):
            if inbox.list_queue():
                break
            await asyncio.sleep(0.02)
        assert len(inbox.list_queue()) == 1
        await active_queue.put("/cancel")
        assert await asyncio.wait_for(chat_task, timeout=8) == 0

        # Real ChatLoop paused the follow-up queue on its own (zero manual pause_queue calls).
        assert inbox.list_queue() == []
        assert "Paused 1 queued follow-up(s)" in output.getvalue()
        assert target.read_text(encoding="utf-8") == "value = 2\n"
        assert not (workspace / "never.py").exists()
        assert agent.results[0].status == "ok"
        assert agent.results[0].data["lsp_meta"]["status"] == "cancelled"
        assert agent.results[1].status == "cancelled"

        snap = SessionStore.inspect(store.path, workspace=workspace)
        assert any(
            item["kind"] == "follow_up" and item["state"] == "paused"
            for item in snap.run_inputs
        )
        undo_report = await ChangesManager(registry.workspace, store, engine).undo()
        assert undo_report["status"] == "ok"
        assert target.read_text(encoding="utf-8") == "value = 1\n"
