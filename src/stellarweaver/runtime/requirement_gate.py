"""Requirement-driven completion gate backed strictly by public prompt and observed tool receipts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.policy.risk import fingerprint
from stellarweaver.runtime.task_evidence import TaskEvidence
from stellarweaver.tools.workspace import ToolError, Workspace

RequirementKind = Literal["deliverable_path", "verification", "negative_constraint", "clause"]
RequirementVerdict = Literal["verified", "unverified", "violated", "not_applicable"]

_MAX_REQUIREMENTS = 12
_MAX_REMINDER_CHARS = 1800

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s+(?P<body>.+?)\s*$")
_PATH_TOKEN_RE = re.compile(
    r"(?:`(?P<quoted>[\w./-]+\.[A-Za-z0-9]{1,10})`|(?<![\w/])(?P<bare>(?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]{1,10})(?![\w/]))"
)
_NEGATIVE_RE = re.compile(
    r"(?:\b(?:do not|don't|must not|never)\s+(?:modify|edit|change|touch|alter|delete)\b|不要修改|不要改动|不允许修改|不得修改|禁止修改)",
    re.IGNORECASE,
)
_VERIFY_REQUEST_RE = re.compile(
    r"(?:\b(?:pytest|unittest|test(?:s)?|lint|ruff|mypy|typecheck|build|compile|verify|verification)\b|单测|测试|验证|编译|构建|检查)",
    re.IGNORECASE,
)
_PASS_CLAIM_RE = re.compile(
    r"(?:\b(?:all\s+tests?\s+(?:pass|passed)|tests?\s+(?:pass|passed)|build\s+(?:succeeded|passed)|all\s+checks?\s+(?:pass|passed)|verified\s+passing)\b|(?:全部|所有)?测试(?:均)?(?:已)?通过|验证(?:已)?通过|编译(?:已)?通过|构建(?:已)?成功)",
    re.IGNORECASE,
)
_EDIT_TOOLS = frozenset({"edit_file", "create_file", "apply_patch"})
_STRUCTURED_VERIFY_TOOLS = frozenset({"run_tests", "run_visible_tests", "run_reproduction", "run_command"})
_BASH_VERIFY_RE = re.compile(
    r"\b(?:pytest|python\s+-m\s+(?:pytest|unittest)|unittest|ruff|mypy|npm\s+(?:test|run\s+build)|cargo\s+test|go\s+test|make\s+test|ctest|mvn\s+test|gradle\s+test)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RequirementItem:
    id: str
    kind: RequirementKind
    text: str
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class RequirementStatus:
    id: str
    kind: RequirementKind
    text: str
    status: RequirementVerdict
    evidence_note: str


@dataclass(frozen=True)
class CompletionGap:
    code: str
    summary: str
    requirement_id: str | None = None


@dataclass(frozen=True)
class CompletionGateReport:
    passed: bool
    candidate_edit_sha256: str | None
    requirements: tuple[RequirementStatus, ...]
    gaps: tuple[CompletionGap, ...]

    def telemetry(self) -> JSONDict:
        return {
            "passed": self.passed,
            "candidate_edit_sha256": self.candidate_edit_sha256,
            "requirement_count": len(self.requirements),
            "gap_count": len(self.gaps),
            "gap_codes": [gap.code for gap in self.gaps],
        }

    def reminder_message(self) -> str:
        lines = [
            "Before finishing, reconcile the following completion-gate checks against the current workspace candidate and observed tool receipts:",
        ]
        for gap in self.gaps:
            prefix = f"[{gap.requirement_id}] " if gap.requirement_id else ""
            lines.append(f"- {prefix}{gap.code}: {gap.summary}")
        if self.requirements:
            lines.append("")
            lines.append("Public requirement checklist:")
            for req in self.requirements[:8]:
                lines.append(f"- {req.id} ({req.status}): {req.text} — {req.evidence_note}")
        lines.append("")
        lines.append(
            "Verify or fix only the flagged items above on the current candidate without repeating already-passing checks. "
            "If an item cannot be verified under the current permissions or environment, state that explicitly instead of claiming it passed."
        )
        text = "\n".join(lines)
        if len(text) > _MAX_REMINDER_CHARS:
            return text[: _MAX_REMINDER_CHARS - 16].rstrip() + "\n...(truncated)"
        return text


def _normalize_path(raw: str) -> str:
    cleaned = raw.strip().strip("`'\"()[].,;:")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.replace("\\", "/")


def _extract_paths(text: str) -> tuple[str, ...]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _PATH_TOKEN_RE.finditer(text):
        token = match.group("quoted") or match.group("bare") or ""
        normalized = _normalize_path(token)
        if not normalized or normalized.startswith("http") or normalized in seen:
            continue
        seen.add(normalized)
        found.append(normalized)
    return tuple(found)


def _classify_clause(clause: str, paths: tuple[str, ...]) -> RequirementKind:
    if _NEGATIVE_RE.search(clause):
        return "negative_constraint"
    if _VERIFY_REQUEST_RE.search(clause):
        return "verification"
    if paths:
        return "deliverable_path"
    return "clause"


def extract_public_requirements(
    prompt: str,
    steering_updates: Sequence[str] = (),
) -> tuple[RequirementItem, ...]:
    """Deterministically extract public requirements from task prompt and steering updates."""
    sources = [prompt, *steering_updates]
    items: list[RequirementItem] = []
    seen_texts: set[str] = set()

    def add(kind: RequirementKind, text: str, paths: tuple[str, ...]) -> None:
        if len(items) >= _MAX_REQUIREMENTS:
            return
        compact = " ".join(text.split())[:160]
        key = compact.lower()
        if not compact or key in seen_texts:
            return
        seen_texts.add(key)
        items.append(RequirementItem(f"R{len(items) + 1}", kind, compact, paths))

    for source in sources:
        if not source or not source.strip():
            continue
        list_matched = False
        for raw_line in source.splitlines():
            match = _LIST_ITEM_RE.match(raw_line)
            if match:
                list_matched = True
                body = match.group("body").strip()
                paths = _extract_paths(body)
                add(_classify_clause(body, paths), body, paths)
        if not list_matched:
            sentences = re.split(r"(?<=[。！？.!?])\s+|\n+", source.strip())
            for sentence in sentences:
                body = sentence.strip()
                if not body:
                    continue
                paths = _extract_paths(body)
                kind = _classify_clause(body, paths)
                if kind in {"negative_constraint", "verification", "deliverable_path"}:
                    add(kind, body, paths)
    return tuple(items)


def _is_verification_result(result: ToolResult) -> bool:
    if result.tool_name in _STRUCTURED_VERIFY_TOOLS:
        if result.tool_name == "run_command":
            argv = result.data.get("argv")
            if isinstance(argv, list):
                joined = " ".join(str(part) for part in argv[:8])
                return bool(_VERIFY_REQUEST_RE.search(joined))
            return False
        return True
    if result.tool_name == "bash":
        command = str(result.data.get("command") or "")
        return bool(_BASH_VERIFY_RE.search(command))
    return False


def _verification_passed(result: ToolResult) -> bool:
    exit_code = result.data.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return result.status == "ok" and exit_code == 0
    return result.status == "ok"


def _verification_failed(result: ToolResult) -> bool:
    exit_code = result.data.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        return True
    return result.status == "error"


def _verification_key(result: ToolResult) -> str:
    if result.tool_name == "bash":
        return "bash:" + " ".join(str(result.data.get("command") or "").split())[:120]
    if result.tool_name == "run_command":
        argv = result.data.get("argv")
        if isinstance(argv, list):
            return "cmd:" + " ".join(str(part) for part in argv[:8])
    diag = result.data.get("diagnostic")
    if isinstance(diag, dict):
        return f"{result.tool_name}:{diag.get('target', '')}:{diag.get('selector', '')}:{diag.get('keyword', '')}"
    return result.tool_name


def _edited_paths_from_result(result: ToolResult) -> list[str]:
    if result.status != "ok" or result.tool_name not in _EDIT_TOOLS:
        return []
    if result.tool_name == "apply_patch":
        entries = result.data.get("files")
        if not isinstance(entries, list):
            return []
        paths: list[str] = []
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                if entry.get("before_sha256") != entry.get("after_sha256"):
                    paths.append(_normalize_path(entry["path"]))
        return paths
    path = result.data.get("path")
    if isinstance(path, str) and result.data.get("before_sha256") != result.data.get("after_sha256"):
        return [_normalize_path(path)]
    return []


def _observed_paths(results: Sequence[ToolResult]) -> set[str]:
    seen: set[str] = set()
    for result in results:
        if result.status != "ok":
            continue
        path = result.data.get("path")
        if isinstance(path, str):
            seen.add(_normalize_path(path))
        entries = result.data.get("files")
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    seen.add(_normalize_path(entry["path"]))
    return seen


def evaluate_completion_gate(
    requirements: Sequence[RequirementItem],
    results: Sequence[ToolResult],
    *,
    final_text: str,
    evidence: TaskEvidence | None = None,
    workspace: Workspace | None = None,
) -> CompletionGateReport:
    """Evaluate completion readiness strictly from public requirements and observed receipts."""
    last_edit_index = -1
    edited_paths: set[str] = set()
    for idx, result in enumerate(results):
        changed = _edited_paths_from_result(result)
        if changed:
            last_edit_index = idx
            edited_paths.update(changed)
    if evidence is not None and evidence.edits:
        edited_paths.update(_normalize_path(path) for path in evidence.edits)

    candidate_sha = fingerprint(evidence.edits) if (evidence is not None and evidence.edits) else (
        fingerprint(sorted(edited_paths)) if edited_paths else None
    )

    last_pass_index = -1
    post_edit_passes = 0
    unresolved_by_key: dict[str, ToolResult] = {}
    for idx, result in enumerate(results):
        if idx <= last_edit_index:
            if _is_verification_result(result) and _verification_passed(result):
                last_pass_index = idx
            continue
        if not _is_verification_result(result):
            continue
        key = _verification_key(result)
        if _verification_passed(result):
            last_pass_index = idx
            post_edit_passes += 1
            unresolved_by_key.pop(key, None)
        elif _verification_failed(result):
            unresolved_by_key[key] = result

    if evidence is not None:
        for test_key, failure in evidence.unresolved_failures.items():
            label = ":".join(part for part in test_key if part)
            if label and label not in unresolved_by_key:
                unresolved_by_key[label] = ToolResult(
                    call_id="evidence",
                    operation_id="evidence",
                    tool_name=str(failure.get("tool", "run_tests")),
                    status="error",
                    content=f"exit_code={failure.get('exit_code')}",
                    data=failure,
                )

    observed = _observed_paths(results)
    gaps: list[CompletionGap] = []
    statuses: list[RequirementStatus] = []

    has_edits = last_edit_index >= 0 or bool(edited_paths)
    if has_edits and last_pass_index <= last_edit_index and last_pass_index >= 0:
        gaps.append(
            CompletionGap(
                code="STALE_VERIFICATION",
                summary="Files were modified after the last passing verification check; re-verify the current candidate.",
            )
        )

    if unresolved_by_key:
        sample_names = ", ".join(list(unresolved_by_key.keys())[:3])
        gaps.append(
            CompletionGap(
                code="UNRESOLVED_CHECK_FAILURE",
                summary=f"Failing verification check(s) remain unresolved on the current candidate: {sample_names}.",
            )
        )

    if _PASS_CLAIM_RE.search(final_text or "") and (
        post_edit_passes == 0 or bool(unresolved_by_key)
    ):
        gaps.append(
            CompletionGap(
                code="UNSUPPORTED_PASS_CLAIM",
                summary="The final response claims tests or checks passed, but no clean passing verification receipt exists for the current candidate.",
            )
        )

    for req in requirements:
        if req.kind == "negative_constraint":
            violated = [
                path
                for path in req.paths
                if any(ed == path or ed.endswith("/" + path) for ed in edited_paths)
            ]
            if violated:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "violated",
                        f"modified restricted path(s): {', '.join(violated)}",
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="NEGATIVE_CONSTRAINT_VIOLATION",
                        summary=f"Restricted path(s) were modified ({', '.join(violated)}), conflicting with '{req.text}'.",
                        requirement_id=req.id,
                    )
                )
            else:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "verified",
                        "no conflicting file modification observed",
                    )
                )
        elif req.kind == "verification":
            if post_edit_passes > 0 and not unresolved_by_key:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "verified",
                        f"{post_edit_passes} passing verification receipt(s) on current candidate",
                    )
                )
            else:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "unverified",
                        "no clean passing verification receipt after the latest change",
                    )
                )
                if not any(g.code in {"STALE_VERIFICATION", "UNRESOLVED_CHECK_FAILURE"} for g in gaps):
                    gaps.append(
                        CompletionGap(
                            code="MISSING_VERIFICATION_EVIDENCE",
                            summary=f"Prompt requires verification ('{req.text}'), but no passing verification receipt was observed for the current candidate.",
                            requirement_id=req.id,
                        )
                    )
        elif req.kind == "deliverable_path":
            missing_paths: list[str] = []
            for path in req.paths:
                matched_observed = any(obs == path or obs.endswith("/" + path) for obs in observed)
                exists_on_disk = False
                if workspace is not None:
                    try:
                        resolved = workspace.resolve(path)
                        exists_on_disk = resolved.exists()
                    except ToolError:
                        exists_on_disk = False
                if not matched_observed and not exists_on_disk:
                    missing_paths.append(path)
            if missing_paths:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "unverified",
                        f"referenced path(s) missing or unverified: {', '.join(missing_paths)}",
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="UNVERIFIED_DELIVERABLE_PATH",
                        summary=f"Referenced path(s) not observed or missing on disk: {', '.join(missing_paths)}.",
                        requirement_id=req.id,
                    )
                )
            else:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "verified",
                        "referenced path(s) present or observed",
                    )
                )
        else:
            statuses.append(
                RequirementStatus(
                    req.id,
                    req.kind,
                    req.text,
                    "not_applicable",
                    "manual semantic check",
                )
            )

    return CompletionGateReport(
        passed=not gaps,
        candidate_edit_sha256=candidate_sha,
        requirements=tuple(statuses),
        gaps=tuple(gaps),
    )
