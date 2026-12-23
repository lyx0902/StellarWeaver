"""Web-only runtime adapters injected into Agent without altering CLI or benchmark behavior (P0.3, P1.2, P1.3)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from stellarweaver.context.cache_audit import PrefixCacheAuditor, _canonical_message
from stellarweaver.domain import JSONDict, Message, ModelRequest, RunStatus, ToolResult
from stellarweaver.policy.risk import fingerprint
from stellarweaver.runtime.repair import RepairController
from stellarweaver.runtime.verification_receipts import parse_tool_receipt
from stellarweaver.web.answer_resolution import decide_answer

_EPHEMERAL_TAIL_PREFIXES = (
    "Derived tool evidence.",
    "Derived repair feedback.",
    "Derived budget advice",
)


def _is_ephemeral_tail_message(message: Message) -> bool:
    return message.role == "system" and message.content.startswith(_EPHEMERAL_TAIL_PREFIXES)


def _stable_prefix_length(messages: Sequence[Message]) -> int:
    """Return index where the contiguous trailing dynamic system block begins."""
    idx = len(messages)
    while idx > 0 and _is_ephemeral_tail_message(messages[idx - 1]):
        idx -= 1
    return idx


@dataclass
class _WebAuditSnapshot:
    model_key: str
    tools_json: str
    messages: tuple[str, ...]
    stable_len: int


class WebPrefixCacheAuditor(PrefixCacheAuditor):
    """Web-only prefix cache auditor recognizing contiguous trailing dynamic system blocks (P1.2)."""

    def __init__(self) -> None:
        super().__init__()
        self._web_last: _WebAuditSnapshot | None = None

    def reset(self) -> None:
        super().reset()
        self._web_last = None

    def audit(
        self,
        request: ModelRequest,
        *,
        model_key: str,
        compacted: bool,
        request_index: int,
    ) -> JSONDict | None:
        prev = self._web_last
        canonical = tuple(_canonical_message(m) for m in request.messages)
        tools_json = json.dumps(request.tools, sort_keys=True, ensure_ascii=False)
        stable_len = _stable_prefix_length(request.messages)
        curr = _WebAuditSnapshot(
            model_key=model_key,
            tools_json=tools_json,
            messages=canonical,
            stable_len=stable_len,
        )
        self._web_last = curr

        event = super().audit(
            request,
            model_key=model_key,
            compacted=compacted,
            request_index=request_index,
        )
        if event is None:
            return None
        if prev is None or compacted:
            return event

        is_tail_refresh = False
        if (
            event.get("first_diff_section") not in {"model", "tools"}
            and curr.model_key == prev.model_key
            and curr.tools_json == prev.tools_json
            and curr.stable_len >= prev.stable_len
            and curr.messages[: prev.stable_len] == prev.messages[: prev.stable_len]
        ):
            # Stable historical prefix is byte-identical; differences occur exclusively
            # in the trailing dynamic block (added, replaced, reordered, removed, or
            # superseded in place by legitimate appended history).
            is_tail_refresh = True

        return {
            **event,
            "divergence_kind": (
                "ephemeral_tail_refresh" if is_tail_refresh else "unexpected_prefix_divergence"
            ),
            "prev_stable_prefix_messages": prev.stable_len,
            "curr_stable_prefix_messages": curr.stable_len,
        }


class WebRepairController(RepairController):
    """Web-only repair controller that never classifies skipped/zero-test checks as CHECK_PASSED (P1.3)."""

    def observe(
        self, result: ToolResult, *, command: bool, hard_threshold: int = 6
    ) -> tuple[JSONDict | None, bool]:
        data = result.data or {}
        if (
            command
            and result.tool_name != "discover_tests"
            and result.status == "ok"
            and data.get("exit_code") == 0
        ):
            diagnostic = data.get("diagnostic")
            is_skipped = isinstance(diagnostic, dict) and diagnostic.get("skipped") is True
            receipt = parse_tool_receipt(result, 0)
            is_zero_tests = receipt.is_verification and receipt.zero_tests and not receipt.valid_pass
            if is_skipped or is_zero_tests:
                candidate = fingerprint(self.edits) if self.edits else None
                skip_reason = (
                    str(diagnostic.get("reason") or "skipped")
                    if is_skipped and isinstance(diagnostic, dict)
                    else "zero_tests"
                )
                return {
                    "category": "CHECK_SKIPPED",
                    "operation_id": result.operation_id,
                    "candidate_edit_sha256": candidate,
                    "tool": result.tool_name,
                    "reason": skip_reason,
                }, False
        return super().observe(result, command=command, hard_threshold=hard_threshold)


class WebAnswerSelector:
    """Web-only live primary answer selector sharing exact decision logic with historical recovery (P0.3)."""

    def __init__(self) -> None:
        self._pending: JSONDict | None = None

    def reset(self) -> None:
        self._pending = None

    def on_steering(self, _steering_seq: int | None) -> None:
        # A genuine injected user steering message starts a fresh segment.
        self._pending = None

    def on_gate_reminded(
        self,
        *,
        source: str,
        primary_text: str,
        primary_seq: int | None,
        reminded_seq: int | None,
        results_before_count: int,
    ) -> None:
        if not primary_text.strip():
            return
        self._pending = {
            "source": source,
            "primary_text": primary_text,
            "primary_seq": primary_seq,
            "reminded_seq": reminded_seq,
            "results_before_count": results_before_count,
        }

    def resolve(
        self,
        *,
        status: RunStatus,
        reason: str,
        latest_text: str,
        latest_seq: int | None,
        results: Sequence[ToolResult],
    ) -> tuple[str, JSONDict | None, list[JSONDict], JSONDict | None]:
        pending = self._pending
        self._pending = None
        if pending is None:
            return latest_text, None, [], None

        before_count = int(pending["results_before_count"])
        followup_results = results[before_count:]
        resolved = decide_answer(
            status=status,
            reason=reason,
            primary_text=str(pending["primary_text"]),
            followup_text=latest_text,
            followup_results=followup_results,
            trigger_source=str(pending["source"]),
            source_origin="runtime",
            primary_seq=pending["primary_seq"],
            reminded_seq=pending["reminded_seq"],
            followup_seq=latest_seq,
        )
        selection = resolved.answer_selection
        event_payload: JSONDict | None = dict(selection) if selection is not None else None
        return resolved.final_text, selection, resolved.system_supplements, event_payload
