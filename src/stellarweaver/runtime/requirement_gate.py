"""Requirement-driven completion gate backed strictly by public prompt and observed tool receipts."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.policy.risk import fingerprint
from stellarweaver.runtime.task_evidence import TaskEvidence
from stellarweaver.runtime.verification_receipts import (
    _NON_VERIFY_PROGRAMS,
    _SHELL_SEP_RE,
    CheckIdentity,
    VerificationCategory,
    _bin_name,
    _unwrap_tokens,
    parse_tool_receipt,
)
from stellarweaver.tools.workspace import ToolError, Workspace

RequirementKind = Literal[
    "deliverable_path",
    "verification",
    "negative_constraint",
    "no_verification",
    "forbid_verification",
    "ambiguous_exemption",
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

_DEFENSIVE_MAX_ITEMS = 2048
_MAX_REMINDER_REQUIREMENTS = 12
_MAX_REMINDER_GAPS = 8
_MAX_REMINDER_CHARS = 1800

_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、])\s+(?P<body>.+?)\s*$")
_PROTECTED_SPAN_RE = re.compile(r"`[^`\n]+`|\"[^\"\n]+\"|'[^'\n]+'")
_COMMA_CLAUSE_SPLIT_RE = re.compile(
    r"\s*[，,]\s*(?=(?:不要|不用|无需|不需要|不得|禁止|不允许|勿|切勿|允许|可以|现在|请|并|且|同时|但是|但|另外|再|重新|"
    r"do not|don't|must not|never|no need|skip|without|allow|you may|please|rerun|re-run|and\s+(?:run|do|don't|never|skip)))",
    re.IGNORECASE,
)

_QUOTED_OR_BARE_TOKEN_RE = re.compile(
    r"`(?P<bt>[^`\n]+)`|\"(?P<dq>[^\"\n]+)\"|'(?P<sq>[^'\n]+)'|(?P<raw>[^\s，,、。！？；;()（）\[\]{}<>]+)"
)
_ROOT_KNOWN_FILES = frozenset({"Dockerfile", "Makefile", "Procfile", "Jenkinsfile", "LICENSE", "README"})
_BARE_FILE_EXT_RE = re.compile(
    r"^(?:\.[A-Za-z0-9][A-Za-z0-9._-]*|[\w\u4e00-\u9fff.-]+\.[A-Za-z][A-Za-z0-9]{0,9})$"
)
_DIR_PATH_RE = re.compile(
    r"^(?:\.?[\w\u4e00-\u9fff.-]+/)+[\w\u4e00-\u9fff.-]+(?:\.[A-Za-z0-9]{1,10})?$"
)

_NEGATIVE_EDIT_RE = re.compile(
    r"(?:\b(?:do not|don't|must not|never)\s+(?:modify|edit|change|touch|alter|delete|write)\b|"
    r"(?:不要|不允许|不可以|不得|禁止|切勿|勿)\s*(?:修改|改动|编辑|更新))",
    re.IGNORECASE,
)
_ANY_FILE_SCOPE_RE = re.compile(
    r"(?:\b(?:any\s+(?:files?|code|sources?)|all\s+files?|anything|the\s+(?:repo|repository|codebase|workspace)|read[- ]?only)\b|"
    r"任何文件|所有文件|全部文件|任何代码|文件|代码|仓库)",
    re.IGNORECASE,
)
_ALLOW_EDIT_RE = re.compile(
    r"(?:\b(?:allow(?:ed|ing)?|you may|can now|now allow(?:ed)?|ok(?:ay)? to|permit(?:ted|ting)?|feel free to)\s+"
    r"(?:to\s+)?(?:modify|modifying|edit|editing|change|changing|touch|touching|update|updating|write|writing)\b|"
    r"(?:现在)?(?:允许|可以|放开|准许)(?:你)?(?:修改|改动|编辑|更新))",
    re.IGNORECASE,
)
_EXPLICIT_GLOBAL_ALLOW_RE = re.compile(
    r"(?:\b(?:all\s+files?|any\s+files?|everything|entire\s+(?:repo|repository|workspace|codebase)|whole\s+(?:repo|workspace))\b|"
    r"所有文件|全部文件|任何文件|任意文件|整个仓库|整个工作区)",
    re.IGNORECASE,
)
_FORBID_ACTION_RE = re.compile(
    r"(?:不要|禁止|不得|不允许|不可以|别|勿|切勿)\s*(?:再)?(?:运行|跑|执行|做|触发|进行)|"
    r"\b(?:do not|don't|must not|never)\s+(?:run|execute|perform|trigger)\b",
    re.IGNORECASE,
)
_EXEMPT_ACTION_RE = re.compile(
    r"(?:不用|无需|不需要|免除|跳过)\s*(?:再)?(?:运行|跑|执行|做|进行)?|"
    r"\b(?:no need to|don't need to|do not need to|without running|skip(?:ping)?)\b",
    re.IGNORECASE,
)
_POSSIBLE_NEGATION_RE = re.compile(
    r"(?:不要|禁止|不得|不允许|不可以|别|勿)|\b(?:do not|don't|must not|never|avoid)\b",
    re.IGNORECASE,
)
_FORBID_VERIFY_RE = re.compile(
    r"(?:\b(?:do not|don't|must not|never)\s+(?:run|execute|perform|trigger)\s+(?:any\s+)?(?:tests?|testing|pytest|unittest|checks?|verification|build|lint|typecheck|mypy)\b|"
    r"(?:不要|禁止|不得|不允许)(?:运行|跑|执行)(?:任何)?(?:测试|单测|验证|检查|构建|编译|lint|类型检查))",
    re.IGNORECASE,
)
_NO_VERIFY_RE = re.compile(
    r"(?:\b(?:no need to|don't need to|do not need to|without running|skip(?:ping)?|no)\s+"
    r"(?:any\s+)?(?:tests?|testing|pytest|unittest|verification|checks?|build|lint|typecheck)\b|"
    r"(?:不用|无需|不需要|暂(?:时)?不用|先不用|免除)(?:做|跑|运行|执行)?(?:任何)?(?:测试|单测|验证|检查|构建|编译|lint|类型检查))",
    re.IGNORECASE,
)
_VERIFY_REQUEST_RE = re.compile(
    r"(?:\b(?:pytest|unittest|test(?:s)?|lint|ruff|eslint|mypy|pyright|basedpyright|typecheck|build|compile|verify|verification)\b|"
    r"单测|测试|验证|编译|构建|检查)",
    re.IGNORECASE,
)
_RERUN_RE = re.compile(
    r"(?:\b(?:re-?run|run\s+again|re-?verify|re-?test|re-?check)\b|重新(?:运行|跑|执行|验证|测试|检查)|再(?:跑|运行|验证|测)一次)",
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
_CLAIM_TEST_RE = re.compile(
    r"(?:\b(?:all\s+tests?\s+(?:pass|passed)|tests?\s+(?:pass|passed)|pytest\s+(?:pass|passed)|unittest\s+(?:pass|passed))\b|"
    r"(?:全部|所有)?(?:测试|单测)(?:均)?(?:已)?通过)",
    re.IGNORECASE,
)
_CLAIM_BUILD_RE = re.compile(
    r"(?:\b(?:build\s+(?:succeeded|passed)|compiled?\s+(?:successfully|cleanly))\b|"
    r"(?:编译|构建)(?:均)?(?:已)?(?:通过|成功))",
    re.IGNORECASE,
)
_CLAIM_LINT_RE = re.compile(
    r"(?:\b(?:lint(?:er|ing)?\s+(?:pass|passed|clean)|ruff\s+(?:pass|passed|clean))\b|"
    r"(?:代码规范|风格检查|lint)\s*(?:均)?(?:已)?通过)",
    re.IGNORECASE,
)
_CLAIM_TYPE_RE = re.compile(
    r"(?:\b(?:typecheck(?:ing)?\s+(?:pass|passed|clean)|mypy\s+(?:pass|passed|clean)|pyright\s+(?:pass|passed|clean))\b|"
    r"类型检查(?:均)?(?:已)?通过)",
    re.IGNORECASE,
)
_CLAIM_GENERIC_RE = re.compile(
    r"(?:\b(?:all\s+checks?\s+(?:pass|passed)|verified\s+passing)\b|验证(?:均)?(?:已)?通过)",
    re.IGNORECASE,
)
_EDIT_TOOLS = frozenset({"edit_file", "create_file", "apply_patch"})


@dataclass(frozen=True)
class PathExemption:
    scope: Literal["explicit_global", "resolved_paths"]
    paths: tuple[str, ...]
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
    require_after_index: int = 0
    ended_at_result_index: int | None = None
    exemptions: tuple[PathExemption, ...] = ()
    superseded_categories: tuple[VerificationCategory, ...] = ()
    superseded_after: int | None = None
    coverage_incomplete: bool = False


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
    coverage_incomplete: bool = False
    zero_tests_observed: bool = False

    def telemetry(self) -> JSONDict:
        return {
            "passed": self.passed,
            "candidate_edit_sha256": self.candidate_edit_sha256,
            "requirement_count": len(self.requirements),
            "gap_count": len(self.gaps),
            "gap_codes": [gap.code for gap in self.gaps],
            "coverage_incomplete": self.coverage_incomplete,
        }

    def reminder_message(self) -> str:
        lines = [
            "Before finishing, reconcile the following completion-gate checks against the current workspace candidate and observed tool receipts:",
        ]
        gap_priority = {
            "NEGATIVE_CONSTRAINT_VIOLATION": 0,
            "FORBIDDEN_VERIFICATION_EXECUTED": 1,
            "UNRESOLVED_CHECK_FAILURE": 2,
            "UNSUPPORTED_PASS_CLAIM": 3,
            "STALE_VERIFICATION": 4,
            "MISSING_VERIFICATION_EVIDENCE": 5,
            "UNVERIFIED_DELIVERABLE_PATH": 6,
            "REQUIREMENT_COVERAGE_INCOMPLETE": 7,
        }
        ordered_gaps = sorted(self.gaps, key=lambda g: gap_priority.get(g.code, 9))
        shown_gaps = ordered_gaps[:_MAX_REMINDER_GAPS]
        for gap in shown_gaps:
            prefix = f"[{gap.requirement_id}] " if gap.requirement_id else ""
            lines.append(f"- {prefix}{gap.code}: {gap.summary}")
        if len(ordered_gaps) > len(shown_gaps):
            lines.append(f"- ... ({len(ordered_gaps) - len(shown_gaps)} more gap(s) omitted)")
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
            )
            shown_reqs = ordered[:_MAX_REMINDER_REQUIREMENTS]
            lines.append("")
            lines.append("Public requirement checklist:")
            for req in shown_reqs:
                lines.append(f"- {req.id} ({req.status}): {req.text} — {req.evidence_note}")
            if len(ordered) > len(shown_reqs):
                lines.append(f"- ... ({len(ordered) - len(shown_reqs)} more item(s) omitted)")
        lines.append("")
        if self.zero_tests_observed and any(
            gap.code == "MISSING_VERIFICATION_EVIDENCE" for gap in self.gaps
        ):
            lines.append(
                "Note: the configured test runner discovered 0 tests in this repository; do not repeat empty test-runner calls. "
                "Use an explicit assertion-checked verification (e.g. run_python_snippet with import + assert) or clearly report that no test suite exists."
            )
        lines.append(
            "Verify or fix only the flagged items above on the current candidate without repeating already-passing checks. "
            "If an item cannot be verified under the current permissions or environment, state that explicitly instead of claiming it passed."
        )
        text = "\n".join(lines)
        if len(text) > _MAX_REMINDER_CHARS:
            omitted_note = "\n...(truncated; additional items omitted)"
            return text[: _MAX_REMINDER_CHARS - len(omitted_note)].rstrip() + omitted_note
        return text


def _strip_paired_wrappers(value: str) -> str:
    s = value.strip()
    pairs = (("`", "`"), ('"', '"'), ("'", "'"), ("(", ")"), ("[", "]"))
    changed = True
    while changed and len(s) >= 2:
        changed = False
        for left, right in pairs:
            if s.startswith(left) and s.endswith(right):
                s = s[1:-1].strip()
                changed = True
    return s


def _normalize_relative_path(raw: str) -> str | None:
    """Normalize a workspace-relative path while preserving hidden dotfiles and rejecting unsafe paths."""
    cleaned = _strip_paired_wrappers(raw).rstrip(",;:!?。！？；")
    if not cleaned:
        return None
    if cleaned.startswith(("http://", "https://", "file://")):
        return None
    normalized = cleaned.replace("\\", "/")
    if any(ch in normalized for ch in ("\0", "\n", "\r", "*", "?")):
        return None
    # Reject absolute POSIX/UNC paths and Windows drive paths.
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return None
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.rstrip("/")
    if not normalized or normalized == ".":
        return None
    parts = normalized.split("/")
    if any(part in {"", ".."} for part in parts):
        return None
    return "/".join(parts)


def _normalize_observed_path(raw: str) -> str:
    cleaned = _strip_paired_wrappers(raw).replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/")


def _looks_like_path_candidate(token: str, *, quoted: bool) -> bool:
    if not token:
        return False
    if token in _ROOT_KNOWN_FILES:
        return True
    if "/" in token or "\\" in token:
        return True
    if _BARE_FILE_EXT_RE.fullmatch(token):
        return True
    if quoted and "." in token and not token.endswith("."):
        return True
    return False


def _is_unsafe_path_attempt(token: str) -> bool:
    t = _strip_paired_wrappers(token).rstrip(",;:!?。！？；").replace("\\", "/")
    if not t or t.startswith(("http://", "https://")):
        return False
    if t.startswith("/") and len(t) > 1 and ("/" in t[1:] or "." in t[1:]):
        return True
    if re.match(r"^[A-Za-z]:/", t):
        return True
    if ".." in t.split("/"):
        return True
    if ("*" in t or "?" in t) and ("/" in t or "." in t):
        return True
    return False


def _extract_paths(text: str) -> tuple[tuple[str, ...], bool]:
    """Return (resolved_safe_relative_paths, rejected_unsafe_path_attempt)."""
    found: list[str] = []
    seen: set[str] = set()
    had_unsafe = False
    # Chinese prose often has no whitespace before the object of an edit verb.
    action = _NEGATIVE_EDIT_RE.search(text) or _ALLOW_EDIT_RE.search(text)
    if action:
        text = text[action.end():].lstrip(" ：:")
    for match in _QUOTED_OR_BARE_TOKEN_RE.finditer(text):
        quoted = match.group("raw") is None
        token = match.group("bt") or match.group("dq") or match.group("sq") or match.group("raw") or ""
        token = token.strip()
        if not token:
            continue
        if _is_unsafe_path_attempt(token):
            had_unsafe = True
            continue
        cleaned_raw = token.rstrip(",;:!?。！？；")
        if not quoted and cleaned_raw.endswith(".") and not cleaned_raw.endswith(".."):
            cleaned_raw = cleaned_raw[:-1]
        if not _looks_like_path_candidate(cleaned_raw, quoted=quoted):
            continue
        # For unquoted bare tokens with slash, require valid directory-path syntax.
        if not quoted and "/" in cleaned_raw and not _DIR_PATH_RE.fullmatch(
            cleaned_raw.lstrip("./") if cleaned_raw.startswith("./") else cleaned_raw
        ):
            continue
        normalized = _normalize_relative_path(cleaned_raw)
        if normalized is None:
            had_unsafe = True
            continue
        if normalized not in seen:
            seen.add(normalized)
            found.append(normalized)
    return tuple(found), had_unsafe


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


def _split_protected_sentences(block: str) -> list[str]:
    """Split prose into clauses without breaking paths, backticks, or quoted strings."""
    placeholders: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"\x00SPAN{idx}\x00"

    masked = _PROTECTED_SPAN_RE.sub(_stash, block)
    out: list[str] = []
    for sentence in re.split(r"(?<=[。！？；])|(?<=[.!?;])(?:\s+|$)|\n+", masked):
        piece = sentence.strip()
        if not piece:
            continue
        for sub in _COMMA_CLAUSE_SPLIT_RE.split(piece):
            sub_clean = sub.strip()
            if not sub_clean:
                continue
            restored = re.sub(
                r"\x00SPAN(\d+)\x00", lambda m: placeholders[int(m.group(1))], sub_clean
            )
            if restored.strip():
                out.append(restored.strip())
    return out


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
        for part in _split_protected_sentences(block):
            clauses.append((part, False))

    for raw_line in source.splitlines():
        match = _LIST_ITEM_RE.match(raw_line)
        if match:
            flush_prose()
            body = match.group("body").strip()
            if body:
                sub_parts = _split_protected_sentences(body)
                for part in (sub_parts or [body]):
                    clauses.append((part, True))
        else:
            prose_lines.append(raw_line)
    flush_prose()
    return clauses


def _path_matches(edited: str, target: str, *, case_insensitive: bool = False) -> bool:
    """Exact workspace-relative path matching (never suffix-match subdirectories)."""
    left = _normalize_observed_path(edited)
    right = _normalize_observed_path(target)
    if case_insensitive:
        return left.casefold() == right.casefold()
    return left == right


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
    coverage_incomplete = False

    def apply_allow_override(
        allow_paths: tuple[str, ...],
        *,
        explicit_global: bool,
        had_unsafe: bool,
        after_idx: int,
        reason: str,
        source_index: int,
    ) -> None:
        if explicit_global and not had_unsafe:
            exemption = PathExemption(
                scope="explicit_global", paths=(), after_result_index=after_idx, reason=reason
            )
            for i, existing in enumerate(items):
                if existing.kind != "negative_constraint":
                    continue
                items[i] = replace(
                    existing,
                    exemptions=(*existing.exemptions, exemption),
                    superseded_after=after_idx,
                )
            return
        if allow_paths and not had_unsafe:
            exemption = PathExemption(
                scope="resolved_paths",
                paths=allow_paths,
                after_result_index=after_idx,
                reason=reason,
            )
            for i, existing in enumerate(items):
                if existing.kind != "negative_constraint":
                    continue
                if existing.scope == "any_file":
                    # Preserve global restriction while carving out only explicitly resolved paths.
                    items[i] = replace(existing, exemptions=(*existing.exemptions, exemption))
                elif existing.scope == "paths":
                    if any(_path_matches(p, allowed) for p in existing.paths for allowed in allow_paths):
                        all_covered = all(
                            any(_path_matches(p, allowed) for allowed in allow_paths)
                            for p in existing.paths
                        )
                        items[i] = replace(
                            existing,
                            exemptions=(*existing.exemptions, exemption),
                            superseded_after=(after_idx if all_covered else existing.superseded_after),
                        )
            return
        # Unresolved or unsafe path exemption: DO NOT lift any existing restriction; record unknown.
        add_item(
            "ambiguous_exemption",
            reason,
            (),
            scope="semantic",
            categories=(),
            source_index=source_index,
            after_result_index=after_idx,
            seen_in_source=set(),
        )

    def apply_verification_exemption(
        categories: tuple[VerificationCategory, ...], after_idx: int
    ) -> None:
        all_cats = "generic" in categories
        for i, existing in enumerate(items):
            if existing.kind != "verification":
                continue
            target_cats = existing.categories or ("generic",)
            if all_cats:
                sup = tuple(dict.fromkeys((*existing.superseded_categories, *target_cats)))
                items[i] = replace(existing, superseded_categories=sup, superseded_after=after_idx)
            else:
                matched = tuple(cat for cat in target_cats if cat in categories)
                if not matched:
                    continue
                sup = tuple(dict.fromkeys((*existing.superseded_categories, *matched)))
                fully_covered = all(cat in sup for cat in target_cats)
                items[i] = replace(
                    existing,
                    superseded_categories=sup,
                    superseded_after=(after_idx if fully_covered else existing.superseded_after),
                )

    def end_forbid_verification(
        categories: tuple[VerificationCategory, ...], after_idx: int
    ) -> None:
        all_cats = "generic" in categories
        for i, existing in enumerate(items):
            if existing.kind != "forbid_verification" or existing.ended_at_result_index is not None:
                continue
            forbid_cats = existing.categories or ("generic",)
            if all_cats or any(c in forbid_cats for c in categories):
                items[i] = replace(existing, ended_at_result_index=after_idx)

    def add_item(
        kind: RequirementKind,
        text: str,
        paths: tuple[str, ...],
        *,
        scope: ConstraintScope,
        categories: tuple[VerificationCategory, ...],
        source_index: int,
        after_result_index: int,
        seen_in_source: set[str],
        require_after_index: int = 0,
    ) -> None:
        nonlocal coverage_incomplete
        compact = " ".join(text.split())[:160]
        if not compact:
            return
        key = f"{kind}:{scope}:{','.join(paths)}:{','.join(categories)}:{compact.lower()}"
        if key in seen_in_source:
            return
        seen_in_source.add(key)
        if len(items) >= _DEFENSIVE_MAX_ITEMS:
            coverage_incomplete = True
            # Evict oldest non-constraint clause so newer constraints are never silently dropped.
            evict_idx = next(
                (
                    i
                    for i, existing in enumerate(items)
                    if existing.kind not in {"negative_constraint", "forbid_verification"}
                ),
                0,
            )
            items.pop(evict_idx)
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
                require_after_index=require_after_index,
            )
        )

    for source_index, after_idx, source in normalized_sources:
        if not source or not source.strip():
            continue
        # Deduplication is strictly scoped within one input source so repeated bans across turns take effect.
        seen_in_source: set[str] = set()
        for body, is_list_item in _iter_clauses(source):
            paths, had_unsafe = _extract_paths(body)
            emitted_any = False

            # 1) Steering edit exemption (only if not also stating an edit ban in the same clause).
            if source_index > 0 and _ALLOW_EDIT_RE.search(body) and not _NEGATIVE_EDIT_RE.search(body):
                apply_allow_override(
                    paths,
                    explicit_global=bool(_EXPLICIT_GLOBAL_ALLOW_RE.search(body)),
                    had_unsafe=had_unsafe,
                    after_idx=after_idx,
                    reason=" ".join(body.split())[:120],
                    source_index=source_index,
                )
                emitted_any = True

            # 2) Edit negative constraint (can coexist with verification clauses in one sentence).
            if _NEGATIVE_EDIT_RE.search(body):
                if paths:
                    scope: ConstraintScope = "paths"
                elif _ANY_FILE_SCOPE_RE.search(body):
                    scope = "any_file"
                else:
                    scope = "semantic"
                add_item(
                    "negative_constraint",
                    body,
                    paths,
                    scope=scope,
                    categories=(),
                    source_index=source_index,
                    after_result_index=after_idx,
                    seen_in_source=seen_in_source,
                )
                emitted_any = True

            # 3) Verification forbid / exempt / request (mutually exclusive within a single clause).
            # Normalize the command boundary for e.g. 不要运行pytest and 不用跑 npm run build.
            exempt = _EXEMPT_ACTION_RE.search(body)
            forbid = _FORBID_ACTION_RE.search(body)
            action = exempt or forbid
            verify_text = body[action.end():] if action else body
            # Python's Unicode word boundaries don't separate Chinese and Latin
            # letters, e.g. "请运行pytest" or "pytest和build".
            verify_text = re.sub(
                r"(?<=[\u4e00-\u9fff])(?=[a-zA-Z])|(?<=[a-zA-Z])(?=[\u4e00-\u9fff])",
                " ",
                verify_text.strip(),
            )
            cats = _extract_verification_categories(verify_text)
            mentions_check = bool(_VERIFY_REQUEST_RE.search(verify_text)) or cats != ("generic",)
            if _FORBID_VERIFY_RE.search(body) or (
                forbid and mentions_check
            ):
                apply_verification_exemption(cats, after_idx)
                # Each ban has its own time interval, including generic checks when
                # a broad ban is subsequently relaxed for just one framework.
                if cats == ("generic",):
                    cats = ("test", "build", "lint", "typecheck", "generic")
                for category in cats:
                    add_item(
                        "forbid_verification",
                        body,
                        (),
                        scope="paths",
                        categories=(category,),
                        source_index=source_index,
                        after_result_index=after_idx,
                        seen_in_source=seen_in_source,
                    )
                emitted_any = True
            elif _NO_VERIFY_RE.search(body) or (
                exempt and mentions_check
            ):
                apply_verification_exemption(cats, after_idx)
                add_item(
                    "no_verification",
                    body,
                    (),
                    scope="paths",
                    categories=cats,
                    source_index=source_index,
                    after_result_index=after_idx,
                    seen_in_source=seen_in_source,
                )
                emitted_any = True
            elif not emitted_any and (_POSSIBLE_NEGATION_RE.search(body) or action):
                # Ambiguous negative prose must not turn into a positive verification
                # request or terminate an active ban.
                add_item(
                    "clause", body, (), scope="semantic", categories=(),
                    source_index=source_index, after_result_index=after_idx,
                    seen_in_source=seen_in_source,
                )
                emitted_any = True
            elif (
                not emitted_any
                and _VERIFY_REQUEST_RE.search(verify_text)
                and not re.match(
                    r"^\s*(?:验证状态(?:为|是)|verification\s+status\s+(?:is|:))",
                    body,
                    re.IGNORECASE,
                )
            ):
                if source_index > 0:
                    end_forbid_verification(cats, after_idx)
                req_after = after_idx if _RERUN_RE.search(body) else 0
                add_item(
                    "verification",
                    body,
                    (),
                    scope="paths",
                    categories=cats,
                    source_index=source_index,
                    after_result_index=after_idx,
                    seen_in_source=seen_in_source,
                    require_after_index=req_after,
                )
                emitted_any = True

            # 4) Deliverable path or general list clause if nothing higher-priority matched.
            if not emitted_any:
                if paths:
                    add_item(
                        "deliverable_path",
                        body,
                        paths,
                        scope="paths",
                        categories=(),
                        source_index=source_index,
                        after_result_index=after_idx,
                        seen_in_source=seen_in_source,
                    )
                elif is_list_item:
                    add_item(
                        "clause",
                        body,
                        (),
                        scope="paths",
                        categories=(),
                        source_index=source_index,
                        after_result_index=after_idx,
                        seen_in_source=seen_in_source,
                    )

    if coverage_incomplete and items:
        items[-1] = replace(items[-1], coverage_incomplete=True)
    # Re-assign stable sequential IDs after any defensive eviction.
    return tuple(replace(item, id=f"R{i + 1}") for i, item in enumerate(items))


def _claimed_categories(final_text: str) -> set[VerificationCategory]:
    text = final_text or ""
    claimed: set[VerificationCategory] = set()
    if _CLAIM_TEST_RE.search(text):
        claimed.add("test")
    if _CLAIM_BUILD_RE.search(text):
        claimed.add("build")
    if _CLAIM_LINT_RE.search(text):
        claimed.add("lint")
    if _CLAIM_TYPE_RE.search(text):
        claimed.add("typecheck")
    if _CLAIM_GENERIC_RE.search(text):
        claimed.add("generic")
    return claimed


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
                    paths.append(_normalize_observed_path(entry["path"]))
        return paths
    path = result.data.get("path")
    if isinstance(path, str) and result.data.get("before_sha256") != result.data.get("after_sha256"):
        return [_normalize_observed_path(path)]
    return []


def _observed_paths(results: Sequence[ToolResult]) -> set[str]:
    seen: set[str] = set()
    for result in results:
        if result.status != "ok":
            continue
        path = result.data.get("path")
        if isinstance(path, str):
            seen.add(_normalize_observed_path(path))
        entries = result.data.get("files")
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    seen.add(_normalize_observed_path(entry["path"]))
    return seen


def _is_exempt_at(
    path: str,
    edit_index: int,
    exemptions: tuple[PathExemption, ...],
    *,
    case_insensitive: bool,
) -> bool:
    for ex in exemptions:
        if edit_index < ex.after_result_index:
            continue
        if ex.scope == "explicit_global":
            return True
        if ex.scope == "resolved_paths" and any(
            _path_matches(path, allowed, case_insensitive=case_insensitive) for allowed in ex.paths
        ):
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
    case_insensitive = workspace is not None and os.name == "nt"
    coverage_incomplete = any(req.coverage_incomplete for req in requirements)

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
            norm = _normalize_observed_path(raw_path)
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
    latest_pass_index_by_category: dict[VerificationCategory, int] = {}
    executed_verifications: list[tuple[int, frozenset[VerificationCategory], str]] = []
    parsed_operation_ids: set[str] = set()
    parsed_legacy_keys: set[tuple[str, str, str, str]] = set()
    unresolved_identities: dict[CheckIdentity, str] = {}
    unresolved_labels: dict[str, str] = {}

    zero_tests_observed = False
    for idx, result in enumerate(results):
        receipt = parse_tool_receipt(result, idx)
        if not receipt.is_verification:
            continue
        if receipt.zero_tests and receipt.observed == "unconfirmed":
            zero_tests_observed = True
        parsed_operation_ids.add(receipt.operation_id)
        if receipt.identity.kind == "structured":
            parsed_legacy_keys.add(
                (
                    receipt.identity.tool,
                    receipt.identity.target,
                    receipt.identity.selector,
                    receipt.identity.keyword,
                )
            )
        elif receipt.identity.kind == "command":
            parsed_legacy_keys.add(
                ("run_command", receipt.identity.cwd, " ".join(receipt.identity.argv[:6]), "")
            )
        if receipt.executed:
            executed_verifications.append((idx, receipt.categories, receipt.identity.label()))
        if receipt.observed in {"failed", "timed_out", "cancelled"}:
            unresolved_identities[receipt.identity] = receipt.identity.label()
        elif receipt.valid_pass:
            resolved_keys = [
                prior_id
                for prior_id in unresolved_identities
                if receipt.identity.can_resolve(prior_id)
            ]
            for prior_id in resolved_keys:
                unresolved_identities.pop(prior_id, None)
            if idx <= last_edit_index:
                last_pass_index = idx
            else:
                last_pass_index = idx
                post_edit_passes += 1
                passed_categories.update(receipt.categories)
                for cat in receipt.categories:
                    latest_pass_index_by_category[cat] = idx
                if receipt.categories - {"syntax"}:
                    passed_categories.add("generic")
                    latest_pass_index_by_category["generic"] = idx

    for label in unresolved_identities.values():
        unresolved_labels[label] = label

    if evidence is not None:
        for test_key, failure in evidence.unresolved_failures.items():
            op_id = failure.get("operation_id")
            if isinstance(op_id, str) and op_id in parsed_operation_ids:
                continue
            if test_key in parsed_legacy_keys:
                continue
            label = ":".join(part for part in test_key if part)
            if label and label not in unresolved_labels:
                unresolved_labels[label] = label

    observed = _observed_paths(results)
    gaps: list[CompletionGap] = []
    statuses: list[RequirementStatus] = []

    if coverage_incomplete:
        gaps.append(
            CompletionGap(
                code="REQUIREMENT_COVERAGE_INCOMPLETE",
                summary="Input exceeded defensive requirement tracking limit; review full prompt manually.",
            )
        )

    has_edits = last_edit_index >= 0 or bool(edited_paths)
    if has_edits and last_pass_index <= last_edit_index and last_pass_index >= 0:
        gaps.append(
            CompletionGap(
                code="STALE_VERIFICATION",
                summary="Files were modified after the last passing verification check; re-verify the current candidate.",
            )
        )

    if unresolved_labels:
        sample_names = ", ".join(list(unresolved_labels.keys())[:3])
        gaps.append(
            CompletionGap(
                code="UNRESOLVED_CHECK_FAILURE",
                summary=f"Failing verification check(s) remain unresolved on the current candidate: {sample_names}.",
            )
        )

    claimed = _claimed_categories(final_text or "")
    if claimed:
        unsupported_claims = sorted(
            cat for cat in claimed if cat not in passed_categories or bool(unresolved_labels)
        )
        if unsupported_claims or post_edit_passes == 0:
            detail = (
                f"unverified category claim(s): {', '.join(unsupported_claims)}"
                if unsupported_claims
                else "no clean passing verification receipt exists for the current candidate"
            )
            gaps.append(
                CompletionGap(
                    code="UNSUPPORTED_PASS_CLAIM",
                    summary=f"The final response claims checks passed ({detail}).",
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
            violated_entries: list[str] = []
            for edit_idx, edited in edited_events:
                if edit_idx < req.after_result_index:
                    continue
                if req.scope == "any_file":
                    if not _is_exempt_at(
                        edited, edit_idx, req.exemptions, case_insensitive=case_insensitive
                    ):
                        entry = f"{edited} (result #{edit_idx})"
                        if entry not in violated_entries:
                            violated_entries.append(entry)
                else:
                    if any(
                        _path_matches(edited, target, case_insensitive=case_insensitive)
                        for target in req.paths
                    ) and not _is_exempt_at(
                        edited, edit_idx, req.exemptions, case_insensitive=case_insensitive
                    ):
                        entry = f"{edited} (result #{edit_idx})"
                        if entry not in violated_entries:
                            violated_entries.append(entry)
            if violated_entries:
                joined = ", ".join(violated_entries)
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "violated",
                        f"modified restricted path(s): {joined}",
                        req.source_index,
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="NEGATIVE_CONSTRAINT_VIOLATION",
                        summary=f"Restricted path(s) were modified ({joined}), conflicting with '{req.text}'.",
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
        elif req.kind == "ambiguous_exemption":
            statuses.append(
                RequirementStatus(
                    req.id,
                    req.kind,
                    req.text,
                    "unknown",
                    "exemption scope could not be safely resolved; prior restrictions retained",
                    req.source_index,
                )
            )
        elif req.kind == "forbid_verification":
            forbid_cats = set(req.categories or ("generic",))
            violating_runs: list[str] = []
            for res_idx, res_cats, res_label in executed_verifications:
                if res_idx < req.after_result_index:
                    continue
                if req.ended_at_result_index is not None and res_idx >= req.ended_at_result_index:
                    continue
                if res_cats & forbid_cats:
                    violating_runs.append(f"{res_label} (result #{res_idx})")
            if violating_runs:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "violated",
                        f"forbidden verification executed: {', '.join(violating_runs)}",
                        req.source_index,
                    )
                )
                gaps.append(
                    CompletionGap(
                        code="FORBIDDEN_VERIFICATION_EXECUTED",
                        summary=f"Forbidden verification ran ({', '.join(violating_runs)}), conflicting with '{req.text}'.",
                        requirement_id=req.id,
                    )
                )
            elif req.ended_at_result_index is not None:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "superseded",
                        "prohibition lifted by a later verification request with no violation while active",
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
                        "no forbidden verification command executed while active",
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
            needed_all = req.categories or ("generic",)
            active_needed = tuple(cat for cat in needed_all if cat not in req.superseded_categories)
            if not active_needed or req.superseded_after is not None:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "superseded",
                        "verification requirement exempted or forbidden by a later user update",
                        req.source_index,
                    )
                )
                continue
            min_idx = max(req.require_after_index, last_edit_index + 1)
            missing_cats = [
                cat
                for cat in active_needed
                if latest_pass_index_by_category.get(cat, -1) < min_idx
            ]
            if post_edit_passes > 0 and not unresolved_labels and not missing_cats:
                statuses.append(
                    RequirementStatus(
                        req.id,
                        req.kind,
                        req.text,
                        "verified",
                        f"passing verification receipt(s) covering {', '.join(active_needed)}",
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
                matched_observed = any(
                    _path_matches(obs, path, case_insensitive=case_insensitive) for obs in observed
                )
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
        coverage_incomplete=coverage_incomplete,
        zero_tests_observed=zero_tests_observed,
    )


_EXPLICIT_NAMED_TEST_CLAIM_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|vitest|jest|mocha|cargo\s+test|go\s+test|ctest)"
    r"\s+(?:all\s+)?(?:pass|passed|succeeded|passing)\b",
    re.IGNORECASE,
)
_CUSTOM_VERIFY_HINT_RE = re.compile(
    r"(?:\b(?:test|tests|verify|verification|check|validate|validation|assert|spec|smoke)\b|"
    r"(?:^|[/_\-.])(?:test|verify|check|validate)[A-Za-z0-9_.\-]*\.(?:py|sh|js|ts|mjs|rb|pl)\b)",
    re.IGNORECASE,
)
_NON_EXEC_VERIFY_CMDS = _NON_VERIFY_PROGRAMS | frozenset(
    {
        "cp",
        "mv",
        "rm",
        "mkdir",
        "rmdir",
        "touch",
        "chmod",
        "chown",
        "ln",
        "tee",
        "pip",
        "pip3",
        "apt",
        "apt-get",
        "dpkg",
        "curl",
        "wget",
        "tar",
        "unzip",
        "zip",
        "gzip",
        "gunzip",
        "export",
        "unset",
        "which",
        "command",
        "type",
        "file",
        "du",
        "df",
        "ps",
        "kill",
        "pkill",
        "sleep",
    }
)
_CUSTOM_BUILD_BINS = frozenset(
    {
        "gcc",
        "g++",
        "clang",
        "clang++",
        "cc",
        "c++",
        "cmake",
        "ninja",
        "make",
        "meson",
        "rustc",
        "javac",
        "gfortran",
        "f90",
        "ld",
        "nasm",
        "cython",
        "maturin",
    }
)


def _split_shell_segments(command: str) -> list[list[str]]:
    segments: list[list[str]] = []
    for raw_seg in _SHELL_SEP_RE.split(command.strip()):
        seg = raw_seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        unwrapped = _unwrap_tokens(tokens)
        if unwrapped:
            segments.append(unwrapped)
    return segments


def _is_custom_container_verify_cmd(command: str) -> bool:
    """Return True if any shell segment executes a non-read command running custom checks."""
    for seg in _split_shell_segments(command):
        prog = _bin_name(seg[0])
        if prog in _NON_EXEC_VERIFY_CMDS:
            continue
        if _CUSTOM_VERIFY_HINT_RE.search(" ".join(seg)):
            return True
    return False


def _is_custom_container_build_cmd(command: str) -> bool:
    """Return True if any shell segment executes a compiler/build binary directly."""
    for seg in _split_shell_segments(command):
        prog = _bin_name(seg[0])
        if prog in _CUSTOM_BUILD_BINS:
            return True
        if prog in {"python", "python3"} and any("setup.py" in tok for tok in seg[1:]):
            return True
    return False


@dataclass(frozen=True)
class TerminalVerificationGateReport:
    """Container-safe deterministic verification gate for `terminal-minimal` bash receipts."""

    passed: bool
    unresolved_checks: tuple[str, ...]
    passed_categories: tuple[VerificationCategory, ...]
    gaps: tuple[CompletionGap, ...]

    def telemetry(self) -> JSONDict:
        return {
            "passed": self.passed,
            "unresolved_checks": list(self.unresolved_checks),
            "passed_categories": list(self.passed_categories),
            "gap_count": len(self.gaps),
            "gap_codes": [g.code for g in self.gaps],
        }

    def reminder_message(self) -> str:
        lines = [
            "[Terminal Verification Gate] Before finalizing, deterministic checks on your "
            "container command receipts flagged the following issue(s):",
        ]
        for gap in self.gaps:
            lines.append(f"- {gap.code}: {gap.summary}")
        lines.extend(
            [
                "",
                "Action required:",
                "1. Re-run any unresolved failing or timed-out verification command in the "
                "container and fix genuine defects until it passes cleanly.",
                "2. Ensure your final response only claims checks/tests passed when backed by "
                "passing container command receipts.",
                "3. If a narrower failing check was genuinely superseded by a broader passing "
                "verification command on the final deliverable, briefly confirm the exact "
                "passing command and result before finishing.",
            ]
        )
        return "\n".join(lines)


def evaluate_terminal_verification_gate(
    results: Sequence[ToolResult],
    *,
    final_text: str,
) -> TerminalVerificationGateReport:
    """Deterministic `bash`-only completion gate with zero host-workspace dependencies.

    Flags strictly two container-safe failure classes before invoking the critic or finishing:
      1. `UNRESOLVED_CHECK_FAILURE`: a recognized `bash` verification command failed, timed out,
         or was cancelled and was never resolved by a subsequent clean passing receipt for the
         same `CheckIdentity` (zero-test or skipped reruns do NOT clear failures).
      2. `UNSUPPORTED_PASS_CLAIM`: `final_text` claims tests/build/lint/typecheck/checks passed
         while unresolved failures remain or no matching passing container receipt exists.
    """
    unresolved_identities: dict[CheckIdentity, str] = {}
    passed_categories: set[VerificationCategory] = set()
    has_any_ok_bash = False
    last_custom_verify_idx = -1
    last_unconfirmed_test_idx = -1
    has_custom_build_pass = False

    for idx, result in enumerate(results):
        if result.tool_name != "bash":
            continue
        data = result.data if isinstance(result.data, dict) else {}
        cmd = str(data.get("command") or "")
        exit_code = data.get("exit_code")
        clean_ok = (
            result.status == "ok"
            and not bool(data.get("timed_out", False))
            and not bool(data.get("cancelled", False))
            and (exit_code is None or (isinstance(exit_code, int) and exit_code == 0))
        )
        if clean_ok:
            has_any_ok_bash = True
        receipt = parse_tool_receipt(result, idx)
        if not receipt.is_verification:
            if clean_ok and cmd:
                if _is_custom_container_verify_cmd(cmd):
                    last_custom_verify_idx = idx
                if _is_custom_container_build_cmd(cmd):
                    has_custom_build_pass = True
            continue
        if receipt.observed in {"failed", "timed_out", "cancelled"}:
            unresolved_identities[receipt.identity] = receipt.identity.label()
        elif receipt.valid_pass:
            resolved_keys = [
                prior_id
                for prior_id in unresolved_identities
                if receipt.identity.can_resolve(prior_id)
            ]
            for prior_id in resolved_keys:
                unresolved_identities.pop(prior_id, None)
            passed_categories.update(receipt.categories)
        elif "test" in receipt.categories and receipt.observed in {"unconfirmed", "skipped"}:
            last_unconfirmed_test_idx = idx

    has_effective_custom_verify = (
        last_custom_verify_idx >= 0 and last_custom_verify_idx > last_unconfirmed_test_idx
    )
    unresolved_labels = tuple(unresolved_identities.values())
    gaps: list[CompletionGap] = []
    if unresolved_labels:
        sample = ", ".join(unresolved_labels[:3])
        gaps.append(
            CompletionGap(
                code="UNRESOLVED_CHECK_FAILURE",
                summary=(
                    f"Failing container verification check(s) remain unresolved: {sample}."
                ),
            )
        )

    claimed = _claimed_categories(final_text or "")
    explicit_named_test = bool(_EXPLICIT_NAMED_TEST_CLAIM_RE.search(final_text or ""))
    if explicit_named_test:
        claimed.add("test")

    unsupported: list[str] = []
    for cat in sorted(claimed):
        if unresolved_labels:
            unsupported.append(cat)
            continue
        if cat == "test":
            if explicit_named_test:
                if "test" not in passed_categories:
                    unsupported.append(cat)
            elif "test" not in passed_categories and not has_effective_custom_verify:
                unsupported.append(cat)
        elif cat == "build":
            if "build" not in passed_categories and not has_custom_build_pass:
                unsupported.append(cat)
        elif cat in {"lint", "typecheck"}:
            if cat not in passed_categories:
                unsupported.append(cat)
        elif cat == "generic":
            if not passed_categories and not has_any_ok_bash:
                unsupported.append(cat)

    if unsupported:
        gaps.append(
            CompletionGap(
                code="UNSUPPORTED_PASS_CLAIM",
                summary=(
                    "The final response claims verification passed without supporting passing "
                    f"container receipts ({', '.join(unsupported)})."
                ),
            )
        )

    return TerminalVerificationGateReport(
        passed=not gaps,
        unresolved_checks=unresolved_labels,
        passed_categories=tuple(sorted(passed_categories)),
        gaps=tuple(gaps),
    )
