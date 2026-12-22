"""Deterministic, evidence-first recall over persisted session messages (GPT P1.1).

Strictly opt-in for daily Web/CLI workflows; never enabled in benchmark profiles.
Returns bounded historical observations without vector databases, external models,
or elevated authorization.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from stellarweaver.domain import JSONDict, Message
from stellarweaver.tools.registry import PreparedTool, ToolContext, ToolRegistry

RECALL_EVIDENCE_TOOL = "recall_evidence"

_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:-]{2,}|[\u4e00-\u9fff]{2,}")
_PRIORITY_ORDER = {
    "user_constraint": 0,
    "failure": 1,
    "verification": 2,
    "file_change": 3,
    "observation": 4,
}


class RecallEvidenceArgs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    query: str = Field(
        min_length=1,
        max_length=240,
        description="Keywords, file path, symbol, or error text to locate in session history.",
    )
    category: Literal["all", "user_constraint", "failure", "verification", "file_change"] = Field(
        default="all",
        description="Optional evidence category filter.",
    )
    max_items: int = Field(
        default=6,
        ge=1,
        le=15,
        description="Maximum number of historical excerpts to return.",
    )


def _classify_message(item: Message) -> tuple[str, str | None, str | None, str]:
    if item.role == "user":
        return "user_constraint", None, None, item.content
    if item.role == "tool":
        try:
            body = json.loads(item.content)
        except ValueError:
            return "observation", None, None, item.content
        if not isinstance(body, dict):
            return "observation", None, None, item.content
        tname = str(body.get("tool_name") or "")
        op_id = str(body.get("operation_id") or "") or None
        status = str(body.get("status") or "")
        if status and status != "ok":
            return "failure", tname or None, op_id, item.content
        if tname in {"run_command", "run_tests", "check_syntax", "run_linter", "bash"}:
            return "verification", tname, op_id, item.content
        if tname in {"create_file", "edit_file", "apply_patch", "multi_edit"}:
            return "file_change", tname, op_id, item.content
        return "observation", tname or None, op_id, item.content
    return "observation", None, None, item.content


def recall_evidence(
    messages: Sequence[Message],
    query: str,
    *,
    category: str = "all",
    max_items: int = 6,
    max_excerpt_chars: int = 800,
) -> JSONDict:
    """Deterministically rank and extract matching historical evidence from messages."""
    q_lower = query.strip().lower()
    terms = [t.lower() for t in _TOKEN_RE.findall(query) if len(t) >= 2]
    if not terms and q_lower:
        terms = [q_lower]

    matches: list[tuple[tuple[int, int, int], JSONDict]] = []
    for pos, item in enumerate(messages):
        if item.role == "system":
            continue
        cat, tool_name, op_id, raw_text = _classify_message(item)
        if category != "all" and cat != category:
            continue
        lower_text = raw_text.lower()
        exact = 1 if q_lower and q_lower in lower_text else 0
        term_hits = sum(1 for t in terms if t in lower_text)
        if exact == 0 and term_hits == 0:
            continue

        # Locate best matching snippet window.
        anchor = lower_text.find(q_lower) if exact else -1
        if anchor < 0:
            for t in terms:
                idx = lower_text.find(t)
                if idx >= 0:
                    anchor = idx
                    break
        start = max(0, anchor - 120) if anchor >= 0 else 0
        excerpt = raw_text[start : start + max_excerpt_chars]
        if start > 0:
            excerpt = "…" + excerpt
        if start + max_excerpt_chars < len(raw_text):
            excerpt = excerpt + "…"

        rank_key = (-exact, -term_hits, _PRIORITY_ORDER.get(cat, 9), -pos)
        matches.append(
            (
                (rank_key[0] * 100 + rank_key[1], rank_key[2], rank_key[3]),
                {
                    "message_position": pos,
                    "role": item.role,
                    "category": cat,
                    "tool_name": tool_name,
                    "operation_id": op_id,
                    "excerpt": excerpt,
                },
            )
        )

    matches.sort(key=lambda pair: pair[0])
    chosen = [record for _, record in matches[:max_items]]
    return {
        "query": query,
        "category": category,
        "total_matches": len(matches),
        "shown": len(chosen),
        "omitted": max(0, len(matches) - len(chosen)),
        "note": "Historical observations only; re-read files before editing and do not infer current verification.",
        "items": chosen,
    }


def register_recall_tool(
    registry: ToolRegistry,
    get_messages: Callable[[], Sequence[Message]],
) -> None:
    """Register read-only deterministic evidence recall tool for daily Web/CLI sessions."""

    async def prepare(args: RecallEvidenceArgs, _ctx: ToolContext) -> PreparedTool:
        async def execute() -> JSONDict:
            result = recall_evidence(
                get_messages(),
                args.query,
                category=args.category,
                max_items=args.max_items,
            )
            return {
                "status": "ok",
                "data": result,
                "content": json.dumps(result, ensure_ascii=False),
            }

        return PreparedTool(
            {"query": args.query, "category": args.category, "max_items": args.max_items},
            execute,
        )

    registry.unregister(RECALL_EVIDENCE_TOOL)
    registry.register(
        RECALL_EVIDENCE_TOOL,
        "Deterministically recall earlier user constraints, failed checks, verification outputs, "
        "or edited file records from this session's history after compaction.",
        RecallEvidenceArgs,
        prepare,
        read_only=True,
    )
