"""Unit tests for the Requirement-driven Completion Gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import AssistantReply, ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.loop import Agent
from stellarweaver.runtime.requirement_gate import (
    evaluate_completion_gate,
    extract_public_requirements,
)
from stellarweaver.runtime.task_evidence import TaskEvidence
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.workspace import Workspace


def test_extract_public_requirements_parses_clauses_constraints_and_steering() -> None:
    prompt = """Please complete the following:
1. Update `src/db/pool.py` to cap idle connections.
2. Run pytest to verify connection pooling.
- Do not modify `src/db/schema.py`.
"""
    items = extract_public_requirements(prompt, steering_updates=("不要修改 docs/API.md",))
    kinds = {item.kind for item in items}
    assert {"deliverable_path", "verification", "negative_constraint"} <= kinds
    negatives = [item for item in items if item.kind == "negative_constraint"]
    assert any("src/db/schema.py" in item.paths for item in negatives)
    assert any("docs/API.md" in item.paths for item in negatives)


def test_evaluate_completion_gate_flags_stale_check_unsupported_claim_and_constraint(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "schema.py").write_text("x = 1\n", encoding="utf-8")
    reqs = extract_public_requirements(
        "1. Do not modify `src/schema.py`.\n2. Run pytest before finishing.\n3. Create `src/report.json`."
    )
    evidence = TaskEvidence()
    r1 = ToolResult(
        "c1", "op1", "run_tests", "ok", "ok", {"exit_code": 0, "diagnostic": {"target": "tests"}}
    )
    r2 = ToolResult(
        "c2",
        "op2",
        "edit_file",
        "ok",
        "edited",
        {"path": "src/schema.py", "before_sha256": "a" * 64, "after_sha256": "b" * 64},
    )
    evidence.observe(r1, 1)
    evidence.observe(r2, 2)
    report = evaluate_completion_gate(
        reqs,
        [r1, r2],
        final_text="Done! All tests passed cleanly.",
        evidence=evidence,
        workspace=Workspace(tmp_path),
    )
    assert report.passed is False
    codes = {gap.code for gap in report.gaps}
    assert "STALE_VERIFICATION" in codes
    assert "UNSUPPORTED_PASS_CLAIM" in codes
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in codes
    assert "UNVERIFIED_DELIVERABLE_PATH" in codes
    reminder = report.reminder_message()
    assert "STALE_VERIFICATION" in reminder
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in reminder


async def test_agent_requirement_gate_reminds_once_and_does_not_loop(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    before = hashlib.sha256((tmp_path / "calc.py").read_bytes()).hexdigest()
    model = FakeModel(
        [
            AssistantReply(
                tool_calls=(
                    ToolCall(
                        "e1",
                        "edit_file",
                        json.dumps(
                            {
                                "path": "calc.py",
                                "expected_sha256": before,
                                "old_text": "return a - b",
                                "new_text": "return a + b",
                            }
                        ),
                    ),
                ),
                stop_reason="tool_calls",
            ),
            AssistantReply("Fixed calc.py and all tests passed."),
            AssistantReply("Verified calc.py; unable to run pytest in this fixture."),
        ]
    )
    events: list[str] = []
    with SessionStore(tmp_path, data_dir=tmp_path / "state") as store:
        registry = ToolRegistry(
            tmp_path,
            PolicyEngine("auto", workspace=tmp_path),
            artifacts_dir=store.artifacts_dir,
        )
        agent = Agent(
            model,
            registry,
            harness_config=HarnessConfig(requirement_completion_gate=True),
            store=store,
            on_event=lambda e: events.append(e.type),
        )
        outcome = await agent.run("1. Fix `calc.py`.\n2. Run pytest to verify.")
    assert outcome.run_status == "completed"
    assert outcome.model_calls == 3
    assert events.count("requirement_gate.reminded") == 1
    assert "UNSUPPORTED_PASS_CLAIM" in model.requests[-1].messages[-1].content


async def test_agent_requirement_gate_silent_when_disabled_or_clean(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("x = 1\n", encoding="utf-8")
    # Default-off: zero gate events.
    model_off = FakeModel([AssistantReply("All tests passed.")])
    events_off: list[str] = []
    with SessionStore(tmp_path, data_dir=tmp_path / "state_off") as store:
        registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
        agent = Agent(
            model_off,
            registry,
            harness_config=HarnessConfig(),
            store=store,
            on_event=lambda e: events_off.append(e.type),
        )
        outcome = await agent.run("Analyze calc.py and run pytest.")
    assert outcome.model_calls == 1
    assert "requirement_gate.evaluated" not in events_off

    # Enabled + clean read-only task with no unsupported pass claim -> zero extra model calls.
    model_clean = FakeModel([AssistantReply("Analysis complete; no changes were made.")])
    events_clean: list[str] = []
    with SessionStore(tmp_path, data_dir=tmp_path / "state_clean") as store:
        registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
        agent = Agent(
            model_clean,
            registry,
            harness_config=HarnessConfig(requirement_completion_gate=True),
            store=store,
            on_event=lambda e: events_clean.append(e.type),
        )
        outcome = await agent.run("Explain how calc.py works.")
    assert outcome.model_calls == 1
    assert "requirement_gate.evaluated" in events_clean
    assert "requirement_gate.reminded" not in events_clean
