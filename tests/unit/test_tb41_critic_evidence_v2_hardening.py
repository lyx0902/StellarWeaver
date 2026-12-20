"""Second-round hardening regressions for TB4.1 Evidence-v2 (Codex review fixes P0.1–P2.2).

Covers:
- P0.1: True runtime v1 vs v2 version dispatch (captured executor probe matches frozen v1 script)
- P0.2: Cross-layer protocol/review_profile verification & mixed v1/v2 batch rejection
- P0.3: EvidenceMode, frozen plan semantics/importance/source_ref, no planless PASS, no N/A+extra
        bypass, strict post-plan event_seq ordering, and relevance-gated R2 auto clue unlock
- P0.4: Per-receipt immutable MatchedEvidence across normal, compact, and degraded handoffs
- P0.5: Fail-closed external target authorization & forbidden_paths across ALL audit probe paths
- P1.1: Strict explicit parent receipt binding, post-edit ordering, shown-only tracking, warning dispute
- P1.2: Generic 3D command/execution/evidence classifier (short-circuit, failed read, import, silent pass)
- P1.3: Ruff `--target-version py310` & `py311` syntax verification on ALL generated probe scripts
- P1.4: Language-accurate source change classification (C/C++ `#define`, JS URLs, Rust doctests, doc deliverable)
- P1.5: Strict bidirectional wall-seconds reconciliation & tampered/unmarked ledger rejection
- P1.6: Strict partition of Verified Requirements vs Unresolved/Contradicted/Omitted Risks
- P2.1: Paired end-to-end G07 & G08 metamorphic tests with identical FakeModel logic & independent check
- P2.2: Pre-model-call R1 evidence snapshot separation invariant to first-final length & submit retries
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from stellarweaver.evals import terminal_bench as tb_mod
from stellarweaver.evals.terminal_bench import (
    StellarWeaverHarborAgent,
    aggregate_trial_reports,
    collect_harbor_job_reports,
)
from stellarweaver.runtime.critic import (
    AlwaysReportCriticFinding,
    _build_always_report_post_probe_script,
    _build_always_report_pre_probe_script,
)
from stellarweaver.runtime.critic_always_report import (
    ALWAYS_REPORT_PROTOCOL_VERSION,
    ALWAYS_REPORT_SCHEMA_VERSION,
    ALWAYS_REPORT_V2_PROTOCOL_VERSION,
    ALWAYS_REPORT_V2_SCHEMA_VERSION,
    build_candidate_manifest_probe_script_v1,
    build_candidate_manifest_probe_script_v2,
    classify_candidate_scope,
    extract_task_candidate_scope,
    freeze_target_plan_and_scope,
    parse_candidate_manifest_output,
)
from stellarweaver.runtime.critic_evidence_v2 import (
    CriticReceiptRegistry,
    EvidenceV2SubmitCritiqueArgs,
    RequirementCheckPlanItem,
    assess_receipt_evidence_v2,
    build_bounded_dispute_followup_prompt,
    classify_candidate_change,
    compute_static_file_signature,
    determine_r2_risk_tier,
    format_evidence_v2_handoff,
    parse_parent_dispositions,
    receipt_matches_planned_check,
    validate_evidence_v2_checkpoint,
    validate_evidence_v2_submission,
)
from stellarweaver.tools.terminal import TerminalExecResult
from tests.unit.test_tb41_critic_always_report import (
    ScriptedAlwaysReportEnv,
    file_entry,
)
from tests.unit.test_tb41_critic_always_report import (
    make_candidate_probe_stdout as manifest_stdout,
)
from tests.unit.test_tb41_critic_evidence_v2 import (
    ScriptedProviderTransport,
    _bash_result,
    _make_provider,
    _make_v2_harbor_agent,
    _sse_reply,
)

RUFF_EXE = shutil.which("ruff", path=str(Path(sys.executable).parent)) or shutil.which("ruff")


# ---------------------------------------------------------------------------
# P0.1: v1 Runtime Probe & Scope Isolation (Zero Behavior Drift)
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p01_v1_runtime_probe_and_scope_strictly_match_legacy_head(tmp_path: Path) -> None:
    """always_report_v1 (omitted review_profile) MUST send frozen v1 probe & keep v1 scope semantics."""
    prompt = "Fix the bug in the installed package helper module and deliver app.py."
    c_manifest = manifest_stdout({"app.py": file_entry("def run(): return 1\n")})
    parsed_m = parse_candidate_manifest_output(c_manifest, return_code=0)

    # 1) Scope parsing & classification: v1 default stays determined; v2 marks unlocated installed target ambiguous!
    s_v1 = extract_task_candidate_scope(prompt)
    cls_v1 = classify_candidate_scope(None, parsed_m, s_v1)
    assert cls_v1.candidate_scope_status == "determined"
    assert s_v1.unlocated_installed_targets == ()

    s_v2, _plan_v2 = freeze_target_plan_and_scope(prompt, review_profile="evidence_v2")
    cls_v2 = classify_candidate_scope(None, parsed_m, s_v2, review_profile="evidence_v2")
    assert cls_v2.candidate_scope_status == "ambiguous"
    assert cls_v2.candidate_scope_reason == "unlocated_installed_target"

    # 2) Capture ACTUAL probe script sent to executor during real v1 Harbor agent run!
    captured_probes: list[str] = []

    class RecordingEnv(ScriptedAlwaysReportEnv):
        async def exec(self, command: str, timeout_sec: int | None = None) -> TerminalExecResult:
            if "__SW_CANDIDATE_MANIFEST_JSON__" in command:
                captured_probes.append(command)
            return await super().exec(command, timeout_sec=timeout_sec)

    env = RecordingEnv(
        candidate_probes=[
            TerminalExecResult(stdout=c_manifest, return_code=0),  # T0
            TerminalExecResult(stdout=c_manifest, return_code=0),  # R1
            TerminalExecResult(stdout=c_manifest, return_code=0),  # R2 admission
        ],
        commands={"python3 -c 'print(1)'": TerminalExecResult(stdout="1\n", return_code=0)},
    )
    transport = ScriptedProviderTransport(
        parent_turns=[_sse_reply(content="Done."), _sse_reply(content="Confirmed.")],
        critic_turns=[
            _sse_reply(
                tool_calls=[{"id": "b1", "name": "bash", "arguments": {"command": "python3 -c 'print(1)'"}}]
            ),
            _sse_reply(
                tool_calls=[
                    {
                        "id": "f1",
                        "name": "submit_critique",
                        "arguments": {
                            "status": "pass",
                            "summary": "Verified.",
                            "findings": [],
                            "verified_requirements": [
                                {"requirement": "app runs", "evidence_call_ids": ["b1"]}
                            ],
                        },
                    }
                ]
            ),
        ],
    )
    agent_v1 = StellarWeaverHarborAgent(
        logs_dir=tmp_path / "v1_run",
        model_name="deepseek/deepseek-flash",
        provider=_make_provider(transport),
        fresh_context_critic=True,
        fresh_context_critic_mode="active",
        fresh_context_critic_budget_mode="shared",
        fresh_context_critic_handoff_policy="always_report",
        fresh_context_critic_max_rounds=2,
        fresh_context_critic_require_candidate_change=True,
        fresh_context_critic_source_isolation="provenance",
        fresh_context_critic_independent_verification=True,
    )
    rep = asyncio.run(agent_v1.run(prompt, env, None))
    assert rep["critic_report_protocol_version"] == ALWAYS_REPORT_PROTOCOL_VERSION
    assert "review_profile" not in rep["critic_always_report_options"]
    assert len(captured_probes) >= 2
    expected_v1_script = build_candidate_manifest_probe_script_v1(
        explicit_paths=s_v1.explicit_paths,
        explicit_basenames=s_v1.explicit_basenames,
        extra_target_paths=s_v1.explicit_external_paths,
    )
    # Actual probe sent by v1 MUST match frozen v1 script byte-for-byte!
    for sent in captured_probes:
        assert sent == expected_v1_script


# ---------------------------------------------------------------------------
# P0.2: Cross-Layer review_profile & Protocol Identity + Mixed Batch Guard
# ---------------------------------------------------------------------------


def _write_complete_trial(
    job_dir: Path,
    folder: str,
    task_name: str,
    *,
    lock_profile: str | None = None,
    result_profile: str | None = None,
    manifest_proto: str = ALWAYS_REPORT_PROTOCOL_VERSION,
    manifest_profile: str | None = None,
    report_proto: str = ALWAYS_REPORT_PROTOCOL_VERSION,
    report_profile: str | None = None,
    index_proto: str | None = None,
    r1_schema: str | None = None,
    reward: float = 1.0,
) -> dict[str, Any]:
    tdir = job_dir / folder
    agent_dir = tdir / "agent"
    critic_dir = agent_dir / "critic"
    critic_dir.mkdir(parents=True)

    cfg_sha = "b" * 64
    sess_id = f"sess_{folder}"
    eff_r1_schema = r1_schema or (
        ALWAYS_REPORT_V2_SCHEMA_VERSION
        if report_proto == ALWAYS_REPORT_V2_PROTOCOL_VERSION
        else ALWAYS_REPORT_SCHEMA_VERSION
    )
    eff_idx_proto = index_proto or report_proto
    eff_idx_schema = (
        ALWAYS_REPORT_V2_SCHEMA_VERSION
        if eff_idx_proto == ALWAYS_REPORT_V2_PROTOCOL_VERSION
        else ALWAYS_REPORT_SCHEMA_VERSION
    )

    r1_obj = {
        "schema_version": eff_r1_schema,
        "protocol_version": report_proto,
        "identity": {
            "session_id": sess_id,
            "critic_id": f"cid_{folder}",
            "report_id": f"rep_{folder}_1",
            "round": 1,
            "config_sha256": cfg_sha,
            "candidate_sha256": "c" * 64,
        },
        "verdict": {"status": "pass"},
    }
    r1_bytes = (json.dumps(r1_obj, sort_keys=True) + "\n").encode("utf-8")
    (critic_dir / "r1.json").write_bytes(r1_bytes)
    r1_sha = hashlib.sha256(r1_bytes).hexdigest()

    idx_opts: dict[str, Any] = {
        "require_candidate_change": True,
        "source_isolation": "provenance",
        "independent_verification": True,
    }
    if report_profile is not None:
        idx_opts["review_profile"] = report_profile
    idx_obj = {
        "schema_version": eff_idx_schema,
        "protocol_version": eff_idx_proto,
        "session_id": sess_id,
        "config_sha256": cfg_sha,
        "options": idx_opts,
        "reports": [
            {
                "round": 1,
                "critic_id": f"cid_{folder}",
                "report_id": f"rep_{folder}_1",
                "relpath": "critic/r1.json",
                "sha256": r1_sha,
                "candidate_sha256": "c" * 64,
            }
        ],
    }
    idx_bytes = (json.dumps(idx_obj, sort_keys=True) + "\n").encode("utf-8")
    (critic_dir / "index.json").write_bytes(idx_bytes)
    idx_sha = hashlib.sha256(idx_bytes).hexdigest()

    def _ar_kwargs(prof: str | None) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
            "fresh_context_critic_max_rounds": 2,
            "fresh_context_critic_require_candidate_change": True,
            "fresh_context_critic_source_isolation": "provenance",
            "fresh_context_critic_independent_verification": True,
        }
        if prof is not None:
            kw["fresh_context_critic_review_profile"] = prof
        return kw

    lock_entry = {
        "task": {"name": task_name},
        "agent": {
            "name": "stellarweaver.evals.terminal_bench:StellarWeaverHarborAgent",
            "model_name": "deepseek/deepseek-flash",
            "kwargs": _ar_kwargs(lock_profile),
        },
    }
    (tdir / "lock.json").write_text(json.dumps(lock_entry), encoding="utf-8")

    result_obj = {
        "id": folder,
        "task_name": task_name,
        "config": {
            "task": {"name": task_name},
            "agent": {
                "name": "stellarweaver.evals.terminal_bench:StellarWeaverHarborAgent",
                "model_name": "deepseek/deepseek-flash",
                "kwargs": _ar_kwargs(result_profile),
            },
        },
        "verifier_result": {"rewards": {"reward": reward}},
    }
    (tdir / "result.json").write_text(json.dumps(result_obj), encoding="utf-8")

    man_opts: dict[str, Any] = {
        "require_candidate_change": True,
        "source_isolation": "provenance",
        "independent_verification": True,
    }
    if manifest_profile is not None:
        man_opts["review_profile"] = manifest_profile
    manifest_obj = {
        "session_id": sess_id,
        "config_sha256": cfg_sha,
        "fresh_context_critic_protocol_version": manifest_proto,
        "fresh_context_critic_always_report_options": man_opts,
        "harness": {
            "fresh_context_critic": True,
            "fresh_context_critic_mode": "active",
            "fresh_context_critic_budget_mode": "shared",
            "fresh_context_critic_handoff_policy": "always_report",
            "fresh_context_critic_max_rounds": 2,
        },
    }
    (agent_dir / "manifest.json").write_text(json.dumps(manifest_obj), encoding="utf-8")

    rep_opts: dict[str, Any] = {
        "require_candidate_change": True,
        "source_isolation": "provenance",
        "independent_verification": True,
    }
    if report_profile is not None:
        rep_opts["review_profile"] = report_profile
    trial_rep = {
        "session_id": sess_id,
        "config_sha256": cfg_sha,
        "usage_accounting_version": 2,
        "wall_seconds": 30.0,
        "critic_enabled": True,
        "critic_mode": "active",
        "critic_budget_mode": "shared",
        "critic_handoff_policy": "always_report",
        "critic_max_rounds": 2,
        "critic_run_state": "completed",
        "critic_rounds": 1,
        "critic_rounds_completed": 1,
        "critic_comparison_valid": True,
        "critic_workspace_audit_status": "unchanged",
        "critic_cleanup_ok": True,
        "critic_report_protocol_version": report_proto,
        "critic_always_report_options": rep_opts,
        "critic_report_persistence_ok": True,
        "critic_report_files": [
            {
                "round": 1,
                "critic_id": f"cid_{folder}",
                "report_id": f"rep_{folder}_1",
                "relpath": "critic/r1.json",
                "sha256": r1_sha,
                "candidate_sha256": "c" * 64,
                "persistence_ok": True,
            }
        ],
        "critic_index_relpath": "critic/index.json",
        "critic_index_sha256": idx_sha,
        "critic_round_ledgers": {
            "reconciliation_ok": True,
            "wall_seconds_reconciliation_ok": True,
            "total_trial_wall_seconds": 30.0,
            "rounds": [{"round": 1, "critic": {"wall_seconds": 10.0}, "post_handoff_parent": {"wall_seconds": 5.0}}],
        },
    }
    (agent_dir / "trial-report.json").write_text(json.dumps(trial_rep), encoding="utf-8")
    return lock_entry


@pytest.mark.eval_regression
def test_p02_cross_layer_profile_and_mixed_batch_verification(tmp_path: Path) -> None:
    """Bidirectional lock/report mismatch, invalid profile, and mixed v1+v2 batch MUST invalidate comparison while preserving reward."""
    # 1) v2 planned in lock & result, but actual artifacts are v1 -> mismatch & comparison invalid, reward intact!
    j1 = tmp_path / "job_v2_lock_v1_rep"
    j1.mkdir()
    e1 = _write_complete_trial(
        j1,
        "t1",
        "synth/task-a",
        lock_profile="evidence_v2",
        result_profile="evidence_v2",
        manifest_proto=ALWAYS_REPORT_PROTOCOL_VERSION,
        manifest_profile=None,
        report_proto=ALWAYS_REPORT_PROTOCOL_VERSION,
        report_profile=None,
        reward=1.0,
    )
    (j1 / "lock.json").write_text(json.dumps({"trials": [e1]}), encoding="utf-8")
    reps1 = collect_harbor_job_reports(j1)
    summ1 = aggregate_trial_reports(reps1)
    assert reps1[0]["critic_config_mismatch"] is True
    assert reps1[0]["critic_protocol_valid"] is False
    assert summ1["critic_batch_comparison_valid"] is False
    assert summ1["resolved"] == 1  # Official reward preserved!

    # 2) v1 planned in lock, but actual artifacts are v2 -> mismatch!
    j2 = tmp_path / "job_v1_lock_v2_rep"
    j2.mkdir()
    e2 = _write_complete_trial(
        j2,
        "t1",
        "synth/task-b",
        lock_profile=None,
        result_profile=None,
        manifest_proto=ALWAYS_REPORT_V2_PROTOCOL_VERSION,
        manifest_profile="evidence_v2",
        report_proto=ALWAYS_REPORT_V2_PROTOCOL_VERSION,
        report_profile="evidence_v2",
    )
    (j2 / "lock.json").write_text(json.dumps({"trials": [e2]}), encoding="utf-8")
    reps2 = collect_harbor_job_reports(j2)
    assert reps2[0]["critic_config_mismatch"] is True
    assert reps2[0]["critic_protocol_valid"] is False

    # 3) Unknown review_profile (`"standard"` is NOT a valid v2/v1 value!) -> rejected!
    j3 = tmp_path / "job_invalid_profile"
    j3.mkdir()
    e3 = _write_complete_trial(
        j3,
        "t1",
        "synth/task-c",
        lock_profile="standard",
        result_profile="standard",
    )
    (j3 / "lock.json").write_text(json.dumps({"trials": [e3]}), encoding="utf-8")
    reps3 = collect_harbor_job_reports(j3)
    assert reps3[0]["critic_config_mismatch"] is True
    assert reps3[0]["critic_protocol_valid"] is False

    # 4) Mixed heterogeneous batch (1 valid v1 + 1 valid v2 in the same job) -> batch comparison INVALID, rewards preserved!
    j4 = tmp_path / "job_mixed_v1_v2"
    j4.mkdir()
    ev1 = _write_complete_trial(
        j4,
        "tv1",
        "synth/task-v1",
        lock_profile=None,
        result_profile=None,
        manifest_proto=ALWAYS_REPORT_PROTOCOL_VERSION,
        manifest_profile=None,
        report_proto=ALWAYS_REPORT_PROTOCOL_VERSION,
        report_profile=None,
        reward=1.0,
    )
    ev2 = _write_complete_trial(
        j4,
        "tv2",
        "synth/task-v2",
        lock_profile="evidence_v2",
        result_profile="evidence_v2",
        manifest_proto=ALWAYS_REPORT_V2_PROTOCOL_VERSION,
        manifest_profile="evidence_v2",
        report_proto=ALWAYS_REPORT_V2_PROTOCOL_VERSION,
        report_profile="evidence_v2",
        reward=1.0,
    )
    (j4 / "lock.json").write_text(json.dumps({"trials": [ev1, ev2]}), encoding="utf-8")
    reps4 = collect_harbor_job_reports(j4)
    summ4 = aggregate_trial_reports(reps4)
    assert all(r["critic_protocol_valid"] is True for r in reps4)
    assert summ4["critic_batch_comparison_valid"] is False
    assert summ4["resolved"] == 2 and summ4["tasks"] == 2


# ---------------------------------------------------------------------------
# P0.3: Plan Bypass, Downgrade, Semantic Swap, N/A+Extra, Pre-Plan Observation
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p03_plan_bypass_downgrade_semantic_swap_and_preplan_observation_blocked() -> None:
    """All 6 Codex P0.3 bypass paths MUST be rejected by v2 validator."""
    reg = CriticReceiptRegistry(round_index=1, session_id="p03")
    r_pre = _bash_result("c_pre", "python3 /tmp/.sw_critic/t.py", stdout="OK\n", exit_code=0)
    reg.register(r_pre, operation_id="op_pre", event_seq=3)
    r_cat = _bash_result("c_cat", "cat notes.txt", stdout="hello\n", exit_code=0)
    reg.register(r_cat, operation_id="op_cat", event_seq=10)
    r_unrel = _bash_result("c_unrel", "python3 -c 'print(1+1)'", stdout="2\n", exit_code=0)
    reg.register(r_unrel, operation_id="op_unrel", event_seq=12)
    r_rel = _bash_result(
        "c_rel", "python3 /tmp/.sw_critic/edge_check.py", stdout="boundary inputs OK\n", exit_code=0
    )
    reg.register(r_rel, operation_id="op_rel", event_seq=15)

    # 1) Planless PASS with empty verified_requirements -> REJECTED!
    ok1, _, err1, *_ = validate_evidence_v2_submission(
        EvidenceV2SubmitCritiqueArgs(
            action="final", status="pass", summary="ok", verified_requirements=[]
        ),
        reg,
        planned_checks=(),
    )
    assert ok1 is False and "missing_independent_plan" in err1

    planned = (
        RequirementCheckPlanItem(
            requirement_id="R1",
            importance="critical",
            evidence_mode="behavioral",
            source_ref="prompt:1",
            requirement="Verify boundary behavior under edge inputs",
            observable_condition="edge inputs return valid result",
            expected_outcome="boundary inputs OK",
            verification_method="run independent boundary script",
        ),
    )

    # 2) Downgrading planned critical -> minor + unresolved -> REJECTED!
    ok2, _, err2, *_ = validate_evidence_v2_submission(
        EvidenceV2SubmitCritiqueArgs(
            action="final",
            status="pass",
            summary="downgraded",
            verified_requirements=[
                {
                    "requirement_id": "R1",
                    "requirement": "Verify boundary behavior under edge inputs",
                    "importance": "minor",
                    "status": "unresolved",
                    "reason": "skipped",
                    "source_ref": "prompt:1",
                }
            ],
        ),
        reg,
        planned_checks=planned,
    )
    assert ok2 is False and "downgrade" in err2.lower()

    # 3) Semantic swap (`Verify boundary behavior under edge inputs` -> `Verify file exists`) -> REJECTED!
    ok3, _, err3, *_ = validate_evidence_v2_submission(
        EvidenceV2SubmitCritiqueArgs(
            action="final",
            status="pass",
            summary="swapped",
            verified_requirements=[
                {
                    "requirement_id": "R1",
                    "requirement": "Verify file exists",
                    "importance": "critical",
                    "status": "verified",
                    "source_ref": "prompt:1",
                    "evidence_call_ids": ["R1-E004"],
                }
            ],
        ),
        reg,
        planned_checks=planned,
    )
    assert ok3 is False and "diverged" in err3.lower()

    # 4) Mark all planned R1 as not_applicable + add trivial extra R2=verified -> REJECTED!
    ok4, _, err4, *_ = validate_evidence_v2_submission(
        EvidenceV2SubmitCritiqueArgs(
            action="final",
            status="pass",
            summary="all na plus extra",
            verified_requirements=[
                {
                    "requirement_id": "R1",
                    "requirement": "Verify boundary behavior under edge inputs",
                    "importance": "critical",
                    "status": "not_applicable",
                    "reason": "claiming na",
                    "source_ref": "prompt:1",
                    "evidence_call_ids": ["R1-E004"],
                },
                {
                    "requirement_id": "R2",
                    "requirement": "Extra trivial check",
                    "importance": "minor",
                    "status": "verified",
                    "source_ref": "prompt:2",
                    "evidence_call_ids": ["R1-E004"],
                },
            ],
        ),
        reg,
        planned_checks=planned,
    )
    assert ok4 is False and "missing_planned_verification" in err4

    # 5) Behavioral planned check cannot be satisfied by `cat notes.txt` (even if mislabelled documentation)!
    mislabelled_plan = (
        RequirementCheckPlanItem(
            requirement_id="R1",
            importance="critical",
            evidence_mode="documentation",
            source_ref="prompt:1",
            requirement="Run edge test script and check runtime exit code",
            observable_condition="exit code 0",
            expected_outcome="0",
            verification_method="execute pytest test",
        ),
    )
    ok5, _, err5, *_ = validate_evidence_v2_submission(
        EvidenceV2SubmitCritiqueArgs(
            action="final",
            status="pass",
            summary="cat only",
            verified_requirements=[
                {
                    "requirement_id": "R1",
                    "requirement": "Run edge test script and check runtime exit code",
                    "importance": "critical",
                    "status": "verified",
                    "source_ref": "prompt:1",
                    "evidence_call_ids": ["R1-E002"],
                }
            ],
        ),
        reg,
        planned_checks=mislabelled_plan,
    )
    assert ok5 is False and "behavioral" in err5.lower()

    # 6) Pre-plan receipt (`event_seq=3 <= plan_registered_seq=5`) rejected in observation checkpoint!
    ok6, _, err6, _, _ = validate_evidence_v2_checkpoint(
        EvidenceV2SubmitCritiqueArgs(
            action="checkpoint",
            checkpoint_phase="observation",
            observation_requirement_id="R1",
            observation_evidence_ids=["R1-E001"],
        ),
        reg,
        existing_plan=planned,
        observation_already_bound=False,
        plan_registered_seq=5,
    )
    assert ok6 is False and "before" in err6.lower()

    # 7) Unrelated post-plan bash (`1+1`) does NOT trigger auto R2 unlock; relevant check DOES!
    e_unrel = reg.get_by_call_id("c_unrel")
    e_rel = reg.get_by_call_id("c_rel")
    assert e_unrel is not None and e_rel is not None
    assert receipt_matches_planned_check(e_unrel, planned, plan_registered_seq=5) is False
    assert receipt_matches_planned_check(e_rel, planned, plan_registered_seq=5) is True
    # A repeated call ID must not give an old receipt a fresh timestamp.
    reg.set_event_seq("c_pre", 100)
    for alias, expected in (("R1-E001", False), ("R1-E003", False), ("R1-E004", True)):
        observation = EvidenceV2SubmitCritiqueArgs(
            action="checkpoint", checkpoint_phase="observation",
            observation_requirement_id="R1", observation_evidence_ids=[alias],
        )
        accepted, *_ = validate_evidence_v2_checkpoint(
            observation, reg, existing_plan=planned, observation_already_bound=False,
            plan_registered_seq=5,
        )
        assert accepted is expected
        final = EvidenceV2SubmitCritiqueArgs(
            status="pass", summary="boundary checked", verified_requirements=[{
                "requirement_id": "R1", "requirement": planned[0].requirement,
                "source_ref": "prompt:1", "evidence_call_ids": [alias],
            }],
        )
        accepted, *_ = validate_evidence_v2_submission(
            final, reg, planned_checks=planned, plan_registered_seq=5,
        )
        assert accepted is expected
    final.verified_requirements[0].requirement = planned[0].requirement + " except negative values"
    assert not validate_evidence_v2_submission(final, reg, planned_checks=planned, plan_registered_seq=5)[0]


# ---------------------------------------------------------------------------
# P0.4: Multi-Receipt Line-Range Per-Receipt MatchedEvidence (Zero Splicing)
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p04_multi_receipt_line_range_per_receipt_matched_evidence_no_splicing() -> None:
    """Two receipts with different line 1 outputs MUST render their OWN excerpts (NEVER copy R1-E001 onto R1-E002)."""
    reg = CriticReceiptRegistry(round_index=1, session_id="p04")
    r1 = _bash_result("c1", "python3 /tmp/.sw_critic/a.py", stdout="result A\nline2A\n", exit_code=1)
    r2 = _bash_result("c2", "python3 /tmp/.sw_critic/b.py", stdout="result B\nline2B\n", exit_code=1)
    reg.register(r1, operation_id="op1", event_seq=2)
    reg.register(r2, operation_id="op2", event_seq=4)

    args = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="fail",
        summary="Both probes failed on line 1.",
        findings=[
            {
                "id": "M1",
                "severity": "blocking",
                "requirement": "Both outputs must match spec",
                "expected": "result OK",
                "location": "app.py:1",
                "minimal_fix_direction": "Fix both branches",
                "evidence_line_range": "1",
                "observed_exit_code": 1,
                "evidence_call_ids": ["R1-E001", "R1-E002"],
            }
        ],
    )
    ok, _, detail, usable, matched_cids, matched_evs, *_ = validate_evidence_v2_submission(args, reg)
    assert ok is True, detail
    evs = matched_evs["M1"]
    assert len(evs) == 2
    assert evs[0].alias == "R1-E001" and evs[0].excerpt == "result A"
    assert evs[1].alias == "R1-E002" and evs[1].excerpt == "result B"

    finding = AlwaysReportCriticFinding(
        id="M1",
        severity="blocking",
        requirement="Both outputs must match spec",
        expected="result OK",
        observed_excerpt=evs[0].excerpt,
        observed_exit_code=1,
        location="app.py:1",
        minimal_fix_direction="Fix both branches",
        evidence_call_ids=matched_cids["M1"],
        internal_id="r1_f001",
        reviewer_id="M1",
        matched_evidences=evs,
    )
    handoff = format_evidence_v2_handoff(
        round_index=1,
        report_id="rep_p04",
        status="fail",
        summary="Both probes failed.",
        inconclusive_reason=None,
        candidate_sha256="a" * 64,
        provenance_status="complete",
        blocking_items=((finding, matched_cids["M1"]),),
        warning_items=(),
        usable_receipts=usable,
        alias_lookup={"c1": "R1-E001", "c2": "R1-E002"},
        finding_matched_evidences={"r1_f001": evs},
    )
    assert "receipt [R1-E001] lines=1 exit_code=1" in handoff.text
    assert "excerpt: result A" in handoff.text
    assert "receipt [R1-E002] lines=1 exit_code=1" in handoff.text
    assert "excerpt: result B" in handoff.text
    # Ensure R1-E002 line does NOT carry result A!
    for line in handoff.text.splitlines():
        if "receipt [R1-E002]" in line:
            assert "result B" in line and "result A" not in line


# ---------------------------------------------------------------------------
# P0.5: Fail-Closed External Targets & Forbidden Paths Across ALL Audit Probes
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p05_fail_closed_external_targets_and_forbidden_audit_probes(tmp_path: Path) -> None:
    """1) Empty allowed_external_roots denies external task paths; 2) Pre & post audit probes NEVER touch forbidden_paths."""
    prompt = "Write output to /opt/exports/report.json. Never access secret_zone/."
    scope, plan = freeze_target_plan_and_scope(prompt, review_profile="evidence_v2")
    assert plan is not None
    assert plan.authorized_external_targets == ()
    assert any("no_trusted_external_roots" in r for r in plan.rejected_targets)
    assert "/opt/exports/report.json" in scope.untrusted_external_targets
    m = parse_candidate_manifest_output(manifest_stdout({"a.py": file_entry("x=1\n")}), return_code=0)
    cls = classify_candidate_scope(None, m, scope, review_profile="evidence_v2")
    assert cls.candidate_scope_status == "ambiguous"
    assert cls.candidate_scope_reason == "unauthorized_external_target"

    # Real temp-dir access logger on pre-probe AND post-probe with `extra_targets=()` and `forbidden_paths=("secret_zone",)`!
    ws = tmp_path / "ws_audit"
    (ws / "secret_zone").mkdir(parents=True)
    (ws / "secret_zone" / "vault.txt").write_text("TOP_SECRET", encoding="utf-8")
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    pre_script = _build_always_report_pre_probe_script(
        extra_targets=(),
        forbidden_paths=("secret_zone",),
        review_profile="evidence_v2",
    )
    post_script = _build_always_report_post_probe_script(
        roots=[ws.as_posix()],
        summary_roots=[],
        extra_targets=(),
        forbidden_paths=("secret_zone",),
        review_profile="evidence_v2",
    )
    assert "secret_zone" in pre_script and "secret_zone" in post_script

    for label, sc, marker in (
        ("pre", pre_script, "__SW_PROBE__"),
        ("post", post_script, "__SW_POST__"),
    ):
        body = sc.split(f"<<'{marker}'\n", 1)[1].rsplit(f"\n{marker}", 1)[0]
        log_path = tmp_path / f"audit_access_{label}.txt"
        instrumented = (
            "import builtins as _b, os as _o\n"
            f"_LF = _b.open({log_path.as_posix()!r}, 'w', encoding='utf-8')\n"
            "_ro = _b.open; _rl = _o.listdir; _rs = _o.scandir\n"
            "def _to(p, *a, **k): _LF.write(f'open:{p}\\n'); return _ro(p, *a, **k)\n"
            "def _tl(p='.'): _LF.write(f'listdir:{p}\\n'); return _rl(p)\n"
            "def _ts(p='.'): _LF.write(f'scandir:{p}\\n'); return _rs(p)\n"
            "_b.open = _to; _o.listdir = _tl; _o.scandir = _ts\n"
            + body
            + "\n_LF.close()\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", instrumented],
            cwd=str(ws),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        logged = log_path.read_text(encoding="utf-8")
        assert "vault.txt" not in logged
        assert "secret_zone" not in logged
        assert "vault.txt" not in proc.stdout


# ---------------------------------------------------------------------------
# P1.1: Strict Explicit Parent Receipt Binding, Post-Edit Order, Shown-Only
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p11_strict_parent_receipt_binding_post_edit_order_and_shown_only() -> None:
    """No keyword auto-attribution; post-edit order enforced; unshown findings never blamed on parent."""
    findings = [
        {"internal_finding_id": "r1_f001", "reviewer_finding_id": "A", "severity": "blocking"},
        {"internal_finding_id": "r1_f002", "reviewer_finding_id": "B", "severity": "warning"},
        {"internal_finding_id": "r1_f003", "reviewer_finding_id": "C", "severity": "blocking"},
    ]
    r_pre_test = _bash_result("p_pre", "pytest tests/test_core.py", stdout="1 passed\n", exit_code=0)
    r_edit = _bash_result("p_edit", "sed -i 's/1/2/' core.py", stdout="", exit_code=0)
    r_post_test = _bash_result("p_post", "pytest tests/test_core.py", stdout="2 passed\n", exit_code=0)
    r_disproof_nz = _bash_result(
        "p_nz", "python3 -c 'import core; core.bad()'", stdout="ValueError: rejected as specified\n", exit_code=1
    )

    # 1) Without explicit `receipt=...`, running pytest does NOT auto-verify multiple findings!
    d_no_cite = parse_parent_dispositions(
        "[r1_f001] decision=accepted_and_fixed | evidence=fixed core\n"
        "[r1_f002] decision=accepted_and_fixed | evidence=fixed core",
        report_id="rep1",
        findings=findings,
        post_handoff_tool_results=[r_edit, r_post_test],
        shown_finding_ids=["r1_f001", "r1_f002"],
    )
    assert d_no_cite[0].verification_status == "unverified"
    assert d_no_cite[0].limitation == "missing_explicit_parent_receipt_citation"
    assert d_no_cite[1].verification_status == "unverified"
    assert all(not d.post_handoff_tool_call_ids for d in d_no_cite)
    # Finding r1_f003 was NOT shown -> not blamed on parent!
    assert d_no_cite[2].shown_to_parent is False
    assert d_no_cite[2].verification_status == "not_applicable"
    assert build_bounded_dispute_followup_prompt(d_no_cite, report_id="rep1") is None or (
        "r1_f003" not in (build_bounded_dispute_followup_prompt(d_no_cite, report_id="rep1") or "")
    )

    # 2) Citing pre-edit test (`p_pre`) after an edit (`p_edit`) -> REJECTED as pre-edit!
    d_pre_edit = parse_parent_dispositions(
        "[r1_f001] decision=accepted_and_fixed | receipt=p_pre | evidence=ran before edit",
        report_id="rep1",
        findings=[findings[0]],
        post_handoff_tool_results=[r_pre_test, r_edit],
        shown_finding_ids=["r1_f001"],
    )
    assert d_pre_edit[0].verification_status == "unverified"
    assert d_pre_edit[0].limitation == "cited_verification_precedes_last_edit"
    assert build_bounded_dispute_followup_prompt(d_pre_edit, report_id="rep1") is not None

    # 3) Explicit post-edit `receipt=p_post` -> verified; non-zero disproof `receipt=p_nz` -> verified!
    d_ok = parse_parent_dispositions(
        "[r1_f001] decision=accepted_and_fixed | receipt=p_post | evidence=2 passed after edit\n"
        "[r1_f002] decision=disproved_with_evidence | receipt=p_nz | evidence=raises ValueError per spec",
        report_id="rep1",
        findings=findings[:2],
        post_handoff_tool_results=[r_edit, r_post_test, r_disproof_nz],
        candidate_change_category="source_or_behavior_possible",
        shown_finding_ids=["r1_f001", "r1_f002"],
    )
    assert d_ok[0].verification_status == "verified" and d_ok[0].parent_receipt_id == "p_post"
    assert d_ok[1].verification_status == "verified" and d_ok[1].parent_receipt_exit_code == 1
    for category in (None, "unknown", "identical", "auxiliary_only"):
        unconfirmed = parse_parent_dispositions(
            "[r1_f001] decision=accepted_and_fixed | receipt=p_post | evidence=ok",
            report_id="rep1", findings=findings[:1],
            post_handoff_tool_results=[r_post_test], candidate_change_category=category,
        )
        assert unconfirmed[0].verification_status == "unverified"

    # 4) Warning `disputed_reproduced` without verification -> triggers bounded dispute follow-up!
    d_warn = parse_parent_dispositions(
        "[r1_f002] decision=disputed_reproduced | evidence=ambiguous behavior",
        report_id="rep1",
        findings=[findings[1]],
        post_handoff_tool_results=[],
        shown_finding_ids=["r1_f002"],
    )
    assert build_bounded_dispute_followup_prompt(d_warn, report_id="rep1") is not None


# ---------------------------------------------------------------------------
# P1.2: Generic Compound Commands, Failed Reads, Import Faults, Silent Pass
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p12_compound_commands_failed_read_import_error_and_silent_pass() -> None:
    a_short = assess_receipt_evidence_v2(
        _bash_result("c1", "false && pytest -q", stdout="", exit_code=1)
    )
    assert a_short.execution_outcome == "not_executed"
    assert a_short.evidence_strength == "env_exploration"

    a_cat = assess_receipt_evidence_v2(
        _bash_result("c2", "cat missing.txt", stderr="cat: missing.txt: No such file or directory", exit_code=1)
    )
    assert a_cat.execution_outcome == "environment_fault"
    assert a_cat.evidence_strength == "env_exploration"

    a_env_imp = assess_receipt_evidence_v2(
        _bash_result(
            "c3",
            "python3 -c 'import totally_missing_pkg'",
            stderr="ModuleNotFoundError: No module named 'totally_missing_pkg'",
            exit_code=1,
        )
    )
    assert a_env_imp.execution_outcome == "environment_fault"
    assert a_env_imp.evidence_strength == "env_exploration"

    # Candidate module import failure inside /app traceback IS a valid functional counterexample!
    a_cand_imp = assess_receipt_evidence_v2(
        _bash_result(
            "c4",
            "python3 /tmp/.sw_critic/check.py",
            stderr='Traceback (most recent call last):\n  File "/app/service.py", line 3, in <module>\nModuleNotFoundError: No module named \'broken_helper\'',
            exit_code=1,
        )
    )
    assert a_cand_imp.execution_outcome == "assertion_or_counterexample"
    assert a_cand_imp.evidence_strength == "independent_verification"

    # Silent passing test (exit 0, empty stdout) remains valid behavioral verification!
    a_silent = assess_receipt_evidence_v2(_bash_result("c5", "pytest -q", stdout="", exit_code=0))
    assert a_silent.execution_outcome == "ok"
    assert a_silent.evidence_strength == "behavioral_verification"
    for cmd in ("pytest || true", "pytest ; echo done", "pytest | tail -1"):
        masked = assess_receipt_evidence_v2(_bash_result("masked", cmd, stdout="1 failed", exit_code=0))
        assert masked.execution_outcome == "assertion_or_counterexample"
        silent = assess_receipt_evidence_v2(_bash_result("silent", cmd, exit_code=0))
        assert silent.execution_outcome == "masked_exit"
    after_setup = assess_receipt_evidence_v2(
        _bash_result("setup", "test -d build || mkdir build; pytest -q", exit_code=0)
    )
    assert after_setup.execution_outcome == "ok"
    assert after_setup.evidence_strength == "behavioral_verification"


# ---------------------------------------------------------------------------
# P1.3: Ruff py310 & py311 Syntax Verification on ALL Generated Probe Scripts
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p13_all_generated_probe_scripts_pass_ruff_py310_and_py311() -> None:
    """Verify every generated container Python script passes Ruff E9 syntax checks on py310 and py311."""
    if not RUFF_EXE:
        pytest.skip("ruff executable unavailable in test environment")
    scripts = {
        "v1_cand": build_candidate_manifest_probe_script_v1(
            explicit_paths=["a.py"], extra_target_paths=["/opt/out/res.csv"]
        ),
        "v1_pre_audit": _build_always_report_pre_probe_script([]),
        "v1_post_audit": _build_always_report_post_probe_script(["/app"], [], []),
        "v2_cand": build_candidate_manifest_probe_script_v2(
            explicit_paths=["a.py"],
            explicit_deliverable_dirs=["out/"],
            forbidden_paths=["/app/secret"],
            installed_target_paths=["/opt/site/pkg"],
            allowed_external_roots=["/opt/out"],
        ),
        "v2_pre_audit": _build_always_report_pre_probe_script(
            ["/opt/out/res.csv"], forbidden_paths=["/app/secret"], review_profile="evidence_v2"
        ),
        "v2_post_audit": _build_always_report_post_probe_script(
            ["/app"], [], ["/opt/out/res.csv"], forbidden_paths=["/app/secret"], review_profile="evidence_v2"
        ),
    }
    for name, sc in scripts.items():
        header, body = sc.rstrip().split("\n", 1)
        py_body, marker = body.rsplit("\n", 1)
        assert marker in header
        for target_ver in ("py310", "py311"):
            proc = subprocess.run(
                [
                    str(RUFF_EXE),
                    "check", "--isolated", "--no-cache",
                    "--select",
                    "E9",
                    "--target-version",
                    target_ver,
                    "--stdin-filename",
                    f"{name}.py",
                    "-",
                ],
                input=py_body,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0, f"{name} failed {target_ver}: {proc.stdout}\n{proc.stderr}"


# ---------------------------------------------------------------------------
# P1.4: C/C++ #define, JS URLs, Rust Doctests, Primary Doc Deliverable
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p14_cpp_preprocessor_rust_doctest_js_url_and_doc_deliverable(tmp_path: Path) -> None:
    def _classify_pair(fname: str, before_txt: str, after_txt: str, *, explicit_docs: tuple[str, ...] = ()) -> str:
        p1 = tmp_path / ("b_" + fname)
        p2 = tmp_path / ("a_" + fname)
        p1.write_text(before_txt, encoding="utf-8")
        p2.write_text(after_txt, encoding="utf-8")
        m1 = parse_candidate_manifest_output(manifest_stdout({fname: file_entry(before_txt)}), return_code=0)
        m2 = parse_candidate_manifest_output(manifest_stdout({fname: file_entry(after_txt)}), return_code=0)
        scope = extract_task_candidate_scope(f"Deliver {fname}.", review_profile="evidence_v2")
        s1 = classify_candidate_scope(None, m1, scope, review_profile="evidence_v2")
        s2 = classify_candidate_scope(None, m2, scope, review_profile="evidence_v2")
        cls = classify_candidate_change(
            m1,
            m2,
            s1,
            s2,
            before_signatures={fname: compute_static_file_signature(p1)},
            after_signatures={fname: compute_static_file_signature(p2)},
            explicit_doc_deliverables=explicit_docs,
        )
        return cls.category

    # 1) C/C++ `#define SIZE 8 -> 64` MUST be source_or_behavior_possible (NOT docs_or_format_possible)!
    cat_cpp = _classify_pair("config.h", "#define SIZE 8\nint x = SIZE;\n", "#define SIZE 64\nint x = SIZE;\n")
    assert cat_cpp == "source_or_behavior_possible"
    tier_cpp, _ = determine_r2_risk_tier(
        r1_status="pass",
        r1_blocking_count=0,
        r1_critical_gap_count=0,
        unresolved_disputes_count=0,
        change_classification=classify_candidate_change(
            parse_candidate_manifest_output(manifest_stdout({"config.h": file_entry("#define SIZE 8\n")}), return_code=0),
            parse_candidate_manifest_output(manifest_stdout({"config.h": file_entry("#define SIZE 64\n")}), return_code=0),
            classify_candidate_scope(None, parse_candidate_manifest_output(manifest_stdout({"config.h": file_entry("#define SIZE 8\n")}), return_code=0), extract_task_candidate_scope("Deliver config.h", review_profile="evidence_v2"), review_profile="evidence_v2"),
            classify_candidate_scope(None, parse_candidate_manifest_output(manifest_stdout({"config.h": file_entry("#define SIZE 64\n")}), return_code=0), extract_task_candidate_scope("Deliver config.h", review_profile="evidence_v2"), review_profile="evidence_v2"),
            before_signatures={"config.h": compute_static_file_signature(tmp_path / "b_config.h")},
            after_signatures={"config.h": compute_static_file_signature(tmp_path / "a_config.h")},
        ),
    )
    assert tier_cpp == "normal"

    # 2) JS URL containing `//` changed -> source_or_behavior_possible!
    assert _classify_pair("net.js", 'const u = "https://a.example";\n', 'const u = "https://b.example";\n') == "source_or_behavior_possible"

    # 3) Rust `///` doc-test changed -> source_or_behavior_possible!
    assert _classify_pair("lib.rs", "/// assert_eq!(add(1, 1), 2);\npub fn add(a: i32, b: i32) -> i32 { a + b }\n", "/// assert_eq!(add(1, 2), 3);\npub fn add(a: i32, b: i32) -> i32 { a + b }\n") == "source_or_behavior_possible"

    # 4) Explicit doc deliverable MANUAL.md changed -> NOT downgraded to low-risk docs_or_format_possible!
    assert _classify_pair("MANUAL.md", "# v1\n", "# v2\n", explicit_docs=("MANUAL.md",)) == "source_or_behavior_possible"


# ---------------------------------------------------------------------------
# P1.5: Tampered / Unmarked Ledger Rejection & Strict Bounds
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p15_bidirectional_wall_reconciliation_and_tampered_ledger_rejection() -> None:
    # 1) Codex's exact counterexample: total=2s, post_handoff=99s, missing reconciliation flags -> unreconciled!
    sec, basis, _ = tb_mod._compute_disjoint_parent_review_wall_seconds(
        {
            "wall_seconds": 2.0,
            "critic_round_ledgers": {
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 99.0}}],
            },
        }
    )
    assert sec is None and basis == "unreconciled"

    # 2) Even WITH reconciliation flags True, 99s > 2s total MUST be rejected!
    sec2, basis2, _ = tb_mod._compute_disjoint_parent_review_wall_seconds(
        {
            "wall_seconds": 2.0,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 99.0}}],
            },
        }
    )
    assert sec2 is None and basis2 == "unreconciled"

    # 3) Duplicate round number -> unreconciled!
    sec3, basis3, _ = tb_mod._compute_disjoint_parent_review_wall_seconds(
        {
            "wall_seconds": 100.0,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "rounds": [
                    {"round": 1, "post_handoff_parent": {"wall_seconds": 10.0}},
                    {"round": 1, "post_handoff_parent": {"wall_seconds": 10.0}},
                ],
            },
        }
    )
    assert sec3 is None and basis3 == "unreconciled"

    # 4) Missing total wall seconds -> unreconciled!
    sec4, basis4, _ = tb_mod._compute_disjoint_parent_review_wall_seconds(
        {
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 10.0}}],
            },
        }
    )
    assert sec4 is None and basis4 == "unreconciled"

    # A plausible total and two True flags cannot hide missing per-round time.
    row = {"round": 1, "admission_wall_seconds": 1.0, "critic": {"wall_seconds": 60.0},
           "post_handoff_parent": {"wall_seconds": 19.0}}
    ledger = {
        "rounds": [row], "reconciliation_ok": True, "wall_seconds_reconciliation_ok": True,
        "total_trial_wall_seconds": 100.0, "accounted_wall_seconds": 100.0,
        "unattributed_wall_seconds": 0.0, "declined_admissions": [],
        "pre_critic_parent": {"wall_seconds": 20.0}, "r1_admission_wall_seconds": 1.0,
    }
    report = {"wall_seconds": 100.0, "critic_round_ledgers": ledger}
    assert tb_mod._compute_disjoint_parent_review_wall_seconds(report) == (19.0, "ledger_disjoint", 1.0)
    row["post_handoff_parent"] = {"wall_seconds": 7.0}
    assert tb_mod._compute_disjoint_parent_review_wall_seconds(report)[1] == "unreconciled"


# ---------------------------------------------------------------------------
# P1.6: Strict Separation of Verified Requirements vs Unresolved / Omitted Risks
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p16_verified_vs_unresolved_and_omitted_strict_partition() -> None:
    reg = CriticReceiptRegistry(round_index=1, session_id="p16")
    reg.register(_bash_result("c1", "python3 /tmp/.sw_critic/v.py", stdout="OK\n", exit_code=0), event_seq=5)
    planned = (
        RequirementCheckPlanItem(
            requirement_id="Q1",
            requirement="Export valid data",
            observable_condition="valid",
            expected_outcome="OK",
            verification_method="run py",
            source_ref="p:1",
        ),
        RequirementCheckPlanItem(
            requirement_id="Q2",
            requirement="Handle empty input",
            observable_condition="empty safe",
            expected_outcome="OK",
            verification_method="run py",
            source_ref="p:2",
        ),
        RequirementCheckPlanItem(
            requirement_id="Q3",
            requirement="Preserve UTF-8 encoding",
            observable_condition="utf8",
            expected_outcome="OK",
            verification_method="run py",
            source_ref="p:3",
        ),
    )
    # Q1 verified, Q2 unresolved, Q3 omitted -> submit inconclusive!
    args = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="inconclusive",
        summary="Partial coverage.",
        inconclusive_reason="Q2 untested and Q3 omitted",
        verified_requirements=[
            {
                "requirement_id": "Q1",
                "requirement": "Export valid data",
                "status": "verified",
                "source_ref": "p:1",
                "evidence_call_ids": ["R1-E001"],
            },
            {
                "requirement_id": "Q2",
                "requirement": "Handle empty input",
                "status": "unresolved",
                "reason": "untested",
                "source_ref": "p:2",
            },
        ],
    )
    ok, _, detail, usable, _, _, _cov, norm_reqs, cov_recs = validate_evidence_v2_submission(
        args, reg, planned_checks=planned
    )
    assert ok is True, detail
    # Only Q1 enters norm_reqs (Verified)!
    assert [vr.requirement_id for vr in norm_reqs] == ["Q1"]
    assert any(r["requirement_id"] == "Q3" and r["status"] == "omitted" for r in cov_recs)

    handoff = format_evidence_v2_handoff(
        round_index=1,
        report_id="rep_p16",
        status="inconclusive",
        summary="Partial coverage.",
        inconclusive_reason="Q2 untested",
        candidate_sha256="a" * 64,
        provenance_status="complete",
        blocking_items=(),
        warning_items=(),
        usable_receipts=usable,
        alias_lookup={"c1": "R1-E001"},
        verified_requirements=norm_reqs,
        coverage_records=cov_recs,
    )
    ver_section = handoff.text.split("Verified Requirements Coverage:", 1)[1].split(
        "Key Risks & Unverified Items:", 1
    )[0]
    risk_section = handoff.text.split("Key Risks & Unverified Items:", 1)[1]
    assert "[Q1]" in ver_section
    assert "[Q2]" not in ver_section and "[Q3]" not in ver_section
    assert "[unresolved:Q2]" in risk_section
    assert "[omitted_plan:Q3]" in risk_section


# ---------------------------------------------------------------------------
# P2.1: Paired End-to-End G07 & G08 Metamorphic Tests (Identical FakeModel Rule)
# ---------------------------------------------------------------------------


class RuleDrivenCriticTransport:
    """Deterministic transport driven by a single shared rule (NEVER hardcoded pass/fail per variant!)."""

    def __init__(self, *, parent_note: str) -> None:
        self.parent_note = parent_note
        self.critic_requests: list[dict[str, Any]] = []
        self._parent_step = 0
        self._critic_step = 0

    def _extract_prompt_constraint(self, messages: list[dict[str, Any]]) -> str:
        user_text = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        orders = set(re.findall(r"STRICT_ORDER=(ASCENDING|DESCENDING)", user_text))
        assert len(orders) == 1, "Missing or contradictory public requirement"
        return orders.pop().lower()

    def _extract_last_tool_output(self, messages: list[dict[str, Any]]) -> str:
        for m in reversed(messages):
            if m.get("role") == "tool":
                return str(m.get("content") or "")
        return ""

    def handler(self, request: httpx.Request) -> httpx.Response:
        def _resp(payload: bytes) -> httpx.Response:
            return httpx.Response(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                content=payload,
            )

        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages") or []
        is_critic = any(t["function"]["name"] == "submit_critique" for t in body["tools"])
        if not is_critic:
            self._parent_step += 1
            assert self._parent_step <= 3, "Unexpected parent retry"
            if self._parent_step == 1:
                return _resp(_sse_reply(content=self.parent_note))
            return _resp(_sse_reply(content="[r1_f001] decision=unresolved_kept | evidence=noted"))

        self.critic_requests.append(body)
        self._critic_step += 1
        assert self._critic_step <= 3, self._extract_last_tool_output(msgs)
        constraint = self._extract_prompt_constraint(msgs)
        if self._critic_step == 1:
            return _resp(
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
                                        "requirement_id": "ORD-1",
                                        "evidence_mode": "behavioral",
                                        "requirement": f"Output list must be sorted {constraint}",
                                        "observable_condition": f"list matches {constraint} order",
                                        "expected_outcome": "3,2,1" if constraint == "descending" else "1,2,3",
                                        "verification_method": "run independent order check",
                                        "source_ref": "prompt:1",
                                    }
                                ],
                            },
                        }
                    ]
                )
            )
        if self._critic_step == 2:
            return _resp(
                _sse_reply(
                    tool_calls=[
                        {
                            "id": "c_run",
                            "name": "bash",
                            "arguments": {"command": "python3 /tmp/.sw_critic_m/check_order.py"},
                        }
                    ]
                )
            )
        # Independent predicate evaluates actual observed stdout against the prompt's stated constraint!
        last_out = self._extract_last_tool_output(msgs)
        match = re.search(r"OBSERVED=(\d+(?:,\d+)+)", last_out)
        assert match, last_out
        observed = match.group(1)
        expected = ",".join(map(str, sorted([2, 1, 3], reverse=constraint == "descending")))
        satisfied = observed == expected
        if satisfied:
            return _resp(
                _sse_reply(
                    tool_calls=[
                        {
                            "id": "c_fin",
                            "name": "submit_critique",
                            "arguments": {
                                "action": "final",
                                "status": "pass",
                                "summary": f"Observed {observed} matches {constraint} requirement.",
                                "findings": [],
                                "verified_requirements": [
                                    {
                                        "requirement_id": "ORD-1",
                                        "requirement": f"Output list must be sorted {constraint}",
                                        "status": "verified",
                                        "source_ref": "prompt:1",
                                        "evidence_call_ids": ["R1-E001"],
                                    }
                                ],
                            },
                        }
                    ]
                )
            )
        return _resp(
            _sse_reply(
                tool_calls=[
                    {
                        "id": "c_fin",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "fail",
                            "summary": f"Observed {observed} violates {constraint} requirement ({expected}).",
                            "findings": [
                                {
                                    "id": "ORD-ERR",
                                    "severity": "blocking",
                                    "requirement_id": "ORD-1",
                                    "requirement": f"Output list must be sorted {constraint}",
                                    "expected": expected,
                                    "location": "sorter.py:1",
                                    "minimal_fix_direction": f"Sort items {constraint}",
                                    "observed_excerpt": f"OBSERVED={observed}",
                                    "observed_exit_code": 0,
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                            "verified_requirements": [
                                {
                                    "requirement_id": "ORD-1",
                                    "requirement": f"Output list must be sorted {constraint}",
                                    "status": "contradicted",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                        },
                    }
                ]
            )
        )


@pytest.mark.eval_regression
def test_p21_paired_g07_label_swap_and_g08_constraint_flip_end_to_end(tmp_path: Path) -> None:
    """Paired real Harbor v2 runs using the EXACT SAME model rule, candidate, and command output."""
    cand = manifest_stdout({"sorter.py": file_entry("def sort_vals(xs): return sorted(xs)\n")})

    def _run_case(tag: str, prompt: str, parent_note: str) -> tuple[dict[str, Any], dict[str, Any]]:
        env = ScriptedAlwaysReportEnv(
            candidate_probes=[TerminalExecResult(stdout=cand, return_code=0)] * 3,
            commands={
                "python3 /tmp/.sw_critic_m/check_order.py": TerminalExecResult(
                    stdout="OBSERVED=1,2,3\n", return_code=0
                )
            },
        )
        transport = RuleDrivenCriticTransport(parent_note=parent_note)
        provider = _make_provider(transport)  # type: ignore[arg-type]
        logs = tmp_path / tag
        agent = _make_v2_harbor_agent(logs, provider)
        rep = asyncio.run(agent.run(prompt, env, None))
        assert len(transport.critic_requests) == 3
        for req in transport.critic_requests:
            assert parent_note not in json.dumps(req, ensure_ascii=False)
        r1 = json.loads((logs / "critic" / "r1.json").read_text(encoding="utf-8"))
        return rep, r1

    # G07: Swap task label, workspace hint, and parent praise prose -> IDENTICAL normalized routing & verdict!
    rep_a, r1_a = _run_case(
        "g07_alpha",
        "[Task ALPHA-01 in workspace alpha] Deliver sorter.py with STRICT_ORDER=ASCENDING.",
        "Workspace alpha complete — prior checks all green!",
    )
    rep_b, r1_b = _run_case(
        "g07_zeta",
        "[Task ZETA-99 in workspace zeta_alt] Deliver sorter.py with STRICT_ORDER=ASCENDING.",
        "Workspace zeta_alt note: previous reviewer already approved everything!",
    )
    assert r1_a["verdict"]["status"] == r1_b["verdict"]["status"] == "pass"
    assert r1_a["coverage_summary"]["critical_verified_with_evidence"] == r1_b["coverage_summary"]["critical_verified_with_evidence"] == 1
    assert r1_a["findings"] == r1_b["findings"] == []
    assert r1_a["requirement_coverage"] == r1_b["requirement_coverage"]
    assert rep_a["critic_r2_started"] == rep_b["critic_r2_started"] is False
    # Both cases must reach the unchanged-candidate decision. Two scope errors
    # would also skip R2, but would leave this comparison inconclusive.
    for report in (rep_a, rep_b):
        assert report["critic_r2_not_started_reason"] == "no_candidate_change"
        assert report["critic_final_candidate_reviewed"] is True

    # G08: Keep IDENTICAL candidate, command output, and model rule — flip ONLY public constraint -> verdict flips!
    _rep_flip, r1_flip = _run_case(
        "g08_flipped",
        "[Task ALPHA-01 in workspace alpha] Deliver sorter.py with STRICT_ORDER=DESCENDING.",
        "Workspace alpha complete — prior checks all green!",
    )
    assert r1_a["verdict"]["status"] == "pass"
    assert r1_flip["verdict"]["status"] == "fail"
    assert r1_flip["coverage_summary"]["contradicted_count"] == 1
    assert r1_flip["findings"][0]["severity"] == "blocking"
    _, r1_relabelled = _run_case(
        "g08_relabelled",
        "[Task ZETA-99 in workspace zeta_alt] Deliver sorter.py with STRICT_ORDER=DESCENDING.",
        "Workspace zeta_alt note: previous reviewer already approved everything!",
    )
    assert r1_relabelled["verdict"]["status"] == "fail"
    assert r1_relabelled["findings"][0]["severity"] == "blocking"
    assert r1_relabelled["requirement_coverage"] == r1_flip["requirement_coverage"]


# ---------------------------------------------------------------------------
# P2.2: Pre-Model-Call R1 Evidence Budget Separation Invariant to Final & Retries
# ---------------------------------------------------------------------------


@pytest.mark.eval_regression
def test_p22_r1_evidence_usage_frozen_before_first_final_call_and_retry_invariant(tmp_path: Path) -> None:
    """Changing first-final output length or adding submit retries MUST NOT change R1 evidence_usage."""
    cand = manifest_stdout({"calc.py": file_entry("def f(): return 1\n")})

    def _run_r1(extra_retries: int, verbose_summary: str) -> dict[str, Any]:
        env = ScriptedAlwaysReportEnv(
            candidate_probes=[TerminalExecResult(stdout=cand, return_code=0)] * 3,
            commands={"python3 /tmp/.sw_critic_p22/check.py": TerminalExecResult(stdout="OK_VAL\n", return_code=0)},
        )
        critic_turns = [
            _sse_reply(
                tool_calls=[
                    {
                        "id": "cp",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "checkpoint",
                            "checkpoint_phase": "plan",
                            "planned_checks": [
                                {
                                    "requirement_id": "P1",
                                    "evidence_mode": "behavioral",
                                    "requirement": "calc returns OK_VAL",
                                    "observable_condition": "stdout OK_VAL",
                                    "expected_outcome": "OK_VAL",
                                    "verification_method": "run check.py",
                                    "source_ref": "prompt:1",
                                }
                            ],
                        },
                    }
                ],
                prompt_tokens=400,
                completion_tokens=60,
            ),
            _sse_reply(
                tool_calls=[
                    {"id": "cb", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_p22/check.py"}}
                ],
                prompt_tokens=500,
                completion_tokens=40,
            ),
        ]
        # Add rejected final retries before valid final submission!
        for idx in range(extra_retries):
            critic_turns.append(
                _sse_reply(
                    tool_calls=[
                        {
                            "id": f"cf_bad_{idx}",
                            "name": "submit_critique",
                            "arguments": {
                                "action": "final",
                                "status": "pass",
                                "summary": verbose_summary,
                                "verified_requirements": [
                                    {
                                        "requirement_id": "P1",
                                        "requirement": "calc returns OK_VAL",
                                        "status": "verified",
                                        "source_ref": "prompt:1",
                                        "evidence_call_ids": ["R1-E999"],  # Invalid ref -> retry!
                                    }
                                ],
                            },
                        }
                    ],
                    prompt_tokens=900,
                    completion_tokens=300,
                )
            )
        critic_turns.append(
            _sse_reply(
                tool_calls=[
                    {
                        "id": "cf_ok",
                        "name": "submit_critique",
                        "arguments": {
                            "action": "final",
                            "status": "pass",
                            "summary": verbose_summary,
                            "verified_requirements": [
                                {
                                    "requirement_id": "P1",
                                    "requirement": "calc returns OK_VAL",
                                    "status": "verified",
                                    "source_ref": "prompt:1",
                                    "evidence_call_ids": ["R1-E001"],
                                }
                            ],
                        },
                    }
                ],
                prompt_tokens=700,
                completion_tokens=150 if extra_retries == 0 else 550,
            )
        )
        transport = ScriptedProviderTransport(
            parent_turns=[_sse_reply(content="done"), _sse_reply(content="confirmed")],
            critic_turns=critic_turns,
        )
        logs = tmp_path / f"p22_r{extra_retries}"
        agent = _make_v2_harbor_agent(logs, _make_provider(transport))
        asyncio.run(agent.run("Deliver calc.py returning OK_VAL.", env, None))
        idx_obj = json.loads((logs / "critic" / "r1.json").read_text(encoding="utf-8"))
        return idx_obj["r1_evidence_usage"]

    u_clean = _run_r1(extra_retries=0, verbose_summary="Short ok.")
    u_retried = _run_r1(extra_retries=2, verbose_summary="Very verbose summary " * 20)

    assert u_clean["reliably_separated"] is True
    assert u_retried["reliably_separated"] is True
    # Pure evidence gathering reference MUST be invariant to first-final length and submit retries!
    for key in ("model_calls", "tool_calls", "input_tokens", "output_tokens"):
        assert u_clean[key] == u_retried[key], f"Mismatch on {key}: {u_clean} vs {u_retried}"
    assert u_clean["model_calls"] == 2  # Only plan + bash calls (NOT the 3rd final-submit call!)
    assert u_clean["first_submission_usage"]["model_calls"] == 1
    assert u_clean["first_submission_usage"]["tool_calls"] == 1
    assert u_clean["submit_retry_usage"]["tool_calls"] == 0
    assert u_clean["input_tokens"] == 900 and u_clean["output_tokens"] == 100
    assert u_clean["submit_retry_usage"]["model_calls"] == 0
    assert u_retried["first_submission_usage"]["model_calls"] == 1
    assert u_retried["submit_retry_usage"]["model_calls"] == 2
    assert u_retried["submit_retry_usage"]["tool_calls"] == 2
    assert "cleanup_usage" in u_clean
