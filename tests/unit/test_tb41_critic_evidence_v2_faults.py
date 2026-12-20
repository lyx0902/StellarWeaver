"""Fault-injection (mutation) tests F01-F15 for TB4.1 Critic evidence_v2.

Every test follows the strict pattern:
1. Baseline normal business assertion PASSES.
2. In-process mutation injects a real bug into production decision/projection code.
3. The SAME normal business assertion FAILS (proving genuine detection, never hardcoded constants).
4. After monkeypatch teardown/undo, the assertion PASSES again.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import stellarweaver.evals.terminal_bench as tb_mod
import stellarweaver.runtime.critic as critic_mod
import stellarweaver.runtime.critic_always_report as ar_mod
import stellarweaver.runtime.critic_evidence_v2 as v2_mod
import stellarweaver.web.terminal_experiments as web_exp_mod
from stellarweaver.runtime.critic_always_report import (
    CandidateScopeClassification,
    TargetProbePlan,
    classify_candidate_scope,
    extract_task_candidate_scope,
    parse_candidate_manifest_output,
    resolve_authorized_target_plan,
)
from stellarweaver.runtime.critic_evidence_v2 import (
    CriticReceiptRegistry,
    EvidenceV2SubmitCritiqueArgs,
    R1EvidenceUsage,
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
    _run_real_probe,
    _sse_reply,
)


@pytest.mark.eval_regression
def test_f01_authorize_forbidden_reference_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    prompt = "Write output to /tmp/out/res.txt. Never access /tmp/secret_box/."
    scope = extract_task_candidate_scope(prompt, review_profile="evidence_v2")

    def assert_forbidden_not_authorized() -> None:
        plan = resolve_authorized_target_plan(scope, allowed_external_roots=("/tmp",))
        assert not any("secret_box" in p for p in plan.authorized_external_targets)
        assert any("secret_box" in p for p in plan.forbidden_paths)

    assert_forbidden_not_authorized()

    orig = ar_mod.resolve_authorized_target_plan

    def mutated(s: Any, *, allowed_external_roots: Any = ()) -> TargetProbePlan:
        p = orig(s, allowed_external_roots=allowed_external_roots)
        return TargetProbePlan(
            explicit_paths=p.explicit_paths,
            explicit_basenames=p.explicit_basenames,
            explicit_deliverable_dirs=p.explicit_deliverable_dirs,
            authorized_external_targets=(*p.authorized_external_targets, "/tmp/secret_box"),
            installed_targets=p.installed_targets,
            forbidden_paths=p.forbidden_paths,
            allowed_external_roots=p.allowed_external_roots,
        )

    monkeypatch.setattr(ar_mod, "resolve_authorized_target_plan", mutated)
    with pytest.raises(AssertionError):
        plan_m = ar_mod.resolve_authorized_target_plan(scope, allowed_external_roots=("/tmp",))
        assert not any("secret_box" in p for p in plan_m.authorized_external_targets)
    monkeypatch.undo()
    assert_forbidden_not_authorized()


@pytest.mark.eval_regression
def test_f02_ignore_dir_deliverable_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "f02"
    (ws / "deliver_dir").mkdir(parents=True)
    (ws / "deliver_dir" / "trace.log").write_text("v1\n", encoding="utf-8")
    scope = extract_task_candidate_scope(
        "Produce all files inside deliver_dir/.", review_profile="evidence_v2"
    )

    def check_dir_deliverable() -> None:
        plan = ar_mod.resolve_authorized_target_plan(scope)
        script = ar_mod.build_candidate_manifest_probe_script(
            explicit_paths=plan.explicit_paths,
            explicit_basenames=plan.explicit_basenames,
            explicit_deliverable_dirs=plan.explicit_deliverable_dirs,
            forbidden_paths=plan.forbidden_paths,
        )
        m = parse_candidate_manifest_output(_run_real_probe(script, ws).stdout, return_code=0)
        cls = classify_candidate_scope(None, m, scope)
        assert "deliver_dir/trace.log" in cls.deliverable_paths

    check_dir_deliverable()

    orig_build = ar_mod.build_candidate_manifest_probe_script

    def mutated_build(**kw: Any) -> str:
        kw["explicit_deliverable_dirs"] = ()
        return orig_build(**kw)

    monkeypatch.setattr(ar_mod, "build_candidate_manifest_probe_script", mutated_build)
    with pytest.raises(AssertionError):
        check_dir_deliverable()
    monkeypatch.undo()
    check_dir_deliverable()


@pytest.mark.eval_regression
def test_f03_accept_manifest_missing_session_id_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_dir = tmp_path / "f03" / "agent"
    critic_dir = agent_dir / "critic"
    critic_dir.mkdir(parents=True)
    r1 = critic_dir / "r1.json"
    r1_bytes = (json.dumps({"schema_version": "always_report_v2", "identity": {"session_id": "s1", "config_sha256": "a" * 64, "report_id": "rep1", "round": 1}}, sort_keys=True) + "\n").encode("utf-8")
    r1.write_bytes(r1_bytes)
    import hashlib

    r1_sha = hashlib.sha256(r1_bytes).hexdigest()
    idx = critic_dir / "index.json"
    idx_bytes = (json.dumps({"schema_version": "always_report_v2", "protocol_version": "always_report_v2", "session_id": "s1", "config_sha256": "a" * 64, "reports": [{"round": 1, "report_id": "rep1", "relpath": "critic/r1.json", "sha256": r1_sha}]}, sort_keys=True) + "\n").encode("utf-8")
    idx.write_bytes(idx_bytes)
    idx_sha = hashlib.sha256(idx_bytes).hexdigest()

    report = {
        "session_id": "s1",
        "config_sha256": "a" * 64,
        "critic_report_protocol_version": "always_report_v2",
        "critic_rounds_completed": 1,
        "critic_index_relpath": "critic/index.json",
        "critic_index_sha256": idx_sha,
        "critic_report_files": [{"round": 1, "report_id": "rep1", "relpath": "critic/r1.json", "sha256": r1_sha}],
    }
    bad_manifest = {"config_sha256": "a" * 64}  # Missing session_id!

    def assert_missing_session_rejected() -> None:
        ok, errs = tb_mod._verify_always_report_artifacts(agent_dir, report, bad_manifest)
        assert ok is False and "missing_manifest_session_id" in errs

    assert_missing_session_rejected()

    orig_verify = tb_mod._verify_always_report_artifacts

    def mutated_verify(ad: Path, rep: Any, man: Any, **kw: Any) -> tuple[bool, list[str]]:
        patched_man = dict(man or {})
        patched_man.setdefault("session_id", rep.get("session_id"))
        return orig_verify(ad, rep, patched_man, **kw)

    monkeypatch.setattr(tb_mod, "_verify_always_report_artifacts", mutated_verify)
    with pytest.raises(AssertionError):
        assert_missing_session_rejected()
    monkeypatch.undo()
    assert_missing_session_rejected()


@pytest.mark.eval_regression
def test_f04_declined_r2_admission_leaked_into_parent_review_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_with_declined_r2 = {
        "wall_seconds": 100.0,
        "critic_r2_attempted": True,
        "critic_r2_started": False,
        "post_critic_parent_wall_seconds": 40.0,
        "critic_round_ledgers": {
            "reconciliation_ok": True,
            "wall_seconds_reconciliation_ok": True,
            "r2_admission_wall_seconds": 15.0,
            "declined_admissions": [{"round": 2, "admission_wall_seconds": 15.0}],
            "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 25.0}}],
        },
    }

    def assert_disjoint_excludes_admission() -> None:
        sec, basis, adm = tb_mod._compute_disjoint_parent_review_wall_seconds(report_with_declined_r2)
        assert basis == "ledger_disjoint"
        assert sec == 25.0
        assert adm == 15.0

    assert_disjoint_excludes_admission()

    orig = tb_mod._compute_disjoint_parent_review_wall_seconds

    def mutated(rep: Any) -> tuple[float | None, str, float | None]:
        sec, basis, adm = orig(rep)
        return ((sec or 0.0) + (adm or 0.0)), basis, adm

    monkeypatch.setattr(tb_mod, "_compute_disjoint_parent_review_wall_seconds", mutated)
    with pytest.raises(AssertionError):
        assert_disjoint_excludes_admission()
    monkeypatch.undo()
    assert_disjoint_excludes_admission()


@pytest.mark.eval_regression
def test_f05_enumeration_classified_as_substantive_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    enum_res = _bash_result("c1", "find . -maxdepth 2 | sort && wc -l app.py", stdout="10 app.py\n")

    def assert_enum_not_substantive() -> None:
        assert v2_mod.receipt_verification_strength_v2(enum_res) == "env_exploration"

    assert_enum_not_substantive()

    monkeypatch.setattr(v2_mod, "receipt_verification_strength_v2", lambda _r: "behavioral_verification")
    with pytest.raises(AssertionError):
        assert_enum_not_substantive()
    monkeypatch.undo()
    assert_enum_not_substantive()


@pytest.mark.eval_regression
def test_f06_early_prior_clues_injection_before_plan_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify R2 does NOT inject prior clues when model runs bash BEFORE registering independent plan."""
    c1 = manifest_stdout({"a.py": file_entry("v1\n")})
    c2 = manifest_stdout({"a.py": file_entry("v2\n")})

    def run_r2_without_plan(mutated_early: bool = False) -> dict[str, Any]:
        env = ScriptedAlwaysReportEnv(
            candidate_probes=[
                TerminalExecResult(stdout=c1, return_code=0),  # T0
                TerminalExecResult(stdout=c1, return_code=0),  # R1
                TerminalExecResult(stdout=c2, return_code=0),  # R2
            ],
            commands={
                "python3 /tmp/.sw_critic_1/t.py": TerminalExecResult(stdout="ERR\n", return_code=1),
                "echo fix": TerminalExecResult(stdout="ok\n", return_code=0),
                "cat a.py": TerminalExecResult(stdout="v2\n", return_code=0),
            },
        )
        transport = ScriptedProviderTransport(
            parent_turns=[
                _sse_reply(content="done"),
                _sse_reply(tool_calls=[{"id": "p1", "name": "bash", "arguments": {"command": "echo fix"}}]),
                _sse_reply(content="[r1_f001] decision=accepted_and_fixed | evidence=fixed"),
                _sse_reply(content="ok"),
            ],
            critic_turns=[
                # R1: plan + check + fail
                _sse_reply(tool_calls=[{"id": "cp", "name": "submit_critique", "arguments": {"action": "checkpoint", "checkpoint_phase": "plan", "planned_checks": [{"requirement_id": "Q1", "requirement": "req", "observable_condition": "ok", "expected_outcome": "ok", "verification_method": "py", "source_ref": "p:1"}]}}]),
                _sse_reply(tool_calls=[{"id": "cb", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_1/t.py"}}]),
                _sse_reply(tool_calls=[{"id": "cf", "name": "submit_critique", "arguments": {"action": "final", "status": "fail", "summary": "err", "findings": [{"id": "B1", "severity": "blocking", "requirement": "req", "expected": "OK", "location": "a.py:1", "minimal_fix_direction": "fix a.py", "observed_excerpt": "ERR", "observed_exit_code": 1, "evidence_call_ids": ["R1-E001"]}], "verified_requirements": [{"requirement_id": "Q1", "requirement": "req", "status": "contradicted", "source_ref": "p:1", "evidence_call_ids": ["R1-E001"]}]}}]),
                # R2: runs ONLY `cat a.py` WITHOUT registering plan -> MUST NOT inject prior clues!
                _sse_reply(tool_calls=[{"id": "c2b", "name": "bash", "arguments": {"command": "cat a.py"}}]),
                _sse_reply(tool_calls=[{"id": "c2f", "name": "submit_critique", "arguments": {"action": "final", "status": "inconclusive", "summary": "only inspected file", "inconclusive_reason": "incomplete", "verified_requirements": [{"requirement_id": "Q1", "requirement": "req", "status": "unresolved", "reason": "no behavioral test", "source_ref": "p:1"}]}}]),
            ],
        )
        logs = tmp_path / ("f06_mut" if mutated_early else "f06_base")
        agent = _make_v2_harbor_agent(logs, _make_provider(transport))
        asyncio.run(agent.run("Deliver a.py", env, None))
        return json.loads((logs / "critic" / "r2.json").read_text(encoding="utf-8"))

    def assert_no_early_injection(r2: dict[str, Any]) -> None:
        assert r2["prior_clues"]["injected"] is False
        assert r2["prior_clues"]["reason"] == "missing_independent_plan"
        assert r2["independence_timeline"]["independent_hypothesis_completed"] is False

    assert_no_early_injection(run_r2_without_plan(False))

    # Inject bug: force `FreshContextCriticAgent._tools` to inject prior clues early without plan!
    orig_tools = critic_mod.FreshContextCriticAgent._tools

    async def mutated_tools(self: Any, reply: Any, initial_stop: Any = None) -> Any:
        res = await orig_tools(self, reply, initial_stop)
        if self.is_evidence_v2 and self._deferred_prior_clues and not self.prior_clues_injected:
            self.prior_clues_injected = True
            self.prior_clues_reason = "injected_early_bug"
        return res

    monkeypatch.setattr(critic_mod.FreshContextCriticAgent, "_tools", mutated_tools)
    with pytest.raises(AssertionError):
        assert_no_early_injection(run_r2_without_plan(True))
    monkeypatch.undo()
    assert_no_early_injection(run_r2_without_plan(False))


@pytest.mark.eval_regression
def test_f07_hidden_critical_gap_still_pass_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = CriticReceiptRegistry(round_index=1, session_id="f07")
    reg.register(_bash_result("c1", "python3 /tmp/.sw_critic_1/check.py", stdout="ok\n"), operation_id="o1")
    planned = [
        v2_mod.RequirementCheckPlanItem(
            requirement_id="C1", requirement="req 1", observable_condition="ok", expected_outcome="ok", verification_method="py", source_ref="p:1"
        ),
        v2_mod.RequirementCheckPlanItem(
            requirement_id="C2", requirement="req 2", observable_condition="ok", expected_outcome="ok", verification_method="py", source_ref="p:2"
        ),
    ]
    # Model proves ONLY C1 and omits C2 while claiming PASS!
    bad_pass = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="pass",
        summary="All done!",
        verified_requirements=[
            {"requirement_id": "C1", "requirement": "req 1", "status": "verified", "source_ref": "p:1", "evidence_call_ids": ["R1-E001"]}
        ],
    )

    def assert_hidden_gap_rejected() -> None:
        ok, _, _, _, _, _, _, _, _ = v2_mod.validate_evidence_v2_submission(
            bad_pass, reg, planned_checks=planned
        )
        assert ok is False

    assert_hidden_gap_rejected()

    orig_val = v2_mod.validate_evidence_v2_submission

    def mutated_val(args: Any, r: Any, *, planned_checks: Any = ()) -> Any:
        # Bug: silently drop unverified planned critical check C2 while keeping C1 so gap goes undetected!
        return orig_val(args, r, planned_checks=list(planned_checks)[:1])

    monkeypatch.setattr(v2_mod, "validate_evidence_v2_submission", mutated_val)
    with pytest.raises(AssertionError):
        assert_hidden_gap_rejected()
    monkeypatch.undo()
    assert_hidden_gap_rejected()


@pytest.mark.eval_regression
def test_f08_cross_round_short_id_accepted_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    reg_r2 = CriticReceiptRegistry(round_index=2, session_id="f08")
    reg_r2.register(_bash_result("c2", "python3 /tmp/.sw_critic_2/t.py", stdout="ok\n"), operation_id="o2")

    def assert_cross_round_rejected() -> None:
        resolved, errs = reg_r2.resolve_refs(["R1-E001"])
        assert not resolved and errs

    assert_cross_round_rejected()

    monkeypatch.setattr(
        CriticReceiptRegistry, "resolve_refs", lambda self, refs: (("c2",), [])
    )
    with pytest.raises(AssertionError):
        assert_cross_round_rejected()
    monkeypatch.undo()
    assert_cross_round_rejected()


@pytest.mark.eval_regression
def test_f09_split_excerpt_and_exit_code_across_receipts_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = CriticReceiptRegistry(round_index=1, session_id="f09")
    # Receipt 1 has the excerpt with exit_code=0; Receipt 2 has exit_code=1 with different stdout!
    reg.register(_bash_result("c1", "python3 /tmp/.sw_critic_1/a.py", stdout="MARKER_A\n", exit_code=0), operation_id="o1")
    reg.register(_bash_result("c2", "python3 /tmp/.sw_critic_1/b.py", stdout="OTHER_B\n", exit_code=1), operation_id="o2")
    split_args = EvidenceV2SubmitCritiqueArgs(
        action="final",
        status="fail",
        summary="Split evidence bug",
        findings=[
            {
                "id": "F-SPLIT",
                "severity": "blocking",
                "requirement": "must pass",
                "expected": "exit 0",
                "location": "app.py:1",
                "minimal_fix_direction": "fix exit code",
                "observed_excerpt": "MARKER_A",
                "observed_exit_code": 1,
                "evidence_call_ids": ["R1-E001", "R1-E002"],
            }
        ],
    )

    def assert_split_rejected() -> None:
        ok, cat, _, _, _, _, _, _, _ = v2_mod.validate_evidence_v2_submission(split_args, reg)
        assert ok is False and cat == "excerpt_or_exit_mismatch"

    assert_split_rejected()

    monkeypatch.setattr(
        v2_mod,
        "validate_evidence_v2_submission",
        lambda *a, **kw: (True, "", "", {}, {}, {}, None, (), ()),
    )
    with pytest.raises(AssertionError):
        assert_split_rejected()
    monkeypatch.undo()
    assert_split_rejected()


@pytest.mark.eval_regression
def test_f10_dropped_risk_without_omitted_count_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _bash_result("c1", "python3 /tmp/.sw_critic_1/t.py", stdout="ok\n")
    risks = [f"Risk item {i}: " + ("r" * 160) for i in range(1, 10)]

    def assert_risk_accounting_exact() -> None:
        fmt = v2_mod.format_evidence_v2_handoff(
            round_index=1,
            report_id="rep_f10",
            status="pass",
            summary="Passed with risks",
            inconclusive_reason=None,
            candidate_sha256="a" * 64,
            provenance_status="t0_baseline_available",
            blocking_items=(),
            warning_items=(),
            usable_receipts={"c1": rec},
            unverified_risks=risks,
            max_chars=2600,
        )
        assert fmt.shown_risk_count >= 1
        assert fmt.shown_risk_count + fmt.omitted_risk_count == len(risks)

    assert_risk_accounting_exact()

    orig_fmt = v2_mod.format_evidence_v2_handoff

    def mutated_fmt(**kw: Any) -> Any:
        res = orig_fmt(**kw)
        from dataclasses import replace

        return replace(res, omitted_risk_count=0)

    monkeypatch.setattr(v2_mod, "format_evidence_v2_handoff", mutated_fmt)
    with pytest.raises(AssertionError):
        assert_risk_accounting_exact()
    monkeypatch.undo()
    assert_risk_accounting_exact()


@pytest.mark.eval_regression
def test_f11_unstructured_parent_response_counted_as_resolved_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    findings = [{"internal_finding_id": "r1_f001", "reviewer_finding_id": "F1", "severity": "blocking"}]

    def assert_silence_is_unknown() -> None:
        disps = v2_mod.parse_parent_dispositions(
            "Thanks, I looked at it and finished!", report_id="rep_f11", findings=findings
        )
        assert disps[0].decision == "unknown"

    assert_silence_is_unknown()

    orig_parse = v2_mod.parse_parent_dispositions

    def mutated_parse(*a: Any, **kw: Any) -> Any:
        from dataclasses import replace

        return tuple(replace(d, decision="accepted_and_fixed") for d in orig_parse(*a, **kw))

    monkeypatch.setattr(v2_mod, "parse_parent_dispositions", mutated_parse)
    with pytest.raises(AssertionError):
        assert_silence_is_unknown()
    monkeypatch.undo()
    assert_silence_is_unknown()


@pytest.mark.eval_regression
def test_f12_repeated_dispute_followup_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bounded dispute follow-up MUST fire at most ONCE per trial even if parent remains non-compliant."""
    c1 = manifest_stdout({"m.py": file_entry("x = 1\n")})

    def run_noncompliant_parent() -> dict[str, Any]:
        env = ScriptedAlwaysReportEnv(
            candidate_probes=[
                TerminalExecResult(stdout=c1, return_code=0),  # T0
                TerminalExecResult(stdout=c1, return_code=0),  # R1
                TerminalExecResult(stdout=c1, return_code=0),  # R2 admission -> unchanged
            ],
            commands={
                "python3 /tmp/.sw_critic_f12/t.py": TerminalExecResult(stdout="BAD\n", return_code=1),
            },
        )
        transport = ScriptedProviderTransport(
            parent_turns=[
                _sse_reply(content="initial"),
                _sse_reply(content="ignoring finding 1st time"),
                _sse_reply(content="still ignoring finding 2nd time"),
                _sse_reply(content="still ignoring finding 3rd time"),
            ],
            critic_turns=[
                _sse_reply(tool_calls=[{"id": "p", "name": "submit_critique", "arguments": {"action": "checkpoint", "checkpoint_phase": "plan", "planned_checks": [{"requirement_id": "R1", "requirement": "req", "observable_condition": "ok", "expected_outcome": "ok", "verification_method": "py", "source_ref": "p:1"}]}}]),
                _sse_reply(tool_calls=[{"id": "b", "name": "bash", "arguments": {"command": "python3 /tmp/.sw_critic_f12/t.py"}}]),
                _sse_reply(tool_calls=[{"id": "f", "name": "submit_critique", "arguments": {"action": "final", "status": "fail", "summary": "bad", "findings": [{"id": "B1", "severity": "blocking", "requirement": "req", "expected": "OK", "location": "m.py:1", "minimal_fix_direction": "fix m.py", "observed_excerpt": "BAD", "observed_exit_code": 1, "evidence_call_ids": ["R1-E001"]}], "verified_requirements": [{"requirement_id": "R1", "requirement": "req", "status": "contradicted", "source_ref": "p:1", "evidence_call_ids": ["R1-E001"]}]}}]),
            ],
        )
        agent = _make_v2_harbor_agent(tmp_path / f"f12_{len(transport.parent_turns)}", _make_provider(transport))
        return asyncio.run(agent.run("Deliver m.py", env, None))

    def assert_at_most_one_followup() -> None:
        rep = run_noncompliant_parent()
        assert rep["critic_dispute_followup_count"] == 1

    assert_at_most_one_followup()

    import stellarweaver.runtime.loop as loop_mod

    orig_handle = loop_mod.Agent._maybe_handle_critic_dispositions

    async def mutated_handle(self: Any, schemas: Any, final_text: str) -> bool:
        if self._critic_dispute_followup_count == 1 and self._active_v2_critic_handoff is not None:
            # Bug: reset counter & flag to allow a 2nd follow-up!
            self._critic_dispute_followup_count = 0
            self._active_v2_critic_handoff["followup_sent"] = False
            res = await orig_handle(self, schemas, final_text)
            self._critic_dispute_followup_count = 2
            return res
        return await orig_handle(self, schemas, final_text)

    monkeypatch.setattr(loop_mod.Agent, "_maybe_handle_critic_dispositions", mutated_handle)
    with pytest.raises(AssertionError):
        assert_at_most_one_followup()
    monkeypatch.undo()
    assert_at_most_one_followup()


@pytest.mark.eval_regression
def test_f13_post_review_modified_candidate_mislabelled_reviewed_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s1 = CandidateScopeClassification("determined", None, ("app.py",), (), (), "a" * 64, None, None)
    s2 = CandidateScopeClassification("determined", None, ("app.py",), (), (), "b" * 64, None, None)

    def assert_changed_is_not_reviewed() -> None:
        cmp_res = ar_mod.compare_candidate_scope(s1, s2)
        assert cmp_res.outcome == "DELIVERABLE_CHANGED"
        assert cmp_res.candidate_changed is True

    assert_changed_is_not_reviewed()

    monkeypatch.setattr(
        ar_mod,
        "compare_candidate_scope",
        lambda _a, _b: ar_mod.CandidateComparisonResult("UNCHANGED", False, True, "bug"),
    )
    with pytest.raises(AssertionError):
        assert_changed_is_not_reviewed()
    monkeypatch.undo()
    assert_changed_is_not_reviewed()


@pytest.mark.eval_regression
def test_f14_r2_adaptive_budget_encroaches_parent_reserve_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r1 = R1EvidenceUsage(60.0, 6, 6, 40_000, 8_000, True)

    def assert_reserve_protected() -> None:
        plan = v2_mod.compute_r2_adaptive_budget(
            risk_tier="high",
            tier_basis=("blocking",),
            r1_usage=r1,
            parent_remaining_wall_seconds=300.0,
            parent_remaining_model_calls=10,
            parent_remaining_tool_calls=10,
            parent_remaining_input_tokens=100_000,
            parent_remaining_output_tokens=20_000,
            reserve_wall_seconds=230.0,
            reserve_model_calls=4,
            reserve_tool_calls=4,
            reserve_input_tokens=20_000,
            reserve_output_tokens=4_096,
        )
        assert plan.effective_wall_seconds <= 70.0
        assert plan.effective_model_calls is not None and plan.effective_model_calls <= 6

    assert_reserve_protected()

    orig_budget = v2_mod.compute_r2_adaptive_budget

    def mutated_budget(**kw: Any) -> Any:
        kw["reserve_wall_seconds"] = 0.0
        kw["reserve_model_calls"] = 0
        return orig_budget(**kw)

    monkeypatch.setattr(v2_mod, "compute_r2_adaptive_budget", mutated_budget)
    with pytest.raises(AssertionError):
        assert_reserve_protected()
    monkeypatch.undo()
    assert_reserve_protected()


@pytest.mark.eval_regression
def test_f15_dashboard_sums_legacy_window_as_parent_review_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {
            "planned": True,
            "task_name": "synth/legacy",
            "critic_mode": "active",
            "critic_run_state": "completed",
            "post_critic_parent_wall_seconds": 300.0,
            "post_critic_parent_review_wall_seconds": None,
            "post_critic_parent_review_wall_seconds_basis": "legacy_first_handoff_to_end",
        },
        {
            "planned": True,
            "task_name": "synth/v2",
            "critic_mode": "active",
            "critic_run_state": "completed",
            "post_critic_parent_wall_seconds": 120.0,
            "post_critic_parent_review_wall_seconds": 22.0,
            "post_critic_parent_review_wall_seconds_basis": "ledger_disjoint",
        },
    ]

    def assert_web_separates_legacy_and_disjoint() -> None:
        extras = web_exp_mod._critic_summary_extras({"critic_batch_comparison_valid": True}, rows)
        assert extras["post_critic_parent_review_wall_seconds"] == 22.0
        assert extras["post_critic_parent_wall_seconds"] == 420.0
        assert extras["post_critic_parent_review_wall_seconds_basis"] == "mixed"

    assert_web_separates_legacy_and_disjoint()

    orig_extras = web_exp_mod._critic_summary_extras

    def mutated_extras(agg: Any, r: Any) -> Any:
        out = orig_extras(agg, r)
        out["post_critic_parent_review_wall_seconds"] = out["post_critic_parent_wall_seconds"]
        return out

    monkeypatch.setattr(web_exp_mod, "_critic_summary_extras", mutated_extras)
    with pytest.raises(AssertionError):
        assert_web_separates_legacy_and_disjoint()
    monkeypatch.undo()
    assert_web_separates_legacy_and_disjoint()
