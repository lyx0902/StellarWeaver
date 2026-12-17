"""Unit tests for update_plan tool, CLI/Web wiring, and read-only Delivery.live_diff."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from stellarweaver.config import (
    AppConfig,
    HarnessConfig,
    swe_python_harness,
    terminal_minimal_harness,
)
from stellarweaver.domain import AssistantReply, ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.loop import Agent
from stellarweaver.runtime.service import attach_harness
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.plan import register_plan_tool
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.web.app import public_event
from stellarweaver.web.delivery import Delivery
from stellarweaver.web.execution import web_harness_config


def test_update_plan_validation_and_benchmark_isolation(tmp_path: Path) -> None:
    # Benchmarks keep task_plan_tool disabled by default.
    assert HarnessConfig().task_plan_tool is False
    assert swe_python_harness().task_plan_tool is False
    assert terminal_minimal_harness().task_plan_tool is False
    # Web enables task_plan_tool by default unless explicitly set to 0.
    assert web_harness_config(repair=True, development_tools=False).task_plan_tool is True

    registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
    attach_harness(registry, AppConfig(harness=HarnessConfig(task_plan_tool=True)))
    names = {s["function"]["name"] for s in registry.schemas()}
    assert "update_plan" in names


async def test_agent_emits_plan_updated_and_rejects_multiple_in_progress(tmp_path: Path) -> None:
    calls = (
        ToolCall(
            "p1",
            "update_plan",
            json.dumps(
                {
                    "explanation": "Initial plan",
                    "steps": [
                        {"step": "Inspect pool.py", "status": "completed"},
                        {"step": "Update connection limits", "status": "in_progress"},
                        {"step": "Run pytest", "status": "pending"},
                    ],
                }
            ),
        ),
        ToolCall(
            "p2",
            "update_plan",
            json.dumps(
                {
                    "steps": [
                        {"step": "Step A", "status": "in_progress"},
                        {"step": "Step B", "status": "in_progress"},
                    ]
                }
            ),
        ),
    )
    model = FakeModel(
        [
            AssistantReply(tool_calls=calls, stop_reason="tool_calls"),
            AssistantReply("Done."),
        ]
    )
    events: list[tuple[str, dict[str, object]]] = []
    with SessionStore(tmp_path, data_dir=tmp_path / "state") as store:
        registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
        register_plan_tool(registry)
        agent = Agent(
            model,
            registry,
            harness_config=HarnessConfig(task_plan_tool=True),
            store=store,
            on_event=lambda e: events.append((e.type, e.payload)),
        )
        outcome = await agent.run("Refactor pool")

    assert outcome.run_status == "completed"
    plan_events = [payload for kind, payload in events if kind == "plan.updated"]
    assert len(plan_events) == 1
    assert plan_events[0]["revision"] == 1
    assert plan_events[0]["completed"] == 1
    assert plan_events[0]["total"] == 3
    assert "update_plan" in model.requests[0].messages[0].content

    projected = public_event({"type": "plan.updated", "payload": plan_events[0]})
    assert projected["payload"]["revision"] == 1
    assert len(projected["payload"]["steps"]) == 3


def test_delivery_live_diff_is_read_only_on_git_index_and_tracks_verification_state(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True, capture_output=True)
    except FileNotFoundError:
        pytest.skip("git executable not on PATH")
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init", "--quiet"], cwd=repo, check=True)

    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    delivery.begin()

    # Edit tracked file + create untracked file.
    (repo / "app.py").write_text("x = 2\ny = 3\n", encoding="utf-8", newline="\n")
    (repo / "new_helper.py").write_text("def ok():\n    return True\n", encoding="utf-8", newline="\n")
    delivery.result(
        ToolResult(
            "c1", "op1", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 2\n"}
        )
    )

    live1 = delivery.live_diff()
    assert live1["revision"] == 1
    assert live1["verification_state"] == "not_run"
    assert live1["total_files"] == 2
    assert {f["path"]: f["status"] for f in live1["files"]} == {
        "app.py": "modified",
        "new_helper.py": "added",
    }
    assert live1["total_additions"] == 4
    assert live1["total_deletions"] == 1

    # Verify Git index was NOT mutated (no intent-to-add entry for new_helper.py).
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert staged == ""

    # Record a supplemental passing check -> live verification state becomes partial
    # (consistent with formal unconfirmed / supplemental_only when no required_commands ran).
    delivery.started({"operation_id": "chk1", "tool": "run_tests", "argv": ["pytest"]})
    delivery.result(
        ToolResult(
            "c2",
            "chk1",
            "run_tests",
            "ok",
            "passed",
            {"exit_code": 0, "stderr": "Ran 2 tests in 0.01s\n"},
        )
    )
    live2 = delivery.live_diff()
    assert live2["verification_state"] == "partial"

    # Record a formal required check -> live verification state becomes passed.
    delivery.required_commands = (("pytest",),)
    delivery.started({"operation_id": "chk2", "tool": "run_command", "argv": ["pytest"]})
    delivery.result(
        ToolResult(
            "c2b",
            "chk2",
            "run_command",
            "ok",
            "passed",
            {
                "argv": ["pytest"],
                "exit_code": 0,
                "stderr": "Ran 2 tests in 0.01s\n",
                "process_management": {"cleanup_confirmed": True},
            },
        )
    )
    live2b = delivery.live_diff()
    assert live2b["verification_state"] == "passed"

    # Another edit after passing check -> live verification state flips to stale.
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8", newline="\n")
    delivery.result(
        ToolResult(
            "c3", "op3", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 3\n"}
        )
    )
    live3 = delivery.live_diff()
    assert live3["verification_state"] == "stale"

    projected = public_event({"type": "diff.updated", "payload": live3})
    assert projected["payload"]["verification_state"] == "stale"
    assert projected["payload"]["total_files"] == 2
