"""Web-only conservative Chinese path parsing, read-vs-deliverable classification, and 4-mode gate policy (P0.1 & P1.1).

Strictly scoped to Web Workbench sessions; CLI and benchmark evaluation paths keep
the baseline shared requirement_gate.py behavior untouched.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.runtime.acceptance import daily_requirements
from stellarweaver.runtime.requirement_gate import (
    _ALLOW_EDIT_RE,
    _DIR_PATH_RE,
    _NEGATIVE_EDIT_RE,
    _QUOTED_OR_BARE_TOKEN_RE,
    CompletionGateReport,
    RequirementItem,
    _is_unsafe_path_attempt,
    _looks_like_path_candidate,
    _normalize_relative_path,
)
from stellarweaver.tools.workspace import ToolError, Workspace

RequirementGateMode = Literal["off", "record_only", "smart", "strict"]

HIGH_CONFIDENCE_GAP_CODES = frozenset(
    {
        "NEGATIVE_CONSTRAINT_VIOLATION",
        "FORBIDDEN_VERIFICATION_EXECUTED",
        "UNRESOLVED_CHECK_FAILURE",
        "STALE_VERIFICATION",
        "UNSUPPORTED_PASS_CLAIM",
        "MISSING_VERIFICATION_EVIDENCE",
    }
)

# Only match unambiguous natural-language Chinese request/verb lead-ins glued without spaces.
# Deliberately excludes noun stems commonly used in real Chinese filenames
# (e.g. 中文, 报告, 版本, 资料, 需求, 分析, 测试, 设计, 文档, 配置, 脚本).
_CJK_REQUEST_LEAD_RE = re.compile(
    r"^(?:"
    r"请你|请帮我|请帮忙|帮我|帮忙|麻烦你|麻烦|请"
    r"|先|再|去|来|把|将"
    r"|读取|读一下|读|查看|看一下|看下|看看|看|审查|评审|解释|打开"
    r"|修改|改动|编辑|更新|创建|新建|生成|写入|保存|删除|修复|重构|运行|执行"
    r"|一下|下"
    r"|我的|你的|这个|那个|当前|本地|项目里的|项目的|仓库里的|仓库的"
    r")+"
)

# Clauses containing a pure read/review verb without concrete mutation intent.
_READ_ONLY_ANALYSIS_RE = re.compile(
    r"(?:\b(?:read|inspect|review|explain|analy[sz]e|audit|summari[sz]e|describe|look\s+at|check\s+out|understand)\b|"
    r"(?:读取|读一下|查看|看一下|看下|审查|评审|分析|解释|总结|说明|看看(?:哪里|怎么|能否|有没有)|哪里(?:还)?能优化|如何优化|优化建议))",
    re.IGNORECASE,
)

# Explicit mutation / creation / delivery verbs (note: "优化建议" is NOT a mutation, while "优化 X" / "optimize X" is).
_DELIVERABLE_MUTATION_RE = re.compile(
    r"(?:\b(?:create|write|add|edit|modify|update|fix|implement|generate|save|output|refactor|delete|remove|build|deliver|patch|rewrite|rename|replace|append|insert|optimi[sz]e)\b|"
    r"(?:创建|新建|生成|写入|输出|保存|修改|改动|编辑|更新|修复|实现|重构|补充|添加|新增|删除|改为|改成|只改|写一个|写一份|写报告|写到|落盘|替换|重命名))",
    re.IGNORECASE,
)

# Sub-clause splitter for mixed "read A and create B" / "不要修改 A，只改 B" sentences.
_MIXED_CONJUNCTION_RE = re.compile(
    r"\s*(?:[，,]\s*(?=(?:只改|只修改|仅修改|并|然后|再|但是|但|同时|另外))|"
    r"(?<=\S)\s+(?:and\s+(?=create|write|add|edit|modify|update|fix|implement|generate|save|refactor|delete|remove|build|deliver|patch|optimi[sz]e)|"
    r"(?:并|并且|然后|再)(?=(?:创建|新建|生成|写入|输出|保存|修改|改动|编辑|更新|修复|实现|重构|补充|添加|新增|删除|写))))",
    re.IGNORECASE,
)


def _exists_in_workspace(path: str, workspace: Workspace | None) -> bool:
    if workspace is None:
        return False
    try:
        return workspace.resolve(path).exists()
    except ToolError:
        return False


def _strip_request_lead_conservative(
    token: str,
    *,
    workspace: Workspace | None,
    conservative: bool,
) -> tuple[str, ...]:
    """Return candidate path(s) for an unquoted bare token without truncating real CJK names.

    - Never strips arbitrary CJK prefixes before ASCII (preserves 报告2026.md, 中文API.py,
      版本v2.py, 资料src/app.py).
    - In conservative mode (negative constraints), keeps the original token so prohibited
      scopes can never shrink.
    """
    if not token or not any("\u4e00" <= ch <= "\u9fff" for ch in token):
        return (token,)
    if _exists_in_workspace(token, workspace):
        return (token,)
    stripped = _CJK_REQUEST_LEAD_RE.sub("", token)
    if not stripped or stripped == token:
        return (token,)
    # Reject degenerate stripping that leaves only an extension like ".py".
    if stripped.startswith(".") and "/" not in stripped:
        return (token,)
    if not _looks_like_path_candidate(stripped, quoted=False):
        return (token,)
    if "/" in stripped and not _DIR_PATH_RE.fullmatch(
        stripped.lstrip("./") if stripped.startswith("./") else stripped
    ):
        return (token,)
    if conservative:
        # Preserve original token alongside stripped candidate to avoid narrowing bans.
        return (token, stripped)
    return (stripped,)


def extract_web_paths(
    text: str,
    *,
    workspace: Workspace | None = None,
    conservative: bool = False,
) -> tuple[tuple[str, ...], bool]:
    """Extract safe relative paths for Web prompts with conservative Chinese boundary handling."""
    found: list[str] = []
    seen: set[str] = set()
    had_unsafe = False
    action = _NEGATIVE_EDIT_RE.search(text) or _ALLOW_EDIT_RE.search(text)
    if action:
        text = text[action.end() :].lstrip(" ：:")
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
        candidates = (
            (cleaned_raw,)
            if quoted
            else _strip_request_lead_conservative(
                cleaned_raw, workspace=workspace, conservative=conservative
            )
        )
        for cand in candidates:
            if not _looks_like_path_candidate(cand, quoted=quoted):
                continue
            if not quoted and "/" in cand and not _DIR_PATH_RE.fullmatch(
                cand.lstrip("./") if cand.startswith("./") else cand
            ):
                continue
            normalized = _normalize_relative_path(cand)
            if normalized is None:
                had_unsafe = True
                continue
            if normalized not in seen:
                seen.add(normalized)
                found.append(normalized)
    return tuple(found), had_unsafe


def _is_read_only_clause(clause: str) -> bool:
    # Remove non-mutation phrase "优化建议" / "能优化" / "如何优化" before checking mutation verbs.
    cleaned = re.sub(r"(?:哪里(?:还)?能优化|如何优化|优化建议)", "", clause)
    return bool(_READ_ONLY_ANALYSIS_RE.search(clause) and not _DELIVERABLE_MUTATION_RE.search(cleaned))


def _has_explicit_mutation(clause: str) -> bool:
    cleaned = re.sub(r"(?:哪里(?:还)?能优化|如何优化|优化建议)", "", clause)
    return bool(_DELIVERABLE_MUTATION_RE.search(cleaned))


def _refine_item_for_web(
    item: RequirementItem,
    *,
    workspace: Workspace | None,
) -> list[RequirementItem]:
    """Refine a baseline RequirementItem with Web-only conservative path and read/deliverable rules."""
    if item.kind == "negative_constraint":
        if item.scope == "paths":
            # Re-extract conservatively so real CJK names are never truncated and bans never shrink.
            paths, _ = extract_web_paths(item.text, workspace=workspace, conservative=True)
            if paths:
                merged = tuple(dict.fromkeys((*paths, *item.paths)))
                # If the baseline already had a clean path (e.g. 中文API.py) and re-extraction matches it,
                # avoid duplicating spurious stripped variants unless glued.
                return [replace(item, paths=paths if set(item.paths) <= set(paths) else merged)]
        return [item]

    if item.kind != "deliverable_path":
        return [item]

    # Split mixed clauses like "请读取 A.py 并创建 B.md" so A is read-only and B stays deliverable.
    subclauses = [part.strip() for part in _MIXED_CONJUNCTION_RE.split(item.text) if part.strip()]
    if len(subclauses) <= 1:
        subclauses = [item.text]

    deliverable_paths: list[str] = []
    seen: set[str] = set()
    kept_clauses: list[str] = []
    for clause in subclauses:
        if _is_read_only_clause(clause):
            continue
        paths, _ = extract_web_paths(clause, workspace=workspace, conservative=False)
        if paths:
            kept_clauses.append(clause)
            for p in paths:
                if p not in seen:
                    seen.add(p)
                    deliverable_paths.append(p)

    if not deliverable_paths:
        return []
    refined_text = "；".join(kept_clauses) if kept_clauses else item.text
    return [replace(item, text=refined_text, paths=tuple(deliverable_paths))]


_SPLIT_ONLY_EDIT_RE = re.compile(
    r"[，,]\s*(?=(?:只改|只修改|仅改|仅修改|但修改|但改|而是修改|而是改))"
)


def _preprocess_web_prompt(text: str) -> str:
    return _SPLIT_ONLY_EDIT_RE.sub("。\n", text)


def extract_web_requirements(
    prompt: str,
    updates: Sequence[str | tuple[int, str]] = (),
    *,
    workspace: Workspace | None = None,
) -> tuple[RequirementItem, ...]:
    """Web-only requirement extractor shared by active gate and final_acceptance."""
    pre_prompt = _preprocess_web_prompt(prompt)
    pre_updates: list[str | tuple[int, str]] = [
        (u[0], _preprocess_web_prompt(u[1])) if isinstance(u, tuple) else _preprocess_web_prompt(u)
        for u in updates
    ]
    base_items = daily_requirements(pre_prompt, pre_updates)
    refined: list[RequirementItem] = []
    for item in base_items:
        refined.extend(_refine_item_for_web(item, workspace=workspace))
    return tuple(replace(item, id=f"R{idx + 1}") for idx, item in enumerate(refined))


def _has_real_edits(results: Sequence[ToolResult]) -> bool:
    for res in results:
        if res.status != "ok" or res.tool_name not in {"create_file", "edit_file", "apply_patch"}:
            continue
        data = res.data or {}
        if data.get("conflict") or data.get("rolled_back") or data.get("reverted"):
            continue
        if res.tool_name == "apply_patch":
            files = data.get("files")
            if isinstance(files, list) and any(
                isinstance(f, dict) and f.get("before_sha256") != f.get("after_sha256")
                for f in files
            ):
                return True
        elif data.get("before_sha256") != data.get("after_sha256"):
            return True
    return False


def should_remind_for_web_mode(
    report: CompletionGateReport,
    mode: RequirementGateMode,
    *,
    requirements: Sequence[RequirementItem] = (),
    results: Sequence[ToolResult] = (),
) -> bool:
    """Decide whether the Web active gate should trigger an extra model turn."""
    if report.passed or mode in {"off", "record_only"}:
        return False
    if mode == "strict":
        return True
    has_edits = _has_real_edits(results)
    req_by_id = {req.id: req for req in requirements}
    for gap in report.gaps:
        if gap.code in HIGH_CONFIDENCE_GAP_CODES:
            return True
        if gap.code == "UNVERIFIED_DELIVERABLE_PATH":
            req = req_by_id.get(gap.requirement_id or "")
            if has_edits or (req is not None and _has_explicit_mutation(req.text)):
                return True
    return False


@dataclass(frozen=True)
class WebRequirementGatePolicy:
    """Explicit Web-only policy object injected into Agent.requirement_gate_policy."""

    mode: RequirementGateMode
    source: str = "preferences"
    reason: str | None = None

    def should_evaluate(self) -> bool:
        return self.mode != "off"

    def telemetry(self) -> JSONDict:
        return {
            "mode": self.mode,
            "mode_source": self.source,
            **({"mode_reason": self.reason} if self.reason else {}),
        }

    def should_remind(
        self,
        report: CompletionGateReport,
        requirements: Sequence[RequirementItem],
        results: Sequence[ToolResult],
    ) -> bool:
        return should_remind_for_web_mode(
            report,
            self.mode,
            requirements=requirements,
            results=results,
        )
