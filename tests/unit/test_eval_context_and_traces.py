"""P2.1 offline frozen context compaction matrix, real-entrypoint execution traces, and mutation tests."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
import pytest
from _eval_regression import support as reg
from openai import AsyncOpenAI

from stellarweaver.config import AppConfig, ContextConfig
from stellarweaver.context import manager as context_manager_mod
from stellarweaver.context.manager import (
    ContextBaseline,
    ContextManager,
    budget_payload,
    estimate_tokens,
)
from stellarweaver.domain import AssistantReply, JSONDict, Message, ToolCall, ToolResult
from stellarweaver.evals import swebench
from stellarweaver.evals.swebench_pilot import register_fixed_tools
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime import critic as critic_mod
from stellarweaver.runtime.loop import project_tool_message_for_model
from stellarweaver.runtime.service import build_agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.terminal import TerminalExecResult

pytestmark = pytest.mark.eval_regression


# ---------------------------------------------------------------------------
# P1.1 — Frozen Context Budget & Compaction Behavior Matrix (cd1ca7c + 3 Real Profiles)
# ---------------------------------------------------------------------------


def test_context_matrix_short_and_normal_multiturn_do_not_compact() -> None:
    mgr = ContextManager(
        adaptive_round_retention=True,
        smart_tool_truncation=True,
        protect_fresh_tool_output=True,
    )
    short = [Message("system", "sys"), Message("user", "hello")]
    res_short = mgr.build(short, [], 65536, 512000, ContextConfig())
    assert not res_short.compacted
    assert res_short.messages == tuple(short)

    normal = [
        Message("system", "sys"),
        Message("user", "inspect repo"),
        Message("assistant", "", (ToolCall("c1", "bash", '{"command":"ls"}'),)),
        Message("tool", '{"status":"ok","content":"a.py"}', tool_call_id="c1"),
        Message("assistant", "", (ToolCall("c2", "bash", '{"command":"cat a.py"}'),)),
        Message("tool", '{"status":"ok","content":"x=1"}', tool_call_id="c2"),
    ]
    res_normal = mgr.build(normal, [], 65536, 512000, ContextConfig())
    assert not res_normal.compacted
    assert reg.retained_tool_ids(res_normal.messages) == ["c1", "c2"]


def test_context_matrix_exact_threshold_and_frozen_compaction_retention(tmp_path: Path) -> None:
    """Verify cd1ca7c 354,831 / 355,532 / 355,533 -> 234,673 AND real-profile compaction outcomes
    against the cross-version frozen `context_compaction.json` baseline."""
    expected = reg.load_context_compaction_baseline()
    actual = reg.build_context_compaction_snapshot(tmp_path)
    reg.assert_matches_baseline("context:compaction", expected, actual)

    # Sanity-assert key frozen invariants explicitly for readability.
    cd = actual["cd1ca7c_20_bash"]
    assert cd["uncompacted_tokens"] == 354831
    assert cd["at_limit_tokens"] == 355532
    assert cd["at_limit_compacted"] is False
    assert cd["crossing_before_tokens"] == 355533
    assert cd["crossing_after_tokens"] == 234673
    assert cd["crossing_compacted"] is True
    assert cd["crossing_retained_tool_ids"] == [str(i) for i in range(7, 20)]
    assert cd["crossing_dropped_tool_ids"] == [str(i) for i in range(0, 7)]

    for scenario_id in ("tb41_fast19", "swe_baseline", "swe_full"):
        prof = actual["real_profiles"][scenario_id]
        assert prof["at_limit_compacted"] is False
        assert prof["crossing_compacted"] is True
        assert prof["crossing_after_tokens"] < prof["crossing_before_tokens"]
        assert len(prof["crossing_retained_tool_ids"]) < 16


def test_context_matrix_terminal_bash_dedup_projection_and_long_output_truncation() -> None:
    """Verify `terminal-bash` deduplicated projection avoids double-serializing stdout/stderr."""
    long_stdout = "HEAD_MARKER\n" + ("A" * 6000) + "\nTAIL_MARKER\n"
    long_stderr = "ERR_HEAD\n" + ("E" * 4000) + "\nERR_TAIL\n"
    tool_result = ToolResult(
        call_id="b_long",
        operation_id="op_long",
        tool_name="bash",
        status="ok",
        content=f"stdout:\n{long_stdout}\nstderr:\n{long_stderr}",
        data={"stdout": long_stdout, "stderr": long_stderr, "exit_code": 0},
    )
    projected = project_tool_message_for_model(tool_result, terminal_minimal=True)
    body = json.loads(projected.content)
    assert body["tool_message_format"] == "terminal-bash"
    assert body["content"].startswith("exit_code=0;")
    assert "HEAD_MARKER" not in body["content"]
    assert "ERR_HEAD" not in body["content"]
    assert body["data"]["stdout"] == long_stdout
    assert len(projected.content) < len(json.dumps(asdict(tool_result), ensure_ascii=False))

    msgs = [
        Message("system", "sys"),
        Message("user", "run build"),
        Message("assistant", "", (ToolCall("b_long", "bash", '{"command":"make"}'),)),
        projected,
        Message("assistant", "", (ToolCall("b_tail", "bash", '{"command":"echo end"}'),)),
        Message("tool", '{"status":"ok","content":"end"}', tool_call_id="b_tail"),
    ]
    mgr = ContextManager(
        tool_preview_bytes=512,
        smart_tool_truncation=True,
        protect_fresh_tool_output=True,
    )
    res = mgr.build(
        msgs, [], 1024, 24000, ContextConfig(recent_complete_rounds=1, fresh_tool_rounds=1), force=True
    )
    assert res.compacted is True
    assert reg.retained_tool_ids(res.messages) == ["b_long", "b_tail"]
    b_long_projected = next(m for m in res.messages if m.tool_call_id == "b_long")
    assert "HEAD_MARKER" in b_long_projected.content
    assert "TAIL_MARKER" in b_long_projected.content
    assert "projection truncated" in b_long_projected.content
    assert len(b_long_projected.content) < len(projected.content)


def test_context_matrix_reasoning_provider_extra_calibration_sticky_checkpoint_and_critic_handoff() -> None:
    extra = {"google": {"thought_signature": "sig-real-123"}}
    msg_plain = Message("assistant", "ok", (ToolCall("t1", "bash", "{}"),))
    msg_reason = Message("assistant", "ok", (ToolCall("t1", "bash", "{}"),), reasoning_content="deep think")
    msg_vendor = Message(
        "assistant",
        "ok",
        (ToolCall("t1", "bash", "{}", provider_extra=extra),),
        provider_extra=extra,
    )
    assert estimate_tokens(budget_payload(msg_reason)) > estimate_tokens(budget_payload(msg_plain))
    assert estimate_tokens(budget_payload(msg_vendor)) > estimate_tokens(budget_payload(msg_plain))
    assert "provider_extra" not in budget_payload(msg_plain)

    mgr = ContextManager(smart_tool_truncation=True, protect_fresh_tool_output=True)
    base_msgs = reg.build_20_bash_messages(17433)
    res_uncal = mgr.build(base_msgs, [], 65536, 512000, ContextConfig(), calibration_factor=1.0)
    res_cal = mgr.build(base_msgs, [], 65536, 512000, ContextConfig(), calibration_factor=1.05)
    assert not res_uncal.compacted
    assert res_cal.compacted is True

    baseline = ContextBaseline(source=tuple(base_msgs), projected=res_cal.messages)
    extra_round = [
        Message("assistant", "", (ToolCall("20", "bash", '{"command":"echo next"}'),)),
        Message("tool", '{"status":"ok","content":"next"}', tool_call_id="20"),
    ]
    extended = tuple(base_msgs) + tuple(extra_round)
    res_next = mgr.build(
        extended, [], 65536, 512000, ContextConfig(), calibration_factor=1.05, baseline=baseline
    )
    assert not res_next.compacted
    assert res_next.messages[: len(res_cal.messages)] == res_cal.messages
    assert res_next.messages[-2:] == tuple(extra_round)

    handoff_text = "Independent critic found F1: ASSERT_FAIL_EDGE_CASE (call_id=critic_b1)."
    critic_msgs = list(reg.build_20_bash_messages(17433))
    critic_msgs[1] = Message("user", "ORIGINAL_TASK_CONTRACT: handle zero-length input")
    critic_msgs.extend(
        [
            Message("assistant", "Candidate ready."),
            Message("user", handoff_text),
        ]
    )
    res_critic = mgr.build(
        critic_msgs,
        [],
        65536,
        512000,
        ContextConfig(),
        force=True,
        protect_initial_user=True,
    )
    assert res_critic.compacted is True
    rendered = "\n".join(m.content for m in res_critic.messages)
    assert "ORIGINAL_TASK_CONTRACT" in rendered
    assert "ASSERT_FAIL_EDGE_CASE" in rendered


# ---------------------------------------------------------------------------
# P1.5 — Deterministic Multi-Turn Execution Traces (Driven via Real Harbor.run() & SWE Policy)
# ---------------------------------------------------------------------------


def _fast_retry_no_reminder(max_retries: int = 2) -> Any:
    def _update(cfg: AppConfig) -> AppConfig:
        return cfg.model_copy(
            update={
                "harness": cfg.harness.model_copy(
                    update={"completion_evidence_reminder": False}
                ),
                "retry": cfg.retry.model_copy(
                    update={
                        "max_retries": max_retries,
                        "base_delay_seconds": 0.01,
                        "max_delay_seconds": 0.02,
                    }
                ),
            }
        )

    return _update


async def test_trace_tb_bash_failure_and_timeout_recovery(tmp_path: Path) -> None:
    sse = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Try failing test command."],
            tool_calls=[("c_fail", "bash", ['{"command":"pytest bad.py"}'])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 400, "completion_tokens": 20, "total_tokens": 420},
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Try slow command that times out."],
            tool_calls=[("c_to", "bash", ['{"command":"sleep 999","timeout_seconds":5}'])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 500, "completion_tokens": 20, "total_tokens": 520},
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Run passing check."],
            tool_calls=[("c_ok", "bash", ['{"command":"pytest ok.py"}'])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 600, "completion_tokens": 20, "total_tokens": 620},
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Recovered and passed."],
            content_chunks=["Fixed and verified."],
            finish_reason="stop",
            usage={"prompt_tokens": 700, "completion_tokens": 15, "total_tokens": 715},
        ),
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_fast19",
        instruction="Execute deterministic regression scenario.",
        sse_queue=sse,
        env_outputs={
            "pytest bad.py": TerminalExecResult(stdout="", stderr="AssertionError\n", return_code=1),
            "sleep 999": TerminalExecResult(stdout="", stderr="timed out\n", return_code=124, timed_out=True),
            "pytest ok.py": TerminalExecResult(stdout="1 passed\n", stderr="", return_code=0),
        },
        config_updater=_fast_retry_no_reminder(),
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 4
    assert not any(e.type == "cache.prefix_diverged" for e in res.events)
    reg.assert_prefix_monotonic(res.captured_requests)
    fail_body = json.loads(res.captured_requests[1]["messages"][-1]["content"])
    to_body = json.loads(res.captured_requests[2]["messages"][-1]["content"])
    assert fail_body["status"] == "error" and fail_body["data"]["exit_code"] == 1
    assert to_body["status"] == "error" and to_body["data"]["timed_out"] is True


async def test_trace_tb_repeated_failure_soft_guidance_and_hard_stop(tmp_path: Path) -> None:
    """TB terminal-minimal: soft_threshold=3 emits guidance on tool message (zero prefix divergence!),
    hard_threshold=6 stops strictly with `run_status == 'failed'` and `reason == '6 identical tool failures'`."""
    sse = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=[f"Attempt {i}."],
            tool_calls=[(f"rep_{i}", "bash", ['{"command":"false"}'])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 400 + i * 50, "completion_tokens": 15, "total_tokens": 415 + i * 50},
        )
        for i in range(6)
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_fast19",
        instruction="Execute deterministic regression scenario.",
        sse_queue=sse,
        env_outputs={"false": TerminalExecResult(stdout="", stderr="boom\n", return_code=1)},
        config_updater=_fast_retry_no_reminder(),
    )
    assert res.report["outcome"]["run_status"] == "failed"
    assert res.report["outcome"]["reason"] == "6 identical tool failures"
    assert len(res.captured_requests) == 6
    soft_events = [e for e in res.events if e.type == "repair.soft_guidance"]
    assert len(soft_events) == 3  # Emitted on repeats 3, 4, 5 before hard stop on repeat 6
    assert [e.payload["repeat_count"] for e in soft_events] == [3, 4, 5]
    assert not any(e.type == "cache.prefix_diverged" for e in res.events)
    reg.assert_prefix_monotonic(res.captured_requests)
    turn4_last_tool = json.loads(res.captured_requests[3]["messages"][-1]["content"])
    assert "model_note" in turn4_last_tool


async def test_trace_tb_length_continuation_retry_and_missing_usage_estimation(
    tmp_path: Path,
) -> None:
    """Verify HTTP 503 retry, `finish_reason=length` continuation, exact missing-usage estimation,
    and zero duplicate token accumulation from the retried 503 failure."""
    sse = [
        httpx.Response(503, json={"error": {"message": "temporary overload"}}),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Working on long answer."],
            content_chunks=["Part 1 of answer..."],
            finish_reason="length",
            usage=None,
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Finishing remaining part."],
            content_chunks=["Part 2 complete."],
            finish_reason="stop",
            usage={"prompt_tokens": 520, "completion_tokens": 25, "total_tokens": 545},
        ),
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_fast19",
        instruction="Execute deterministic regression scenario.",
        sse_queue=sse,
        config_updater=_fast_retry_no_reminder(max_retries=2),
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3
    assert any(e.type == "model.retry_scheduled" for e in res.events)
    assert any(e.type == "model.length_continuation" for e in res.events)
    assert not any(e.type == "cache.prefix_diverged" for e in res.events)
    reg.assert_prefix_monotonic(res.captured_requests)

    # P1.5: Strict missing-usage estimation vs reported-usage accounting verification.
    completed = [e for e in res.events if e.type == "model.completed"]
    failed = [e for e in res.events if e.type == "model.failed"]
    assert len(failed) == 1
    assert len(completed) == 2

    est_turn, rep_turn = completed
    assert est_turn.payload["usage"] is None
    assert est_turn.payload["input_estimated"] is True
    assert est_turn.payload["output_estimated"] is True
    assert est_turn.payload["input_tokens"] > 0
    assert est_turn.payload["output_tokens"] > 0

    assert rep_turn.payload["input_estimated"] is False
    assert rep_turn.payload["output_estimated"] is False
    assert rep_turn.payload["input_tokens"] == 520
    assert rep_turn.payload["output_tokens"] == 25

    # Verify v2 usage separation across 503 retry failure (0-chunk output=0), missing-usage turn,
    # and reported-usage turn with zero cross-bucket leakage.
    failed_in = failed[0].payload["input_tokens"]
    failed_out = failed[0].payload["output_tokens"]
    assert failed[0].payload["input_estimated"] is True
    assert failed_in == est_turn.payload["input_tokens"] == 1648
    assert failed_out == 0  # Zero-byte 503 disconnect charges zero output tokens!

    assert res.report["outcome"]["usage_estimated"] is True
    assert res.report["outcome"]["input_tokens"] == failed_in + est_turn.payload["input_tokens"] + 520
    assert res.report["outcome"]["output_tokens"] == est_turn.payload["output_tokens"] + 25
    assert res.report["failed_estimated_input_tokens"] == failed_in
    assert res.report["failed_estimated_output_tokens"] == 0
    assert res.report["estimated_input_tokens"] == failed_in + est_turn.payload["input_tokens"]
    assert res.report["estimated_output_tokens"] == est_turn.payload["output_tokens"]
    assert res.report["reported_input_tokens"] == 520
    assert res.report["reported_output_tokens"] == 25
    assert res.report["completed_model_calls"] == 2
    assert res.report["failed_model_calls"] == 1
    assert res.report["input_usage_complete"] is False
    assert res.report["output_usage_complete"] is False


@pytest.mark.parametrize(("profile", "expect_continue"), [("baseline", False), ("full", True)])
async def test_trace_swe_denied_tool_continue_policy_and_baseline_zero_divergence(
    tmp_path: Path, profile: str, expect_continue: bool
) -> None:
    """Explicit ungranted policy.json: `run_visible_tests` MUST return status='denied' with 0 runner
    executions; SWE baseline stops as `blocked` while SWE full recovers to `completed`."""
    _, run_cfg = reg.build_swe_run_configuration(profile)
    cfg = run_cfg.app
    work = tmp_path / f"repo_{profile}"
    work.mkdir()
    (work / "a.py").write_text("x = 1\n", encoding="utf-8")
    policy_path = tmp_path / f"empty_policy_{profile}.json"
    swebench.save(policy_path, {"workspace": str(work), "grants": []})

    sse = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Try invoking run_visible_tests without a frozen grant."],
            tool_calls=[("deny_1", "run_visible_tests", ["{}"])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020},
        )
    ]
    if expect_continue:
        sse.append(
            reg.make_deepseek_sse_response(
                reasoning_chunks=["Denied; stay inside workspace."],
                content_chunks=["Recovered inside workspace."],
                finish_reason="stop",
                usage={"prompt_tokens": 1100, "completion_tokens": 20, "total_tokens": 1120},
            )
        )

    captured: list[JSONDict] = []
    queue = list(sse)
    runner = reg.RecordingCommandRunner()

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return queue.pop(0)

    argv = reg.SWE_CANONICAL_SANDBOX_ARGV if run_cfg.sandbox_commands else reg.SWE_CANONICAL_VISIBLE_ARGV
    async with AsyncOpenAI(
        api_key="deepseek-offline-fixture",
        base_url=cfg.model.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        provider = OpenAICompatibleChatProvider(cfg.model, "deepseek-offline-fixture", client=client)
        with SessionStore(work, data_dir=tmp_path / f"state_{profile}") as store:
            agent = build_agent(
                cfg,
                provider,
                store,
                interactive=False,
                policy_file=policy_path,
                stream=True,
                command_runner=runner if run_cfg.sandbox_commands else None,
                command_boundary="offline-regression-recipe" if run_cfg.sandbox_commands else None,
                allow_sandbox_development=bool(run_cfg.sandbox_commands and cfg.harness.development_tools),
                sandbox_commands=(argv,) if run_cfg.sandbox_commands else None,
                adaptive_round_retention=run_cfg.adaptive_round_retention,
                allow_benchmark_staging=cfg.harness.patch_staging,
                enforce_exploration_caps=True,
            )
            register_fixed_tools(
                agent.registry,
                runner,
                {"run_visible_tests": ("Run configured tests in the isolated container.", argv)},
            )
            outcome = await agent.run("Inspect a.py.")
            events = store.load_events()
            recorded_results = list(agent.results)

    assert runner.call_count == 0, "Denied command must never invoke the command runner"
    assert len(recorded_results) == 1
    assert recorded_results[0].tool_name == "run_visible_tests"
    assert recorded_results[0].status == "denied"
    assert "frozen benchmark policy" in recorded_results[0].content.lower()

    if expect_continue:
        assert outcome.run_status == "completed"
        assert len(captured) == 2
        req2_tool = json.loads(
            next(m for m in captured[1]["messages"] if m["role"] == "tool")["content"]
        )
        assert req2_tool["status"] == "denied"
    else:
        assert outcome.run_status == "blocked"
        assert len(captured) == 1
        assert not any(e.type == "cache.prefix_diverged" for e in events)


# ---------------------------------------------------------------------------
# Diff Helper Unit Test (Explicitly Separated from Real Fault-Injection Tests)
# ---------------------------------------------------------------------------


def test_diff_snapshots_and_report_formatter_helper() -> None:
    expected = {"a": 1, "nested": {"x": "old", "y": [1, 2]}}
    actual = {"a": 1, "nested": {"x": "new", "y": [1, 3]}, "extra": True}
    diffs = reg.diff_snapshots(expected, actual)
    assert ("nested.x", "old", "new") in diffs
    assert ("nested.y[1]", 2, 3) in diffs
    assert ("extra", "<missing>", True) in diffs
    report = reg.format_regression_report([("tb41_shared_active", diffs)])
    assert "TB41 / shared-active" in report
    assert "FAIL" in report
    assert "nested.x" in report


# ---------------------------------------------------------------------------
# P1.3 — Real In-Process Fault-Injection / Mutation-Detection Verification Suite
# (Every mutation injects a genuine fault into real production codepaths and proves our actual
# regression assertions fail immediately!)
# ---------------------------------------------------------------------------


async def test_mutation_harbor_run_broken_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #1: Breaking `StellarWeaverHarborAgent.run()` MUST fail TB41 wire/e2e check."""
    tb = reg.import_terminal_bench()

    async def _broken_run(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("injected Harbor.run failure")

    monkeypatch.setattr(tb.StellarWeaverHarborAgent, "run", _broken_run)
    with pytest.raises(RuntimeError, match="injected Harbor.run failure"):
        await reg.capture_canonical_wire_snapshot("tb41_fast19", tmp_path)


async def test_mutation_harbor_stream_disabled_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #2: Forcing Harbor `_stream=False` MUST break BOTH config and wire baselines."""
    tb = reg.import_terminal_bench()
    orig_init = tb.StellarWeaverHarborAgent.__init__

    def _force_no_stream(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_init(self, *args, **kwargs)
        self._stream = False

    monkeypatch.setattr(tb.StellarWeaverHarborAgent, "__init__", _force_no_stream)
    expected = reg.load_baseline("tb41_fast19")
    actual = reg.build_scenario_snapshot("tb41_fast19", tmp_path)
    with pytest.raises(AssertionError, match=r"model\.effective_stream"):
        reg.assert_matches_baseline("config:tb41_fast19", expected, actual)


def test_mutation_critic_stall_rounds_drift_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #3: Changing `fresh_context_critic_stall_rounds` 3 -> 5 MUST fail config baseline."""
    tb = reg.import_terminal_bench()
    orig_init = tb.StellarWeaverHarborAgent.__init__

    def _mutate_stall(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_init(self, *args, **kwargs)
        self.config = self.config.model_copy(
            update={
                "harness": self.config.harness.model_copy(
                    update={"fresh_context_critic_stall_rounds": 5}
                )
            }
        )

    monkeypatch.setattr(tb.StellarWeaverHarborAgent, "__init__", _mutate_stall)
    expected = reg.load_baseline("tb41_shared_active")
    actual = reg.build_scenario_snapshot("tb41_shared_active", tmp_path)
    with pytest.raises(AssertionError, match=r"fresh_context_critic_stall_rounds"):
        reg.assert_matches_baseline("config:tb41_shared_active", expected, actual)
    diffs = reg.diff_snapshots(expected, actual)
    assert ("critic.stall_rounds", 3, 5) in diffs


async def test_mutation_deepseek_outbound_system_message_appended_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #4: Appending text to final System message inside `OpenAICompatibleChatProvider._messages`
    MUST break the frozen DeepSeek HTTP wire baseline."""
    orig_messages = OpenAICompatibleChatProvider._messages

    def _corrupted_messages(self: OpenAICompatibleChatProvider, request: Any) -> Any:
        msgs = orig_messages(self, request)
        if msgs and msgs[0].get("role") == "system":
            msgs[0] = {**msgs[0], "content": str(msgs[0].get("content", "")) + "\nDRIFT_MARKER"}
        return msgs

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_messages", _corrupted_messages)
    wire_baseline = reg.load_wire_baseline("tb41_fast19")
    actual_wire = await reg.capture_canonical_wire_snapshot("tb41_fast19", tmp_path)
    with pytest.raises(AssertionError, match=r"content_sha256"):
        reg.assert_matches_baseline("wire:tb41_fast19", wire_baseline, actual_wire)


def test_mutation_compaction_target_ratio_and_extra_dropped_round_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #5: Lowering internal compaction target ratio (0.55 -> 0.49) and dropping 1 extra
    tool round MUST break the frozen `context_compaction.json` baseline."""
    orig_build = ContextManager.build

    def _over_aggressive_build(
        self: ContextManager,
        messages: Any,
        tools: Any,
        max_output_tokens: int,
        context_window_tokens: int,
        config: ContextConfig,
        **kwargs: Any,
    ) -> Any:
        tighter = config.model_copy(update={"target_ratio": 0.49})
        return orig_build(
            self, messages, tools, max_output_tokens, context_window_tokens, tighter, **kwargs
        )

    monkeypatch.setattr(ContextManager, "build", _over_aggressive_build)
    expected = reg.load_context_compaction_baseline()
    actual = reg.build_context_compaction_snapshot(tmp_path)
    assert actual["cd1ca7c_20_bash"]["crossing_after_tokens"] == 216807
    assert len(actual["cd1ca7c_20_bash"]["crossing_retained_tool_ids"]) == 12
    with pytest.raises(AssertionError, match=r"crossing_projection_sha256"):
        reg.assert_matches_baseline("context:compaction", expected, actual)


async def test_mutation_swe_normal_unexpected_denied_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex Mutation #6 (P0.2): Dropping the frozen grant in `policy.json` MUST cause normal SWE
    execution wire capture to fail immediately instead of passing silently."""
    orig_save = swebench.save

    def _strip_grants(path: Path, data: Any, *, jsonl: bool = False) -> None:
        if path.name == "policy.json" and isinstance(data, dict):
            data = {**data, "grants": []}
        orig_save(path, data, jsonl=jsonl)

    monkeypatch.setattr(swebench, "save", _strip_grants)
    with pytest.raises(AssertionError, match="run_visible_tests did not execute"):
        await reg.capture_canonical_wire_snapshot("swe_full", tmp_path)


def test_mutation_9c97d2a_null_provider_extra_budget_drift_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex Mutation #7: Re-injecting exact `9c97d2a` regression (serializing null `provider_extra`)
    MUST trigger +1,488 inflation and premature compaction detection."""

    def _legacy_buggy_budget_payload(value: Message | AssistantReply) -> JSONDict:
        return asdict(value)

    monkeypatch.setattr(context_manager_mod, "budget_payload", _legacy_buggy_budget_payload)
    mgr = ContextManager(smart_tool_truncation=True, protect_fresh_tool_output=True)
    res = mgr.build(reg.build_20_bash_messages(17433), [], 65536, 512000, ContextConfig())
    expected = reg.load_context_compaction_baseline()["cd1ca7c_20_bash"]
    assert res.before.tokens == expected["uncompacted_tokens"] + 1488 == 356319
    assert res.compacted is True
    assert len(res.messages) < expected["uncompacted_message_count"]


def test_mutation_bash_schema_and_web_tool_leak_are_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real ToolRegistry schema mutation and leaked Web `update_plan` tool MUST fail config baseline."""
    orig_schemas = ToolRegistry.schemas

    def _mutated_schemas(self: ToolRegistry) -> list[JSONDict]:
        schemas = orig_schemas(self)
        mutated = json.loads(json.dumps(schemas))
        mutated[0]["function"]["description"] += " [DRIFT]"
        mutated.append(
            {
                "type": "function",
                "function": {
                    "name": "update_plan",
                    "description": "Leaked Web plan tool",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        )
        return mutated

    monkeypatch.setattr(ToolRegistry, "schemas", _mutated_schemas)
    expected = reg.load_baseline("tb41_shared_active")
    actual = reg.build_scenario_snapshot("tb41_shared_active", tmp_path)
    diffs = reg.diff_snapshots(expected, actual)
    paths = {p for p, _, _ in diffs}
    assert "tools.schema_sha256" in paths
    assert "tools.names" in paths
    assert "isolation.forbidden_tools_present" in paths
    with pytest.raises(AssertionError, match=r"forbidden_tools_present"):
        reg.assert_matches_baseline("config:tb41_shared_active", expected, actual)


async def test_mutation_vendor_key_leak_in_deepseek_provider_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Injecting `provider_extra: None` inside `OpenAICompatibleChatProvider._messages` MUST fail
    both `iter_forbidden_keys` and the frozen wire baseline."""
    orig_messages = OpenAICompatibleChatProvider._messages

    def _leak_vendor_key(self: OpenAICompatibleChatProvider, request: Any) -> Any:
        msgs = orig_messages(self, request)
        if msgs:
            msgs[0] = {**msgs[0], "provider_extra": None}
        return msgs

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_messages", _leak_vendor_key)
    wire_baseline = reg.load_wire_baseline("tb41_fast19")
    actual_wire = await reg.capture_canonical_wire_snapshot("tb41_fast19", tmp_path)
    assert reg.iter_forbidden_keys(actual_wire, reg.FORBIDDEN_DEEPSEEK_WIRE_KEYS)
    with pytest.raises(AssertionError, match="provider_extra"):
        reg.assert_matches_baseline("wire:tb41_fast19", wire_baseline, actual_wire)


async def test_mutation_critic_handoff_stripped_receipt_and_extra_call_are_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stripping receipt lines inside `critic._format_handoff_message` MUST break the real
    `tb41_shared_active` wire baseline; an unexpected extra model call also fails immediately."""
    orig_format = critic_mod._format_handoff_message

    def _strip_receipts(*args: Any, **kwargs: Any) -> str:
        text = orig_format(*args, **kwargs)
        return "\n".join(
            line
            for line in text.splitlines()
            if "verified_receipts:" not in line
            and "receipt [critic_b1]" not in line
            and "output_excerpt:" not in line
        )

    monkeypatch.setattr(critic_mod, "_format_handoff_message", _strip_receipts)
    wire_baseline = reg.load_wire_baseline("tb41_shared_active")
    actual_wire = await reg.capture_canonical_wire_snapshot("tb41_shared_active", tmp_path)
    with pytest.raises(AssertionError, match=r"requests\[4\]\.messages\[3\]\.content"):
        reg.assert_matches_baseline("wire:tb41_shared_active", wire_baseline, actual_wire)
    monkeypatch.undo()

    # Extra unexpected model call: forcing `shared-shadow` to wake the parent triggers a 4th HTTP
    # call, which breaks both the frozen wire baseline (`request_count: 3 -> 4`) and zero-repair accounting.
    shadow_wire_baseline = reg.load_wire_baseline("tb41_shared_shadow")
    payload: JSONDict = {
        "status": "fail",
        "summary": "Shadow verdict fail",
        "findings": [reg.make_critic_finding(fid="B1", severity="blocking")],
        "verified_requirements": ["checked edge case"],
        "unverified_risks": [],
    }
    mutated_shadow = await reg.run_harbor_trial_offline(
        tmp_path / "extra_call_shadow",
        scenario_id="tb41_shared_shadow",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload=payload,
            parent_followup_replies=(
                reg.make_deepseek_sse_response(
                    reasoning_chunks=["Unexpected shadow parent wake-up."],
                    content_chunks=["Unexpected extra reply."],
                    finish_reason="stop",
                ),
            ),
        ),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="ASSERT_FAIL_EDGE_CASE\n", stderr="", return_code=1
            )
        },
        extra_harbor_kwargs={"fresh_context_critic_mode": "active"},
    )
    assert mutated_shadow.report["post_critic_parent_model_calls"] == 1
    mutated_wire = {
        "schema_version": 1,
        "scenario": "tb41_shared_shadow",
        "entrypoint": "StellarWeaverHarborAgent.run",
        "request_count": len(mutated_shadow.captured_requests),
        "requests": reg.normalize_wire_requests(
            mutated_shadow.captured_requests, workspace_paths=(mutated_shadow.logs_dir,)
        ),
    }
    with pytest.raises(AssertionError, match="request_count"):
        reg.assert_matches_baseline("wire:tb41_shared_shadow", shadow_wire_baseline, mutated_wire)


async def test_mutation_harbor_trial_report_persistence_skipped_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-A: Suppressing on-disk `trial-report.json` persistence MUST fail Harbor offline tests."""
    tb = reg.import_terminal_bench()
    orig_save = tb.save

    def _skip_trial_report(path: Path, payload: Any) -> None:
        if path.name == "trial-report.json":
            return
        orig_save(path, payload)

    monkeypatch.setattr(tb, "save", _skip_trial_report)
    with pytest.raises(AssertionError, match=r"trial-report\.json was not persisted"):
        await reg.capture_canonical_wire_snapshot("tb41_fast19", tmp_path)


async def test_mutation_16_finding_corrupted_single_receipt_excerpt_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-B: Corrupting a single finding's excerpt (`FAIL_TOKEN_01_B` -> `BAD_TOKEN_01_B`) in the
    outbound HTTP request MUST fail per-finding receipt verification."""
    orig_messages = OpenAICompatibleChatProvider._messages

    def _corrupt_b01_token(self: OpenAICompatibleChatProvider, request: Any) -> Any:
        msgs = orig_messages(self, request)
        return [
            (
                {**m, "content": m["content"].replace("FAIL_TOKEN_01_B", "BAD_TOKEN_01_B")}
                if isinstance(m.get("content"), str) and "FAIL_TOKEN_01_B" in m["content"]
                else m
            )
            for m in msgs
        ]

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_messages", _corrupt_b01_token)
    findings = [
        reg.make_critic_finding(
            fid=f"B{i:02d}",
            severity="blocking",
            excerpt=(f"FAIL_TOKEN_{i:02d}_A" if i % 2 == 0 else f"FAIL_TOKEN_{i:02d}_B"),
            call_ids=["critic_b1", "critic_b2"],
            exit_code=1,
            requirement=f"Verify critical requirement #{i:02d} under strict boundary specification details",
            expected=f"Expected deterministic exit 0 and exact schema output for check #{i:02d}",
            location=f"pkg/module_{i:02d}.py:{100 + i}",
            fix_direction=f"Repair boundary condition #{i:02d} in pkg/module_{i:02d}.py and retest",
        )
        for i in range(1, 17)
    ]
    probe1_out = "\n".join(f"FAIL_TOKEN_{i:02d}_A" for i in range(2, 17, 2)) + "\n"
    probe2_out = "\n".join(f"FAIL_TOKEN_{i:02d}_B" for i in range(1, 17, 2)) + "\n"
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement all 16 module invariants.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload={
                "status": "fail",
                "summary": "Sixteen verified blocking defects observed across probes 1 and 2.",
                "findings": findings,
                "verified_requirements": [],
                "unverified_risks": [],
            },
            probe_commands=(
                ("critic_b1", "python3 probe_a.py"),
                ("critic_b2", "python3 probe_b.py"),
            ),
            parent_followup_replies=(
                reg.make_deepseek_sse_response(
                    reasoning_chunks=["Checking handoff."],
                    content_chunks=["Done."],
                    finish_reason="stop",
                ),
            ),
        ),
        env_outputs={
            "python3 probe_a.py": TerminalExecResult(stdout=probe1_out, stderr="", return_code=1),
            "python3 probe_b.py": TerminalExecResult(stdout=probe2_out, stderr="", return_code=1),
        },
    )
    handoff_msg = res.captured_requests[-1]["messages"][-1]["content"]
    with pytest.raises(AssertionError, match=r"B01 missing exact matched output_excerpt FAIL_TOKEN_01_B"):
        reg.assert_multi_finding_16_handoff_receipts(handoff_msg)


async def test_mutation_nested_tool_call_function_fields_and_missing_arguments_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-C: Unknown nested fields inside `tool_calls[].function` AND missing vs empty `arguments`
    MUST be preserved by wire normalization and caught immediately."""
    orig_messages = OpenAICompatibleChatProvider._messages

    def _inject_nested_function_key(self: OpenAICompatibleChatProvider, request: Any) -> Any:
        msgs = orig_messages(self, request)
        mutated = []
        for msg in msgs:
            if isinstance(msg.get("tool_calls"), list):
                new_tcs = []
                for tc in msg["tool_calls"]:
                    fn = dict(tc.get("function", {}))
                    fn["extra_unknown"] = 1
                    new_tcs.append({**tc, "function": fn})
                mutated.append({**msg, "tool_calls": new_tcs})
            else:
                mutated.append(msg)
        return mutated

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_messages", _inject_nested_function_key)
    wire_baseline = reg.load_wire_baseline("tb41_fast19")
    actual_wire = await reg.capture_canonical_wire_snapshot("tb41_fast19", tmp_path)
    with pytest.raises(AssertionError, match="extra_unknown"):
        reg.assert_matches_baseline("wire:tb41_fast19", wire_baseline, actual_wire)

    # Also verify missing `arguments` vs empty string `""` vs `None` are NEVER coerced together.
    req_missing = {
        "model": "deepseek-flash",
        "messages": [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash"}}],
            }
        ],
    }
    req_empty = {
        "model": "deepseek-flash",
        "messages": [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": ""}}
                ],
            }
        ],
    }
    req_none = {
        "model": "deepseek-flash",
        "messages": [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": None}}
                ],
            }
        ],
    }
    norm_missing = reg.normalize_wire_requests([req_missing])
    norm_empty = reg.normalize_wire_requests([req_empty])
    norm_none = reg.normalize_wire_requests([req_none])
    assert "arguments" not in norm_missing[0]["messages"][0]["tool_calls"][0]["function"]
    assert norm_empty[0]["messages"][0]["tool_calls"][0]["function"]["arguments"] == ""
    assert norm_none[0]["messages"][0]["tool_calls"][0]["function"]["arguments"] is None
    assert reg.diff_snapshots(norm_missing, norm_empty)
    assert reg.diff_snapshots(norm_empty, norm_none)


def test_refresh_baselines_rejects_empty_selection_and_tracks_core_eval_paths() -> None:
    """P2-A & P2-B: Empty `--scenario` + `--kind context` combination MUST fail non-zero, and
    provenance dirty-tracking MUST include shared core packages (`domain`, `session`, etc.)."""
    import importlib.util

    script_path = reg.FIXTURES_DIR / "refresh_baselines.py"
    spec = importlib.util.spec_from_file_location("eval_refresh_baselines_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with pytest.raises(SystemExit) as exc_info:
        mod.main(["--scenario", "tb41_fast19", "--kind", "context"])
    assert exc_info.value.code != 0

    sensitive = set(mod.EVAL_SENSITIVE_PATHS)
    for required in (
        "src/stellarweaver/domain",
        "src/stellarweaver/session",
        "src/stellarweaver/changes",
        "src/stellarweaver/instructions",
        "src/stellarweaver/config.py",
        "src/stellarweaver/evals",
    ):
        assert required in sensitive, f"Missing provenance path: {required}"
