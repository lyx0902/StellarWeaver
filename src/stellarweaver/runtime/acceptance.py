"""Final, observation-only checks for interactive product entry points."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.runtime.requirement_gate import (
    RequirementItem,
    evaluate_completion_gate,
    extract_public_requirements,
)
from stellarweaver.runtime.task_evidence import TaskEvidence
from stellarweaver.runtime.verification_receipts import (
    CheckIdentity,
    VerificationReceipt,
    extract_python_snippet_code,
    parse_tool_receipt,
    snippet_has_substantive_assertion,
)
from stellarweaver.tools.workspace import Workspace

MAX_ITEMS = 64
_EDITS = {"create_file", "edit_file", "apply_patch"}
_PRIORITY = {"violated": 0, "unverified": 1, "unknown": 2, "verified": 3}
_LABELS = {
    "deliverable_path": "交付文件存在性",
    "verification": "验证要求",
    "negative_constraint": "修改范围限制",
    "no_verification": "用户豁免验证",
    "forbid_verification": "禁止执行检查",
    "ambiguous_exemption": "豁免范围待确认",
    "clause": "需人工确认的要求",
}


def _assertion_check(key: CheckIdentity) -> bool:
    """Narrow support for explicit local Python assertion smoke checks."""
    args = key.argv
    if (
        len(args) != 3
        or args[1] != "-c"
        or len(args[2]) > 4096
        or Path(args[0]).stem.lower()
        not in {"python", "python3", "py", "python3.11", "python3.12", "python3.13"}
    ):
        return False
    try:
        statements = ast.parse(args[2]).body
    except (RecursionError, SyntaxError, ValueError):
        return False
    return bool(
        statements
        and isinstance(statements[-1], ast.Assert)
        and all(isinstance(s, (ast.Import, ast.ImportFrom, ast.Assert)) for s in statements)
    )


def _checks(results: Sequence[ToolResult]) -> tuple[str, list[JSONDict], int]:
    # An edit invalidates a pass. It cannot erase a failure.
    last_edit = -1
    latest: dict[CheckIdentity, VerificationReceipt] = {}
    failures: dict[CheckIdentity, VerificationReceipt] = {}
    for index, result in enumerate(results):
        if result.tool_name in _EDITS and result.status in {"ok", "unknown"}:
            last_edit = index
        receipt = parse_tool_receipt(result, index)
        if not receipt.is_verification:
            if (
                result.tool_name in {"run_command", "bash"}
                and receipt.executed
                and receipt.identity.argv[:2]
                not in {("git", "status"), ("git", "diff"), ("git", "log")}
            ):
                last_edit = index
            continue
        key = receipt.identity
        if receipt.valid_pass and (
            not result.operation_id
            or (key.kind == "structured" and not (key.target or key.argv))
            or (
                receipt.test_count is None
                and "test" in receipt.categories
                and (result.data.get("stdout_truncated") or result.data.get("stderr_truncated"))
            )
            or (
                receipt.categories == {"generic"}
                and not _assertion_check(key)
                and not (
                    receipt.tool_name == "run_python_snippet"
                    and snippet_has_substantive_assertion(
                        extract_python_snippet_code(result.data)
                    )
                )
            )
        ):
            receipt = replace(receipt, valid_pass=False, observed="unconfirmed")
        latest[key] = receipt
        if receipt.observed == "failed" or (
            receipt.observed in {"timed_out", "cancelled"} and key not in failures
        ):
            failures[key] = receipt
        elif receipt.valid_pass:
            for prior in tuple(failures):
                if key.can_resolve(prior) and key.argv == prior.argv:
                    failures.pop(prior)
    ordered = sorted(
        (latest | failures).values(), key=lambda x: (x.identity not in failures, -x.seq_index)
    )
    rows: list[JSONDict] = []
    for item in ordered:
        state: str = item.observed
        if item.valid_pass:
            if item.seq_index < last_edit:
                state = "stale"
        rows.append(
            {
                "operation_id": item.operation_id,
                "tool": item.tool_name,
                "categories": sorted(item.categories),
                "state": state,
                "observed": item.observed,
                "executed": item.executed,
                "cleanup_confirmed": item.cleanup_confirmed,
                "skipped": item.skipped,
                "zero_tests": item.zero_tests,
                "test_count": item.test_count,
                "exit_code": item.exit_code,
                "result_index": item.seq_index,
            }
        )
    states = {x["state"] for x in rows}
    state = next(
        (
            s
            for s in (
                "failed",
                "timed_out",
                "cancelled",
                "stale",
                "unconfirmed",
                "skipped",
                "not_executed",
                "passed",
            )
            if s in states
        ),
        "not_run",
    )
    return state, rows, last_edit


def daily_requirements(
    prompt: str, updates: Sequence[str | tuple[int, str]]
) -> tuple[RequirementItem, ...]:
    """An earlier run cannot discharge a newly injected instruction to verify."""
    return tuple(
        replace(item, require_after_index=max(item.require_after_index, item.after_result_index))
        if item.kind == "verification"
        else item
        for item in extract_public_requirements(prompt, updates)
    )


def final_acceptance(
    prompt: str,
    updates: Sequence[tuple[int, str]],
    results: Sequence[ToolResult],
    final_text: str,
    workspace: Workspace | None,
    evidence: TaskEvidence | None = None,
    *,
    requirements_override: tuple[RequirementItem, ...] | None = None,
) -> JSONDict:
    requirements = (
        requirements_override
        if requirements_override is not None
        else daily_requirements(prompt, updates)
    )
    report = evaluate_completion_gate(
        requirements, results, final_text=final_text, workspace=workspace, evidence=evidence
    )
    state, checks, last_edit = _checks(results)
    by_id = {r.id: r for r in requirements}
    items: list[JSONDict] = []
    # Never send raw prompt fragments, command lines or private diagnostics to the UI.
    for entry in sorted(report.requirements, key=lambda x: _PRIORITY.get(x.status, 4)):
        req = by_id[entry.id]
        categories = sorted(set(req.categories) - set(req.superseded_categories))
        refs: list[str] = []
        if req.kind == "verification":
            for check in checks:
                if check["result_index"] < req.require_after_index:
                    continue
                if (
                    categories
                    and "generic" not in categories
                    and not set(categories).intersection(check["categories"])
                ):
                    continue
                if entry.status == "verified" and check["state"] != "passed":
                    continue
                if check["operation_id"]:
                    refs.append(check["operation_id"])
        items.append(
            {
                "id": entry.id,
                "kind": entry.kind,
                "source_index": entry.source_index,
                "label": _LABELS.get(entry.kind, "任务要求"),
                "categories": categories,
                "status": entry.status,
                "reason_codes": sorted(
                    {g.code for g in report.gaps if g.requirement_id == entry.id}
                ),
                "operations": refs[:8],
                "omitted_operations": max(0, len(refs) - 8),
            }
        )
    return {
        "schema_version": 1,
        "phase": "final",
        "verification": state,
        "candidate_edit_sha256": report.candidate_edit_sha256,
        "total": len(items),
        "shown": min(MAX_ITEMS, len(items)),
        "omitted": max(0, len(items) - MAX_ITEMS),
        "items": items,
        "gap_codes": sorted({g.code for g in report.gaps}),
        "coverage_incomplete": report.coverage_incomplete,
        "last_edit_index": last_edit if last_edit >= 0 else None,
        "scope": "observed_tools_only",
        "checks": checks[:MAX_ITEMS],
        "checks_omitted": max(0, len(checks) - MAX_ITEMS),
    }


def reconcile(summary: JSONDict, status: str, delivery: JSONDict | None = None) -> None:
    """Apply final delivery authority after cancellation and snapshot reconciliation."""
    if delivery is not None:
        summary["scope"] = "delivery_snapshot"
        summary["candidate_id"] = delivery.get("final_sha256")
        summary["verification"] = delivery["verification"]
        summary["proof"] = {
            k: delivery.get("proof", {}).get(k)
            for k in ("required_checks", "covered_checks", "reason")
        }
        if summary["verification"] == "passed" and not summary["candidate_id"]:
            summary["verification"] = "unconfirmed"
        summary["snapshot_scope"] = delivery.get("scope")
        actual = {
            row["operation_id"]: row
            for row in delivery.get("checks", [])
            if row.get("operation_id")
        }
        for row in summary["checks"]:
            check = actual.get(row["operation_id"])
            if check:
                row["state"] = check["state"]
                for field in (
                    "test_count",
                    "skipped_count",
                    "xfailed_count",
                    "edit_generation",
                    "input_sha256",
                    "output_sha256",
                    "unchanged_during_check",
                ):
                    if field in check:
                        row[field] = check[field]
            elif row["state"] == "passed":
                row["state"] = "unconfirmed"
    if status != "completed":
        summary["coverage_incomplete"] = True
        if summary["verification"] == "passed":
            summary["verification"] = "unconfirmed"
    valid = {row["operation_id"] for row in summary["checks"] if row["state"] == "passed"}
    for item in summary["items"]:
        if item["status"] != "verified":
            continue
        if status != "completed":
            item["status"] = "unknown"
        elif item["kind"] == "verification" and (
            summary["verification"] != "passed" or not valid.intersection(item["operations"])
        ):
            item["status"] = "unverified"
    summary["counts"] = dict(Counter(item["status"] for item in summary["items"]))
    summary["pending"] = sum(
        summary["counts"].get(k, 0) for k in ("violated", "unknown", "unverified")
    )
    summary["items"] = sorted(summary["items"], key=lambda x: _PRIORITY.get(x["status"], 4))[
        :MAX_ITEMS
    ]
