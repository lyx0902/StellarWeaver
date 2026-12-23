"""Unified Web-only primary answer selection and read-only historical recovery (P0.2 & P0.3).

Single source of truth shared between:
- Live Web run completion (via WebAnswerSelector before final_acceptance & persistence)
- Focused run snapshot & SSE completion (db.snapshot / app.py)
- Thread history listing (db.recent / frontend non-focused turns)
- Model continuation history (PgJournal.prior_turns)
- JSON / Markdown run export and run receipt summary (run_export / run_receipt)

Never mutates historical sw.events, sw.messages, or sw.runs.outcome rows.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.engine import Connection

from stellarweaver.domain import JSONDict, ToolResult, ToolStatus
from stellarweaver.runtime.requirement_gate import _claimed_categories
from stellarweaver.runtime.verification_receipts import (
    extract_python_snippet_code,
    parse_tool_receipt,
)

ANSWER_SELECTION_SCHEMA = 1

_EDIT_TOOLS = frozenset({"create_file", "edit_file", "apply_patch"})
_READ_ONLY_TOOLS = frozenset(
    {
        "list_files",
        "read_file",
        "search_text",
        "git_status",
        "git_diff",
        "git_log",
        "git_show",
        "load_skill",
        "find_symbol",
        "find_references",
        "find_related_tests",
        "delegate_exploration",
        "update_plan",
        "recall_evidence",
        "read_archived_output",
        "ds_search",
        "google_search",
        "tav_search",
        "discover_tests",
    }
)
_GIT_READ_QUERIES = frozenset(
    {
        ("git", "branch"),
        ("git", "branch", "-a"),
        ("git", "branch", "--all"),
        ("git", "branch", "--show-current"),
        ("git", "worktree", "list"),
        ("git", "status"),
        ("git", "diff"),
        ("git", "log"),
        ("git", "show"),
    }
)
_SELF_CORRECTION_RE = re.compile(
    r"(?:(?:^|[\n。！？])\s*(?:更正|纠正|修正结论|勘误)\s*[:：]|"
    r"(?:此前|之前|前面|上一条)(?:的)?(?:结论|判断|分析|回答)(?:有误|不正确|错误|不准确)|"
    r"\b(?:correction|erratum)\s*:|"
    r"\b(?:my\s+(?:earlier|previous)\s+(?:conclusion|answer|claim)\s+was\s+(?:wrong|incorrect|inaccurate))\b)",
    re.IGNORECASE,
)
_BRIEF_ACK_RE = re.compile(
    r"^(?:好了|完成|已完成|搞定|已修改|已处理|ok|okay|done|fixed|updated|completed)[。！!.\s]*$",
    re.IGNORECASE,
)

RESOLUTION_EVENT_TYPES = (
    "input.injected",
    "requirement_gate.reminded",
    "assistant.completed",
    "assistant.answer_selected",
    "tool.completed",
)


def _sha256_short(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class FollowupEvidence:
    substantive_edits: int
    valid_passes: int
    stale_passes: int
    verification_failures: int
    skipped_checks: int
    zero_tests: int
    unconfirmed_checks: int
    read_only_tools: int
    failure_labels: tuple[str, ...]
    edited_paths: tuple[str, ...]

    def to_summary(self) -> JSONDict:
        return {
            "substantive_edits": self.substantive_edits,
            "valid_passes": self.valid_passes,
            "stale_passes": self.stale_passes,
            "verification_failures": self.verification_failures,
            "skipped_checks": self.skipped_checks,
            "zero_tests": self.zero_tests,
            "unconfirmed_checks": self.unconfirmed_checks,
            "read_only_tools": self.read_only_tools,
        }


@dataclass(frozen=True)
class ResolvedAnswer:
    final_text: str
    answer_selection: JSONDict | None
    system_supplements: list[JSONDict]
    continuation_text: str | None = None

    def effective_continuation(self, limit: int | None = None) -> str:
        # Keep corrections inside the history budget even when the original report fills it.
        notes = [s["content"] for s in self.system_supplements if s.get("prominent") and s.get("content")]
        if not notes:
            return (self.continuation_text or self.final_text)[:limit]
        suffix = "\n\n[后续复核更正与限制]\n" + "\n\n".join(dict.fromkeys(notes))
        if limit is None or len(self.final_text) + len(suffix) <= limit:
            return self.final_text + suffix
        marker = "\n[初版已截断]"
        if len(suffix) + len(marker) >= limit:
            return suffix[:limit]
        return self.final_text[:limit - len(suffix) - len(marker)] + marker + suffix


def _dedup_results(results: Sequence[ToolResult]) -> list[ToolResult]:
    """Keep the latest entry per non-empty operation_id while preserving order."""
    ordered: list[ToolResult] = []
    pos_by_op: dict[str, int] = {}
    for item in results:
        op_id = item.operation_id
        if op_id and op_id in pos_by_op:
            ordered[pos_by_op[op_id]] = item
        else:
            if op_id:
                pos_by_op[op_id] = len(ordered)
            ordered.append(item)
    return ordered


def _is_git_read_query(result: ToolResult) -> bool:
    if result.tool_name != "run_command":
        return False
    data = result.data or {}
    if data.get("query") in {"branches", "all_branches", "current", "worktrees"} and data.get(
        "scope"
    ) in {"original", "isolated"}:
        return True
    argv = data.get("argv")
    if isinstance(argv, (list, tuple)) and argv:
        tokens = tuple(str(x) for x in argv[:3])
        if tokens in _GIT_READ_QUERIES or tokens[:2] in _GIT_READ_QUERIES:
            return True
    return False


def _substantive_edited_paths(result: ToolResult) -> list[str]:
    if result.status != "ok" or result.tool_name not in _EDIT_TOOLS:
        return []
    data = result.data or {}
    if (
        data.get("conflict")
        or data.get("rolled_back")
        or data.get("reverted")
        or data.get("write_state") in {"unknown", "failed", "conflict"}
    ):
        return []
    changed: list[str] = []
    if result.tool_name == "apply_patch":
        entries = data.get("files")
        if not isinstance(entries, list):
            return []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if not isinstance(path, str) or not path:
                continue
            action = entry.get("action")
            before = entry.get("before_sha256")
            after = entry.get("after_sha256")
            if action in {"create", "delete"}:
                if before != after or action == "delete" or after is not None:
                    changed.append(path)
            elif before is not None or after is not None:
                if before != after:
                    changed.append(path)
            else:
                changed.append(path)
        return changed
    path = data.get("path")
    if not isinstance(path, str) or not path:
        return []
    before = data.get("before_sha256")
    after = data.get("after_sha256")
    if before is not None and after is not None and before == after:
        return []
    return [path]


def classify_followup_receipts(results: Sequence[ToolResult]) -> FollowupEvidence:
    """Classify real evidence produced after a system reminder using shared receipt semantics."""
    deduped = _dedup_results(results)
    edited_paths: list[str] = []
    substantive_edits = 0
    last_edit_index = -1

    for idx, res in enumerate(deduped):
        paths = _substantive_edited_paths(res)
        if paths:
            substantive_edits += 1
            last_edit_index = idx
            for p in paths:
                if p not in edited_paths:
                    edited_paths.append(p)

    valid_passes = 0
    stale_passes = 0
    failures: dict[tuple[object, ...], str] = {}
    skipped_checks = 0
    zero_tests = 0
    unconfirmed_checks = 0
    read_only_tools = 0
    generation = 0

    for idx, res in enumerate(deduped):
        if res.tool_name in _EDIT_TOOLS:
            if _substantive_edited_paths(res):
                generation += 1
            continue
        if res.tool_name in _READ_ONLY_TOOLS or _is_git_read_query(res):
            if res.status == "ok":
                read_only_tools += 1
            continue
        data = res.data or {}
        if data.get("code") == "INVALID_ARGUMENTS":
            continue
        if (
            data.get("cleanup_unconfirmed") is True
            or data.get("code") == "RUNNER_CLEANUP_UNCONFIRMED"
        ):
            unconfirmed_checks += 1
            continue
        diagnostic = data.get("diagnostic")
        if isinstance(diagnostic, dict) and diagnostic.get("skipped") is True:
            skipped_checks += 1
            continue

        receipt = parse_tool_receipt(res, idx)
        if not receipt.is_verification:
            if res.status == "ok":
                read_only_tools += 1
            continue
        if receipt.zero_tests and receipt.observed == "unconfirmed":
            zero_tests += 1
            continue
        # A pass only discharges the same check on the same candidate.
        # Historical receipts lacking a digest are partitioned by actual edit boundaries.
        identity = receipt.identity
        key = (
            generation, identity, data.get("input_sha256"), data.get("candidate_edit_sha256"),
            extract_python_snippet_code(data) if res.tool_name == "run_python_snippet" else None,
        )
        if receipt.observed in {"failed", "timed_out"}:
            failures[key] = identity.label()
            continue
        if receipt.observed in {"cancelled", "unconfirmed", "not_run"}:
            unconfirmed_checks += 1
            continue
        if receipt.valid_pass:
            if data.get("unchanged_during_check") is False or (
                data.get("input_sha256") and data.get("output_sha256")
                and data["input_sha256"] != data["output_sha256"]
            ):
                stale_passes += 1
                continue
            if idx > last_edit_index:
                failures.pop(key, None)
                valid_passes += 1
            else:
                stale_passes += 1

    verification_failures = len(failures)
    failure_labels = list(dict.fromkeys(failures.values()))
    return FollowupEvidence(
        substantive_edits=substantive_edits,
        valid_passes=valid_passes,
        stale_passes=stale_passes,
        verification_failures=verification_failures,
        skipped_checks=skipped_checks,
        zero_tests=zero_tests,
        unconfirmed_checks=unconfirmed_checks,
        read_only_tools=read_only_tools,
        failure_labels=tuple(failure_labels),
        edited_paths=tuple(edited_paths),
    )


def _is_brief_uninformative_followup(followup_text: str, primary_text: str) -> bool:
    stripped = followup_text.strip()
    if not stripped:
        return True
    if _BRIEF_ACK_RE.fullmatch(stripped):
        return True
    if len(stripped) < 30 and len(primary_text.strip()) >= 120 and "`" not in stripped:
        return True
    return False


def _dedup_supplements(items: Sequence[JSONDict]) -> list[JSONDict]:
    seen: set[tuple[str, str]] = set()
    out: list[JSONDict] = []
    for item in items:
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        key = (str(item.get("kind") or ""), _sha256_short(content))
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(item))
    return out


def decide_answer(
    *,
    status: str,
    reason: str,
    primary_text: str,
    followup_text: str,
    followup_results: Sequence[ToolResult],
    trigger_source: str = "requirement_gate",
    source_origin: str = "runtime",
    primary_seq: int | None = None,
    reminded_seq: int | None = None,
    followup_seq: int | None = None,
) -> ResolvedAnswer:
    """Evidence-driven primary answer selection shared by live completion and legacy recovery."""
    primary = primary_text or ""
    followup = followup_text or ""
    evidence = classify_followup_receipts(followup_results)
    claimed_pass_in_primary = bool(_claimed_categories(primary))

    def build_selection(
        mode: str,
        select_reason: str,
        chosen_text: str,
        chosen_seq: int | None,
    ) -> JSONDict:
        return {
            "schema_version": ANSWER_SELECTION_SCHEMA,
            "source": source_origin,
            "mode": mode,
            "reason": select_reason,
            "trigger_source": trigger_source,
            "primary_seq": chosen_seq,
            "original_primary_seq": primary_seq,
            "reminded_seq": reminded_seq,
            "followup_seq": followup_seq,
            "primary_sha256": _sha256_short(chosen_text) if chosen_text else "",
            "evidence": evidence.to_summary(),
        }

    # Case 1: Incomplete / failed / cancelled / empty followup -> NEVER promote empty answer.
    if status != "completed" or not followup.strip():
        if primary.strip():
            supplements: list[JSONDict] = []
            notes: list[str] = []
            if evidence.substantive_edits > 0:
                notes.append(
                    f"验收追加阶段已修改 {evidence.substantive_edits} 处文件"
                    + (f"（{', '.join(evidence.edited_paths[:4])}）" if evidence.edited_paths else "")
                    + "，但后续回复未正常完成，请核对当前文件内容并补验。"
                )
            if evidence.verification_failures > 0:
                notes.append(
                    "验收追加阶段存在验证失败"
                    + (f"（{', '.join(evidence.failure_labels[:3])}）" if evidence.failure_labels else "")
                    + "。"
                )
            if status != "completed":
                notes.append(f"后续阶段未完成（状态：{status}，原因：{reason or '未知'}）。")
            elif not followup.strip():
                notes.append("验收追加阶段返回空回复，已保留原主回答。")
            if followup.strip() and followup.strip() != primary.strip():
                supplements.append(
                    {
                        "kind": "incomplete_followup",
                        "source": trigger_source,
                        "content": followup,
                        "prominent": True,
                        "promoted_to_primary": False,
                        "seq": followup_seq,
                    }
                )
            if notes:
                supplements.append(
                    {
                        "kind": "incomplete_followup",
                        "source": trigger_source,
                        "content": " ".join(notes),
                        "prominent": True,
                        "promoted_to_primary": False,
                        "seq": reminded_seq,
                    }
                )
            return ResolvedAnswer(
                final_text=primary,
                answer_selection=build_selection(
                    "incomplete_followup",
                    "followup_empty_or_incomplete",
                    primary,
                    primary_seq,
                ),
                system_supplements=_dedup_supplements(supplements),
            )
        return ResolvedAnswer(
            final_text=followup,
            answer_selection=build_selection(
                "direct", "no_primary_candidate", followup, followup_seq
            ),
            system_supplements=[],
        )

    # Case 2: Verification failed during followup (especially contradicting an earlier pass claim).
    if evidence.verification_failures > 0:
        fail_desc = ", ".join(evidence.failure_labels[:3]) if evidence.failure_labels else "验证命令失败"
        if claimed_pass_in_primary or not _is_brief_uninformative_followup(followup, primary):
            if not _is_brief_uninformative_followup(followup, primary):
                supplements = []
                if primary.strip() and primary.strip() != followup.strip():
                    supplements.append(
                        {
                            "kind": "superseded_draft",
                            "source": trigger_source,
                            "content": primary,
                            "prominent": False,
                            "promoted_to_primary": True,
                            "seq": primary_seq,
                        }
                    )
                return ResolvedAnswer(
                    final_text=followup,
                    answer_selection=build_selection(
                        "corrected_failure",
                        "verification_failure_contradicts_claim"
                        if claimed_pass_in_primary
                        else "verification_failure_reported",
                        followup,
                        followup_seq,
                    ),
                    system_supplements=_dedup_supplements(supplements),
                )
            # Followup is too short to stand alone, but we MUST NOT leave an uncorrected pass claim.
            banner = f"> **验证更正**：后续复核中检测到验证失败（{fail_desc}），此前关于检查通过的陈述已不再成立。\n\n"
            merged = banner + followup.strip() + (f"\n\n---\n\n{primary}" if primary.strip() else "")
            return ResolvedAnswer(
                final_text=merged,
                answer_selection=build_selection(
                    "corrected_failure",
                    "verification_failure_merged_banner",
                    merged,
                    followup_seq,
                ),
                system_supplements=[],
            )

    # Case 3: Substantive edits or fresh post-edit valid verification passes.
    if evidence.substantive_edits > 0 or evidence.valid_passes > 0:
        select_reason = (
            "substantive_edits" if evidence.substantive_edits > 0 else "substantive_verification_pass"
        )
        if _is_brief_uninformative_followup(followup, primary) and primary.strip():
            # Do not let a brief "Done" swallow a rich earlier analysis.
            edit_note = (
                f"已执行实际更新（{', '.join(evidence.edited_paths[:4])}）"
                if evidence.edited_paths
                else "已补充执行有效验证"
            )
            supplements = [
                {
                    "kind": trigger_source,
                    "source": trigger_source,
                    "content": f"{edit_note}：{followup.strip()}",
                    "prominent": True,
                    "promoted_to_primary": False,
                    "seq": followup_seq,
                }
            ]
            continuation = f"{primary}\n\n[{edit_note}] {followup.strip()}"
            return ResolvedAnswer(
                final_text=primary,
                answer_selection=build_selection(
                    "preserved_primary",
                    "substantive_edit_brief_followup",
                    primary,
                    primary_seq,
                ),
                system_supplements=_dedup_supplements(supplements),
                continuation_text=continuation,
            )
        supplements = []
        if primary.strip() and primary.strip() != followup.strip():
            supplements.append(
                {
                    "kind": "superseded_draft",
                    "source": trigger_source,
                    "content": primary,
                    "prominent": False,
                    "promoted_to_primary": True,
                    "seq": primary_seq,
                }
            )
        return ResolvedAnswer(
            final_text=followup,
            answer_selection=build_selection(
                "promoted_followup", select_reason, followup, followup_seq
            ),
            system_supplements=_dedup_supplements(supplements),
        )

    # Case 4: No substantive edits and no valid post-edit pass (only reads, skipped checks,
    # zero-tests, git queries, stale checks, or prose clarification).
    is_explicit_correction = bool(
        _SELF_CORRECTION_RE.search(followup)
        and followup.strip() != primary.strip()
    )
    if is_explicit_correction and primary.strip():
        # Conservative co-display: never bury a genuine read-only correction in a hidden fold.
        supplements = [
            {
                "kind": "verification_correction",
                "source": trigger_source,
                "content": followup,
                "prominent": True,
                "promoted_to_primary": False,
                "seq": followup_seq,
            }
        ]
        continuation = f"{primary}\n\n[后续复核更正]\n{followup}"
        return ResolvedAnswer(
            final_text=primary,
            answer_selection=build_selection(
                "co_displayed",
                "read_only_self_correction",
                primary,
                primary_seq,
            ),
            system_supplements=_dedup_supplements(supplements),
            continuation_text=continuation,
        )

    # Preserve primary; fold clarification or skipped/unconfirmed notes.
    supplements = []
    if followup.strip() and followup.strip() != primary.strip():
        prominent_note = bool(
            claimed_pass_in_primary
            and (
                evidence.skipped_checks > 0
                or evidence.zero_tests > 0
                or evidence.unconfirmed_checks > 0
            )
        )
        supplements.append(
            {
                "kind": trigger_source,
                "source": trigger_source,
                "content": followup,
                "prominent": prominent_note,
                "promoted_to_primary": False,
                "seq": followup_seq,
            }
        )
    if evidence.skipped_checks > 0 or evidence.zero_tests > 0 or evidence.unconfirmed_checks > 0:
        select_reason = "skipped_or_unconfirmed_checks"
    elif evidence.read_only_tools > 0:
        select_reason = "read_only_clarification"
    else:
        select_reason = "clarification_only"
    return ResolvedAnswer(
        final_text=primary if primary.strip() else followup,
        answer_selection=build_selection(
            "preserved_primary",
            select_reason,
            primary if primary.strip() else followup,
            primary_seq if primary.strip() else followup_seq,
        ),
        system_supplements=_dedup_supplements(supplements),
    )


def _event_is_plain_assistant(payload: Mapping[str, Any]) -> bool:
    if not str(payload.get("content") or "").strip():
        return False
    if "has_tools" in payload:
        return not bool(payload.get("has_tools"))
    tool_calls = payload.get("tool_calls")
    return not bool(tool_calls)


def _tool_result_from_event(payload: Mapping[str, Any]) -> ToolResult:
    status_raw = str(payload.get("status") or "error")
    status: ToolStatus = cast(
        ToolStatus,
        status_raw
        if status_raw in {"ok", "error", "denied", "blocked", "cancelled", "unknown"}
        else "error",
    )
    data = payload.get("data")
    return ToolResult(
        call_id=str(payload.get("call_id") or ""),
        operation_id=str(payload.get("operation_id") or ""),
        tool_name=str(payload.get("tool_name") or ""),
        status=status,
        content=str(payload.get("content") or ""),
        data=dict(data) if isinstance(data, dict) else {},
        artifact_ids=(),
        duration_ms=int(payload.get("duration_ms") or 0),
    )


def _normalize_supplements(raw: Any) -> list[JSONDict]:
    if not isinstance(raw, list):
        return []
    out: list[JSONDict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        out.append(
            {
                "kind": str(item.get("kind") or "requirement_gate"),
                "source": str(item.get("source") or item.get("kind") or "requirement_gate"),
                "content": content,
                "prominent": bool(item.get("prominent", False)),
                "promoted_to_primary": bool(item.get("promoted_to_primary", False)),
                **({"seq": item["seq"]} if isinstance(item.get("seq"), int) else {}),
            }
        )
    return _dedup_supplements(out)


def resolve_run_answer(
    *,
    run_id: str,
    status: str,
    outcome: Mapping[str, Any] | None,
    events: Sequence[Mapping[str, Any]] | None = None,
    is_review: bool = False,
    is_undo: bool = False,
    fallback_text: str | None = None,
) -> ResolvedAnswer:
    """Resolve authoritative final_text, selection metadata, and supplements for any Web run."""
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    stored_final = outcome_map.get("final_text")
    base_final = (
        stored_final
        if isinstance(stored_final, str) and stored_final
        else (fallback_text if isinstance(fallback_text, str) else "")
    )

    # Non-agent or non-completed runs are never promoted into successful answers.
    if is_review or is_undo or status in {"interrupted", "cancelled", "blocked", "failed"}:
        persisted_sel = outcome_map.get("answer_selection")
        persisted_supps = _normalize_supplements(outcome_map.get("system_supplements"))
        return ResolvedAnswer(
            final_text=base_final,
            answer_selection=dict(persisted_sel) if isinstance(persisted_sel, dict) else None,
            system_supplements=persisted_supps,
        )

    ordered_events: list[Mapping[str, Any]] = []
    if events:
        ordered_events = sorted(
            (
                e
                for e in events
                if isinstance(e, Mapping)
                and (e.get("run_id") in (None, run_id))
                and isinstance(e.get("seq"), int)
            ),
            key=lambda e: int(e["seq"]),
        )

    # Priority 1: Valid versioned persisted selection in outcome.
    persisted_sel = outcome_map.get("answer_selection")
    persisted_supps = _normalize_supplements(outcome_map.get("system_supplements"))
    if (
        isinstance(persisted_sel, dict)
        and isinstance(persisted_sel.get("schema_version"), int)
        and persisted_sel["schema_version"] >= ANSWER_SELECTION_SCHEMA
        and isinstance(stored_final, str)
        and stored_final.strip()
    ):
        valid = True
        expected_sha = persisted_sel.get("primary_sha256")
        if isinstance(expected_sha, str) and expected_sha:
            if _sha256_short(stored_final) != expected_sha:
                valid = False
        primary_seq = persisted_sel.get("primary_seq")
        if valid and ordered_events and isinstance(primary_seq, int):
            matching = [
                e
                for e in ordered_events
                if e.get("seq") == primary_seq and e.get("type") == "assistant.completed"
            ]
            if matching:
                ev_content = str((matching[0].get("payload") or {}).get("content") or "")
                if (
                    ev_content
                    and persisted_sel.get("mode") != "corrected_failure"
                    and _sha256_short(ev_content) != _sha256_short(stored_final)
                ):
                    valid = False
        if valid:
            continuation = stored_final
            if persisted_sel.get("mode") == "co_displayed":
                prominent = [s["content"] for s in persisted_supps if s.get("prominent")]
                if prominent:
                    continuation = f"{stored_final}\n\n[后续复核更正]\n" + "\n\n".join(prominent)
            elif (
                persisted_sel.get("reason") == "substantive_edit_brief_followup"
                and persisted_supps
            ):
                continuation = f"{stored_final}\n\n" + "\n\n".join(
                    s["content"] for s in persisted_supps
                )
            return ResolvedAnswer(
                final_text=stored_final,
                answer_selection={**persisted_sel, "source": "persisted"},
                system_supplements=persisted_supps,
                continuation_text=continuation,
            )

    if not ordered_events:
        return ResolvedAnswer(
            final_text=base_final,
            answer_selection=None,
            system_supplements=persisted_supps,
        )

    # Locate the active segment after the last truly injected user steering message.
    last_injected_seq = 0
    for ev in ordered_events:
        if ev.get("type") == "input.injected":
            last_injected_seq = int(ev["seq"])

    segment = [ev for ev in ordered_events if int(ev["seq"]) > last_injected_seq]
    gate_reminded = [ev for ev in segment if ev.get("type") == "requirement_gate.reminded"]
    if not gate_reminded:
        # No gate reminder in the final segment -> keep stored final_text or last plain assistant.
        plain = [
            ev
            for ev in segment
            if ev.get("type") == "assistant.completed"
            and _event_is_plain_assistant(ev.get("payload") or {})
        ]
        chosen_text = base_final or (str((plain[-1].get("payload") or {}).get("content") or "") if plain else "")
        return ResolvedAnswer(
            final_text=chosen_text,
            answer_selection=None,
            system_supplements=persisted_supps,
        )

    reminded_ev = gate_reminded[-1]
    reminded_seq = int(reminded_ev["seq"])

    before_plain = [
        ev
        for ev in segment
        if int(ev["seq"]) < reminded_seq
        and ev.get("type") == "assistant.completed"
        and _event_is_plain_assistant(ev.get("payload") or {})
    ]
    after_plain = [
        ev
        for ev in segment
        if int(ev["seq"]) > reminded_seq
        and ev.get("type") == "assistant.completed"
        and _event_is_plain_assistant(ev.get("payload") or {})
    ]
    if not before_plain:
        # Cannot reliably locate pre-reminder primary answer -> conservative fallback.
        return ResolvedAnswer(
            final_text=base_final,
            answer_selection={
                "schema_version": ANSWER_SELECTION_SCHEMA,
                "source": "legacy_events",
                "mode": "fallback_insufficient_evidence",
                "reason": "missing_pre_reminder_primary",
                "reminded_seq": reminded_seq,
                "primary_sha256": _sha256_short(base_final) if base_final else "",
            },
            system_supplements=persisted_supps,
        )

    primary_ev = before_plain[-1]
    primary_text = str((primary_ev.get("payload") or {}).get("content") or "")
    primary_seq = int(primary_ev["seq"])

    followup_ev = after_plain[-1] if after_plain else None
    followup_text = (
        str((followup_ev.get("payload") or {}).get("content") or "")
        if followup_ev is not None
        else ""
    )
    followup_seq = int(followup_ev["seq"]) if followup_ev is not None else None

    followup_tools = [
        _tool_result_from_event(ev.get("payload") or {})
        for ev in segment
        if int(ev["seq"]) > reminded_seq and ev.get("type") == "tool.completed"
    ]
    has_transitional = any(ev.get("type") == "assistant.answer_selected" for ev in segment)
    origin = "transitional_event" if has_transitional else "legacy_events"

    return decide_answer(
        status=status,
        reason=str(outcome_map.get("reason") or ""),
        primary_text=primary_text,
        followup_text=followup_text,
        followup_results=followup_tools,
        trigger_source="requirement_gate",
        source_origin=origin,
        primary_seq=primary_seq,
        reminded_seq=reminded_seq,
        followup_seq=followup_seq,
    )


def load_resolution_events_by_run(
    conn: Connection,
    tenant: str,
    run_ids: Sequence[str],
    *,
    only_with_reminder_or_selection: bool = False,
) -> dict[str, list[JSONDict]]:
    """Batch-load only the minimal ordered events needed for answer resolution (no deltas)."""
    unique_ids = [rid for rid in dict.fromkeys(run_ids) if rid]
    if not unique_ids:
        return {}
    target_ids = unique_ids
    if only_with_reminder_or_selection:
        flagged = conn.execute(
            text("""
                SELECT DISTINCT e.run_id::text
                FROM sw.events e
                JOIN sw.sessions s ON (e.tenant_id, e.session_id) = (s.tenant_id, s.id)
                WHERE e.tenant_id = :tenant
                  AND e.run_id = ANY(CAST(:run_ids AS uuid[]))
                  AND s.deleted_at IS NULL
                  AND e.event->>'type' IN ('requirement_gate.reminded', 'assistant.answer_selected')
            """),
            {"tenant": tenant, "run_ids": unique_ids},
        ).scalars()
        target_ids = list(flagged)
        if not target_ids:
            return {}
    rows = conn.execute(
        text("""
            SELECT e.run_id::text AS run_id, e.seq, e.event
            FROM sw.events e
            JOIN sw.sessions s ON (e.tenant_id, e.session_id) = (s.tenant_id, s.id)
            WHERE e.tenant_id = :tenant
              AND e.run_id = ANY(CAST(:run_ids AS uuid[]))
              AND s.deleted_at IS NULL
              AND e.event->>'type' = ANY(CAST(:types AS text[]))
            ORDER BY e.run_id, e.seq
        """),
        {
            "tenant": tenant,
            "run_ids": target_ids,
            "types": list(RESOLUTION_EVENT_TYPES),
        },
    ).mappings()
    grouped: dict[str, list[JSONDict]] = {}
    for row in rows:
        ev = dict(row["event"])
        ev.setdefault("seq", int(row["seq"]))
        ev.setdefault("run_id", row["run_id"])
        grouped.setdefault(row["run_id"], []).append(ev)
    return grouped


def resolve_runs_in_connection(
    conn: Connection,
    tenant: str,
    runs: Iterable[Mapping[str, Any]],
) -> dict[str, ResolvedAnswer]:
    """Batch-resolve authoritative answers for authorized run rows without mutating DB."""
    run_list = list(runs)
    if not run_list:
        return {}
    needs_events: list[str] = []
    for row in run_list:
        rid = str(row["run_id"])
        status = str(row.get("status") or "")
        if row.get("is_review") or row.get("is_undo") or status != "completed":
            continue
        outcome = row.get("outcome")
        sel = outcome.get("answer_selection") if isinstance(outcome, Mapping) else None
        if not (
            isinstance(sel, dict)
            and isinstance(sel.get("schema_version"), int)
            and sel["schema_version"] >= ANSWER_SELECTION_SCHEMA
        ):
            needs_events.append(rid)

    events_by_run = load_resolution_events_by_run(
        conn,
        tenant,
        needs_events,
        only_with_reminder_or_selection=True,
    )
    resolved: dict[str, ResolvedAnswer] = {}
    for row in run_list:
        rid = str(row["run_id"])
        outcome = row.get("outcome")
        fallback = row.get("final_text") if isinstance(row.get("final_text"), str) else None
        resolved[rid] = resolve_run_answer(
            run_id=rid,
            status=str(row.get("status") or ""),
            outcome=outcome if isinstance(outcome, Mapping) else None,
            events=events_by_run.get(rid),
            is_review=bool(row.get("is_review")),
            is_undo=bool(row.get("is_undo")),
            fallback_text=fallback,
        )
    return resolved
