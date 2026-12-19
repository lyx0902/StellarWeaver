"""P2.1 offline cross-version evaluation baselines, real-entrypoint wire baselines, and Critic e2e matrix."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest
from _eval_regression import support as reg

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import JSONDict
from stellarweaver.evals.provenance import canonical_json, digest
from stellarweaver.runtime.critic import CRITIC_SHARED_HANDOFF_MAX_CHARS
from stellarweaver.tools.terminal import TerminalExecResult

pytestmark = pytest.mark.eval_regression


# ---------------------------------------------------------------------------
# P2.1.1 & P1.2 — Frozen Evaluation Configuration Baselines (5 Real Entrypoints)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", reg.SCENARIO_IDS)
def test_eval_behavior_matches_frozen_baseline(scenario_id: str, tmp_path: Path) -> None:
    expected = reg.load_baseline(scenario_id)
    actual = reg.build_scenario_snapshot(scenario_id, tmp_path)
    reg.assert_matches_baseline(f"config:{scenario_id}", expected, actual)


def test_all_harness_non_bool_fields_are_explicitly_classified() -> None:
    """Ensure every non-boolean HarnessConfig field is explicitly classified in P2.1 freezing."""
    non_bool_fields = {
        key for key, val in HarnessConfig().model_dump().items() if not isinstance(val, bool)
    }
    unclassified = non_bool_fields - reg.KNOWN_NON_BOOL_HARNESS_PARAMS
    assert not unclassified, f"Unclassified non-bool HarnessConfig fields: {sorted(unclassified)}"


def test_harbor_yaml_fallback_parser_matches_pyyaml_on_all_repo_configs() -> None:
    if importlib.util.find_spec("yaml") is None:
        pytest.skip("PyYAML is not installed; cannot run independent parser parity comparison")
    for scenario_id, rel_path in reg.HARBOR_YAML_BY_SCENARIO.items():
        yaml_path = reg.REPO_ROOT / rel_path
        model_name, kwargs, parser_kind = reg.load_harbor_agent_spec(yaml_path)
        assert parser_kind == "pyyaml", scenario_id
        fallback = reg._fallback_parse_harbor_agent(yaml_path.read_text(encoding="utf-8"))
        assert fallback["agent_count"] == 1
        assert fallback["agent_name"] == reg.EXPECTED_HARBOR_AGENT_NAME
        assert fallback["model_name"] == model_name, scenario_id
        assert fallback["kwargs"] == kwargs, scenario_id


def test_default_off_web_flag_does_not_trigger_false_positive_baseline_drift() -> None:
    """Simulated future Web-only default-False HarnessConfig flag must not break active behavior snapshot."""
    base = reg.active_harness_behavior(HarnessConfig(profile="terminal-minimal"))

    class _ExtendedHarness(HarnessConfig):
        future_web_only_feature: bool = False

    extended = reg.active_harness_behavior(_ExtendedHarness(profile="terminal-minimal"))
    assert reg.diff_snapshots(base, extended) == []

    # Enabling that flag in an eval config MUST be caught immediately.
    leaked = reg.active_harness_behavior(
        _ExtendedHarness(profile="terminal-minimal", future_web_only_feature=True)
    )
    diffs = reg.diff_snapshots(base, leaked)
    assert any(path == "enabled_flags" for path, _, _ in diffs)


def test_offline_litellm_env_restores_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2.3: Importing/using eval regression helpers must not permanently mutate os.environ."""
    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)
    with reg.offline_litellm_env():
        assert os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True"
    assert "LITELLM_LOCAL_MODEL_COST_MAP" not in os.environ


# ---------------------------------------------------------------------------
# P0.1, P0.2, P0.3 — Real Evaluation Entrypoints & Frozen Outbound Wire Baselines
# ---------------------------------------------------------------------------


async def test_tb41_fast19_real_harbor_run_wire_baseline_and_manifest(tmp_path: Path) -> None:
    """Drive REAL `StellarWeaverHarborAgent.run()` and freeze every outbound DeepSeek HTTP request."""
    cfg_baseline = reg.load_baseline("tb41_fast19")
    wire_baseline = reg.load_wire_baseline("tb41_fast19")

    responses = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Checking ", "workspace files first."],
            tool_calls=[("call_tb_1", "bash", ['{"com', 'mand":"echo hello"}'])],
            finish_reason="tool_calls",
            usage={
                "prompt_tokens": 500,
                "completion_tokens": 40,
                "total_tokens": 540,
                "prompt_cache_hit_tokens": 0,
                "completion_tokens_details": {"reasoning_tokens": 20},
            },
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Running verification command."],
            tool_calls=[("call_tb_2", "bash", ['{"command":"python3 -c \'print(42)\'"}'])],
            finish_reason="tool_calls",
            usage={
                "prompt_tokens": 620,
                "completion_tokens": 35,
                "total_tokens": 655,
                "prompt_cache_hit_tokens": 500,
                "completion_tokens_details": {"reasoning_tokens": 18},
            },
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["All checks passed; finalizing."],
            content_chunks=["Initial ", "answer ready."],
            finish_reason="stop",
            usage={
                "prompt_tokens": 740,
                "completion_tokens": 30,
                "total_tokens": 770,
                "prompt_cache_hit_tokens": 620,
            },
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Re-checked evidence; confirmed complete."],
            content_chunks=["Verified final answer: 42."],
            finish_reason="stop",
            usage={
                "prompt_tokens": 900,
                "completion_tokens": 25,
                "total_tokens": 925,
                "prompt_cache_hit_tokens": 740,
            },
        ),
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_fast19",
        instruction="Print 42 and confirm output.",
        sse_queue=responses,
        env_outputs={
            "echo hello": TerminalExecResult(return_code=0, stdout="hello\n", stderr=""),
            "python3 -c 'print(42)'": TerminalExecResult(return_code=0, stdout="42\n", stderr=""),
        },
    )

    assert res.report["outcome"]["run_status"] == "completed"
    assert res.report["outcome"]["final_text"] == "Verified final answer: 42."
    assert res.env.commands == ["echo hello", "python3 -c 'print(42)'"]
    assert len(res.captured_requests) == 4

    # Manifest written by real StellarWeaverHarborAgent.run() aligns with frozen config baseline.
    assert res.manifest["tools"] == cfg_baseline["tools"]["names"]
    assert res.manifest["tools_sha256"] == cfg_baseline["tools"]["schema_sha256"]
    assert res.manifest["system_prompt_sha256"] == cfg_baseline["prompts"]["system_prompt_sha256"]
    assert res.manifest["preamble_tokens_estimated"] == cfg_baseline["prompts"]["preamble_tokens_estimated"]
    assert res.manifest["execution"] == cfg_baseline["execution"]
    assert res.report["completion_evidence_reminders"] == 1
    assert res.report["post_reminder_model_calls"] == 1
    assert res.report["unexpected_prefix_divergences"] == 0

    # Harbor AgentContext population matches exact reported usage without double counting.
    assert res.report["reported_input_tokens"] == 500 + 620 + 740 + 900 == 2760
    assert res.report["reported_output_tokens"] == 40 + 35 + 30 + 25 == 130
    assert res.report["reported_cached_input_tokens"] == 0 + 500 + 620 + 740 == 1860
    assert res.context.n_input_tokens == 2760
    assert res.context.n_output_tokens == 130
    assert res.context.n_cache_tokens == 1860

    for req_idx, req in enumerate(res.captured_requests, start=1):
        assert reg.iter_forbidden_keys(req, reg.FORBIDDEN_DEEPSEEK_WIRE_KEYS) == [], (
            f"Unexpected vendor key in DeepSeek request #{req_idx}"
        )
    assert any(e.type == "completion_evidence.reminded" for e in res.events)
    assert not any(e.type == "requirement_gate.reminded" for e in res.events)
    assert not any(e.type == "cache.prefix_diverged" for e in res.events)
    reg.assert_prefix_monotonic(res.captured_requests)

    # Full cross-version DeepSeek HTTP wire baseline comparison.
    actual_wire = {
        "schema_version": 1,
        "scenario": "tb41_fast19",
        "entrypoint": "StellarWeaverHarborAgent.run",
        "request_count": len(res.captured_requests),
        "requests": reg.normalize_wire_requests(
            res.captured_requests, workspace_paths=(res.logs_dir,)
        ),
    }
    reg.assert_matches_baseline("wire:tb41_fast19", wire_baseline, actual_wire)


@pytest.mark.parametrize(
    ("profile", "scenario_id", "expected_argv"),
    [
        ("baseline", "swe_baseline", list(reg.SWE_CANONICAL_VISIBLE_ARGV)),
        ("full", "swe_full", list(reg.SWE_CANONICAL_SANDBOX_ARGV)),
    ],
)
async def test_swe_real_solve_task_authorized_tests_and_wire_baseline(
    tmp_path: Path,
    profile: str,
    scenario_id: str,
    expected_argv: list[str],
) -> None:
    """Drive REAL `swebench.solve_task()` with frozen `policy.json` grants and verify authorized ok."""
    cfg_baseline = reg.load_baseline(scenario_id)
    wire_baseline = reg.load_wire_baseline(scenario_id)

    responses = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Read mod.py first."],
            tool_calls=[("swe_c1", "read_file", ['{"path":', '"mod.py"}'])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 1200, "completion_tokens": 30, "total_tokens": 1230},
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Run visible tests to confirm baseline."],
            tool_calls=[("swe_c2", "run_visible_tests", ["{}"])],
            finish_reason="tool_calls",
            usage={
                "prompt_tokens": 1350,
                "completion_tokens": 28,
                "total_tokens": 1378,
                "prompt_cache_hit_tokens": 1200,
            },
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Tests passed; ready to respond."],
            content_chunks=["Inspected mod.py and ran visible tests."],
            finish_reason="stop",
            usage={
                "prompt_tokens": 1500,
                "completion_tokens": 22,
                "total_tokens": 1522,
                "prompt_cache_hit_tokens": 1350,
            },
        ),
    ]
    res = await reg.run_swebench_solve_task_offline(
        tmp_path,
        profile=profile,
        sse_queue=responses,
    )

    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3

    # P0.2: Verify `run_visible_tests` was genuinely authorized and executed (NEVER silently denied!).
    assert res.policy_grants == [{"tool": "run_command", "argv": expected_argv, "cwd": "."}]
    assert res.runner.call_count == 1
    called_argv, called_cwd = res.runner.calls[0]
    assert called_argv == expected_argv
    assert called_cwd.resolve() == res.workspace.resolve()

    tools_recorded = res.report["tools"]
    assert [t["tool_name"] for t in tools_recorded] == ["read_file", "run_visible_tests"]
    assert all(t["status"] == "ok" for t in tools_recorded), (
        f"Unexpected non-ok tool result in normal {scenario_id} run: {tools_recorded}"
    )
    visible_tool = tools_recorded[1]
    assert visible_tool["data"]["exit_code"] == 0
    assert "1 passed in 0.01s" in visible_tool["data"]["stdout"]

    # Confirm the 3rd outbound HTTP request explicitly delivered the passing tool result to the model.
    req3_tools = [m for m in res.captured_requests[2]["messages"] if m["role"] == "tool"]
    assert len(req3_tools) == 2
    req3_visible = json.loads(req3_tools[1]["content"])
    assert req3_visible["tool_name"] == "run_visible_tests"
    assert req3_visible["status"] == "ok"
    assert req3_visible["data"]["exit_code"] == 0
    assert "1 passed in 0.01s" in req3_visible["data"]["stdout"]

    expected_max_tokens = [16000, 15970, 15942]
    for req, expected_max in zip(res.captured_requests, expected_max_tokens, strict=True):
        assert req["model"] == "deepseek-flash"
        assert req["stream"] is True
        assert req["stream_options"] == {"include_usage": True}
        assert req["thinking"] == {"type": "enabled"}
        assert req["reasoning_effort"] == "high"
        assert req["max_tokens"] == expected_max
        assert [t["function"]["name"] for t in req["tools"]] == cfg_baseline["tools"]["names"]
        assert digest(canonical_json(req["tools"])) == cfg_baseline["tools"]["schema_sha256"]
        assert reg.iter_forbidden_keys(req, reg.FORBIDDEN_DEEPSEEK_WIRE_KEYS) == []

    assert not any(e.type == "requirement_gate.reminded" for e in res.events)
    if profile == "baseline":
        assert not any(e.type == "cache.prefix_diverged" for e in res.events)
        reg.assert_prefix_monotonic(res.captured_requests)
    else:
        base_sys = res.captured_requests[0]["messages"][0]
        assert all(req["messages"][0] == base_sys for req in res.captured_requests)
        conv_only = [
            {"messages": [m for m in req["messages"] if m["role"] != "system"]}
            for req in res.captured_requests
        ]
        reg.assert_prefix_monotonic(conv_only)

    # Full cross-version DeepSeek HTTP wire baseline comparison.
    actual_wire = {
        "schema_version": 1,
        "scenario": scenario_id,
        "entrypoint": f"swebench.solve_task(profile={profile})",
        "request_count": len(res.captured_requests),
        "requests": reg.normalize_wire_requests(
            res.captured_requests, workspace_paths=(res.workspace, res.attempt_dir)
        ),
    }
    reg.assert_matches_baseline(f"wire:{scenario_id}", wire_baseline, actual_wire)


# ---------------------------------------------------------------------------
# P0.1 & P1.4 — Real Harbor Critic E2E Matrix (Receipts, Truncation, Skips & Usage Accounting)
# ---------------------------------------------------------------------------


async def test_critic_off_fast19_never_invokes_critic(tmp_path: Path) -> None:
    sse = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Done."], content_chunks=["Answer 1."], finish_reason="stop"
        ),
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Confirmed."], content_chunks=["Answer 2."], finish_reason="stop"
        ),
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_fast19",
        instruction="Implement main.py edge case handling.",
        sse_queue=sse,
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 2
    assert res.report["critic_enabled"] is False
    assert res.report["critic_run_state"] == "not_run"
    assert not any(e.type.startswith("critic.") for e in res.events)


@pytest.mark.parametrize("critic_status", ["pass", "fail"])
async def test_critic_shared_shadow_real_harbor_run_and_wire_baseline(
    tmp_path: Path, critic_status: str
) -> None:
    payload: JSONDict = {
        "status": critic_status,
        "summary": f"Shadow verdict {critic_status}",
        "findings": [reg.make_critic_finding(fid="B1", severity="blocking")]
        if critic_status == "fail"
        else [],
        "verified_requirements": ["checked edge case"],
        "unverified_risks": [],
    }
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_shadow",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(critique_payload=payload),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="ASSERT_FAIL_EDGE_CASE\n", stderr="", return_code=1
            )
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3  # 1 parent + 2 critic; ZERO parent repair!
    assert res.report["critic_run_state"] == "completed"
    assert res.report["critic_verdicts"] == [critic_status]
    assert res.report["critic_handoff_triggered"] is False
    assert res.report["critic_comparison_valid"] is True
    assert res.report["critic_model_calls"] == 2
    assert res.report["critic_tool_calls"] == 2  # 1 bash probe + 1 submit_critique
    assert res.report["post_critic_parent_model_calls"] == 0
    # Shared usage accounting: total = parent(300/20) + critic(400+500 / 25+45), zero double counting.
    assert res.report["completed_model_calls"] == 3
    assert res.report["outcome"]["model_calls"] == 3
    assert res.report["critic_reported_input_tokens"] == 900
    assert res.report["critic_reported_output_tokens"] == 70
    assert res.report["reported_input_tokens"] == 1200
    assert res.report["reported_output_tokens"] == 90
    assert res.context.n_input_tokens == 1200
    assert res.context.n_output_tokens == 90
    assert not any(e.type == "critic.handoff_injected" for e in res.events)

    if critic_status == "fail":
        wire_baseline = reg.load_wire_baseline("tb41_shared_shadow")
        actual_wire = {
            "schema_version": 1,
            "scenario": "tb41_shared_shadow",
            "entrypoint": "StellarWeaverHarborAgent.run",
            "request_count": len(res.captured_requests),
            "requests": reg.normalize_wire_requests(
                res.captured_requests, workspace_paths=(res.logs_dir,)
            ),
        }
        reg.assert_matches_baseline("wire:tb41_shared_shadow", wire_baseline, actual_wire)


async def test_critic_shared_active_pass_zero_warnings_does_not_wake_parent(tmp_path: Path) -> None:
    payload: JSONDict = {
        "status": "pass",
        "summary": "All public requirements verified.",
        "findings": [],
        "verified_requirements": ["edge case ok"],
        "unverified_risks": [],
    }
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(critique_payload=payload),
        env_outputs={
            "python3 probe.py": TerminalExecResult(stdout="PASS\n", stderr="", return_code=0)
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3
    assert res.report["critic_handoff_triggered"] is False
    assert res.report["post_critic_parent_model_calls"] == 0
    assert not any(e.type == "critic.handoff_injected" for e in res.events)


async def test_critic_shared_active_verified_warning_full_receipt_wire_and_usage(
    tmp_path: Path,
) -> None:
    """Verified warning in shared-active reaches next DeepSeek HTTP request via real Harbor.run(),
    includes exact structured receipt fields, strips unmatched receipts, and reconciles shared usage."""
    wire_baseline = reg.load_wire_baseline("tb41_shared_active")
    warning_finding = reg.make_critic_finding(
        fid="W1",
        severity="warning",
        excerpt="BOUNDARY_WARN_OBSERVED",
        call_ids=["critic_b1", "critic_b2"],
        exit_code=0,
    )
    payload: JSONDict = {
        "status": "pass",
        "summary": "Pass with one verified warning.",
        "findings": [warning_finding],
        "verified_requirements": ["baseline passed"],
        "unverified_risks": [],
    }
    parent_followup = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Inspecting advisory warning from critic."],
            content_chunks=["Reviewed warning and confirmed deliverable."],
            finish_reason="stop",
            usage={"prompt_tokens": 900, "completion_tokens": 30, "total_tokens": 930},
        )
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload=payload,
            probe_commands=(
                ("critic_b1", "python3 probe.py"),
                ("critic_b2", "echo noise"),
            ),
            parent_followup_replies=parent_followup,
        ),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="BOUNDARY_WARN_OBSERVED\n", stderr="", return_code=0
            ),
            "echo noise": TerminalExecResult(
                stdout="UNRELATED_NOISE_999\n", stderr="", return_code=0
            ),
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    # 1 parent + 3 critic (2 bash probes + submit_critique) + 1 parent follow-up = 5 requests.
    assert len(res.captured_requests) == 5
    handoff_events = [e for e in res.events if e.type == "critic.handoff_injected"]
    assert len(handoff_events) == 1

    # P1.4: Structured receipt assertions on actual outbound DeepSeek HTTP request #5.
    followup_req = res.captured_requests[4]
    assert followup_req["stream"] is True
    assert followup_req["reasoning_effort"] == "max"
    assert reg.iter_forbidden_keys(followup_req, reg.FORBIDDEN_DEEPSEEK_WIRE_KEYS) == []
    user_tail = followup_req["messages"][-1]
    assert user_tail["role"] == "user"
    content = user_tail["content"]
    assert content.count("[W1] (warning)") == 1
    assert "verified_receipts:" in content
    assert "- receipt [critic_b1] exit_code=0 cmd=`python3 probe.py`" in content
    assert "output_excerpt: BOUNDARY_WARN_OBSERVED" in content
    # Unmatched receipt `critic_b2` must be stripped cleanly.
    assert "critic_b2" not in content
    assert "UNRELATED_NOISE_999" not in content
    reg.assert_prefix_monotonic([res.captured_requests[0], followup_req])

    # P1.4: Shared budget & usage accounting reconciliation (zero double-counting).
    assert res.report["critic_handoff_triggered"] is True
    assert res.report["critic_verified_warning_findings"] == 1
    assert res.report["critic_model_calls"] == 3
    assert res.report["critic_tool_calls"] == 3  # 2 bash probes + 1 submit_critique
    assert res.report["post_critic_parent_model_calls"] == 1
    assert res.report["completed_model_calls"] == 5
    assert res.report["outcome"]["model_calls"] == 5
    assert res.report["critic_reported_input_tokens"] == 400 + 450 + 500 == 1350
    assert res.report["critic_reported_output_tokens"] == 25 + 25 + 45 == 95
    assert res.report["reported_input_tokens"] == 300 + 1350 + 900 == 2550
    assert res.report["reported_output_tokens"] == 20 + 95 + 30 == 145
    assert res.context.n_input_tokens == 2550
    assert res.context.n_output_tokens == 145
    assert res.report["critic_comparison_valid"] is True

    # Full cross-version DeepSeek HTTP wire baseline comparison.
    actual_wire = {
        "schema_version": 1,
        "scenario": "tb41_shared_active",
        "entrypoint": "StellarWeaverHarborAgent.run",
        "request_count": len(res.captured_requests),
        "requests": reg.normalize_wire_requests(
            res.captured_requests, workspace_paths=(res.logs_dir,)
        ),
    }
    reg.assert_matches_baseline("wire:tb41_shared_active", wire_baseline, actual_wire)


async def test_critic_shared_active_unmatched_warning_receipt_is_rejected_not_handed_off(
    tmp_path: Path,
) -> None:
    bad_warning = reg.make_critic_finding(
        fid="W_BAD",
        severity="warning",
        excerpt="FABRICATED_EXCERPT_NOT_IN_STDOUT",
        call_ids=["critic_b1"],
        exit_code=0,
    )
    bad_payload: JSONDict = {
        "status": "pass",
        "summary": "Claiming fabricated warning.",
        "findings": [bad_warning],
        "verified_requirements": ["checked"],
        "unverified_risks": [],
    }
    clean_payload: JSONDict = {
        "status": "pass",
        "summary": "No verified findings after correction.",
        "findings": [],
        "verified_requirements": ["checked"],
        "unverified_risks": [],
    }
    extra_critic = reg.make_deepseek_sse_response(
        reasoning_chunks=["Receipt mismatch rejected; resubmitting clean pass."],
        tool_calls=[("critic_sc2", "submit_critique", [json.dumps(clean_payload)])],
        finish_reason="tool_calls",
        usage={"prompt_tokens": 550, "completion_tokens": 30, "total_tokens": 580},
    )
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload=bad_payload, extra_critic_turns=(extra_critic,)
        ),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="ACTUAL_CLEAN_OUTPUT\n", stderr="", return_code=0
            )
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 4  # 1 parent + 3 critic, 0 parent handoff
    assert res.report["critic_handoff_triggered"] is False
    assert res.report["post_critic_parent_model_calls"] == 0
    assert not any(e.type == "critic.handoff_injected" for e in res.events)


async def test_critic_shared_active_blocking_fail_full_receipt_and_usage(tmp_path: Path) -> None:
    payload: JSONDict = {
        "status": "fail",
        "summary": "Blocking failure on edge case.",
        "findings": [
            reg.make_critic_finding(
                fid="B1",
                severity="blocking",
                excerpt="ASSERT_FAIL_EDGE_CASE",
                call_ids=["critic_b1"],
                exit_code=1,
            )
        ],
        "verified_requirements": [],
        "unverified_risks": [],
    }
    parent_followup = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Fixing B1 blocking failure."],
            content_chunks=["Fixed B1 and re-verified."],
            finish_reason="stop",
            usage={"prompt_tokens": 920, "completion_tokens": 30, "total_tokens": 950},
        )
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload=payload, parent_followup_replies=parent_followup
        ),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="ASSERT_FAIL_EDGE_CASE\n", stderr="", return_code=1
            )
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 4
    handoff_events = [e for e in res.events if e.type == "critic.handoff_injected"]
    assert len(handoff_events) == 1

    content = res.captured_requests[3]["messages"][-1]["content"]
    assert content.count("[B1] (blocking)") == 1
    assert "verified_receipts:" in content
    assert "- receipt [critic_b1] exit_code=1 cmd=`python3 probe.py`" in content
    assert "output_excerpt: ASSERT_FAIL_EDGE_CASE" in content
    reg.assert_prefix_monotonic([res.captured_requests[0], res.captured_requests[3]])

    assert res.report["critic_blocking_findings"] == 1
    assert res.report["critic_model_calls"] == 2
    assert res.report["post_critic_parent_model_calls"] == 1
    assert res.report["completed_model_calls"] == 4
    assert res.report["reported_input_tokens"] == 300 + 400 + 500 + 920 == 2120
    assert res.report["reported_output_tokens"] == 20 + 25 + 45 + 30 == 120


async def test_critic_shared_active_multi_finding_16_bounded_truncation_http_e2e(
    tmp_path: Path,
) -> None:
    """P1.4: Verify 16 blocking findings across 2 probes stay bounded <= 3600 chars over real HTTP."""
    findings = [
        reg.make_critic_finding(
            fid=f"B{i:02d}",
            severity="blocking",
            excerpt=(
                f"FAIL_TOKEN_{i:02d}_A" if i % 2 == 0 else f"FAIL_TOKEN_{i:02d}_B"
            ),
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
    payload: JSONDict = {
        "status": "fail",
        "summary": "Sixteen verified blocking defects observed across probes 1 and 2.",
        "findings": findings,
        "verified_requirements": [],
        "unverified_risks": [],
    }
    parent_followup = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Addressing bounded multi-finding handoff."],
            content_chunks=["Addressed critical findings."],
            finish_reason="stop",
            usage={"prompt_tokens": 1400, "completion_tokens": 35, "total_tokens": 1435},
        )
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement all 16 module invariants.",
        sse_queue=reg.parent_and_critic_sse_sequence(
            critique_payload=payload,
            probe_commands=(
                ("critic_b1", "python3 probe_a.py"),
                ("critic_b2", "python3 probe_b.py"),
                ("critic_noise", "echo unmatched_noise_xyz"),
            ),
            parent_followup_replies=parent_followup,
        ),
        env_outputs={
            "python3 probe_a.py": TerminalExecResult(stdout=probe1_out, stderr="", return_code=1),
            "python3 probe_b.py": TerminalExecResult(stdout=probe2_out, stderr="", return_code=1),
            "echo unmatched_noise_xyz": TerminalExecResult(
                stdout="unmatched_noise_xyz\n", stderr="", return_code=0
            ),
        },
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert res.report["critic_blocking_findings"] == 16
    assert len(res.captured_requests) == 6  # 1 parent + 4 critic + 1 parent follow-up
    handoff_msg = res.captured_requests[-1]["messages"][-1]["content"]
    shown_ids = reg.assert_multi_finding_16_handoff_receipts(
        handoff_msg, max_chars=CRITIC_SHARED_HANDOFF_MAX_CHARS
    )
    # Confirm both odd (critic_b2) and even (critic_b1) probes were exercised among shown findings.
    assert any(int(fid[1:]) % 2 == 1 for fid in shown_ids)
    assert any(int(fid[1:]) % 2 == 0 for fid in shown_ids)


async def test_critic_shared_active_blocks_handoff_when_workspace_mutated(tmp_path: Path) -> None:
    payload: JSONDict = {
        "status": "fail",
        "summary": "Blocking defect found, but workspace changed.",
        "findings": [
            reg.make_critic_finding(fid="B_MUT", severity="blocking", excerpt="ASSERT_FAIL_EDGE_CASE")
        ],
        "verified_requirements": [],
        "unverified_risks": [],
    }
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(critique_payload=payload),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="ASSERT_FAIL_EDGE_CASE\n", stderr="", return_code=1
            )
        },
        mutate_workspace=True,
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3  # Blocked from waking parent!
    assert not any(e.type == "critic.handoff_injected" for e in res.events)
    assert res.report["critic_workspace_audit_status"] == "mutated"
    assert res.report["critic_workspace_mutated"] is True
    assert res.report["critic_comparison_valid"] is False
    assert res.report["post_critic_parent_model_calls"] == 0


async def test_critic_shared_active_skips_when_parent_budget_insufficient(tmp_path: Path) -> None:
    sse = [
        reg.make_deepseek_sse_response(
            reasoning_chunks=["Only 1 model call allowed."],
            content_chunks=["Done within tight budget."],
            finish_reason="stop",
            usage={"prompt_tokens": 200, "completion_tokens": 15, "total_tokens": 215},
        )
    ]
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=sse,
        config_updater=reg.with_limits_override(max_model_calls=1),
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 1
    assert not any(e.type == "critic.handoff_injected" for e in res.events)
    # P1.4: Explicitly assert `critic.skipped` event and exact skip reason!
    skipped_events = [e for e in res.events if e.type == "critic.skipped"]
    assert len(skipped_events) == 1
    assert skipped_events[0].payload.get("reason") == "insufficient_model_calls"
    assert res.report["critic_run_state"] == "skipped"
    assert res.report["critic_skipped_reasons"] == ["insufficient_model_calls"]


async def test_critic_default_blocking_only_never_hands_off_warning_only_pass(
    tmp_path: Path,
) -> None:
    """Ensure verified_warnings in shared-active YAML does NOT leak into default blocking_only."""
    payload: JSONDict = {
        "status": "pass",
        "summary": "Pass with one verified warning.",
        "findings": [
            reg.make_critic_finding(
                fid="W_DEF",
                severity="warning",
                excerpt="BOUNDARY_WARN_OBSERVED",
                call_ids=["critic_b1"],
                exit_code=0,
            )
        ],
        "verified_requirements": ["ok"],
        "unverified_risks": [],
    }
    res = await reg.run_harbor_trial_offline(
        tmp_path,
        scenario_id="tb41_shared_active",
        instruction="Implement main.py edge case handling.",
        sse_queue=reg.parent_and_critic_sse_sequence(critique_payload=payload),
        env_outputs={
            "python3 probe.py": TerminalExecResult(
                stdout="BOUNDARY_WARN_OBSERVED\n", stderr="", return_code=0
            )
        },
        extra_harbor_kwargs={"fresh_context_critic_handoff_policy": "blocking_only"},
    )
    assert res.report["outcome"]["run_status"] == "completed"
    assert len(res.captured_requests) == 3  # ZERO parent wake-up under blocking_only!
    assert res.report["critic_handoff_policy"] == "blocking_only"
    assert res.report["critic_handoff_triggered"] is False
    assert not any(e.type == "critic.handoff_injected" for e in res.events)
