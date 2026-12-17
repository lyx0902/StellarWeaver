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

RequirementKind = Literal[
    "deliverable_path",
    "verification",
    "negative_constraint",
    "no_verification",
    "forbid_verification",
    "clause",
]
RequirementVerdict = Literal[
    "verified",
    "unverified",
    "violated",
    "unknown",
    "superseded",
    "not_applicable",
]
ConstraintScope = Literal["paths", "any_file", "semantic"]
VerificationCategory = Literal["test", "build", "lint", "typecheck", "generic"]

_MAX_INTERNAL_REQUIREMENTS = 64
_MAX_REMINDER_REQUIREMENTS = 12
_MAX_REMINDER_CHARS = 1800

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s+(?P<body>.+?)\s*$")
_PATH_TOKEN_RE = re.compile(
    r"(?:`(?P<quoted>[\w./-]+\.[A-Za-z0-9]{1,10})`|(?<![\w/])(?P<bare>(?:[\w.-]+/)+[\w.-]+\.[A-Za-z0-9]{1,10})(?![\w/]))"
)
_NEGATIVE_EDIT_RE = re.compile(
    r"(?:\b(?:do not|don't|must not|never)\s+(?:modify|edit|change|touch|alter|delete|write)\b|"
    r"不要修改|不要改动|不要编辑|不允许修改|不得修改|禁止修改|禁止改动|勿修改|切勿修改)",
    re.IGNORECASE,
)
_ANY_FILE_SCOPE_RE = re.compile(
    r"(?:\b(?:any\s+(?:files?|code|sources?)|anything|the\s+(?:repo|repository|codebase|workspace)|read[- ]?only)\b|"
    r"任何文件|所有文件|任何代码|文件|代码|仓库)",
    re.IGNORECASE,
)
_ALLOW_EDIT_RE = re.compile(
    r"(?:\b(?:allow(?:ed)?|you may|can now|now allow(?:ed)?|ok(?:ay)? to|permit(?:ted)?|feel free to)\s+"
    r"(?:to\s+)?(?:modify|edit|change|touch|update|write)\b|"
    r"(?:现在)?(?:允许|可以|放开|准许)(?:你)?(?:修改|改动|编辑|更新))",
    re.IGNORECASE,
)
_FORBID_VERIFY_RE = re.compile(
    r"(?:\b(?:do not|don't|must not|never)\s+(?:run|execute|perform|trigger)\s+(?:any\s+)?(?:tests?|testing|pytest|unittest|checks?|verification|build|lint)\b|"
    r"(?:不要|禁止|不得|不允许)(?:运行|跑|执行)(?:任何)?(?:测试|单测|验证|检查|构建))",
    re.IGNORECASE,
)
_NO_VERIFY_RE = re.compile(
    r"(?:\b(?:no need to|don't need to|do not need to|without running|skip(?:ping)?|no)\s+"
    r"(?:any\s+)?(?:tests?|testing|pytest|unittest|verification|checks?)\b|"
    r"(?:不用|无需|不需要|暂(?:时)?不用|先不用|免除)(?:做|跑|运行|执行)?(?:任何)?(?:测试|单测|验证|检查))",
    re.IGNORECASE,
)
_VERIFY_REQUEST_RE = re.compile(
    r"(?:\b(?:pytest|unittest|test(?:s)?|lint|ruff|eslint|mypy|pyright|basedpyright|typecheck|build|compile|verify|verification)\b|"
    r"单测|测试|验证|编译|构建|检查)",
    re.IGNORECASE,
)
_CAT_TEST_RE = re.compile(r"(?:\b(?:pytest|unittest|vitest|jest|playwright|tests?)\b|单测|测试)", re.IGNORECASE)
_CAT_BUILD_RE = re.compile(
    r"(?:\b(?:build|compile|tsc|vite\s+build|cargo\s+build|go\s+build|npm\s+run\s+build|make\s+build)\b|构建|编译)",
    re.IGNORECASE,
)
_CAT_LINT_RE = re.compile(r"(?:\b(?:lint|linter|ruff|eslint|flake8)\b|代码规范|风格检查)", re.IGNORECASE)
_CAT_TYPE_RE = re.compile(
    r"(?:\b(?:typecheck|mypy|pyright|basedpyright|tsc\s+--noemit)\b|类型检查)",
    re.IGNORECASE,
)
_PASS_CLAIM_RE = re.compile(
    r"(?:\b(?:all\s+tests?\s+(?:pass|passed)|tests?\s+(?:pass|passed)|build\s+(?:succeeded|passed)|all\s+checks?\s+(?:pass|passed)|verified\s+passing)\b|"
    r"(?:全部|所有)?测试(?:均)?(?:已)?通过|验证(?:已)?通过|编译(?:已)?通过|构建(?:已)?成功)",
    re.IGNORECASE,
)
_EDIT_TOOLS = frozenset({"edit_file", "create_file", "apply_patch"})
_STRUCTURED_VERIFY_TOOLS = frozenset(
    {"run_tests", "run_visible_tests", "run_reproduction", "run_command", "run_linter", "check_syntax"}
)
_BASH_VERIFY_RE = re.compile(
    r"\b(?:pytest|python\s+-m\s+(?:pytest|unittest|mypy|py_compile)|unittest|ruff|eslint|mypy|pyright|basedpyright|"
    r"(?:npm|pnpm|yarn)\s+(?:test|run\s+(?:build|test|lint|typecheck))|vite\s+build|tsc|"
    r"cargo\s+(?:test|build|check)|go\s+(?:test|build)|make\s+(?:test|build)|ctest|mvn\s+test|gradle\s+test)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PathExemption:
    paths: tuple[str, ...]  # empty => global exemption
    after_result_index: int
    reason: str


@dataclass(frozen=True)
class RequirementItem:
    id: str
    kind: RequirementKind
    text: str
    paths: tuple[str, ...] = ()
    scope: ConstraintScope = "paths"
    categories: tuple[VerificationCategory, ...] = ()
    source_index: int = 0
    after_result_index: int = 0
    exemptions: tuple[PathExemption, ...] = ()
    superseded_after: int | None = None


@dataclass(frozen=True)
class RequirementStatus:
    id: str
    kind: RequirementKind
    text: str
    status: RequirementVerdict
    evidence_note: str
    source_index: int = 0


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
            priority = {
                "violated": 0,
                "unverified": 1,
                "unknown": 2,
                "verified": 3,
                "superseded": 4,
                "not_applicable": 5,
            }
            ordered = sorted(
                self.requirements,
                key=lambda r: (
                    priority.get(r.status, 9),
                    0 if r.kind in {"negative_constraint", "forbid_verification"} else 1,
                    -r.source_index,
                ),
            )[:_MAX_REMINDER_REQUIREMENTS]
            lines.append("")
            lines.append("Public requirement checklist:")
            for req in ordered:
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


def _extract_verification_categories(text: str) -> tuple[VerificationCategory, ...]:
    cats: list[VerificationCategory] = []
    if _CAT_TEST_RE.search(text):
        cats.append("test")
    if _CAT_BUILD_RE.search(text):
        cats.append("build")
    if _CAT_LINT_RE.search(text):
        cats.append("lint")
    if _CAT_TYPE_RE.search(text):
        cats.append("typecheck")
    if not cats:
        cats.append("generic")
    return tuple(cats)


def _classify_clause(
    clause: str, paths: tuple[str, ...]
) -> tuple[RequirementKind, ConstraintScope, tuple[VerificationCategory, ...]]:
    if _FORBID_VERIFY_RE.search(clause):
        return "forbid_verification", "paths", _extract_verification_categories(clause)
    if _NO_VERIFY_RE.search(clause):
        return "no_verification", "paths", ()
    if _NEGATIVE_EDIT_RE.search(clause):
        if paths:
            return "negative_constraint", "paths", ()
        if _ANY_FILE_SCOPE_RE.search(clause):
            return "negative_constraint", "any_file", ()
        return "negative_constraint", "semantic", ()
    if _VERIFY_REQUEST_RE.search(clause):
        return "verification", "paths", _extract_verification_categories(clause)
    if paths:
        return "deliverable_path", "paths", ()
    return "clause", "paths", ()


def _iter_clauses(source: str) -> list[tuple[str, bool]]:
    """Extract both list items and non-list sentences so leading constraints are never dropped."""
    clauses: list[tuple[str, bool]] = []
    prose_lines: list[str] = []

    def flush_prose() -> None:
        if not prose_lines:
            return
        block = "\n".join(prose_lines).strip()
        prose_lines.clear()
        if not block:
            return
        for sentence in re.split(r"(?<=[。！？；])|(?<=[.!?;])(?:\s+|$)|\n+", block):
            body = sentence.strip()
            if body:
                clauses.append((body, False))

    for raw_line in source.splitlines():
        match = _LIST_ITEM_RE.match(raw_line)
        if match:
            flush_prose()
            body = match.group("body").strip()
            if body:
                clauses.append((body, True))
        else:
            prose_lines.append(raw_line)
    flush_prose()
    return clauses


def _path_matches(edited: str, target: str) -> bool:
    return edited == target or edited.endswith("/" + target)


def extract_public_requirements(
    prompt: str,
    steering_updates: Sequence[str | tuple[int, str]] = (),
) -> tuple[RequirementItem, ...]:
    """Deterministically extract public requirements from task prompt and steering updates."""
    normalized_sources: list[tuple[int, int, str]] = [(0, 0, prompt)]
    for idx, entry in enumerate(steering_updates, start=1):
        if isinstance(entry, tuple):
            after_idx, text = entry
            normalized_sources.append((idx, int(after_idx), text))
        else:
            normalized_sources.append((idx, 0, entry))

    items: list[RequirementItem] = []
    seen_texts: set[str] = set()

    def apply_allow_override(allow_paths: tuple[str, ...], after_idx: int, reason: str) -> None:
        exemption = PathExemption(paths=allow_paths, after_result_index=after_idx, reason=reason)
        for i, existing in enumerate(items):
            if existing.kind != "negative_constraint":
                continue
            if existing.scope == "any_file":
                # Preserve global restriction while carving out only explicitly allowed paths.
                items[i] = RequirementItem(
                    id=existing.id,
                    kind=existing.kind,
                    text=existing.text,
                    paths=existing.paths,
                    scope=existing.scope,
                    categories=existing.categories,
                    source_index=existing.source_index,
                    after_result_index=existing.after_result_index,
                    exemptions=(*existing.exemptions, exemption),
                    superseded_after=(after_idx if not allow_paths else existing.superseded_after),
                )
            elif existing.scope == "paths":
                if not allow_paths or any(
                    _path_matches(p, allowed) for p in existing.paths for allowed in allow_paths
                ):
                    items[i] = RequirementItem(
                        id=existing.id,
                        kind=existing.kind,
                        text=existing.text,
                        paths=existing.paths,
                        scope=existing.scope,
                        categories=existing.categories,
                        source_index=existing.source_index,
                        after_result_index=existing.after_result_index,
                        exemptions=(*existing.exemptions, exemption),
                        superseded_after=(
                            after_idx
                            if not allow_paths
                            or all(
                                any(_path_matches(p, a) for a in allow_paths)
                                for p in existing.paths
                            )
                            else existing.superseded_after
                        ),
                    )

    def apply_no_verification_override(after_idx: int) -> None:
        for i, existing in enumerate(items):
            if existing.kind == "verification" and existing.superseded_after is None:
                items[i] = RequirementItem(
                    id=existing.id,
                    kind=existing.kind,
                    text=existing.text,
                    paths=existing.paths,
                    scope=existing.scope,
                    categories=existing.categories,
                    source_index=existing.source_index,
                    after_result_index=existing.after_result_index,
                    exemptions=existing.exemptions,
                    superseded_after=after_idx,
                )

    def add(
        kind: RequirementKind,
        text: str,
        paths: tuple[str, ...],
        *,
        scope: ConstraintScope,
        categories: tuple[VerificationCategory, ...],
        source_index: int,
        after_result_index: int,
    ) -> None:
        if len(items) >= _MAX_INTERNAL_REQUIREMENTS:
            return
        compact = " ".join(text.split())[:160]
        key = f"{kind}:{compact.lower()}"
        if not compact or key in seen_texts:
            return
        seen_texts.add(key)
        items.append(
            RequirementItem(
                id=f"R{len(items) + 1}",
                kind=kind,
                text=compact,
                paths=paths,
                scope=scope,
                categories=categories,
                source_index=source_index,
                after_result_index=after_result_index,
            )
        )

    for source_index, after_idx, source in normalized_sources:
        if not source or not source.strip():
            continue
        for body, is_list_item in _iter_clauses(source):
            paths = _extract_paths(body)
            if source_index > 0 and _ALLOW_EDIT_RE.search(body) and not _NEGATIVE_EDIT_RE.search(body):
                apply_allow_override(paths, after_idx, " ".join(body.split())[:120])
                continue
            kind, scope, categories = _classify_clause(body, paths)
            if kind == "no_verification" and source_index > 0:
                apply_no_verification_override(after_idx)
            if is_list_item or kind in {
                "negative_constraint",
                "forbid_verification",
                "no_verification",
                "verification",
                "deliverable_path",
            }:
                add(
                    kind,
                    body,
                    paths,
                    scope=scope,
                    categories=categories,
                    source_index=source_index,
                    after_result_index=after_idx,
                )
    return tuple(items)


def _command_text(result: ToolResult) -> str:
    if result.tool_name == "bash":
        return str(result.data.get("command") or "")
    if result.tool_name == "run_command":
        argv = result.data.get("argv")
        if isinstance(argv, list):
            return " ".join(str(part) for part in argv[:12])
    return ""


def _is_verification_result(result: ToolResult) -> bool:
    if result.tool_name in _STRUCTURED_VERIFY_TOOLS:
        if result.tool_name == "run_command":
            joined = _command_text(result)
            return bool(_VERIFY_REQUEST_RE.search(joined) or _BASH_VERIFY_RE.search(joined))
        return True
    if result.tool_name == "bash":
        return bool(_BASH_VERIFY_RE.search(_command_text(result)))
    return False


def _result_verification_categories(result: ToolResult) -> set[VerificationCategory]:
    cats: set[VerificationCategory] = {"generic"}
    if result.tool_name in {"run_tests", "run_visible_tests", "run_reproduction"}:
        cats.add("test")
        return cats
    if result.tool_name == "run_linter":
        cats.add("lint")
        return cats
    if result.tool_name == "check_syntax":
        return cats
    cmd = _command_text(result)
    if _CAT_TEST_RE.search(cmd):
        cats.add("test")
    if _CAT_BUILD_RE.search(cmd):
        cats.add("build")
    if _CAT_LINT_RE.search(cmd):
        cats.add("lint")
    if _CAT_TYPE_RE.search(cmd):
        cats.add("typecheck")
    return cats


def _verification_passed(result: ToolResult) -> bool:
    exit_code = result.data.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return result.status == "ok" and exit_code == 0
    return result.status == "ok"


def _verification_failed(result: ToolResult) -> bool:
    exit_code = result.data.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        return True
    return result.status in {"error", "cancelled", "unknown"} or result.data.get("code") == "COMMAND_TIMEOUT"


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


def _is_exempt_at(path: str, edit_index: int, exemptions: tuple[PathExemption, ...]) -> bool:
    for ex in exemptions:
        if edit_index < ex.after_result_index:
            continue
        if not ex.paths or any(_path_matches(path, allowed) for allowed in ex.paths):
            return True
    return False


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
    edited_events: list[tuple[int, str]] = []
    edited_paths: set[str] = set()
    for idx, result in enumerate(results):
        changed = _edited_paths_from_result(result)
        if changed:
            last_edit_index = idx
            for p in changed:
                edited_events.append((idx, p))
                edited_paths.add(p)
    if evidence is not None and evidence.edits:
        for raw_path in evidence.edits:
            norm = _normalize_path(raw_path)
            if norm not in edited_paths:
                edited_paths.add(norm)
                edited_events.append((max(0, last_edit_index), norm))

    candidate_sha = (
        fingerprint(evidence.edits)
        if (evidence is not None and evidence.edits)
        else (fingerprint(sorted(edited_paths)) if edited_paths else None)
    )

    last_pass_index = -1
    post_edit_passes = 0
    passed_categories: set[VerificationCategory] = set()
    any_verification_executed = False
    unresolved_by_key: dict[str, ToolResult] = {}
    for idx, result in enumerate(results):
        if _is_verification_result(result):
            any_verification_executed = True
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
            passed_categories.update(_result_verification_categories(result))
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
            if req.scope == "semantic":
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "unknown",
                        "semantic constraint cannot be verified mechanically from path receipts alone",
                        req.source_index,
                    )
                )
                continue
            violated: list[str] = []
            for edit_idx, edited in edited_events:
                if edit_idx < req.after_result_index:
                    continue
                if req.scope == "any_file":
                    if not _is_exempt_at(edited, edit_idx, req.exemptions) and edited not in violated:
                        violated.append(edited)
                else:
                    if (
                        any(_path_matches(edited, target) for target in req.paths)
                        and not _is_exempt_at(edited, edit_idx, req.exemptions)
                        and edited not in violated
                    ):
                        violated.append(edited)
            if violated:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "violated",
                        f"modified restricted path(s): {', '.join(violated)}",
                        req.source_index,
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="NEGATIVE_CONSTRAINT_VIOLATION",
                        summary=f"Restricted path(s) were modified ({', '.join(violated)}), conflicting with '{req.text}'.",
                        requirement_id=req.id,
                    )
                )
            elif req.superseded_after is not None:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "superseded",
                        "constraint superseded by a later user update with no prior violation",
                        req.source_index,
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
                        req.source_index,
                    )
                )
        elif req.kind == "forbid_verification":
            if any_verification_executed:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "violated",
                        "verification command was executed despite explicit prohibition",
                        req.source_index,
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="FORBIDDEN_VERIFICATION_EXECUTED",
                        summary=f"A verification command ran despite '{req.text}'.",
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
                        "no verification command executed",
                        req.source_index,
                    )
                )
        elif req.kind == "no_verification":
            statuses.append(
                RequirementStatus(
                    req.id,
                    req.kind,
                    req.text,
                    "not_applicable",
                    "verification explicitly exempted by user",
                    req.source_index,
                )
            )
        elif req.kind == "verification":
            if req.superseded_after is not None:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "superseded",
                        "verification requirement exempted by a later user update",
                        req.source_index,
                    )
                )
                continue
            needed = req.categories or ("generic",)
            missing_cats = [cat for cat in needed if cat not in passed_categories]
            if post_edit_passes > 0 and not unresolved_by_key and not missing_cats:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "verified",
                        f"{post_edit_passes} passing verification receipt(s) covering {', '.join(needed)}",
                        req.source_index,
                    )
                )
            else:
                detail = (
                    f"missing passing verification receipt(s) for: {', '.join(missing_cats)}"
                    if missing_cats
                    else "no clean passing verification receipt after the latest change"
                )
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "unverified",
                        detail,
                        req.source_index,
                    )
                )
                if not any(g.code in {"STALE_VERIFICATION", "UNRESOLVED_CHECK_FAILURE"} for g in gaps):
                    gaps.append(
                        CompletionGap(
                            code="MISSING_VERIFICATION_EVIDENCE",
                            summary=f"Prompt requires verification ('{req.text}'): {detail}.",
                            requirement_id=req.id,
                        )
                    )
        elif req.kind == "deliverable_path":
            missing_paths: list[str] = []
            for path in req.paths:
                matched_observed = any(_path_matches(obs, path) for obs in observed)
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
                        req.source_index,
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
                        req.source_index,
                    )
                )
        else:
            statuses.append(
                RequirementStatus(
                    req.id,
                    req.kind,
                    req.text,
                    "unknown",
                    "free-form clause cannot be verified mechanically",
                    req.source_index,
                )
            )

    return CompletionGateReport(
        passed=not gaps,
        candidate_edit_sha256=candidate_sha,
        requirements=tuple(statuses),
        gaps=tuple(gaps),
    )
