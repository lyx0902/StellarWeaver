"""Publish a compact, read-only projection of an existing Harbor job."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

from stellarweaver.domain import JSONDict
from stellarweaver.evals.provenance import canonical_json, digest

Suite = Literal["terminal_bench"]
Verdict = Literal["passed", "failed", "timeout", "unscored"]
LockStatus = Literal["valid", "absent", "corrupt"]
Count = Annotated[int, Field(ge=0)]
NonNegFloat = Annotated[FiniteFloat, Field(ge=0)]
Key = Annotated[str, StringConstraints(pattern=r"^[\w./:@+-]{1,180}$")]
ReasonText = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
CodeSha = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
TaskDigest = Annotated[str, StringConstraints(pattern=r"^(?:sha256:)?[0-9a-f]{64}$")]
ReceiptStatus = Literal[
    "present", "partial", "missing_receipt", "unplanned", "not_started", "lock_unverifiable", "lock_absent"
]


class _Projection(BaseModel):
    model_config = ConfigDict(strict=True)


class TerminalManifest(_Projection):
    suite: Suite = "terminal_bench"
    schema_version: Literal[1] = 1
    lock_sha256: Sha | None = None
    run_started_at: str | None = None


def parse_experiment_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


class TerminalSummary(_Projection):
    tasks: Count | None
    observed_receipts: Count
    batch_complete: bool
    planned_denominator_verifiable: bool
    lock_status: LockStatus
    passed: Count
    failed: Count
    timeout: Count
    unscored: Count
    missing_receipt: Count
    unplanned: Count
    job_pending_trials: Count | None = None
    resolved_rate: Annotated[FiniteFloat, Field(ge=0, le=1)] | None
    total_reported_input_tokens: Count | None = None
    total_reported_output_tokens: Count | None = None
    total_reported_cached_input_tokens: Count | None = None
    total_estimated_input_tokens: Count | None = None
    total_estimated_output_tokens: Count | None = None
    total_failed_estimated_input_tokens: Count | None = None
    total_failed_estimated_output_tokens: Count | None = None
    input_usage_complete: bool
    output_usage_complete: bool
    cache_usage_complete: bool
    total_reported_estimated_cost_usd: NonNegFloat | None = None
    critic_batch_comparison_valid: bool | None = None
    critic_audited_trials: Count | None = None
    critic_handoff_trials: Count | None = None
    critic_blocking_findings: Count | None = None
    critic_warning_findings: Count | None = None
    critic_verified_warning_findings: Count | None = None
    critic_total_wall_seconds: NonNegFloat | None = None
    post_critic_parent_wall_seconds: NonNegFloat | None = None
    post_critic_parent_review_wall_seconds: NonNegFloat | None = None
    post_critic_parent_review_wall_seconds_basis: Literal[
        "ledger_disjoint", "mixed", "legacy_only", "unavailable"
    ] | None = None
    critic_admission_wall_seconds: NonNegFloat | None = None
    critic_total_estimated_cost_usd: NonNegFloat | None = None
    critic_telemetry_coverage: dict[str, dict[str, Count]] | None = None


class TerminalTrial(_Projection):
    task_name: Key
    task_digest: TaskDigest | None = None
    task_checksum: Sha | None = None
    task_plan_sha256: Sha | None = None
    execution_sha256: Sha | None = None
    agent_plan_sha256: Sha | None = None
    planned: bool | None = None
    planned_index: Count | None = None
    planned_agent: Key | None = None
    planned_model: Key | None = None
    model: Key | None = None
    harbor_version: Key | None = None
    code_sha: CodeSha | None = None
    tools_sha256: Sha | None = None
    config_sha256: Sha | None = None
    receipt_status: ReceiptStatus
    verdict: Verdict
    reward: FiniteFloat | None = None
    reward_valid: bool
    harbor_result_present: bool
    agent_report_present: bool
    ctrf_passed: Count | None = None
    ctrf_total: Count | None = None
    run_status: Key | None = None
    stop_reason: Key | None = None
    duration_ms: Count | None = None
    usage_accounting_source: Key | None = None
    reported_input_tokens: Count | None = None
    reported_output_tokens: Count | None = None
    reported_cached_input_tokens: Count | None = None
    estimated_input_tokens: Count | None = None
    estimated_output_tokens: Count | None = None
    failed_estimated_input_tokens: Count | None = None
    failed_estimated_output_tokens: Count | None = None
    input_usage_complete: bool | None = None
    output_usage_complete: bool | None = None
    cache_usage_complete: bool | None = None
    reported_estimated_cost_usd: NonNegFloat | None = None
    compactions: Count | None = None
    unexpected_prefix_divergences: Count | None = None
    critic_mode: Literal["shadow", "active"] | None = None
    critic_budget_mode: Literal["isolated", "limited", "shared"] | None = None
    critic_handoff_policy: Literal["blocking_only", "verified_warnings", "always_report"] | None = None
    critic_run_state: Key | None = None
    critic_verdicts: list[Literal["pass", "fail", "inconclusive"]] = Field(default_factory=list, max_length=10)
    critic_comparison_valid: bool | None = None
    critic_blocking_findings: Count | None = None
    critic_warning_findings: Count | None = None
    critic_verified_warning_findings: Count | None = None
    critic_handoff_triggered: bool | None = None
    critic_handoff_blocked_reasons: list[ReasonText] = Field(default_factory=list, max_length=20)
    critic_workspace_audit_status: Literal["unchanged", "mutated", "unverified"] | None = None
    critic_model_calls: Count | None = None
    critic_tool_calls: Count | None = None
    critic_wall_seconds: NonNegFloat | None = None
    critic_estimated_cost_usd: NonNegFloat | None = None
    post_critic_parent_model_calls: Count | None = None
    post_critic_parent_tool_calls: Count | None = None
    post_critic_parent_wall_seconds: NonNegFloat | None = None
    post_critic_parent_review_wall_seconds: NonNegFloat | None = None
    post_critic_parent_review_wall_seconds_basis: Literal[
        "ledger_disjoint",
        "legacy_first_handoff_to_end",
        "legacy_skipped_r2_boundary_unknown",
        "unreconciled",
        "no_handoff",
        "unavailable",
    ] | None = None
    critic_admission_wall_seconds: NonNegFloat | None = None
    critic_report_protocol_version: Key | None = None
    critic_final_candidate_reviewed: bool | Literal["unknown"] | None = None
    critic_final_candidate_change_category: Key | None = None

    @model_validator(mode="after")
    def validate_official_result(self) -> TerminalTrial:
        if self.verdict in {"passed", "failed"} and not (
            self.harbor_result_present and self.reward_valid and self.reward is not None
        ):
            raise ValueError("Official verdict requires a verified reward")
        if self.receipt_status == "present" and not (self.harbor_result_present and self.agent_report_present):
            raise ValueError("A complete receipt requires both results")
        return self


class TerminalReport(_Projection):
    manifest: TerminalManifest
    summary: TerminalSummary
    trials: list[TerminalTrial] = Field(max_length=1000)

    @model_validator(mode="after")
    def check_denominator(self) -> TerminalReport:
        summary = self.summary
        if summary.lock_status != "valid":
            if (
                summary.planned_denominator_verifiable or summary.tasks is not None
                or summary.resolved_rate is not None or summary.batch_complete
                or any(row.planned is not None for row in self.trials)
            ):
                raise ValueError("An unverified lock cannot establish a planned denominator")
            return self

        planned = [row for row in self.trials if row.planned is True]
        if (
            summary.tasks != len(planned) or not summary.planned_denominator_verifiable
            or self.manifest.lock_sha256 is None
            or any(row.planned is None for row in self.trials)
            or [row.planned_index for row in planned] != list(range(len(planned)))
        ):
            raise ValueError("Inconsistent Terminal-Bench plan")
        counts = Counter(row.verdict for row in planned)
        if (
            (counts["passed"], counts["failed"], counts["timeout"], counts["unscored"])
            != (summary.passed, summary.failed, summary.timeout, summary.unscored)
            or summary.resolved_rate != (round(counts["passed"] / len(planned), 4) if planned else 0.0)
            or summary.missing_receipt != sum(row.receipt_status == "missing_receipt" for row in planned)
            or summary.observed_receipts != sum(
                row.receipt_status not in {"missing_receipt", "not_started"} for row in planned
            )
            or summary.unplanned != len(self.trials) - len(planned)
            or summary.batch_complete != (
                summary.missing_receipt == 0 and summary.job_pending_trials in {None, 0}
            )
        ):
            raise ValueError("Inconsistent Terminal-Bench results")
        return self


_FIXED_CONTROLS = (
    "task_digest", "task_checksum", "task_plan_sha256", "execution_sha256", "agent_plan_sha256",
    "planned_agent", "harbor_version",
)
_VARIED_CONTROLS = frozenset({"planned_model", "config_sha256", "code_sha", "tools_sha256"})


def _planned_groups(report: TerminalReport) -> dict[str, list[TerminalTrial]]:
    groups: dict[str, list[TerminalTrial]] = {}
    for row in report.trials:
        if row.planned:
            groups.setdefault(row.task_name, []).append(row)
    return groups


def compare_terminal(left: TerminalReport, right: TerminalReport, varied: frozenset[str]) -> JSONDict:
    if varied - _VARIED_CONTROLS:
        raise ValueError("Unsupported Terminal-Bench comparison controls")
    left_plan, right_plan = _planned_groups(left), _planned_groups(right)
    common = sorted(left_plan.keys() & right_plan.keys())
    results = {"both_resolved": 0, "both_unresolved": 0, "left_only_resolved": 0, "right_only_resolved": 0}
    excluded: dict[str, str] = {}
    differences: set[str] = set()
    tasks = []
    for name in common:
        if len(left_plan[name]) != 1 or len(right_plan[name]) != 1:
            excluded[name] = "multiple_planned_trials"
            continue
        a, b = left_plan[name][0], right_plan[name][0]
        if not all(
            row.receipt_status == "present" and row.verdict in {"passed", "failed"}
            and row.critic_comparison_valid is not False for row in (a, b)
        ) or any(report.summary.critic_batch_comparison_valid is False for report in (left, right)):
            excluded[name] = "missing_or_unusable_official_receipt"
            continue
        controls = _FIXED_CONTROLS + tuple(sorted(_VARIED_CONTROLS))
        if any(getattr(row, field) is None for field in controls for row in (a, b)):
            excluded[name] = "unverified_controls"
            continue
        changed = {field for field in controls if getattr(a, field) != getattr(b, field)}
        differences.update(changed - varied)
        if changed - varied:
            excluded[name] = "different_controls"
            continue
        passes = (a.verdict == "passed", b.verdict == "passed")
        key = {
            (True, True): "both_resolved", (False, False): "both_unresolved",
            (True, False): "left_only_resolved", (False, True): "right_only_resolved",
        }[passes]
        results[key] += 1
        tasks.append({"task_name": name, "left": a.verdict, "right": b.verdict, "varied": sorted(changed)})
    return {
        "common_planned": len(common),
        "planned_comparable": left.summary.planned_denominator_verifiable and right.summary.planned_denominator_verifiable,
        "paired_graded": sum(results.values()),
        "pairs": results,
        "excluded": excluded,
        "control_differences": sorted(differences),
        "left_plan_only": sorted(left_plan.keys() - right_plan.keys()),
        "right_plan_only": sorted(right_plan.keys() - left_plan.keys()),
        "tasks": tasks,
    }


def _lock_controls(entry: JSONDict) -> JSONDict:
    agent = entry.get("agent")
    if not isinstance(agent, dict) or not all(
        isinstance(entry.get(key), dict) for key in ("task", "environment", "verifier")
    ):
        return {}
    execution_plan = {key: value for key, value in entry.items() if key not in {"task", "agent"}}
    agent_plan = {key: value for key, value in agent.items() if key not in {"model_name", "kwargs"}}
    return {
        "task_plan_sha256": digest(canonical_json(entry["task"])),
        "execution_sha256": digest(canonical_json(execution_plan)),
        "agent_plan_sha256": digest(canonical_json(agent_plan)),
    }


def _nonneg_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return None


def _opt_nonneg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _critic_summary_extras(agg: JSONDict, rows: list[JSONDict]) -> JSONDict:
    planned = [
        row
        for row in rows
        if row.get("planned") is not False
        and not (row.get("task_name") is None and row.get("trial_dir") is None)
    ]
    has_critic = agg.get("critic_batch_comparison_valid") is not None or any(
        row.get("critic_mode") is not None
        or (row.get("critic_run_state") not in {None, "not_run"})
        for row in planned
    )
    if not has_critic:
        return {}
    total = len(planned)
    audited_vals = [
        row
        for row in planned
        if row.get("critic_run_state") not in {None, "not_run"} or row.get("critic_mode") is not None
    ]
    handoff_vals = [
        row["critic_handoff_triggered"]
        for row in planned
        if isinstance(row.get("critic_handoff_triggered"), bool)
    ]
    blocking_vals = [
        val
        for row in planned
        if (val := _opt_nonneg_int(row.get("critic_blocking_findings"))) is not None
    ]
    warning_vals = [
        val
        for row in planned
        if (val := _opt_nonneg_int(row.get("critic_warning_findings"))) is not None
    ]
    verified_warning_vals = [
        val
        for row in planned
        if (val := _opt_nonneg_int(row.get("critic_verified_warning_findings"))) is not None
    ]
    critic_costs = [
        cost
        for row in planned
        if (cost := _nonneg_float(row.get("critic_estimated_cost_usd"))) is not None
    ]
    critic_wall = [
        sec
        for row in planned
        if (sec := _nonneg_float(row.get("critic_wall_seconds"))) is not None
    ]
    post_wall = [
        sec
        for row in planned
        if (sec := _nonneg_float(row.get("post_critic_parent_wall_seconds"))) is not None
    ]
    review_wall = [
        sec
        for row in planned
        if row.get("post_critic_parent_review_wall_seconds_basis") == "ledger_disjoint"
        and (sec := _nonneg_float(row.get("post_critic_parent_review_wall_seconds"))) is not None
    ]
    has_non_disjoint_review = any(
        row.get("post_critic_parent_review_wall_seconds_basis")
        in {"legacy_first_handoff_to_end", "legacy_skipped_r2_boundary_unknown", "unreconciled"}
        or (
            row.get("post_critic_parent_review_wall_seconds_basis") is None
            and _nonneg_float(row.get("post_critic_parent_wall_seconds")) is not None
        )
        for row in planned
    )
    if review_wall:
        review_basis: Literal["ledger_disjoint", "mixed", "legacy_only", "unavailable"] = (
            "mixed" if has_non_disjoint_review else "ledger_disjoint"
        )
    elif post_wall:
        review_basis = "legacy_only"
    else:
        review_basis = "unavailable"
    admission_wall = [
        sec
        for row in planned
        if (sec := _nonneg_float(row.get("critic_admission_wall_seconds"))) is not None
    ]
    agg_audited = _opt_nonneg_int(agg.get("critic_audited_trials"))
    audited_count = agg_audited if agg_audited is not None else (len(audited_vals) if audited_vals else None)
    return {
        "critic_audited_trials": audited_count,
        "critic_handoff_trials": sum(1 for flag in handoff_vals if flag) if handoff_vals else None,
        "critic_blocking_findings": sum(blocking_vals) if blocking_vals else None,
        "critic_warning_findings": sum(warning_vals) if warning_vals else None,
        "critic_verified_warning_findings": (
            sum(verified_warning_vals) if verified_warning_vals else None
        ),
        "critic_total_wall_seconds": round(sum(critic_wall), 3) if critic_wall else None,
        "post_critic_parent_wall_seconds": round(sum(post_wall), 3) if post_wall else None,
        "post_critic_parent_review_wall_seconds": (
            round(sum(review_wall), 3) if review_wall else None
        ),
        "post_critic_parent_review_wall_seconds_basis": review_basis,
        "critic_admission_wall_seconds": (
            round(sum(admission_wall), 3) if admission_wall else None
        ),
        "critic_total_estimated_cost_usd": round(sum(critic_costs), 4) if critic_costs else None,
        "critic_telemetry_coverage": {
            "handoff_triggered": {"observed": len(handoff_vals), "total": total},
            "blocking_findings": {"observed": len(blocking_vals), "total": total},
            "warning_findings": {"observed": len(warning_vals), "total": total},
            "verified_warning_findings": {"observed": len(verified_warning_vals), "total": total},
            "wall_seconds": {"observed": len(critic_wall), "total": total},
            "post_parent_wall_seconds": {"observed": len(post_wall), "total": total},
            "post_parent_review_wall_seconds": {"observed": len(review_wall), "total": total},
            "admission_wall_seconds": {"observed": len(admission_wall), "total": total},
            "estimated_cost_usd": {"observed": len(critic_costs), "total": total},
        },
    }


def project_terminal_report(report: TerminalReport) -> JSONDict:
    """Read-only Web projection that recovers verifiable per-trial Critic telemetry
    from legacy archives without modifying files on disk.

    When a legacy summary carries a non-null count/cost without per-trial evidence
    (e.g. an older publisher coerced missing -> 0), omit its coverage entry so the
    UI displays '历史覆盖未知' rather than guessing true zero or missing.
    """
    dumped = report.model_dump(mode="json")
    summary = dumped.get("summary")
    trials = dumped.get("trials")
    if (
        not isinstance(summary, dict)
        or not isinstance(trials, list)
        or summary.get("critic_telemetry_coverage") is not None
    ):
        return dumped
    extras = _critic_summary_extras(summary, trials)
    if not extras:
        return dumped
    raw_cov = extras.get("critic_telemetry_coverage")
    if not isinstance(raw_cov, dict):
        return dumped
    metric_pairs = (
        ("critic_handoff_trials", "handoff_triggered"),
        ("critic_blocking_findings", "blocking_findings"),
        ("critic_warning_findings", "warning_findings"),
        ("critic_verified_warning_findings", "verified_warning_findings"),
        ("critic_total_wall_seconds", "wall_seconds"),
        ("post_critic_parent_wall_seconds", "post_parent_wall_seconds"),
        ("post_critic_parent_review_wall_seconds", "post_parent_review_wall_seconds"),
        ("critic_admission_wall_seconds", "admission_wall_seconds"),
        ("critic_total_estimated_cost_usd", "estimated_cost_usd"),
    )
    resolved_cov: dict[str, dict[str, int]] = {}
    for summary_key, cov_key in metric_pairs:
        cov_entry = raw_cov.get(cov_key)
        if not isinstance(cov_entry, dict):
            continue
        observed = int(cov_entry.get("observed", 0))
        if observed > 0:
            summary[summary_key] = extras[summary_key]
            resolved_cov[cov_key] = cov_entry
        elif summary.get(summary_key) is None:
            resolved_cov[cov_key] = cov_entry
        # Else: legacy summary has a non-null value with 0 per-trial observations ->
        # leave summary[summary_key] intact and omit cov_key so UI marks '历史覆盖未知'.
    if summary.get("post_critic_parent_review_wall_seconds_basis") is None:
        summary["post_critic_parent_review_wall_seconds_basis"] = extras.get(
            "post_critic_parent_review_wall_seconds_basis"
        )
    if resolved_cov:
        summary["critic_telemetry_coverage"] = resolved_cov
    return dumped


def build_publication(job_dir: Path) -> TerminalReport:
    from stellarweaver.evals.terminal_bench import (
        aggregate_trial_reports,
        collect_harbor_job_reports,
    )

    lock = job_dir / "lock.json"
    before = lock.read_bytes() if lock.is_file() else None
    rows = collect_harbor_job_reports(job_dir)
    agg = aggregate_trial_reports(rows)
    summary_payload: JSONDict = {**agg, **_critic_summary_extras(agg, rows)}
    for float_key in (
        "total_reported_estimated_cost_usd",
        "critic_total_wall_seconds",
        "post_critic_parent_wall_seconds",
        "post_critic_parent_review_wall_seconds",
        "critic_admission_wall_seconds",
        "critic_total_estimated_cost_usd",
    ):
        if float_key in summary_payload and summary_payload[float_key] is not None:
            summary_payload[float_key] = _nonneg_float(summary_payload[float_key])
    summary = TerminalSummary.model_validate(summary_payload)
    entries = []
    lock_sha256 = None
    run_started_at = None
    if summary.lock_status == "valid":
        if before is None or before != lock.read_bytes():
            raise ValueError("Harbor lock changed while publishing")
        frozen = json.loads(before)
        entries = frozen["trials"]
        run_started_at = parse_experiment_timestamp(frozen.get("created_at"))
        lock_sha256 = digest(before)
    trials = []
    for row in rows:
        if row.get("task_name") is None and row.get("trial_dir") is None:
            continue  # Harbor emits a diagnostic sentinel when there is no trial to display.
        index = row.get("planned_index")
        controls = _lock_controls(entries[index]) if type(index) is int and row.get("planned") is True else {}
        outcome = row.get("outcome") or {}
        values = {key: row[key] for key in TerminalTrial.model_fields if key in row}
        for float_key in (
            "reported_estimated_cost_usd",
            "critic_wall_seconds",
            "critic_estimated_cost_usd",
            "post_critic_parent_wall_seconds",
            "post_critic_parent_review_wall_seconds",
            "critic_admission_wall_seconds",
        ):
            if float_key in values and values[float_key] is not None:
                values[float_key] = _nonneg_float(values[float_key])
        if isinstance(values.get("critic_handoff_blocked_reasons"), list):
            values["critic_handoff_blocked_reasons"] = [
                str(reason)[:120]
                for reason in values["critic_handoff_blocked_reasons"][:20]
                if str(reason).strip()
            ]
        trials.append(TerminalTrial.model_validate({
            **values, **controls,
            **{key: outcome[key] for key in ("run_status", "stop_reason", "duration_ms") if key in outcome},
        }))
    manifest = TerminalManifest(
        lock_sha256=lock_sha256,
        run_started_at=run_started_at.isoformat() if run_started_at is not None else None,
    )
    return TerminalReport(manifest=manifest, summary=summary, trials=trials)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path, help="Existing Harbor job directory")
    parser.add_argument("output", type=Path, help="New JSON file in the workbench reports directory")
    options = parser.parse_args()
    report = build_publication(options.job_dir)
    options.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=options.output.parent) as staging:
        staged = Path(staging) / "report.json"
        staged.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        if os.name == "nt":
            staged.rename(options.output)
        else:
            os.link(staged, options.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
