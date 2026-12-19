"""Offline tests for TB 4.1 opt-in full-power enhancements.

Covers:
  1. `task_plan_tool` (`update_plan`) opt-in wiring, benchmark policy gating, system prompt
     guidance, and default-OFF isolation.
  2. `terminal_verification_gate` (`bash`-only deterministic check gate): unresolved failures,
     zero-test non-clearance, unsupported pass claims, custom container scripts, and execution
     strictly BEFORE Fresh-Context Critic.
  3. `fresh_context_critic_anti_anchoring`: opt-in gather + finalize prompt injection,
     `fresh_context_critic_fingerprints()` hash separation, and parent-flag isolation inside Critic.
  4. `wall_clock_convergence_reminder`: one-shot tail `user` reminder at ratio threshold, zero
     Prefix Cache divergence, initial-task protection, and non-duplication.
  5. End-to-end real `StellarWeaverHarborAgent.run()` with `deploy/harbor-tb41-fullpower.yaml`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from _eval_regression import support as reg

from stellarweaver.config import (
    AppConfig,
    HarnessConfig,
    LimitsConfig,
    long_horizon_deepseek_flash,
    terminal_minimal_harness,
)
from stellarweaver.domain import AssistantReply, ModelRequest, ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.critic import (
    CRITIC_ANTI_ANCHORING_RULES,
    CRITIC_SYSTEM_PROMPT,
    fresh_context_critic_fingerprints,
    resolve_critic_system_prompt,
    resolve_critic_verdict_rules,
    run_fresh_context_critic,
)
from stellarweaver.runtime.requirement_gate import evaluate_terminal_verification_gate
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.terminal import TerminalExecResult


def _workspace_dir(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    return work


def _bash_result(
    command: str,
    *,
    exit_code: int | None = 0,
    stdout: str = "",
    stderr: str = "",
    status: str = "ok",
    timed_out: bool = False,
    code: str | None = None,
    call_id: str = "c1",
    op_id: str = "op1",
) -> ToolResult:
    data: dict[str, object] = {
        "command": command,
        "cwd": "/app",
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "cancelled": False,
    }
    if code is not None:
        data["code"] = code
    return ToolResult(
        call_id=call_id,
        operation_id=op_id,
        tool_name="bash",
        status=status,  # type: ignore[arg-type]
        content=f"exit_code={exit_code}\n{stdout}\n{stderr}",
        data=data,
    )


# ---------------------------------------------------------------------------
# 1. `update_plan` (`task_plan_tool`) opt-in in `terminal-minimal`
# ---------------------------------------------------------------------------


def test_default_terminal_minimal_keeps_all_new_enhancements_off() -> None:
    harness = terminal_minimal_harness()
    assert harness.task_plan_tool is False
    assert harness.terminal_verification_gate is False
    assert harness.fresh_context_critic_anti_anchoring is False
    assert harness.wall_clock_convergence_reminder is False
    assert harness.wall_clock_convergence_ratio == pytest.approx(0.80)


def test_benchmark_policy_gates_update_plan_by_allow_terminal_plan(tmp_path: Path) -> None:
    default_engine = PolicyEngine("benchmark", workspace=tmp_path, allow_terminal_container=True)
    assert "update_plan" not in default_engine.benchmark_tools

    plan_engine = PolicyEngine(
        "benchmark",
        workspace=tmp_path,
        allow_terminal_container=True,
        allow_terminal_plan=True,
    )
    assert "update_plan" in plan_engine.benchmark_tools
    assert default_engine.binding() != plan_engine.binding()


@pytest.mark.asyncio
async def test_terminal_minimal_task_plan_tool_executes_and_emits_plan_updated(
    tmp_path: Path,
) -> None:
    tb = reg.import_terminal_bench()
    env = reg.DeterministicTerminalEnv()
    cfg = long_horizon_deepseek_flash(harness_profile="terminal-minimal")
    cfg = cfg.model_copy(
        update={
            "harness": cfg.harness.model_copy(update={"task_plan_tool": True}),
        }
    )
    replies = [
        AssistantReply(
            text="",
            tool_calls=(
                ToolCall(
                    "plan1",
                    "update_plan",
                    json.dumps(
                        {
                            "steps": [
                                {"step": "Inspect input data", "status": "completed"},
                                {"step": "Implement solver", "status": "in_progress"},
                                {"step": "Run verification", "status": "pending"},
                            ],
                            "explanation": "Initial task breakdown",
                        }
                    ),
                ),
            ),
            stop_reason="tool_calls",
        ),
        AssistantReply(text="Done after updating plan.", stop_reason="stop"),
    ]
    with SessionStore(_workspace_dir(tmp_path), data_dir=tmp_path / "state") as store:
        agent = tb.build_terminal_agent(cfg, FakeModel(replies), store, env, stream=False)
        tool_names = [s["function"]["name"] for s in agent.registry.schemas()]
        assert tool_names == ["bash", "update_plan"]
        assert tb.TERMINAL_MINIMAL_PLAN_GUIDANCE.strip() in agent.system_prompt
        outcome = await agent.run("Solve multi-step container task.")
        events = store.load_events()

    assert outcome.run_status == "completed"
    plan_events = [e for e in events if e.type == "plan.updated"]
    assert len(plan_events) == 1
    assert plan_events[0].payload["completed"] == 1
    assert plan_events[0].payload["total"] == 3
    assert not any(e.type == "cache.prefix_diverged" for e in events)


# ---------------------------------------------------------------------------
# 2. `terminal_verification_gate` (`bash`-only deterministic gate)
# ---------------------------------------------------------------------------


def test_terminal_verification_gate_unit_rules() -> None:
    # Unresolved failing pytest is caught.
    failed = _bash_result("pytest -q tests/test_a.py", exit_code=1, stdout="1 failed", status="error")
    rep_fail = evaluate_terminal_verification_gate([failed], final_text="Done.")
    assert not rep_fail.passed
    assert "UNRESOLVED_CHECK_FAILURE" in rep_fail.telemetry()["gap_codes"]

    # Zero-test rerun does NOT clear a prior failure.
    zero = _bash_result(
        "pytest -q tests/test_a.py",
        exit_code=5,
        stdout="collected 0 items / no tests ran",
        status="error",
    )
    rep_zero = evaluate_terminal_verification_gate([failed, zero], final_text="All tests passed.")
    assert not rep_zero.passed
    assert set(rep_zero.telemetry()["gap_codes"]) == {
        "UNRESOLVED_CHECK_FAILURE",
        "UNSUPPORTED_PASS_CLAIM",
    }

    # Clean passing rerun of the SAME command clears the failure.
    passed = _bash_result(
        "pytest -q tests/test_a.py",
        exit_code=0,
        stdout="3 passed in 0.12s",
        status="ok",
    )
    rep_ok = evaluate_terminal_verification_gate([failed, passed], final_text="All tests passed.")
    assert rep_ok.passed
    assert rep_ok.unresolved_checks == ()

    # Reading test files with `cat` or `ls` does NOT count as passing tests.
    cat_tests = _bash_result("cat tests/test_a.py", exit_code=0, stdout="def test_x(): pass")
    rep_cat = evaluate_terminal_verification_gate([cat_tests], final_text="All tests passed.")
    assert not rep_cat.passed
    assert rep_cat.telemetry()["gap_codes"] == ["UNSUPPORTED_PASS_CLAIM"]

    # Custom container verification script allows generic "All tests passed", but NOT "pytest passed".
    custom_ok = _bash_result("python3 /tmp/verify_solution.py", exit_code=0, stdout="OK")
    rep_custom = evaluate_terminal_verification_gate([custom_ok], final_text="All tests passed.")
    assert rep_custom.passed

    rep_fake_pytest = evaluate_terminal_verification_gate([custom_ok], final_text="pytest passed.")
    assert not rep_fake_pytest.passed
    assert rep_fake_pytest.telemetry()["gap_codes"] == ["UNSUPPORTED_PASS_CLAIM"]

    # Zero-test pytest followed by NO custom verify blocks "All tests passed".
    rep_only_zero = evaluate_terminal_verification_gate([zero], final_text="All tests passed.")
    assert not rep_only_zero.passed
    assert rep_only_zero.telemetry()["gap_codes"] == ["UNSUPPORTED_PASS_CLAIM"]

    # Timed-out verification command is flagged as unresolved.
    timed_out = _bash_result(
        "cargo test",
        exit_code=None,
        stderr="Command timed out after 120s inside container.",
        status="error",
        timed_out=True,
        code="COMMAND_TIMEOUT",
    )
    rep_to = evaluate_terminal_verification_gate([timed_out], final_text="Finished implementation.")
    assert not rep_to.passed
    assert rep_to.telemetry()["gap_codes"] == ["UNRESOLVED_CHECK_FAILURE"]


@pytest.mark.asyncio
async def test_terminal_verification_gate_runs_before_critic_and_only_reminds_once(
    tmp_path: Path,
) -> None:
    calls = {"pytest": 0}

    class _SeqEnv(reg.DeterministicTerminalEnv):
        async def exec(self, command: str, cwd=None, env=None, timeout_sec=None):
            if command.startswith("pytest"):
                calls["pytest"] += 1
                if calls["pytest"] == 1:
                    return TerminalExecResult(stdout="1 failed in 0.05s\n", stderr="", return_code=1)
                return TerminalExecResult(stdout="2 passed in 0.05s\n", stderr="", return_code=0)
            return await super().exec(command, cwd=cwd, env=env, timeout_sec=timeout_sec)

    critic_calls = 0

    async def _counting_critic(parent_agent, round_index, prior_findings):
        nonlocal critic_calls
        critic_calls += 1
        from stellarweaver.runtime.loop import CriticHandoff

        return CriticHandoff(status="pass", handoff_message=None, summary="clean")

    cfg = long_horizon_deepseek_flash(harness_profile="terminal-minimal")
    cfg = cfg.model_copy(
        update={
            "harness": cfg.harness.model_copy(
                update={
                    "terminal_verification_gate": True,
                    "fresh_context_critic": True,
                    "fresh_context_critic_mode": "active",
                }
            )
        }
    )
    seen_requests: list[ModelRequest] = []

    def _model_cb(req: ModelRequest) -> AssistantReply:
        seen_requests.append(req)
        step = len(seen_requests)
        if step == 1:
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b1", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        if step == 2:
            # Premature finish while pytest is still failing -> gate MUST intercept before critic!
            assert critic_calls == 0
            return AssistantReply(text="Everything is ready.", stop_reason="stop")
        if step == 3:
            # Gate reminder arrived; critic STILL has not been called yet.
            assert critic_calls == 0
            assert "[Terminal Verification Gate]" in req.messages[-1].content
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b2", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        return AssistantReply(text="All tests passed cleanly.", stop_reason="stop")

    tb = reg.import_terminal_bench()
    with SessionStore(_workspace_dir(tmp_path), data_dir=tmp_path / "state") as store:
        agent = tb.build_terminal_agent(
            cfg,
            FakeModel(_model_cb),
            store,
            _SeqEnv(),
            stream=False,
            completion_critic=_counting_critic,
        )
        outcome = await agent.run("Fix the bug and verify.")
        events = store.load_events()

    assert outcome.run_status == "completed"
    assert calls["pytest"] == 2
    assert critic_calls == 1
    reminded = [e for e in events if e.type == "terminal_verification_gate.reminded"]
    assert len(reminded) == 1
    assert reminded[0].payload["gap_codes"] == ["UNRESOLVED_CHECK_FAILURE"]
    assert not any(e.type == "cache.prefix_diverged" for e in events)


# ---------------------------------------------------------------------------
# 3. `fresh_context_critic_anti_anchoring`
# ---------------------------------------------------------------------------


def test_critic_anti_anchoring_prompt_and_fingerprints_are_strictly_opt_in() -> None:
    assert resolve_critic_system_prompt(anti_anchoring=False) == CRITIC_SYSTEM_PROMPT
    assert CRITIC_ANTI_ANCHORING_RULES not in resolve_critic_system_prompt(anti_anchoring=False)
    assert CRITIC_ANTI_ANCHORING_RULES in resolve_critic_system_prompt(anti_anchoring=True)
    assert CRITIC_ANTI_ANCHORING_RULES in resolve_critic_verdict_rules(anti_anchoring=True)

    fp_default = fresh_context_critic_fingerprints()
    fp_off = fresh_context_critic_fingerprints(anti_anchoring=False)
    fp_on = fresh_context_critic_fingerprints(anti_anchoring=True)
    assert fp_default == fp_off
    assert fp_on["prompt_sha256"] != fp_off["prompt_sha256"]


@pytest.mark.asyncio
async def test_critic_anti_anchoring_reaches_critic_and_isolates_parent_flags(
    tmp_path: Path,
) -> None:
    env = reg.DeterministicTerminalEnv({"python3 -c 'print(1)'": TerminalExecResult(stdout="1\n")})
    critic_requests: list[ModelRequest] = []

    def _cb(req: ModelRequest) -> AssistantReply:
        if req.messages[0].content.startswith("You are an independent adversarial completion critic"):
            critic_requests.append(req)
            if len(critic_requests) == 1:
                return AssistantReply(
                    text="",
                    tool_calls=(
                        ToolCall("cb1", "bash", json.dumps({"command": "python3 -c 'print(1)'"})),
                    ),
                    stop_reason="tool_calls",
                )
            return AssistantReply(
                text="",
                tool_calls=(
                    ToolCall(
                        "cs1",
                        "submit_critique",
                        json.dumps(
                            {
                                "status": "pass",
                                "summary": "Verified independently from raw inputs.",
                                "findings": [],
                                "verified_requirements": ["output == 1"],
                                "unverified_risks": [],
                            }
                        ),
                    ),
                ),
                stop_reason="tool_calls",
            )
        return AssistantReply(text="Done.", stop_reason="stop")

    cfg = long_horizon_deepseek_flash(harness_profile="terminal-minimal")
    cfg = cfg.model_copy(
        update={
            "harness": cfg.harness.model_copy(
                update={
                    "task_plan_tool": True,
                    "terminal_verification_gate": True,
                    "wall_clock_convergence_reminder": True,
                    "fresh_context_critic": True,
                    "fresh_context_critic_mode": "active",
                    "fresh_context_critic_budget_mode": "shared",
                    "fresh_context_critic_anti_anchoring": True,
                }
            )
        }
    )

    tb = reg.import_terminal_bench()
    with SessionStore(_workspace_dir(tmp_path), data_dir=tmp_path / "state") as store:
        parent = tb.build_terminal_agent(cfg, FakeModel(_cb), store, env, stream=False)
        parent._start = time.monotonic()
        parent._save_task("Compute value 1 from raw input.")
        handoff = await run_fresh_context_critic(
            parent,
            env,
            logs_dir=tmp_path / "state",
            round_index=1,
            prior_findings=(),
        )

    assert handoff.status == "pass"
    assert len(critic_requests) >= 1
    assert CRITIC_ANTI_ANCHORING_RULES in critic_requests[0].messages[0].content
    critic_tool_names = [t["function"]["name"] for t in critic_requests[0].tools]
    assert "update_plan" not in critic_tool_names
    assert set(critic_tool_names) == {"bash", "submit_critique"}


# ---------------------------------------------------------------------------
# 4. `wall_clock_convergence_reminder`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wall_clock_convergence_reminder_fires_once_without_prefix_divergence(
    tmp_path: Path,
) -> None:
    env = reg.DeterministicTerminalEnv()
    cfg = AppConfig(
        limits=LimitsConfig(max_wall_seconds=100, max_tool_calls=20, max_model_calls=10),
        harness=terminal_minimal_harness(
            wall_clock_convergence_reminder=True,
            wall_clock_convergence_ratio=0.80,
        ),
    )
    seen_requests: list[ModelRequest] = []
    agent_ref: list[object] = []

    def _cb(req: ModelRequest) -> AssistantReply:
        seen_requests.append(req)
        step = len(seen_requests)
        if step == 1:
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("t1", "bash", json.dumps({"command": "echo step1"})),),
                stop_reason="tool_calls",
            )
        if step == 2:
            # Simulate 85% elapsed wall time right before turn 3.
            agent_ref[0]._start = time.monotonic() - 85.0  # type: ignore[attr-defined]
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("t2", "bash", json.dumps({"command": "echo step2"})),),
                stop_reason="tool_calls",
            )
        if step == 3:
            assert "[Time Budget Notice]" in req.messages[-1].content
            assert req.messages[-1].role == "user"
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("t3", "bash", json.dumps({"command": "echo step3"})),),
                stop_reason="tool_calls",
            )
        # Reminder must NOT fire a second time on step 4.
        assert "[Time Budget Notice]" not in req.messages[-1].content
        return AssistantReply(text="Converged cleanly before timeout.", stop_reason="stop")

    tb = reg.import_terminal_bench()
    with SessionStore(_workspace_dir(tmp_path), data_dir=tmp_path / "state") as store:
        agent = tb.build_terminal_agent(cfg, FakeModel(_cb), store, env, stream=False)
        agent_ref.append(agent)
        outcome = await agent.run("Long container task.")
        events = store.load_events()

    assert outcome.run_status == "completed"
    # System prompt MUST remain byte-identical across all 4 model requests.
    assert len({req.messages[0].content for req in seen_requests}) == 1
    assert not any(e.type == "cache.prefix_diverged" for e in events)
    wc_events = [e for e in events if e.type == "convergence.wall_clock_reminder"]
    assert len(wc_events) == 1
    assert wc_events[0].payload["threshold_ratio"] == pytest.approx(0.80)


# ---------------------------------------------------------------------------
# 5. Harbor Full-Power YAML + End-to-End `StellarWeaverHarborAgent.run()`
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_harbor_fullpower_yaml_loads_and_runs_end_to_end_offline(tmp_path: Path) -> None:
    yaml_path = reg.REPO_ROOT / "deploy" / "harbor-tb41-fullpower.yaml"
    assert yaml_path.is_file()
    model_name, kwargs, _ = reg.load_harbor_agent_spec(yaml_path)
    assert model_name == "deepseek/deepseek-flash"
    assert kwargs["task_plan_tool"] is True
    assert kwargs["terminal_verification_gate"] is True
    assert kwargs["wall_clock_convergence_reminder"] is True
    assert kwargs["wall_clock_convergence_ratio"] == pytest.approx(0.80)
    assert kwargs["fresh_context_critic"] is True
    assert kwargs["fresh_context_critic_mode"] == "active"
    assert kwargs["fresh_context_critic_budget_mode"] == "shared"
    assert kwargs["fresh_context_critic_handoff_policy"] == "verified_warnings"
    assert kwargs["fresh_context_critic_anti_anchoring"] is True
    assert kwargs["fresh_context_critic_max_rounds"] == 2

    env = reg.DeterministicTerminalEnv(
        {"pytest -q": TerminalExecResult(stdout="2 passed in 0.02s\n", stderr="", return_code=0)}
    )
    critic_seen = 0

    def _cb(req: ModelRequest) -> AssistantReply:
        nonlocal critic_seen
        if req.messages[0].content.startswith("You are an independent adversarial completion critic"):
            critic_seen += 1
            assert CRITIC_ANTI_ANCHORING_RULES in req.messages[0].content
            if critic_seen == 1:
                return AssistantReply(
                    text="",
                    tool_calls=(ToolCall("cb1", "bash", json.dumps({"command": "pytest -q"})),),
                    stop_reason="tool_calls",
                )
            return AssistantReply(
                text="",
                tool_calls=(
                    ToolCall(
                        "cs1",
                        "submit_critique",
                        json.dumps(
                            {
                                "status": "pass",
                                "summary": "All public requirements verified.",
                                "findings": [],
                                "verified_requirements": ["pytest passes"],
                                "unverified_risks": [],
                            }
                        ),
                    ),
                ),
                stop_reason="tool_calls",
            )
        if len(req.messages) == 2:
            return AssistantReply(
                text="",
                tool_calls=(
                    ToolCall(
                        "p1",
                        "update_plan",
                        json.dumps(
                            {
                                "steps": [
                                    {"step": "Verify tests", "status": "in_progress"},
                                ]
                            }
                        ),
                    ),
                ),
                stop_reason="tool_calls",
            )
        if len(req.messages) == 4:
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b1", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        return AssistantReply(text="All tests passed.", stop_reason="stop")

    tb = reg.import_terminal_bench()
    with pytest.raises(ValueError):
        tb.StellarWeaverHarborAgent(
            logs_dir=tmp_path / "bad_ratio",
            wall_clock_convergence_reminder=True,
            wall_clock_convergence_ratio="1.5",
        )

    logs_dir = tmp_path / "fullpower_trial"
    harbor_agent = tb.StellarWeaverHarborAgent(
        logs_dir=logs_dir,
        model_name=model_name,
        provider=FakeModel(_cb),
        stream=False,
        **kwargs,
    )
    assert isinstance(harbor_agent.config.harness, HarnessConfig)
    assert harbor_agent.config.harness.fresh_context_critic_max_rounds == 2

    ctx = reg.DummyHarborContext()
    report = await harbor_agent.run("Implement and verify solution.", env, ctx)
    manifest = json.loads((logs_dir / "manifest.json").read_text(encoding="utf-8"))

    assert report["outcome"]["run_status"] == "completed"
    assert report["tools"] == ["bash", "update_plan"]
    assert report["plan_updates"] == 1
    assert report["terminal_verification_gate_reminders"] == 0
    assert report["wall_clock_convergence_reminders"] == 0
    assert report["critic_enabled"] is True
    assert report["critic_rounds"] == 1
    assert report["unexpected_prefix_divergences"] == 0
    assert manifest["fresh_context_critic_prompt_sha256"] == fresh_context_critic_fingerprints(
        anti_anchoring=True
    )["prompt_sha256"]
    assert manifest["system_prompt_sha256"] != reg.digest(
        tb.TERMINAL_MINIMAL_SYSTEM_PROMPT.encode("utf-8")
    )


@pytest.mark.asyncio
async def test_terminal_verification_gate_catches_post_critic_failure(tmp_path: Path) -> None:
    tb = reg.import_terminal_bench()
    pytest_calls = 0

    class _PostCriticEnv(reg.DeterministicTerminalEnv):
        async def exec(self, command: str, cwd=None, env=None, timeout_sec=None):
            nonlocal pytest_calls
            if command.startswith("pytest"):
                pytest_calls += 1
                if pytest_calls == 1:
                    return TerminalExecResult(stdout="2 passed in 0.02s\n", return_code=0)
                if pytest_calls == 2:
                    return TerminalExecResult(stdout="1 failed in 0.02s\n", return_code=1)
                return TerminalExecResult(stdout="2 passed in 0.02s\n", return_code=0)
            return await super().exec(command, cwd=cwd, env=env, timeout_sec=timeout_sec)

    critic_calls = 0

    async def _one_handoff_critic(parent_agent, round_index, prior_findings):
        nonlocal critic_calls
        critic_calls += 1
        from stellarweaver.runtime.loop import CriticHandoff

        return CriticHandoff(
            status="fail",
            handoff_message="Fix edge case X.",
            summary="Edge case X broken.",
        )

    cfg = long_horizon_deepseek_flash(harness_profile="terminal-minimal")
    cfg = cfg.model_copy(
        update={
            "harness": cfg.harness.model_copy(
                update={
                    "terminal_verification_gate": True,
                    "fresh_context_critic": True,
                    "fresh_context_critic_mode": "active",
                    "fresh_context_critic_max_rounds": 1,
                }
            )
        }
    )
    step = 0

    def _cb(req: ModelRequest) -> AssistantReply:
        nonlocal step
        step += 1
        if step == 1:
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b1", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        if step == 2:
            return AssistantReply(text="All tests passed.", stop_reason="stop")
        if step == 3:
            # Post-critic edit breaks pytest.
            assert "Fix edge case X." in req.messages[-1].content
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b2", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        if step == 4:
            # Attempts to finish while post-critic pytest is failing!
            return AssistantReply(text="Fixed edge case X.", stop_reason="stop")
        if step == 5:
            # Terminal verification gate must still be armed and intercept now!
            assert "[Terminal Verification Gate]" in req.messages[-1].content
            return AssistantReply(
                text="",
                tool_calls=(ToolCall("b3", "bash", json.dumps({"command": "pytest -q"})),),
                stop_reason="tool_calls",
            )
        return AssistantReply(text="All tests passed cleanly.", stop_reason="stop")

    with SessionStore(_workspace_dir(tmp_path), data_dir=tmp_path / "state") as store:
        agent = tb.build_terminal_agent(
            cfg,
            FakeModel(_cb),
            store,
            _PostCriticEnv(),
            stream=False,
            completion_critic=_one_handoff_critic,
        )
        outcome = await agent.run("Solve task.")
        events = store.load_events()

    assert outcome.run_status == "completed"
    assert critic_calls == 1
    assert pytest_calls == 3
    reminded = [e for e in events if e.type == "terminal_verification_gate.reminded"]
    assert len(reminded) == 1
    assert reminded[0].payload["gap_codes"] == ["UNRESOLVED_CHECK_FAILURE"]


def test_critic_anti_anchoring_included_in_finalize_rules() -> None:
    off_rules = resolve_critic_verdict_rules(anti_anchoring=False)
    on_rules = resolve_critic_verdict_rules(anti_anchoring=True)
    assert "Untrusted parent-authored artifacts" not in off_rules
    assert "Untrusted parent-authored artifacts" in on_rules
    assert "Independent derivation from raw inputs" in on_rules
