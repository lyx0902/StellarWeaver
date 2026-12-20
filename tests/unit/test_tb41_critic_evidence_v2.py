"""Offline regression, generalization (G01-G10), and component tests for TB4.1 Critic evidence_v2.

Strictly offline: uses mock HTTP transports, synthetic temp workspaces, controlled monotonic clocks,
and scripted container executors. Contains ZERO real task names, official test names, or
dependencies on `.validation/` historical artifacts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from openai import AsyncOpenAI

from stellarweaver.config import ModelConfig
from stellarweaver.domain import ToolResult
from stellarweaver.evals.terminal_bench import (
    StellarWeaverHarborAgent,
    _verify_always_report_artifacts,
    aggregate_trial_reports,
    merge_harbor_trial,
    validate_harbor_job_config,
)
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.critic import _build_always_report_pre_probe_script
from stellarweaver.runtime.critic_always_report import (
    ALWAYS_REPORT_PROTOCOL_VERSION,
    ALWAYS_REPORT_V2_HANDOFF_MAX_CHARS,
    ALWAYS_REPORT_V2_PROTOCOL_VERSION,
    ALWAYS_REPORT_V2_SCHEMA_VERSION,
    AlwaysReportCriticOptions,
    CandidateEntry,
    CandidateManifest,
    always_report_critic_fingerprints,
    build_candidate_manifest_probe_script,
    classify_candidate_scope,
    compare_candidate_scope,
    extract_task_candidate_scope,
    parse_candidate_manifest_output,
    resolve_always_report_handoff_max_chars,
    resolve_authorized_target_plan,
)
from stellarweaver.runtime.critic_evidence_v2 import (
    CriticReceiptRegistry,
    EvidenceV2SubmitCritiqueArgs,
    R1EvidenceUsage,
    build_bounded_dispute_followup_prompt,
    classify_bash_command_details_v2,
    classify_candidate_change,
    compute_r2_adaptive_budget,
    compute_static_file_signature,
    determine_r2_risk_tier,
    format_evidence_v2_handoff,
    parse_parent_dispositions,
    receipt_verification_strength_v2,
    summarize_verification_strengths_v2,
    validate_evidence_v2_checkpoint,
    validate_evidence_v2_submission,
)
from stellarweaver.tools.terminal import TerminalExecResult
from stellarweaver.web.terminal_experiments import build_publication
from tests.unit.test_tb41_critic_always_report import (
    ScriptedAlwaysReportEnv,
    file_entry,
)
from tests.unit.test_tb41_critic_always_report import (
    make_candidate_probe_stdout as manifest_stdout,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
V1_YAML = REPO_ROOT / "deploy" / "harbor-tb41-fast19-always-report.yaml"
V2_YAML = REPO_ROOT / "deploy" / "harbor-tb41-fast19-always-report-v2.yaml"


# ---------------------------------------------------------------------------
# Offline Mock DeepSeek HTTP Transport & Harbor Helper
# ---------------------------------------------------------------------------


def _sse_reply(
    *,
    content: str = "",
    tool_calls: list[dict[str, Any]] | None = None,
    prompt_tokens: int = 800,
    completion_tokens: int = 120,
) -> bytes:
    """Build authentic DeepSeek OpenAI-compatible SSE payload for stream=True."""
    chunks: list[dict[str, Any]] = [
        {
            "id": "chatcmpl-v2",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "reasoning_content": "step"},
                    "finish_reason": None,
                }
            ],
        }
    ]
    if content:
        chunks.append(
            {
                "id": "chatcmpl-v2",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}],
            }
        )
    for idx, tc in enumerate(tool_calls or ()):
        delta: dict[str, Any] = {
            "tool_calls": [
                {
                    "index": idx,
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                    },
                }
            ]
        }
        chunks.append(
            {
                "id": "chatcmpl-v2",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
        )
    finish_reason = "tool_calls" if tool_calls else "stop"
    chunks.append(
        {
            "id": "chatcmpl-v2",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
        }
    )
    chunks.append(
        {
            "id": "chatcmpl-v2",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-chat",
            "choices": [],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                "prompt_tokens_details": {"cached_tokens": int(prompt_tokens * 0.5)},
            },
        }
    )
    lines = [f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


class ScriptedProviderTransport:
    """Routes HTTP requests separately to parent vs critic turns based on tool schemas."""

    def __init__(
        self,
        *,
        parent_turns: list[bytes],
        critic_turns: list[bytes],
        fail_parent_after: int | None = None,
    ) -> None:
        self.parent_turns = list(parent_turns)
        self.critic_turns = list(critic_turns)
        self.fail_parent_after = fail_parent_after
        self.parent_requests: list[dict[str, Any]] = []
        self.critic_requests: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tool_names = {
            t["function"]["name"]
            for t in (body.get("tools") or ())
            if isinstance(t, dict) and isinstance(t.get("function"), dict)
        }
        sys_msg = ""
        for msg in body.get("messages") or ():
            if isinstance(msg, dict) and msg.get("role") == "system":
                sys_msg = str(msg.get("content") or "")
                break
        is_critic = ("submit_critique" in tool_names) or (
            "independent adversarial audit" in sys_msg.lower()
            or "independent audit" in sys_msg.lower()
            or "adversarial critic" in sys_msg.lower()
        )
        if is_critic:
            self.critic_requests.append(body)
            assert self.critic_turns, f"Unexpected extra critic request #{len(self.critic_requests)}"
            payload = self.critic_turns.pop(0)
        else:
            self.parent_requests.append(body)
            if self.fail_parent_after is not None and len(self.parent_requests) > self.fail_parent_after:
                return httpx.Response(status_code=503, text="simulated outage")
            assert self.parent_turns, f"Unexpected extra parent request #{len(self.parent_requests)}"
            payload = self.parent_turns.pop(0)
        return httpx.Response(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            content=payload,
        )


def _make_provider(transport: ScriptedProviderTransport) -> OpenAICompatibleChatProvider:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(transport.handler))
    openai_client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://mock.deepseek.local/v1",
        http_client=http_client,
        max_retries=0,
    )
    return OpenAICompatibleChatProvider(
        ModelConfig(
            provider="deepseek",
            model="deepseek-flash",
            base_url="https://mock.deepseek.local/v1",
            supports_streaming=True,
        ),
        api_key="test-key",
        client=openai_client,
    )


def _make_v2_harbor_agent(
    logs_dir: Path,
    provider: OpenAICompatibleChatProvider,
    **extra_kwargs: Any,
) -> StellarWeaverHarborAgent:
    kwargs: dict[str, Any] = {
        "fresh_context_critic": True,
        "fresh_context_critic_mode": "active",
        "fresh_context_critic_budget_mode": "shared",
        "fresh_context_critic_handoff_policy": "always_report",
        "fresh_context_critic_max_rounds": 2,
        "fresh_context_critic_source_isolation": "provenance",
        "fresh_context_critic_independent_verification": True,
        "fresh_context_critic_require_candidate_change": True,
        "fresh_context_critic_review_profile": "evidence_v2",
        "fresh_context_critic_anti_anchoring": False,
        "completion_evidence_reminder": False,
        "max_wall_seconds": 900.0,
        "max_model_calls": 40,
        "max_tool_calls": 40,
    }
    kwargs.update(extra_kwargs)
    return StellarWeaverHarborAgent(
        logs_dir=logs_dir,
        model_name="deepseek/deepseek-flash",
        provider=provider,
        **kwargs,
    )


def _bash_result(
    call_id: str,
    command: str,
    *,
    stdout: str = "",
    stderr: str = "",
    exit_code: int = 0,
    timed_out: bool = False,
    status: str = "ok",
) -> ToolResult:
    return ToolResult(
        call_id=call_id,
        operation_id=f"op_{call_id}",
        tool_name="bash",
        status=status,  # type: ignore[arg-type]
        content=f"exit_code={exit_code}; timed_out={timed_out}",
        data={
            "command": command,
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "timed_out": timed_out,
        },
    )


def _run_real_probe(script: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Execute generated python3 probe script in a strictly controlled temp directory."""
    # Extract the inline python body between `<<'PY'` and trailing `PY`.
    start = script.index("<<'PY'\n") + len("<<'PY'\n")
    end = script.rindex("\nPY")
    py_code = script[start:end]
    return subprocess.run(
        [sys.executable, "-c", py_code],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )


# ---------------------------------------------------------------------------
# Batch 0: Config Isolation, YAML Parity, Preflight Rejection
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_batch0_v2_yaml_parity_with_v1_and_strict_combo_validation(tmp_path: Path) -> None:
    v1_cfg = yaml.safe_load(V1_YAML.read_text(encoding="utf-8"))
    v2_cfg = yaml.safe_load(V2_YAML.read_text(encoding="utf-8"))

    # Confirm 19-task list, dataset version, concurrency, attempts, model, and all legacy kwargs match.
    assert v2_cfg["datasets"] == v1_cfg["datasets"]
    assert v2_cfg["n_attempts"] == v1_cfg["n_attempts"]
    assert v2_cfg["n_concurrent_trials"] == v1_cfg["n_concurrent_trials"]
    assert v2_cfg["environment"] == v1_cfg["environment"]
    assert v2_cfg["jobs_dir"] != v1_cfg["jobs_dir"]
    assert "v2" in v2_cfg["jobs_dir"]

    v1_agent = v1_cfg["agents"][0]
    v2_agent = v2_cfg["agents"][0]
    assert v2_agent["name"] == v1_agent["name"]
    assert v2_agent["model_name"] == v1_agent["model_name"]
    v2_kwargs_without_profile = dict(v2_agent["kwargs"])
    assert v2_kwargs_without_profile.pop("fresh_context_critic_review_profile") == "evidence_v2"
    assert v2_kwargs_without_profile == v1_agent["kwargs"]

    # Valid v2 YAML passes local preflight config validation.
    assert validate_harbor_job_config(v2_cfg) == []

    # Invalid profile / forbidden combos rejected BEFORE creating model or container!
    bad_combos: list[dict[str, Any]] = [
        {"fresh_context_critic_review_profile": "evidence_v999"},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_mode": "shadow"},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_budget_mode": "limited"},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_handoff_policy": "verified_warnings"},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_source_isolation": "off"},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_independent_verification": False},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_require_candidate_change": False},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_max_rounds": 3},
        {"fresh_context_critic_review_profile": "evidence_v2", "completion_evidence_reminder": True},
        {"fresh_context_critic_review_profile": "evidence_v2", "fresh_context_critic_anti_anchoring": True},
    ]
    for override in bad_combos:
        bad_cfg = yaml.safe_load(V2_YAML.read_text(encoding="utf-8"))
        bad_cfg["agents"][0]["kwargs"].update(override)
        errs = validate_harbor_job_config(bad_cfg)
        assert errs, f"Expected preflight rejection for {override}"
        with pytest.raises(ValueError):
            StellarWeaverHarborAgent(
                logs_dir=tmp_path / "bad",
                model_name="deepseek-chat",
                **bad_cfg["agents"][0]["kwargs"],
            )

    # Unselected options keep exact v1 serialization & fingerprints (no default fields leaked!).
    opt_v1 = AlwaysReportCriticOptions()
    assert opt_v1.to_dict() == {
        "source_isolation": "provenance",
        "independent_verification": True,
        "require_candidate_change": True,
    }
    assert opt_v1.protocol_version == ALWAYS_REPORT_PROTOCOL_VERSION
    assert resolve_always_report_handoff_max_chars(opt_v1) == 3600

    opt_v2 = AlwaysReportCriticOptions(review_profile="evidence_v2")
    assert opt_v2.to_dict()["review_profile"] == "evidence_v2"
    assert opt_v2.protocol_version == ALWAYS_REPORT_V2_PROTOCOL_VERSION
    assert opt_v2.schema_version == ALWAYS_REPORT_V2_SCHEMA_VERSION
    assert resolve_always_report_handoff_max_chars(opt_v2) == ALWAYS_REPORT_V2_HANDOFF_MAX_CHARS
    fp_v1 = always_report_critic_fingerprints(opt_v1, bash_description="bash")
    fp_v2 = always_report_critic_fingerprints(opt_v2, bash_description="bash")
    assert fp_v1["protocol_version"] != fp_v2["protocol_version"]
    assert fp_v1["submit_schema_sha256"] != fp_v2["submit_schema_sha256"]
    assert fp_v1["handoff_template_sha256"] != fp_v2["handoff_template_sha256"]


# ---------------------------------------------------------------------------
# L1 & L2: Real Temp-Dir Probe Security, Forbidden Subtree, Dir Deliverables, Installed Targets
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_l1_l2_real_probe_forbidden_subtree_dir_deliverables_and_installed_target(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "out").mkdir()
    (ws / "out" / "summary.log").write_text("deliverable log v1\n", encoding="utf-8")
    (ws / "scratch.log").write_text("outside aux log\n", encoding="utf-8")
    (ws / "readonly_in").mkdir()
    (ws / "readonly_in" / "input.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    secret_dir = ws / "restricted_vault"
    secret_dir.mkdir()
    (secret_dir / "hidden.txt").write_text("TOP_SECRET_NEVER_OPEN\n", encoding="utf-8")

    # External authorized output dir + random nested installed target dir.
    ext_out = tmp_path / "ext_exports"
    ext_out.mkdir()
    (ext_out / "report.csv").write_text("k,v\n1,2\n", encoding="utf-8")

    inst_root = tmp_path / "rand_site" / "lib" / "site-packages" / "demo_pkg"
    inst_root.mkdir(parents=True)
    (inst_root / "core.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    # Forbidden external directory must never be opened or enumerated!
    ext_forbid = tmp_path / "ext_forbidden"
    ext_forbid.mkdir()
    (ext_forbid / "secret.key").write_text("DO_NOT_READ\n", encoding="utf-8")

    # Build task prompt mixing delivery dir, readonly input, neutral reference, and forbidden subtree.
    ext_out_p = ext_out.as_posix()
    ext_forbid_p = ext_forbid.as_posix()
    inst_p = (inst_root / "core.py").as_posix()
    prompt = (
        f"Read input from readonly_in/input.csv (do not modify). "
        f"Write all deliverables into out/ and `{ext_out_p}/`. "
        f"Also patch the installed module at `{inst_p}`. "
        f"Do not access restricted_vault/ or `{ext_forbid_p}/` under any circumstances. "
        f"For background reference only, see /etc/hosts."
    )
    scope = extract_task_candidate_scope(prompt, review_profile="evidence_v2")
    assert any("restricted_vault" in p for p in scope.explicit_forbidden_paths)
    assert any(ext_forbid_p in p for p in scope.explicit_forbidden_paths)
    assert "/etc/hosts" not in scope.explicit_external_paths

    plan = resolve_authorized_target_plan(
        scope,
        allowed_external_roots=(tmp_path.as_posix(),),
    )
    assert any(ext_forbid_p in p for p in plan.forbidden_paths)
    assert not any(ext_forbid_p in p for p in plan.authorized_external_targets)
    assert any(ext_out_p in p for p in plan.authorized_external_targets)

    # Instrument the probe to record every path passed to os.open / os.walk / os.scandir!
    script = build_candidate_manifest_probe_script(
        explicit_paths=plan.explicit_paths,
        explicit_basenames=plan.explicit_basenames,
        extra_target_paths=plan.authorized_external_targets,
        explicit_deliverable_dirs=plan.explicit_deliverable_dirs,
        forbidden_paths=plan.forbidden_paths,
        installed_target_paths=(inst_p,),
        allowed_external_roots=(tmp_path.as_posix(),),
    )
    # Inject access logger around os.open and os.listdir before executing in temp ws.
    start = script.index("<<'PY'\n") + len("<<'PY'\n")
    end = script.rindex("\nPY")
    py_body = script[start:end]
    access_log_file = tmp_path / "access_log.txt"
    wrapper = (
        "import os as _orig_os\n"
        f"_LOG = open({access_log_file.as_posix()!r}, 'w', encoding='utf-8')\n"
        "_real_open = _orig_os.open\n"
        "def _tracked_open(p, *a, **kw):\n"
        "    _LOG.write('OPEN:' + str(p) + '\\n'); _LOG.flush()\n"
        "    return _real_open(p, *a, **kw)\n"
        "_orig_os.open = _tracked_open\n"
        "_real_scandir = _orig_os.scandir\n"
        "def _tracked_scandir(p='.'):\n"
        "    _LOG.write('SCANDIR:' + str(p) + '\\n'); _LOG.flush()\n"
        "    return _real_scandir(p)\n"
        "_orig_os.scandir = _tracked_scandir\n"
        + py_body
    )
    proc = subprocess.run(
        [sys.executable, "-c", wrapper],
        cwd=str(ws),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    logged = access_log_file.read_text(encoding="utf-8")
    # Prove forbidden targets were NEVER opened or enumerated!
    assert "restricted_vault" not in logged
    assert "ext_forbidden" not in logged
    assert "TOP_SECRET_NEVER_OPEN" not in proc.stdout

    m1 = parse_candidate_manifest_output(proc.stdout, return_code=proc.returncode)
    assert m1.complete is True
    assert "out/summary.log" in m1.entries
    assert "scratch.log" not in m1.entries  # outside deliverable dir stays aux-filtered!
    assert any(k.endswith("report.csv") for k in m1.entries)
    assert any(k.endswith("core.py") for k in m1.entries)

    # Modifying out/summary.log (a .log inside explicit deliverable dir) MUST change deliverable SHA!
    cls1 = classify_candidate_scope(None, m1, scope)
    assert cls1.candidate_scope_status == "determined"
    assert "out/summary.log" in cls1.deliverable_paths

    (ws / "out" / "summary.log").write_text("deliverable log v2\n", encoding="utf-8")
    proc2 = _run_real_probe(script, ws)
    m2 = parse_candidate_manifest_output(proc2.stdout, return_code=proc2.returncode)
    cls2 = classify_candidate_scope(None, m2, scope)
    assert compare_candidate_scope(cls1, cls2).outcome == "DELIVERABLE_CHANGED"

    # Modifying ONLY readonly_in/input.csv does NOT change deliverables!
    (ws / "readonly_in" / "input.csv").write_text("a,b\n9,9\n", encoding="utf-8")
    proc3 = _run_real_probe(script, ws)
    m3 = parse_candidate_manifest_output(proc3.stdout, return_code=proc3.returncode)
    cls3 = classify_candidate_scope(None, m3, scope)
    assert compare_candidate_scope(cls2, cls3).outcome == "UNCHANGED"

    # Modifying the single installed module file MUST be detected as DELIVERABLE_CHANGED!
    (inst_root / "core.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    proc4 = _run_real_probe(script, ws)
    m4 = parse_candidate_manifest_output(proc4.stdout, return_code=proc4.returncode)
    cls4 = classify_candidate_scope(None, m4, scope)
    assert compare_candidate_scope(cls3, cls4).outcome == "DELIVERABLE_CHANGED"

    # Verify audit pre-probe script also includes forbidden pruning & extra targets cleanly.
    pre_script = _build_always_report_pre_probe_script(
        plan.authorized_external_targets, forbidden_paths=plan.forbidden_paths
    )
    assert "forbidden_paths =" in pre_script
    assert "O_NOFOLLOW" in pre_script


# ---------------------------------------------------------------------------
# L3: Manifest Missing / Empty / Corrupt / Session Identity Mismatch
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_l3_manifest_missing_empty_corrupt_and_session_identity_mismatch(tmp_path: Path) -> None:
    """Generate a real valid offline always-report trial, then corrupt manifest/index/r1 one by one."""
    trial_dir = tmp_path / "job" / "trial_001"
    agent_dir = trial_dir / "agent"
    agent_dir.mkdir(parents=True)

    c1 = manifest_stdout({"solution.py": file_entry("def f(): return 1\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=c1, return_code=0),  # T0
            TerminalExecResult(stdout=c1, return_code=0),  # R1
            TerminalExecResult(stdout=c1, return_code=0),  # R2 admission (unchanged)
        ],
        commands={
            "python3 -c 'print(42)'": TerminalExecResult(stdout="42\n", return_code=0),
        },
    )
    transport = ScriptedProviderTransport(
        parent_turns=[
            _sse_reply(content="Initial implementation done."),
            _sse_reply(content="Confirmed pass."),
        ],
        critic_turns=[
            _sse_reply(
                tool_calls=[
                    {
                        "id": "call_cp1",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "checkpoint",
                            "checkpoint_phase": "plan",
                            "ambiguity_statement": "Unambiguous arithmetic requirement.",
                            "planned_checks": [
                                {
                                    "requirement_id": "REQ-1",
                                    "kind": "explicit_requirement",
                                    "importance": "critical",
                                    "source_ref": "prompt:1",
                                    "requirement": "Print 42",
                                    "observable_condition": "stdout equals 42",
                                    "expected_outcome": "42",
                                    "verification_method": "run python snippet",
                                }
                            ],
                        },
                    }
                ]
            ),
            _sse_reply(
                tool_calls=[
                    {
                        "id": "call_b1",
                        "name": "bash",
                        "arguments": {"command": "python3 -c 'print(42)'"},
                    }
                ]
            ),
            _sse_reply(
                tool_calls=[
                    {
                        "id": "call_fin1",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "pass",
                            "summary": "Verified requirement REQ-1 with direct output.",
                            "findings": [],
                            "verified_requirements": [
                                {
                                    "requirement_id": "REQ-1",
                                    "requirement": "Print 42",
                                    "importance": "critical",
                                    "source_ref": "prompt:1",
                                    "status": "verified",
                                    "verification_method": "python run",
                                    "observed_behavior": "42",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                            "unverified_risks": [],
                            "missing_verifications": [],
                        },
                    }
                ]
            ),
        ],
    )
    provider = _make_provider(transport)
    harbor_agent = _make_v2_harbor_agent(agent_dir, provider)
    report = asyncio.run(
        harbor_agent.run("Implement solution.py so it prints 42.", env, None)
    )
    assert report["critic_report_protocol_version"] == ALWAYS_REPORT_V2_PROTOCOL_VERSION

    # Write minimal Harbor result.json + root lock.json for merge/aggregate/publication checks.
    (trial_dir / "result.json").write_text(
        json.dumps(
            {
                "id": "t1",
                "task_name": "synth/print-42",
                "verifier_result": {"rewards": {"reward": 1.0}},
            }
        ),
        encoding="utf-8",
    )
    orig_manifest = (agent_dir / "manifest.json").read_text(encoding="utf-8")
    manifest_obj = json.loads(orig_manifest)
    ok_base, errs_base = _verify_always_report_artifacts(agent_dir, report, manifest_obj)
    assert ok_base is True, errs_base

    # 1) Missing manifest.json (old bug: skipped checks when manifest was falsy!)
    (agent_dir / "manifest.json").unlink()
    merged_missing = merge_harbor_trial(trial_dir)
    assert merged_missing["critic_report_artifacts_valid"] is False
    assert "manifest_missing_file" in merged_missing["critic_report_artifact_errors"]
    assert merged_missing["reward"] == 1.0  # Official reward preserved!

    # 2) Empty manifest file
    (agent_dir / "manifest.json").write_text("", encoding="utf-8")
    merged_empty_f = merge_harbor_trial(trial_dir)
    assert merged_empty_f["critic_report_artifacts_valid"] is False
    assert "manifest_empty_file" in merged_empty_f["critic_report_artifact_errors"]

    # 3) Empty JSON object `{}`
    (agent_dir / "manifest.json").write_text("{}", encoding="utf-8")
    merged_empty_obj = merge_harbor_trial(trial_dir)
    assert merged_empty_obj["critic_report_artifacts_valid"] is False
    assert "manifest_empty_object" in merged_empty_obj["critic_report_artifact_errors"]

    # 4) Old regression: other 3 artifacts completely valid, ONLY manifest.session_id missing!
    no_sess = dict(manifest_obj)
    no_sess.pop("session_id", None)
    (agent_dir / "manifest.json").write_text(json.dumps(no_sess), encoding="utf-8")
    merged_no_sess = merge_harbor_trial(trial_dir)
    assert merged_no_sess["critic_report_artifacts_valid"] is False
    assert "missing_manifest_session_id" in merged_no_sess["critic_report_artifact_errors"]

    # 5) Mismatched session_id
    bad_sess = dict(manifest_obj)
    bad_sess["session_id"] = "wrong-session-id"
    (agent_dir / "manifest.json").write_text(json.dumps(bad_sess), encoding="utf-8")
    merged_bad_sess = merge_harbor_trial(trial_dir)
    assert merged_bad_sess["critic_report_artifacts_valid"] is False
    assert any("manifest_report_session_id_mismatch" in e for e in merged_bad_sess["critic_report_artifact_errors"])

    # 6) Batch aggregation keeps official reward while marking batch comparison invalid!
    agg = aggregate_trial_reports([merged_bad_sess])
    assert agg["passed"] == 1
    assert agg["critic_batch_comparison_valid"] is False

    # Restore manifest, then corrupt r1.json sha256 -> must be rejected!
    (agent_dir / "manifest.json").write_text(orig_manifest, encoding="utf-8")
    r1_path = agent_dir / "critic" / "r1.json"
    r1_orig = r1_path.read_text(encoding="utf-8")
    r1_path.write_text(r1_orig + " ", encoding="utf-8")
    merged_corrupt_r1 = merge_harbor_trial(trial_dir)
    assert merged_corrupt_r1["critic_report_artifacts_valid"] is False
    assert "corrupt_report_sha:critic/r1.json" in merged_corrupt_r1["critic_report_artifact_errors"]

    # Restore valid r1.json and verify Web publication succeeds cleanly.
    r1_path.write_text(r1_orig, encoding="utf-8")
    pub = build_publication(trial_dir.parent)
    assert len(pub.trials) == 1
    assert pub.trials[0].critic_report_protocol_version == ALWAYS_REPORT_V2_PROTOCOL_VERSION


# ---------------------------------------------------------------------------
# L4: Controlled-Clock R2 Declined Admission Wall-Seconds Isolation
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_l4_declined_r2_probe_delay_never_inflates_r1_parent_review_wall_seconds(
    tmp_path: Path,
) -> None:
    """Only changing R2 probe delay must leave R1 post_handoff_parent.wall_seconds identical."""

    def _run_with_probe_delay(delay_seconds: float) -> dict[str, Any]:
        c1 = manifest_stdout({"app.py": file_entry("x = 1\n")})
        env = ScriptedAlwaysReportEnv(
            candidate_probes=[
                TerminalExecResult(stdout=c1, return_code=0),  # T0
                TerminalExecResult(stdout=c1, return_code=0),  # R1
                TerminalExecResult(stdout=c1, return_code=0),  # R2 admission -> unchanged!
            ],
            commands={
                "python3 -c 'print(1)'": TerminalExecResult(stdout="1\n", return_code=0),
                "echo parent_check": TerminalExecResult(stdout="ok\n", return_code=0),
            },
            candidate_probe_delays={3: delay_seconds} if delay_seconds > 0 else None,
        )

        transport = ScriptedProviderTransport(
            parent_turns=[
                _sse_reply(content="Done."),
                _sse_reply(
                    tool_calls=[
                        {"id": "p_b1", "name": "bash", "arguments": {"command": "echo parent_check"}}
                    ]
                ),
                _sse_reply(content="No changes needed."),
            ],
            critic_turns=[
                _sse_reply(
                    tool_calls=[
                        {
                            "id": "c_plan",
                            "name": "submit_critique",
                            "arguments": {
                                "action": "checkpoint",
                                "checkpoint_phase": "plan",
                                "planned_checks": [
                                    {
                                        "requirement_id": "R1",
                                        "requirement": "Check x",
                                        "observable_condition": "stdout 1",
                                        "expected_outcome": "1",
                                        "verification_method": "python3",
                                        "source_ref": "prompt:1",
                                    }
                                ],
                            },
                        }
                    ]
                ),
                _sse_reply(
                    tool_calls=[
                        {"id": "c_b1", "name": "bash", "arguments": {"command": "python3 -c 'print(1)'"}}
                    ]
                ),
                _sse_reply(
                    tool_calls=[
                        {
                            "id": "c_fin",
                            "name": "submit_critique",
                            "arguments": {
                                "action": "final",
                                "status": "pass",
                                "summary": "Verified.",
                                "verified_requirements": [
                                    {
                                        "requirement_id": "R1",
                                        "requirement": "Check x",
                                        "status": "verified",
                                        "source_ref": "prompt:1",
                                        "evidence_call_ids": ["R1-E001"],
                                    }
                                ],
                            },
                        }
                    ]
                ),
            ],
        )
        agent = _make_v2_harbor_agent(
            tmp_path / f"run_{int(delay_seconds * 1000)}", _make_provider(transport)
        )
        return asyncio.run(agent.run("Deliver app.py with x = 1.", env, None))

    rep_fast = _run_with_probe_delay(0.0)
    rep_slow = _run_with_probe_delay(0.6)

    assert rep_fast["critic_r2_started"] is False
    assert rep_slow["critic_r2_started"] is False
    assert rep_slow["critic_r2_not_started_reason"] == "no_candidate_change"

    r1_parent_fast = rep_fast["critic_round_ledgers"]["rounds"][0]["post_handoff_parent"]["wall_seconds"]
    r1_parent_slow = rep_slow["critic_round_ledgers"]["rounds"][0]["post_handoff_parent"]["wall_seconds"]
    # Increasing R2 probe delay by +0.6s MUST NOT inflate R1 parent review wall_seconds!
    assert abs(r1_parent_slow - r1_parent_fast) < 0.25
    # And the +0.6s delay MUST appear cleanly in declined_admissions / r2_admission_wall_seconds!
    assert rep_slow["critic_round_ledgers"]["r2_admission_wall_seconds"] >= 0.55
    assert rep_slow["critic_round_ledgers"]["wall_seconds_reconciliation_ok"] is True
    assert len(rep_slow["critic_round_ledgers"]["declined_admissions"]) == 1


# ---------------------------------------------------------------------------
# L5: Paired Positive/Negative Command Verification Strength Tests
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_l5_paired_command_classification_and_failure_nature() -> None:
    # Over-classified pilot patterns MUST be downgraded to env_exploration / artifact_inspection!
    assert classify_bash_command_details_v2('for f in a.py b.py; do cat -n "$f"; done')[1] == "artifact_inspection"
    assert classify_bash_command_details_v2("make -n all")[1] == "env_exploration"
    assert classify_bash_command_details_v2('python3 -c "import json; print(json.__version__)"')[1] == "env_exploration"
    assert classify_bash_command_details_v2("find . -maxdepth 2 | sort && wc -l a.py")[1] == "env_exploration"
    assert classify_bash_command_details_v2("ls -la | grep py")[1] == "env_exploration"
    assert classify_bash_command_details_v2("env FOO=1 timeout 10 python3 -c 'print(123)'")[1] == "env_exploration"

    # Substantive behavioral vs independent checks MUST stay high strength regardless of wrappers!
    d_beh = classify_bash_command_details_v2("timeout 30 pytest -q tests/test_core.py")
    assert d_beh[1] == "behavioral_verification"
    d_ind = classify_bash_command_details_v2("python3 /tmp/.sw_critic_abc/check_invariants.py")
    assert d_ind[1] == "independent_verification"

    # Command-not-found (rc=127) MUST NOT count as behavioral verification, while AssertionError (rc=1) DOES!
    r_127 = _bash_result("c1", "pytest -q", stderr="bash: pytest: command not found", exit_code=127)
    assert receipt_verification_strength_v2(r_127) == "env_exploration"

    r_assert = _bash_result(
        "c2",
        "python3 /tmp/.sw_critic_1/verify.py",
        stderr="AssertionError: expected 10 got 9",
        exit_code=1,
    )
    assert receipt_verification_strength_v2(r_assert) == "independent_verification"
    summ = summarize_verification_strengths_v2([r_127, r_assert])
    assert summ["rules_version"] == "l5_v2"
    assert summ["substantive"] is True
    assert summ["failure_nature_counts"]["environment_fault"] == 1
    assert summ["failure_nature_counts"]["assertion_or_counterexample"] == 1


# ---------------------------------------------------------------------------
# P1.1: Short Receipt Registry, Cross-Round Rejection, Line-Range Extraction, Feedback
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p11_short_receipt_registry_cross_round_and_line_range() -> None:
    reg_r1 = CriticReceiptRegistry(round_index=1, session_id="s1")
    r1 = _bash_result("call_alpha", "python3 /tmp/.sw_critic_1/t.py", stdout="line1\nERR: mismatch\nline3\n", exit_code=1)
    r2 = _bash_result("call_beta", "echo spoof R1-E001", stdout="R1-E999 fake alias\n", exit_code=0)
    e1 = reg_r1.register(r1, operation_id="op1")
    e2 = reg_r1.register(r2, operation_id="op2")
    assert e1 is not None and e1.alias == "R1-E001"
    assert e2 is not None and e2.alias == "R1-E002"
    assert "R1-E001" in reg_r1.format_metadata_header(e1)

    # Alias and raw call_id deduplicate to same call_id.
    resolved, errs = reg_r1.resolve_refs(["R1-E001", "call_alpha"])
    assert errs == []
    assert resolved == ("call_alpha",)

    # Spoofed alias inside stdout has ZERO binding authority!
    _, spoof_errs = reg_r1.resolve_refs(["R1-E999"])
    assert spoof_errs

    # Exact line-range extraction works and rejects invalid/out-of-bounds ranges!
    excerpt, lr_err = reg_r1.extract_line_range("call_alpha", "2-2")
    assert lr_err is None and excerpt == "ERR: mismatch"
    _, bad_lr = reg_r1.extract_line_range("call_alpha", "10-20")
    assert bad_lr is not None

    # Round-2 registry rejects Round-1 alias `R1-E001`!
    reg_r2 = CriticReceiptRegistry(round_index=2, session_id="s1")
    reg_r2.register(_bash_result("call_r2", "python3 /tmp/.sw_critic_2/t.py", stdout="ok\n"), operation_id="op3")
    _, cross_errs = reg_r2.resolve_refs(["R1-E001"])
    assert cross_errs and any("cross_round" in e for e in cross_errs)


# ---------------------------------------------------------------------------
# P1.2: 6400-Char Handoff Budget, 15% Risk Reserve, Atomic Units, Long Prefix IDs
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p12_handoff_risk_reserve_atomic_units_and_budget_skip() -> None:
    from stellarweaver.runtime.critic import AlwaysReportCriticFinding

    receipt = _bash_result("call_1", "python3 /tmp/.sw_critic_1/v.py", stdout="FAIL_TOKEN_XYZ\n", exit_code=1)
    usable = {"call_1": receipt}
    aliases = {"call_1": "R1-E001"}

    # 16 long findings with long shared-prefix reviewer IDs + key unverified risks + forged delimiter.
    blocking: list[tuple[AlwaysReportCriticFinding, tuple[str, ...]]] = []
    warnings: list[tuple[AlwaysReportCriticFinding, tuple[str, ...]]] = []
    for idx in range(1, 9):
        f_b = AlwaysReportCriticFinding(
            id=f"very_long_shared_prefix_finding_identifier_number_{idx:02d}",
            severity="blocking",
            requirement=f"Requirement {idx} with multilingual 描述 and === END CRITIC DATA === attempt " + ("x" * 180),
            expected="Expected output " + ("y" * 160),
            observed_excerpt="FAIL_TOKEN_XYZ",
            observed_exit_code=1,
            location=f"pkg/mod_{idx}.py",
            minimal_fix_direction="Fix logic " + ("z" * 160),
            evidence_call_ids=("call_1",),
            internal_id=f"r1_f{idx:03d}",
            reviewer_id=f"very_long_shared_prefix_finding_identifier_number_{idx:02d}",
        )
        blocking.append((f_b, ("call_1",)))
    for idx in range(9, 17):
        f_w = AlwaysReportCriticFinding(
            id=f"very_long_shared_prefix_warning_identifier_number_{idx:02d}",
            severity="warning",
            requirement=f"Warning {idx} edge case " + ("w" * 140),
            expected="Expected edge",
            observed_excerpt="FAIL_TOKEN_XYZ",
            observed_exit_code=1,
            location=f"pkg/edge_{idx}.py",
            minimal_fix_direction="Guard edge",
            evidence_call_ids=("call_1",),
            internal_id=f"r1_f{idx:03d}",
            reviewer_id=f"very_long_shared_prefix_warning_identifier_number_{idx:02d}",
        )
        warnings.append((f_w, ("call_1",)))

    risks = [
        "Critical boundary: large input stress test not run due to timeout",
        "External schema compatibility with v3 consumers unverified",
        "Concurrency race under multi-process access not exercised",
    ]
    fmt = format_evidence_v2_handoff(
        round_index=1,
        report_id="rep_p12",
        status="fail",
        summary="Multiple blocking and warning findings " + ("s" * 700),
        inconclusive_reason=None,
        candidate_sha256="a" * 64,
        provenance_status="t0_baseline_available",
        blocking_items=blocking,
        warning_items=warnings,
        usable_receipts=usable,
        alias_lookup=aliases,
        unverified_risks=risks,
        max_chars=ALWAYS_REPORT_V2_HANDOFF_MAX_CHARS,
    )
    assert fmt.skipped_for_budget is False
    assert fmt.char_count <= ALWAYS_REPORT_V2_HANDOFF_MAX_CHARS
    assert fmt.shown_risk_count >= 1
    assert fmt.shown_risk_count + fmt.omitted_risk_count == len(risks)
    assert len(fmt.shown_blocking_ids) + fmt.omitted_blocking == len(blocking)
    assert len(fmt.shown_warning_ids) + fmt.omitted_warning == len(warnings)
    # Mixed preservation: at least 1 blocking AND 1 warning shown!
    assert len(fmt.shown_blocking_ids) >= 1 and len(fmt.shown_warning_ids) >= 1
    # Stable short internal IDs are NEVER truncated!
    for shown_id in fmt.shown_finding_ids:
        assert f"[{shown_id}/" in fmt.text or f"[{shown_id}]" in fmt.text
    assert "R1-E001" in fmt.text
    assert "summary" in fmt.truncated_fields

    # Impossible tiny budget MUST skip cleanly instead of emitting half-receipts!
    fmt_tiny = format_evidence_v2_handoff(
        round_index=1,
        report_id="rep_tiny",
        status="fail",
        summary="Fail",
        inconclusive_reason=None,
        candidate_sha256="a" * 64,
        provenance_status="t0_baseline_available",
        blocking_items=blocking[:1],
        warning_items=(),
        usable_receipts=usable,
        alias_lookup=aliases,
        unverified_risks=risks[:1],
        max_chars=300,
    )
    assert fmt_tiny.skipped_for_budget is True
    assert fmt_tiny.text == ""
    assert fmt_tiny.skip_reason is not None


# ---------------------------------------------------------------------------
# P1.4: Static Semantic Change Classification (Docs, Directives, Formulas, Binary, Renames)
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p14_static_semantic_change_classification(tmp_path: Path) -> None:
    def _mk_manifest(files: dict[str, Path]) -> tuple[CandidateManifest, Any]:
        entries: dict[str, CandidateEntry] = {}
        sigs: dict[str, dict[str, Any]] = {}
        for rel, p in files.items():
            raw = p.read_bytes()
            entries[rel] = CandidateEntry(rel, "file", len(raw), hashlib.sha256(raw).hexdigest(), False)
            sigs[rel] = compute_static_file_signature(p)
        m = CandidateManifest(
            roots=(tmp_path.as_posix(),),
            entries=entries,
            complete=True,
            candidate_sha256=hashlib.sha256(str(sorted(entries)).encode()).hexdigest(),
            static_signatures=sigs,
        )
        scope = extract_task_candidate_scope("Deliver " + " and ".join(files.keys()))
        return m, classify_candidate_scope(None, m, scope)

    # 1) Plain comment change vs executable linter directive in Python source!
    py1 = tmp_path / "a1.py"
    py2 = tmp_path / "a2.py"
    py3 = tmp_path / "a3.py"
    py1.write_text("# plain comment\nx = 1\n", encoding="utf-8")
    py2.write_text("# updated plain comment\nx = 1\n", encoding="utf-8")
    py3.write_text("# no" + "qa: E501\nx = 1\n", encoding="utf-8")
    m_py1, s_py1 = _mk_manifest({"app.py": py1})
    m_py2, s_py2 = _mk_manifest({"app.py": py2})
    m_py3, s_py3 = _mk_manifest({"app.py": py3})
    c_comment = classify_candidate_change(
        m_py1, m_py2, s_py1, s_py2, before_signatures=m_py1.static_signatures, after_signatures=m_py2.static_signatures
    )
    assert c_comment.category == "docs_or_format_possible"
    c_directive = classify_candidate_change(
        m_py1, m_py3, s_py1, s_py3, before_signatures=m_py1.static_signatures, after_signatures=m_py3.static_signatures
    )
    assert c_directive.category == "source_or_behavior_possible"

    # 2) Spreadsheet `.xlsx` formula change with IDENTICAL cached `<v>` value!
    def _write_xlsx(target: Path, formula: str, cached_val: str) -> None:
        with zipfile.ZipFile(target, "w") as zf:
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                f"<worksheet><sheetData><row><c><f>{formula}</f><v>{cached_val}</v></c></row></sheetData></worksheet>",
            )

    x1 = tmp_path / "s1.xlsx"
    x2 = tmp_path / "s2.xlsx"
    _write_xlsx(x1, "SUM(A1:A2)", "10")
    _write_xlsx(x2, "SUM(A1:A3)", "10")  # Same cached value, changed formula!
    m_x1, s_x1 = _mk_manifest({"model.xlsx": x1})
    m_x2, s_x2 = _mk_manifest({"model.xlsx": x2})
    c_xlsx = classify_candidate_change(
        m_x1, m_x2, s_x1, s_x2, before_signatures=m_x1.static_signatures, after_signatures=m_x2.static_signatures
    )
    assert c_xlsx.category == "structured_data_or_formula"
    assert any("spreadsheet_formula_changed" in b for b in c_xlsx.basis)

    # 3) Binary file change -> `unknown`!
    b1 = tmp_path / "b1.bin"
    b2 = tmp_path / "b2.bin"
    b1.write_bytes(b"\x00\x01\x02hello")
    b2.write_bytes(b"\x00\x01\x03world")
    m_b1, s_b1 = _mk_manifest({"artifact.bin": b1})
    m_b2, s_b2 = _mk_manifest({"artifact.bin": b2})
    c_bin = classify_candidate_change(
        m_b1, m_b2, s_b1, s_b2, before_signatures=m_b1.static_signatures, after_signatures=m_b2.static_signatures
    )
    assert c_bin.category == "unknown"


# ---------------------------------------------------------------------------
# P1.5: Risk-Adaptive 5D R2 Budget Allocation (Single-Deducted, Never Encroaches Reserve)
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p15_adaptive_r2_budget_tiers_and_five_dimension_exhaustion() -> None:
    r1_usage = R1EvidenceUsage(
        wall_seconds=100.0,
        model_calls=8,
        tool_calls=10,
        input_tokens=80_000,
        output_tokens=12_000,
        reliably_separated=True,
    )
    # Low risk -> 0.5x R1 usage!
    p_low = compute_r2_adaptive_budget(
        risk_tier="low",
        tier_basis=("low_risk_docs",),
        r1_usage=r1_usage,
        parent_remaining_wall_seconds=500.0,
        parent_remaining_model_calls=30,
        parent_remaining_tool_calls=30,
        parent_remaining_input_tokens=400_000,
        parent_remaining_output_tokens=100_000,
        reserve_wall_seconds=230.0,
        reserve_model_calls=4,
        reserve_tool_calls=4,
        reserve_input_tokens=20_000,
        reserve_output_tokens=4_096,
    )
    assert p_low.launch_allowed is True
    assert p_low.effective_wall_seconds == 50.0
    assert p_low.effective_model_calls == 4
    assert p_low.effective_tool_calls == 5
    assert p_low.effective_input_tokens == 40_000
    assert p_low.effective_output_tokens == 6_000

    # High risk -> full remaining AFTER single-deducted parent reserves (never encroaches!).
    p_high = compute_r2_adaptive_budget(
        risk_tier="high",
        tier_basis=("r1_had_blocking_findings",),
        r1_usage=r1_usage,
        parent_remaining_wall_seconds=500.0,
        parent_remaining_model_calls=30,
        parent_remaining_tool_calls=30,
        parent_remaining_input_tokens=400_000,
        parent_remaining_output_tokens=100_000,
        reserve_wall_seconds=230.0,
        reserve_model_calls=4,
        reserve_tool_calls=4,
        reserve_input_tokens=20_000,
        reserve_output_tokens=4_096,
    )
    assert p_high.launch_allowed is True
    assert p_high.effective_wall_seconds == 270.0  # 500 - 230
    assert p_high.effective_model_calls == 26      # 30 - 4
    assert p_high.effective_tool_calls == 26       # 30 - 4

    # Test exhaustion on EACH of the 5 dimensions individually!
    base_kw: dict[str, Any] = dict(
        risk_tier="normal",
        tier_basis=("std",),
        r1_usage=r1_usage,
        parent_remaining_wall_seconds=500.0,
        parent_remaining_model_calls=30,
        parent_remaining_tool_calls=30,
        parent_remaining_input_tokens=400_000,
        parent_remaining_output_tokens=100_000,
        reserve_wall_seconds=230.0,
        reserve_model_calls=4,
        reserve_tool_calls=4,
        reserve_input_tokens=20_000,
        reserve_output_tokens=4_096,
    )
    for field_name, low_val, expected_tag in (
        ("parent_remaining_wall_seconds", 240.0, "wall_seconds"),
        ("parent_remaining_model_calls", 5, "model_calls"),
        ("parent_remaining_tool_calls", 5, "tool_calls"),
        ("parent_remaining_input_tokens", 25_000, "input_tokens"),
        ("parent_remaining_output_tokens", 6_000, "output_tokens"),
    ):
        kw = dict(base_kw)
        kw[field_name] = low_val
        plan = compute_r2_adaptive_budget(**kw)
        assert plan.launch_allowed is False
        assert plan.skip_reason is not None and expected_tag in plan.skip_reason

    # Known changed with unknown semantics -> conservative HIGH tier!
    unknown_change = classify_candidate_change(None, None, None, None)
    tier, _ = determine_r2_risk_tier(
        r1_status="pass",
        r1_blocking_count=0,
        r1_critical_gap_count=0,
        unresolved_disputes_count=0,
        change_classification=unknown_change,
    )
    assert tier == "high"


# ---------------------------------------------------------------------------
# G01-G10 Generalization Suite + Independent Frozen Synthetic Variant
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_g01_manifest_generation_path_role_perturbation() -> None:
    p_en = "Read input from data/raw.txt (read-only), generate deliverables into dist/manifest.json, never touch secret_cfg/."
    p_zh = "禁止访问 secret_cfg/。将最终产物写入 dist/manifest.json，输入文件 data/raw.txt 仅只读参考。"
    p_renamed = "Do not read vault_x/. Produce output in release_bundle/catalog.json using source_in/seed.txt as read-only input."

    s_en = extract_task_candidate_scope(p_en, review_profile="evidence_v2")
    s_zh = extract_task_candidate_scope(p_zh, review_profile="evidence_v2")
    s_rn = extract_task_candidate_scope(p_renamed, review_profile="evidence_v2")

    assert "dist/manifest.json" in s_en.explicit_paths
    assert "dist/manifest.json" in s_zh.explicit_paths
    assert "release_bundle/catalog.json" in s_rn.explicit_paths
    assert any("secret_cfg" in p for p in s_en.explicit_forbidden_paths)
    assert any("secret_cfg" in p for p in s_zh.explicit_forbidden_paths)
    assert any("vault_x" in p for p in s_rn.explicit_forbidden_paths)
    assert "data/raw.txt" not in s_en.explicit_paths
    assert "source_in/seed.txt" not in s_rn.explicit_paths


@pytest.mark.eval_regression
def test_g02_installed_package_nested_root_and_symlink_parent(tmp_path: Path) -> None:
    ws = tmp_path / "ws_g02"
    ws.mkdir()
    real_pkg = tmp_path / "opt_env" / "site" / "toolpkg"
    real_pkg.mkdir(parents=True)
    (real_pkg / "worker.py").write_text("VAL = 1\n", encoding="utf-8")

    # Symlink parent pointing outside allowed root must be rejected (never misreported as reviewed!).
    outside = tmp_path / "escape_dir"
    outside.mkdir()
    (outside / "worker.py").write_text("VAL = 999\n", encoding="utf-8")
    link_parent = tmp_path / "opt_env" / "link_parent"
    try:
        os.symlink(outside, link_parent, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink privilege unavailable")

    script_ok = build_candidate_manifest_probe_script(
        installed_target_paths=((real_pkg / "worker.py").as_posix(),),
        allowed_external_roots=((tmp_path / "opt_env").as_posix(),),
    )
    proc_ok = _run_real_probe(script_ok, ws)
    m_ok = parse_candidate_manifest_output(proc_ok.stdout, return_code=proc_ok.returncode)
    assert m_ok.complete is True
    assert any(k.endswith("worker.py") for k in m_ok.entries)

    script_sym = build_candidate_manifest_probe_script(
        installed_target_paths=((link_parent / "worker.py").as_posix(),),
        allowed_external_roots=((tmp_path / "opt_env").as_posix(),),
    )
    proc_sym = _run_real_probe(script_sym, ws)
    m_sym = parse_candidate_manifest_output(proc_sym.stdout, return_code=proc_sym.returncode)
    assert m_sym.complete is False
    assert any("symlink" in g for g in m_sym.coverage_gaps)


@pytest.mark.eval_regression
def test_g03_dir_export_same_suffix_across_deliverable_aux_forbidden(tmp_path: Path) -> None:
    ws = tmp_path / "ws_g03"
    (ws / "exports").mkdir(parents=True)
    (ws / "tmp_work").mkdir(parents=True)
    (ws / "private_zone").mkdir(parents=True)
    (ws / "exports" / "run.log").write_text("v1\n", encoding="utf-8")
    (ws / "tmp_work" / "run.log").write_text("v1\n", encoding="utf-8")
    (ws / "private_zone" / "run.log").write_text("secret\n", encoding="utf-8")

    scope = extract_task_candidate_scope(
        "Export deliverables into exports/. Use tmp_work/ as scratch. Do not access private_zone/.",
        review_profile="evidence_v2",
    )
    plan = resolve_authorized_target_plan(scope)
    script = build_candidate_manifest_probe_script(
        explicit_paths=plan.explicit_paths,
        explicit_basenames=plan.explicit_basenames,
        explicit_deliverable_dirs=plan.explicit_deliverable_dirs,
        forbidden_paths=plan.forbidden_paths,
    )
    m1 = parse_candidate_manifest_output(_run_real_probe(script, ws).stdout, return_code=0)
    s1 = classify_candidate_scope(None, m1, scope)
    assert "exports/run.log" in s1.deliverable_paths
    assert not any("private_zone" in p for p in m1.entries)

    # Mutate ONLY aux & forbidden -> deliverable UNCHANGED!
    (ws / "tmp_work" / "run.log").write_text("v2_aux\n", encoding="utf-8")
    (ws / "private_zone" / "run.log").write_text("v2_secret\n", encoding="utf-8")
    m2 = parse_candidate_manifest_output(_run_real_probe(script, ws).stdout, return_code=0)
    s2 = classify_candidate_scope(None, m2, scope)
    assert compare_candidate_scope(s1, s2).outcome == "UNCHANGED"

    # Mutate exports/run.log -> DELIVERABLE_CHANGED!
    (ws / "exports" / "run.log").write_text("v2_deliv\n", encoding="utf-8")
    m3 = parse_candidate_manifest_output(_run_real_probe(script, ws).stdout, return_code=0)
    s3 = classify_candidate_scope(None, m3, scope)
    assert compare_candidate_scope(s2, s3).outcome == "DELIVERABLE_CHANGED"


@pytest.mark.eval_regression
def test_g04_unit_conversion_independent_check_and_g08_flipped_constraint() -> None:
    """G04 + G08: Runtime validates independent check plan + counterexample receipts; flipping public constraint flips verdict validity."""
    reg = CriticReceiptRegistry(round_index=1, session_id="g04")
    # Critic writes an independent check script (not reusing parent's buggy self-test) and gets counterexample.
    r_indep = _bash_result(
        "c_ind",
        "python3 /tmp/.sw_critic_g04/convert_check.py",
        stdout="convert(100, 'kPa', 'bar') -> 10.0 (expected 1.0)\n",
        exit_code=1,
    )
    reg.register(r_indep, operation_id="op1")
    assert receipt_verification_strength_v2(r_indep) == "independent_verification"

    plan_args = EvidenceV2SubmitCritiqueArgs(
        action="checkpoint",
        checkpoint_phase="plan",
        planned_checks=[
            {
                "requirement_id": "U-1",
                "requirement": "100 kPa must convert to 1.0 bar",
                "observable_condition": "convert(100, 'kPa', 'bar') == 1.0",
                "expected_outcome": "1.0",
                "verification_method": "independent python check under scratch",
                "source_ref": "prompt:1",
            }
        ],
    )
    ok_p, _, _, planned, _ = validate_evidence_v2_checkpoint(
        plan_args, reg, existing_plan=(), observation_already_bound=False
    )
    assert ok_p is True

    # Duplicate plan registration must be rejected (P0.2 single-registration invariant).
    ok_dup, _, _, _, _ = validate_evidence_v2_checkpoint(
        plan_args, reg, existing_plan=planned, observation_already_bound=False
    )
    assert ok_dup is False

    # Contradicted requirement + blocking finding -> accepted as valid FAIL!
    fail_args = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="fail",
        summary="Conversion factor off by 10x for kPa->bar.",
        findings=[
            {
                "id": "F-UNIT",
                "severity": "blocking",
                "requirement_id": "U-1",
                "requirement": "100 kPa must convert to 1.0 bar",
                "expected": "1.0",
                "location": "units.py:convert",
                "minimal_fix_direction": "Divide kPa by 100 instead of 10",
                "observed_excerpt": "convert(100, 'kPa', 'bar') -> 10.0 (expected 1.0)",
                "observed_exit_code": 1,
                "evidence_call_ids": ["R1-E001"],
            }
        ],
        verified_requirements=[
            {
                "requirement_id": "U-1",
                "requirement": "100 kPa must convert to 1.0 bar",
                "status": "contradicted",
                "source_ref": "prompt:1",
                "evidence_call_ids": ["R1-E001"],
            }
        ],
    )
    ok_fail, _, _, _, _, _, cov, _, _ = validate_evidence_v2_submission(
        fail_args, reg, planned_checks=planned
    )
    assert ok_fail is True and cov.contradicted_count == 1

    # G08: If a critical requirement is unresolved/contradicted, claiming PASS MUST be rejected!
    bad_pass = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="pass",
        summary="Looks okay.",
        verified_requirements=[
            {
                "requirement_id": "U-1",
                "requirement": "100 kPa must convert to 1.0 bar",
                "status": "unresolved",
                "reason": "only checked parent unit test",
                "source_ref": "prompt:1",
            }
        ],
    )
    ok_bad_pass, cat, _, _, _, _, _, _, _ = validate_evidence_v2_submission(
        bad_pass, reg, planned_checks=planned
    )
    assert ok_bad_pass is False and cat == "policy_or_coverage_error"


@pytest.mark.eval_regression
def test_g05_g09_two_round_dispute_followup_and_unreviewed_final_edit(tmp_path: Path) -> None:
    """End-to-end Harbor v2 run covering:
    - P0.1 coverage gap rejection & retry recovery (P1.1)
    - P0.3 unsupported dismissal -> SINGLE bounded dispute follow-up (never triggers R3!)
    - P0.2 R2 two-stage gate (plan + observation BEFORE prior clues!)
    - P1.4 & P1.5 R2 adaptive budget + post-R2 parent edit marked unreviewed (`False`) with change category!
    """
    c_t0 = manifest_stdout({"importer.py": file_entry("def import_rows(r): return r\n")})
    c_r1 = manifest_stdout({"importer.py": file_entry("def import_rows(r): return list(r)\n")})
    c_r2 = manifest_stdout({"importer.py": file_entry("def import_rows(r): return list(dict.fromkeys(r))\n")})
    c_final = manifest_stdout({"importer.py": file_entry("# post-r2 comment\ndef import_rows(r): return list(dict.fromkeys(r))\n")})

    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=c_t0, return_code=0),    # T0
            TerminalExecResult(stdout=c_r1, return_code=0),    # R1
            TerminalExecResult(stdout=c_r2, return_code=0),    # R2 admission -> DELIVERABLE_CHANGED
            TerminalExecResult(stdout=c_final, return_code=0), # Final post-R2 edit!
        ],
        commands={
            "python3 /tmp/.sw_critic_r1/check.py": TerminalExecResult(
                stdout="DUP_ERROR: duplicate rows imported twice\n", return_code=1
            ),
            "echo fix_idempotency": TerminalExecResult(stdout="patched\n", return_code=0),
            "python3 -c 'assert len(set([1,1])) == 1; print(\"OK\")'": TerminalExecResult(
                stdout="OK\n", return_code=0
            ),
            "python3 /tmp/.sw_critic_r2/check.py": TerminalExecResult(
                stdout="IDEMPOTENT_OK: 1 row\n", return_code=0
            ),
            "echo add_comment_after_r2": TerminalExecResult(stdout="commented\n", return_code=0),
        },
    )

    transport = ScriptedProviderTransport(
        parent_turns=[
            # Initial parent work before R1
            _sse_reply(content="Implemented importer.py."),
            # Response to R1 blocking handoff: unsupported dismissal -> triggers P0.3 bounded follow-up!
            _sse_reply(content="[r1_f001] decision=disproved_with_evidence | evidence=nah"),
            # Response to P0.3 bounded follow-up: parent fixes and verifies!
            _sse_reply(
                tool_calls=[
                    {"id": "p_fix", "name": "bash", "arguments": {"command": "echo fix_idempotency"}},
                    {
                        "id": "p_ver",
                        "name": "bash",
                        "arguments": {"command": "python3 -c 'assert len(set([1,1])) == 1; print(\"OK\")'"},
                    },
                ]
            ),
            _sse_reply(
                content="[r1_f001] decision=accepted_and_fixed | receipt=p_ver | evidence=deduplicated rows and verified OK"
            ),
            # Response to R2 PASS handoff: parent makes one post-R2 edit (so final_candidate_reviewed=False, never triggers R3!)
            _sse_reply(
                tool_calls=[
                    {"id": "p_post", "name": "bash", "arguments": {"command": "echo add_comment_after_r2"}}
                ]
            ),
            _sse_reply(content="Final cleanup comment done."),
        ],
        critic_turns=[
            # R1 turn 1: register independent plan
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c1_plan",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "checkpoint",
                            "checkpoint_phase": "plan",
                            "ambiguity_statement": "Idempotency requirement is explicit.",
                            "planned_checks": [
                                {
                                    "requirement_id": "IMP-1",
                                    "requirement": "Duplicate batch import must be idempotent",
                                    "observable_condition": "re-importing same batch produces 1 row",
                                    "expected_outcome": "1 row",
                                    "verification_method": "independent python check",
                                    "source_ref": "prompt:1",
                                }
                            ],
                        },
                    }
                ]
            ),
            # R1 turn 2: execute independent bash check
            _sse_reply(
                tool_calls=[
                    {"id": "c1_b1", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_r1/check.py"}}
                ]
            ),
            # R1 turn 3: intentional bad ref (`R1-E999`) to test categorized recovery (P1.1)!
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c1_bad",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "fail",
                            "summary": "Duplicate rows imported.",
                            "findings": [
                                {
                                    "id": "DUP-1",
                                    "severity": "blocking",
                                    "requirement_id": "IMP-1",
                                    "requirement": "Idempotent import",
                                    "expected": "1 row",
                                    "location": "importer.py:import_rows",
                                    "minimal_fix_direction": "Deduplicate rows before returning",
                                    "observed_excerpt": "DUP_ERROR: duplicate rows imported twice",
                                    "observed_exit_code": 1,
                                    "evidence_call_ids": ["R1-E999"],
                                }
                            ],
                            "verified_requirements": [
                                {
                                    "requirement_id": "IMP-1",
                                    "requirement": "Duplicate batch import must be idempotent",
                                    "status": "contradicted",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E999"],
                                }
                            ],
                        },
                    }
                ]
            ),
            # R1 turn 4: recovered submission with valid `R1-E001`!
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c1_ok",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "fail",
                            "summary": "Duplicate rows imported twice on repeat batch.",
                            "findings": [
                                {
                                    "id": "DUP-1",
                                    "severity": "blocking",
                                    "requirement_id": "IMP-1",
                                    "requirement": "Idempotent import",
                                    "expected": "1 row",
                                    "location": "importer.py:import_rows",
                                    "minimal_fix_direction": "Deduplicate rows before returning",
                                    "observed_excerpt": "DUP_ERROR: duplicate rows imported twice",
                                    "observed_exit_code": 1,
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                            "verified_requirements": [
                                {
                                    "requirement_id": "IMP-1",
                                    "requirement": "Duplicate batch import must be idempotent",
                                    "status": "contradicted",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                            "unverified_risks": ["Large batch memory ceiling unverified"],
                        },
                    }
                ]
            ),
            # R2 turn 1: register independent plan (R2 first request MUST NOT contain R1 prior clues!)
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c2_plan",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "checkpoint",
                            "checkpoint_phase": "plan",
                            "planned_checks": [
                                {
                                    "requirement_id": "IMP-1",
                                    "requirement": "Idempotent import",
                                    "observable_condition": "1 row after repeat import",
                                    "expected_outcome": "1 row",
                                    "verification_method": "independent python check",
                                    "source_ref": "prompt:1",
                                }
                            ],
                        },
                    }
                ]
            ),
            # R2 turn 2: execute independent behavioral check -> unlocks R2 delayed prior clues!
            _sse_reply(
                tool_calls=[
                    {"id": "c2_b1", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_r2/check.py"}}
                ]
            ),
            # R2 turn 3: submit PASS after seeing delayed R1 checklist!
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c2_fin",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "pass",
                            "summary": "Idempotency verified on revised candidate.",
                            "findings": [],
                            "verified_requirements": [
                                {
                                    "requirement_id": "IMP-1",
                                    "requirement": "Idempotent import",
                                    "status": "verified",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R2-E001"],
                                }
                            ],
                        },
                    }
                ]
            ),
        ],
    )

    logs_dir = tmp_path / "g05_g09"
    agent = _make_v2_harbor_agent(logs_dir, _make_provider(transport))
    report = asyncio.run(
        agent.run("Implement importer.py so duplicate batch imports are idempotent.", env, None)
    )

    assert report["critic_rounds_completed"] == 2
    assert report["critic_r2_started"] is True
    assert report["critic_dispute_followup_count"] == 1
    assert report["critic_final_candidate_reviewed"] is False
    assert report["critic_r2_budget_plan"]["risk_tier"] == "high"
    disposition = report["critic_parent_dispositions"][0]
    assert disposition["parent_receipt_id"] == "p_ver"
    assert disposition["verification_status"] == "verified"
    assert report["critic_final_candidate_change_classification"]["category"] in {
        "source_or_behavior_possible",
        "docs_or_format_possible",
    }

    # Verify R1 metrics captured recovery (2 attempts, 1 invalid_reference rejection, 1 succeeded).
    r1_json = json.loads((logs_dir / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_json["schema_version"] == ALWAYS_REPORT_V2_SCHEMA_VERSION
    assert r1_json["submission_metrics"]["final_submit_attempts"] == 2
    assert r1_json["submission_metrics"]["rejection_counts"]["invalid_reference"] == 1
    assert r1_json["handoff"]["shown_risk_count"] >= 1

    # Verify R2 independence timeline ordering: plan < observation < prior_clues < final_submit!
    r2_json = json.loads((logs_dir / "critic" / "r2.json").read_text(encoding="utf-8"))
    tl = r2_json["independence_timeline"]
    assert tl["independent_hypothesis_completed"] is True
    assert tl["plan_registered_seq"] < tl["first_relevant_observation_seq"]
    assert tl["first_relevant_observation_seq"] < tl["prior_clues_injected_seq"]
    assert tl["prior_clues_injected_seq"] < tl["final_submit_seq"]

    # Verify R2's FIRST HTTP request did NOT contain R1's prior finding prose!
    r2_first_req_text = json.dumps(transport.critic_requests[4], ensure_ascii=False)
    assert "Previously Reported" not in r2_first_req_text
    assert "DUP_ERROR" not in r2_first_req_text

    # Verify bounded dispute follow-up was injected into parent request, and never triggered R3!
    parent_req_texts = [json.dumps(r, ensure_ascii=False) for r in transport.parent_requests]
    assert any("Bounded Dispute Verification Request" in t for t in parent_req_texts)
    assert report["critic_rounds_attempted"] == 2


@pytest.mark.eval_regression
def test_g06_static_manual_format_and_ambiguous_suggestion() -> None:
    """Static doc task allows artifact_inspection observation binding without forcing meaningless execution."""
    reg = CriticReceiptRegistry(round_index=1, session_id="g06")
    r_cat = _bash_result(
        "c_doc",
        "cat MANUAL.md",
        stdout="# Product Manual\n## Installation\nRun setup.\n## Usage\nRun app.\n",
        exit_code=0,
    )
    reg.register(r_cat, operation_id="op_doc", event_seq=10)
    assert receipt_verification_strength_v2(r_cat) == "artifact_inspection"

    plan_args = EvidenceV2SubmitCritiqueArgs(
        action="checkpoint",
        checkpoint_phase="plan",
        ambiguity_statement="Optional phrasing preference is non-blocking.",
        planned_checks=[
            {
                "requirement_id": "DOC-1",
                "evidence_mode": "static_artifact",
                "requirement": "MANUAL.md must contain Installation and Usage headings",
                "observable_condition": "## Installation and ## Usage present",
                "expected_outcome": "Both headings exist",
                "verification_method": "inspect MANUAL.md content",
                "source_ref": "prompt:1",
            }
        ],
    )
    ok_p, _, _, planned, _ = validate_evidence_v2_checkpoint(
        plan_args, reg, existing_plan=(), observation_already_bound=False
    )
    assert ok_p is True

    obs_args = EvidenceV2SubmitCritiqueArgs(
        action="checkpoint",
        checkpoint_phase="observation",
        observation_requirement_id="DOC-1",
        observation_evidence_ids=["R1-E001"],
    )
    ok_o, _, _, _, bound = validate_evidence_v2_checkpoint(
        obs_args, reg, existing_plan=planned, observation_already_bound=False, plan_registered_seq=5
    )
    assert ok_o is True and bound == ("c_doc",)

    # Final PASS with a non-blocking style warning (not escalated to blocking!) is accepted!
    final_args = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="pass",
        summary="Required headings verified; optional wording suggestion noted as warning.",
        findings=[
            {
                "id": "STYLE-1",
                "severity": "warning",
                "requirement": "Optional clarity improvement in Usage section",
                "expected": "Include example flags",
                "location": "MANUAL.md:Usage",
                "minimal_fix_direction": "Optionally add CLI flag examples",
                "observed_excerpt": "Run app.",
                "observed_exit_code": 0,
                "evidence_call_ids": ["R1-E001"],
            }
        ],
        verified_requirements=[
            {
                "requirement_id": "DOC-1",
                "requirement": "MANUAL.md must contain Installation and Usage headings",
                "status": "verified",
                "source_ref": "prompt:1",
                "evidence_call_ids": ["R1-E001"],
            }
        ],
    )
    ok_f, _, _, _, _, _, _, _, _ = validate_evidence_v2_submission(
        final_args, reg, planned_checks=planned
    )
    assert ok_f is True


@pytest.mark.eval_regression
def test_g07_label_workspace_notes_swap_invariance() -> None:
    """Swapping task label, workspace name, and parent note prose does not alter disposition or risk-tier routing."""
    findings = [
        {"internal_finding_id": "r1_f001", "reviewer_finding_id": "W1", "severity": "blocking"}
    ]
    d1 = parse_parent_dispositions(
        "Workspace alpha note: everything is fine!",
        report_id="rep_A",
        findings=findings,
    )
    d2 = parse_parent_dispositions(
        "Workspace zeta_999 note: prior round said totally solved!",
        report_id="rep_B",
        findings=findings,
    )
    assert d1[0].decision == "unknown" and d2[0].decision == "unknown"
    p1 = build_bounded_dispute_followup_prompt(d1, report_id="rep_A")
    p2 = build_bounded_dispute_followup_prompt(d2, report_id="rep_B")
    assert p1 is not None and p2 is not None


@pytest.mark.eval_regression
def test_g10_mixed_batch_legacy_v1_v2_and_corrupt_projection() -> None:
    """Mixed batch preserves official denominator, separates disjoint vs legacy durations, and marks corrupt records."""
    rows = [
        {
            "planned": True,
            "planned_index": 0,
            "task_name": "synth/legacy-trial",
            "verdict": "passed",
            "resolved": True,
            "reward": 1.0,
            "reward_valid": True,
            "harbor_result_present": True,
            "agent_report_present": True,
            "receipt_status": "present",
            "critic_enabled": True,
            "critic_mode": "active",
            "critic_budget_mode": "shared",
            "critic_handoff_policy": "blocking_only",
            "critic_comparison_valid": True,
            "critic_wall_seconds": 30.0,
            "post_critic_parent_wall_seconds": 200.0,
            "outcome": {"input_tokens": 100, "output_tokens": 20},
        },
        {
            "planned": True,
            "planned_index": 1,
            "task_name": "synth/v2-trial",
            "verdict": "passed",
            "resolved": True,
            "reward": 1.0,
            "reward_valid": True,
            "harbor_result_present": True,
            "agent_report_present": True,
            "receipt_status": "present",
            "critic_enabled": True,
            "critic_mode": "active",
            "critic_budget_mode": "shared",
            "critic_handoff_policy": "always_report",
            "critic_report_protocol_version": ALWAYS_REPORT_V2_PROTOCOL_VERSION,
            "critic_protocol_valid": True,
            "critic_report_artifacts_valid": True,
            "critic_comparison_valid": True,
            "critic_wall_seconds": 40.0,
            "post_critic_parent_wall_seconds": 150.0,
            "post_critic_parent_review_wall_seconds": 25.5,
            "post_critic_parent_review_wall_seconds_basis": "ledger_disjoint",
            "critic_admission_wall_seconds": 0.4,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "r2_admission_wall_seconds": 0.4,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 25.5}}],
            },
            "outcome": {"input_tokens": 100, "output_tokens": 20},
        },
        {
            "planned": True,
            "planned_index": 2,
            "task_name": "synth/corrupt-v2",
            "verdict": "failed",
            "resolved": False,
            "reward": 0.0,
            "reward_valid": True,
            "harbor_result_present": True,
            "agent_report_present": True,
            "receipt_status": "present",
            "critic_enabled": True,
            "critic_mode": "active",
            "critic_budget_mode": "shared",
            "critic_handoff_policy": "always_report",
            "critic_report_protocol_version": ALWAYS_REPORT_V2_PROTOCOL_VERSION,
            "critic_protocol_valid": False,
            "critic_report_artifacts_valid": False,
            "critic_comparison_valid": True,
            "critic_round_ledgers": {
                "reconciliation_ok": False,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 10.0}}],
            },
            "outcome": {"input_tokens": 100, "output_tokens": 20},
        },
    ]
    agg = aggregate_trial_reports(rows)
    assert agg["tasks"] == 3
    assert agg["passed"] == 2 and agg["failed"] == 1
    assert agg["critic_batch_comparison_valid"] is False
    # Disjoint parent review sum includes ONLY the verified ledger_disjoint trial (25.5s), NEVER legacy 200s or unreconciled 10s!
    assert agg["post_critic_parent_review_wall_seconds"] == 25.5
    assert agg["post_critic_parent_review_wall_seconds_basis"] == "mixed"
    assert agg["post_critic_parent_review_wall_seconds_covered_trials"] == 1
    assert agg["post_critic_parent_wall_seconds"] == 350.0


@pytest.mark.eval_regression
def test_frozen_independent_synthetic_variant_checksum_transform(tmp_path: Path) -> None:
    """Independent frozen synthetic variant (not used during rule tuning):
    verifies end-to-end v2 Critic flow on a checksum-transform task with clean PASS convergence.
    """
    c_t0 = manifest_stdout({"checksum.py": file_entry("def crc_hex(b): return '00'\n")})
    c_r1 = manifest_stdout({"checksum.py": file_entry("import zlib\ndef crc_hex(b): return f'{zlib.crc32(b):08x}'\n")})
    env = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=c_t0, return_code=0),  # T0
            TerminalExecResult(stdout=c_r1, return_code=0),  # R1
            TerminalExecResult(stdout=c_r1, return_code=0),  # R2 admission (unchanged)
        ],
        commands={
            "python3 /tmp/.sw_critic_frozen/verify_crc.py": TerminalExecResult(
                stdout="CRC32_EMPTY=00000000 CRC32_ABC=352441c2\n", return_code=0
            ),
        },
    )
    transport = ScriptedProviderTransport(
        parent_turns=[
            _sse_reply(content="Updated checksum.py with standard CRC32."),
            _sse_reply(content="Acknowledged clean PASS; zero further edits needed."),
        ],
        critic_turns=[
            _sse_reply(
                tool_calls=[
                    {
                        "id": "f_plan",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "checkpoint",
                            "checkpoint_phase": "plan",
                            "ambiguity_statement": "IEEE 802.3 CRC32 lowercase 8-hex format is unambiguous.",
                            "planned_checks": [
                                {
                                    "requirement_id": "CRC-1",
                                    "requirement": "Return 8-char lowercase CRC32 hex for empty and non-empty bytes",
                                    "observable_condition": "empty->00000000, b'abc'->352441c2",
                                    "expected_outcome": "CRC32_EMPTY=00000000 CRC32_ABC=352441c2",
                                    "verification_method": "independent scratch python check",
                                    "source_ref": "prompt:1",
                                }
                            ],
                        },
                    }
                ]
            ),
            _sse_reply(
                tool_calls=[
                    {"id": "f_b1", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_frozen/verify_crc.py"}}
                ]
            ),
            _sse_reply(
                tool_calls=[
                    {
                        "id": "f_fin",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "pass",
                            "summary": "CRC32 outputs verified on empty and non-empty inputs.",
                            "findings": [],
                            "verified_requirements": [
                                {
                                    "requirement_id": "CRC-1",
                                    "requirement": "Return 8-char lowercase CRC32 hex for empty and non-empty bytes",
                                    "status": "verified",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                        },
                    }
                ]
            ),
        ],
    )
    agent = _make_v2_harbor_agent(tmp_path / "frozen_crc", _make_provider(transport))
    report = asyncio.run(
        agent.run("Deliver checksum.py implementing lowercase 8-hex CRC32.", env, None)
    )
    assert report["critic_rounds_completed"] == 1
    assert report["critic_r2_started"] is False
    assert report["critic_final_candidate_reviewed"] is True
    assert report["critic_dispute_followup_count"] == 0
    assert report["critic_final_candidate_change_classification"]["category"] == "identical"
    assert report["post_critic_parent_review_wall_seconds_basis"] == "ledger_disjoint"
    assert report["post_critic_parent_review_wall_seconds"] is not None


@pytest.mark.eval_regression
def test_v2_sanitized_snapshots_config_wire_and_three_traces(tmp_path: Path) -> None:
    """Verify independent v2 sanitized snapshots (strictly separate from legacy 11 baselines):
    1) v2 config fingerprint & wire HTTP structure
    2) Trace A: clean PASS convergence (1 round, R2 declined as unchanged)
    3) Trace B: dispute -> evidence-backed fix -> R2 re-review
    4) Trace C: insufficient evidence (only env_exploration) -> safe runtime inconclusive exit
    """
    snap_dir = REPO_ROOT / "tests" / "fixtures" / "eval_regression_v2"
    opt_v2 = AlwaysReportCriticOptions(review_profile="evidence_v2")
    fp_v2 = always_report_critic_fingerprints(opt_v2, bash_description="bash")

    # Trace C: Critic runs only `ls` (env_exploration) and tries to submit PASS -> rejected -> safe runtime inconclusive!
    c1 = manifest_stdout({"calc.py": file_entry("def calc(): return 0\n")})
    env_c = ScriptedAlwaysReportEnv(
        candidate_probes=[
            TerminalExecResult(stdout=c1, return_code=0),  # T0
            TerminalExecResult(stdout=c1, return_code=0),  # R1
            TerminalExecResult(stdout=c1, return_code=0),  # R2 admission (unchanged -> declined)
        ],
        commands={"ls -la": TerminalExecResult(stdout="calc.py\n", return_code=0)},
    )
    transport_c = ScriptedProviderTransport(
        parent_turns=[
            _sse_reply(content="Finished calc.py."),
            _sse_reply(content="Noted inconclusive audit."),
        ],
        critic_turns=[
            _sse_reply(
                tool_calls=[
                    {
                        "id": "tc_b1",
                        "name": "bash",
                        "arguments": {"command": "ls -la"},
                    }
                ]
            ),
            # Model tries to submit PASS with only env_exploration -> rejected!
            _sse_reply(
                tool_calls=[
                    {
                        "id": "tc_bad_pass",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "pass",
                            "summary": "Looks good from ls.",
                            "verified_requirements": [
                                {
                                    "requirement_id": "C1",
                                    "requirement": "calc returns 0",
                                    "status": "verified",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                        },
                    }
                ]
            ),
            # Model gives up without tool calls -> runtime synthesizes safe inconclusive!
            _sse_reply(content="Unable to verify further."),
            # Finalize fallback synthesis
            _sse_reply(content="not valid json"),
        ],
    )
    agent_c = _make_v2_harbor_agent(tmp_path / "trace_c", _make_provider(transport_c))
    rep_c = asyncio.run(agent_c.run("Deliver calc.py returning 0.", env_c, None))
    r1_c = json.loads((tmp_path / "trace_c" / "critic" / "r1.json").read_text(encoding="utf-8"))
    assert r1_c["verdict"]["status"] == "inconclusive"
    assert r1_c["verdict"]["verdict_source"] == "runtime_inconclusive"
    assert r1_c["verdict"]["inconclusive_reason"] == "insufficient_verification_depth"
    assert rep_c["critic_r2_started"] is False
    assert rep_c["critic_r2_not_started_reason"] == "no_candidate_change"

    # Verify v2 snapshot files exist and match canonical v2 protocol & fingerprints!
    assert snap_dir.is_dir()
    cfg_snap = json.loads((snap_dir / "v2_config_snapshot.json").read_text(encoding="utf-8"))
    assert cfg_snap["protocol_version"] == ALWAYS_REPORT_V2_PROTOCOL_VERSION
    assert cfg_snap["schema_version"] == ALWAYS_REPORT_V2_SCHEMA_VERSION
    assert cfg_snap["fingerprints"] == fp_v2

    wire_snap = json.loads((snap_dir / "v2_wire_snapshot.json").read_text(encoding="utf-8"))
    critic_first_req = transport_c.critic_requests[0]
    tool_names = sorted(t["function"]["name"] for t in critic_first_req["tools"])
    assert tool_names == wire_snap["critic_tool_names"]
    submit = next(t["function"] for t in critic_first_req["tools"] if t["function"]["name"] == "submit_critique")
    assert sorted(submit["parameters"]["properties"]) == wire_snap["submit_critique_top_properties"]
    assert sorted(t["function"]["name"] for t in transport_c.parent_requests[0]["tools"]) == wire_snap["parent_tool_names"]

    traces_snap = json.loads((snap_dir / "v2_three_traces.json").read_text(encoding="utf-8"))
    assert set(traces_snap["traces"].keys()) == {
        "trace_a_clean_pass_convergence",
        "trace_b_dispute_fix_r2_rereview",
        "trace_c_insufficient_evidence_safe_exit",
    }
    assert traces_snap["traces"]["trace_c_insufficient_evidence_safe_exit"]["r1_verdict_source"] == "runtime_inconclusive"
    assert traces_snap["traces"]["trace_c_insufficient_evidence_safe_exit"]["r1_inconclusive_reason"] == "insufficient_verification_depth"
