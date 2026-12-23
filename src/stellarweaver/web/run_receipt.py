"""Credential-free execution settings and measured run evidence for the Workbench."""

import re
from collections.abc import Iterable
from dataclasses import asdict

from sqlalchemy import text
from sqlalchemy.engine import Connection

from stellarweaver import __version__
from stellarweaver.config import AppConfig
from stellarweaver.domain import JSONDict
from stellarweaver.policy.risk import fingerprint
from stellarweaver.web.isolation import DockerRunner
from stellarweaver.web.remote_runner import RemoteRunner

ENFORCE_RUN_BUDGET = False
ADAPTIVE_ROUND_RETENTION = True
_MAX_EVENTS = 20_000
_RECEIPT_SCHEMA = "stellarweaver.web.run-receipt.v1"
_SETTINGS_SCHEMA = "stellarweaver.web.run-settings.v1"
_REVISION = re.compile(r"[0-9a-f]{7,64}")
_IMAGE_SHA = re.compile(r"(?:^|@)sha256:([a-f0-9]{64})$")


def _pick(payload: JSONDict, *keys: str) -> JSONDict:
    return {key: payload[key] for key in keys if key in payload}


def run_settings(
    config: AppConfig,
    runner: DockerRunner | RemoteRunner | None,
    *,
    purpose: str,
    continuation: str | None,
    approval_ttl: float,
    metered: bool,
    capability_snapshot: JSONDict | None = None,
    web_snapshot: JSONDict | None = None,
) -> JSONDict:
    is_agent = purpose == "agent"
    is_online = is_agent and config.model.provider != "fake"
    from stellarweaver.web.settings import WebDeploymentSettings

    revision = WebDeploymentSettings.from_env().build_revision
    isolation = runner.isolation if runner is not None else None
    image_sha = _IMAGE_SHA.search(isolation.image) if isolation is not None else None
    harness = config.harness.model_dump(
        exclude={"budget_guidance", "benchmark_allow_denied_tool_continue"}
        | {
            field
            for field in type(config.harness).model_fields
            if field.startswith(("fresh_context_critic", "completion_evidence_reminder"))
        }
    )
    settings: JSONDict = {
        "schema": _SETTINGS_SCHEMA,
        "release": __version__,
        "revision": revision if _REVISION.fullmatch(revision) else None,
        "purpose": purpose,
        "policy": config.policy.preset,
        "continuation": continuation if is_agent else None,
        "model": (
            {
                "provider": config.model.provider,
                "model": config.model.model if is_online else "fake",
                "thinking": config.model.thinking if is_online else None,
                "reasoning_effort": (
                    config.model.reasoning_effort
                    if is_online and config.model.thinking == "enabled"
                    else None
                ),
                "context_window_tokens": config.model.context_window_tokens,
                "max_output_tokens": config.model.max_output_tokens,
                "request_timeout_seconds": config.model.request_timeout_seconds
                if is_online
                else None,
                "streaming": config.model.supports_streaming,
            }
            if is_agent
            else None
        ),
        "context": (
            {**config.context.model_dump(), "adaptive_round_retention": ADAPTIVE_ROUND_RETENTION}
            if is_agent
            else None
        ),
        "retry": config.retry.model_dump() if is_agent else None,
        "harness": harness if is_agent else None,
        "budget": {
            "cumulative_run_limits": ENFORCE_RUN_BUDGET if is_agent else None,
            "member_token_quota": "weekly" if metered and is_agent else "not_applied",
            "guidance": (
                "inactive_without_run_limits" if config.harness.budget_guidance else "disabled"
            )
            if is_agent
            else "not_applicable",
            "approval_ttl_seconds": approval_ttl
            if is_agent and config.policy.preset == "ask"
            else None,
        },
        "verification": {
            "runner": "broker" if isinstance(runner, RemoteRunner) else "docker",
            "isolation": isolation.profile,
            "config_sha256": fingerprint(asdict(isolation)),
            "image_sha256": image_sha[1] if image_sha is not None else None,
            "command_count": len(isolation.commands),
            "allow_argv": isolation.allow_argv,
            "development": isolation.development,
            "operation_default_timeout_seconds": config.execution.default_timeout_seconds,
            "operation_max_timeout_seconds": config.execution.max_timeout_seconds,
        }
        if isolation is not None and purpose != "undo"
        else None,
    }
    if web_snapshot:
        settings["preferences"] = _pick(
            web_snapshot,
            "profile",
            "revision",
            "native_search",
            "tavily",
            "auto_title",
            "workspace",
            "delivery",
            "requirement_gate_mode",
            "requirement_gate",
            "source",
            "untracked",
            "commands",
            "recall",
            "discover_skills",
            "chat_skills",
            "reuse_grants",
            "budget",
        )
    return {
        **settings,
        "config_sha256": fingerprint(settings),
        "config_provenance": {
            "source_kind": "server_settings",
            "sources": ["service_environment", "database_run_settings"],
            "workspace_toml_loaded": False,
        },
        **({"capability_snapshot": capability_snapshot} if capability_snapshot is not None else {}),
    }


def model_telemetry(payload: JSONDict) -> JSONDict:
    return _pick(
        payload,
        "input_tokens",
        "output_tokens",
        "input_estimated",
        "output_estimated",
        "estimated",
        "usage_incomplete",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
        "retry_index",
        "streaming",
        "stream_fallback",
        "stop_reason",
        "purpose",
        "exploration_id",
        "exploration_phase",
    )


def public_receipt_event(kind: str, payload: JSONDict) -> JSONDict | None:
    if kind in {"requirement_gate.evaluated", "requirement_gate.reminded"}:
        return _pick(
            payload,
            "passed",
            "requirement_count",
            "gap_count",
            "gap_codes",
            "coverage_incomplete",
            "candidate_edit_sha256",
        )
    if kind == "acceptance.finalized":
        result = _pick(
            payload,
            "schema_version",
            "run_id",
            "revision",
            "phase",
            "verification",
            "total",
            "shown",
            "omitted",
            "checks_omitted",
            "counts",
            "gap_codes",
            "coverage_incomplete",
            "candidate_edit_sha256",
            "candidate_id",
            "snapshot_scope",
            "last_edit_index",
            "scope",
            "pending",
        )
        result["proof"] = _pick(
            payload.get("proof", {}), "required_checks", "covered_checks", "reason"
        )
        result["items"] = [
            _pick(
                row,
                "id",
                "kind",
                "source_index",
                "label",
                "categories",
                "status",
                "reason_codes",
                "operations",
                "omitted_operations",
            )
            for row in payload.get("items", [])
        ]
        result["checks"] = [
            _pick(
                row,
                "operation_id",
                "tool",
                "categories",
                "state",
                "observed",
                "test_count",
                "exit_code",
                "result_index",
                "event_seq",
                "executed",
                "skipped",
                "zero_tests",
                "cleanup_confirmed",
                "skipped_count",
                "xfailed_count",
                "edit_generation",
                "input_sha256",
                "output_sha256",
                "unchanged_during_check",
            )
            for row in payload.get("checks", [])
        ]
        return result
    if kind in {"budget.progress", "budget.updated"}:
        return {
            **_pick(
                payload,
                "revision",
                "active_seconds",
                "approval_seconds",
                "input_tokens",
                "output_tokens",
                "cache_hit_tokens",
                "estimated",
                "requests",
                "failed",
                "estimated_usd",
                "rate_version",
                "percent",
                "resource",
                "level",
                "notified",
                "threshold_changed",
                "incomplete",
                "elapsed_seconds",
            ),
            "targets": _pick(
                payload.get("targets", {}), "minutes", "usd", "input_tokens", "output_tokens"
            ),
        }
    if kind in {"run.settings", "run.receipt"}:
        # These Web-only events are constructed here from typed settings and scalar fields.
        return payload
    if kind == "run.authorization_restore":
        return _pick(payload, "dropped_stale_grants")
    if kind == "cache.prefix_diverged":
        return _pick(
            payload,
            "request_index",
            "common_prefix_messages",
            "first_diff_section",
            "first_diff_offset_chars",
            "prev_message_count",
            "messages_shrunk",
            "divergence_kind",
        )
    if kind == "model.retry_scheduled":
        return _pick(payload, "after_request_index", "delay_seconds", "next_retry_index", "purpose", "run_retries", "run_retry_limit")
    return None


def _amount(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _tokens(accounting: list[JSONDict], requests: int, key: str, estimated: str = "") -> JSONDict:
    totals = {
        "reported_tokens": 0,
        "reported_requests": 0,
        "estimated_tokens": 0,
        "estimated_requests": 0,
        "unknown_requests": requests,
    }
    for line in accounting:
        value = _amount(line.get(key))
        source = line.get(estimated) if estimated else False
        if value is None or (source is not True and source is not False):
            continue
        label = "estimated" if source else "reported"
        totals[label + "_tokens"] += value
        totals[label + "_requests"] += 1
        totals["unknown_requests"] -= 1
    return totals


def build_run_receipt(events: Iterable[JSONDict], outcome: JSONDict) -> JSONDict | None:
    settings = None
    counts = {
        "model.started": 0,
        "model.failed": 0,
        "model.retry_scheduled": 0,
        "model.length_continuation": 0,
        "model.truncated_thinking": 0,
        "context.compacted": 0,
        "context.retry": 0,
        "cache.prefix_diverged": 0,
        "input.injected": 0,
        "input.requested": 0,
        "input.scheduled": 0,
        "input.expired": 0,
        "input.paused": 0,
    }
    accounting = []
    partial = False
    tail_refreshes = 0
    failed_input = {"reported": 0, "estimated": 0}
    in_gate_followup = False
    followup_stats: JSONDict = {
        "count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_hit_tokens": 0,
        "tool_calls": 0,
        "substantive_edits": 0,
    }
    details: JSONDict = {
        "plans": 0,
        "tools": 0,
        "denied": 0,
        "cancelled": 0,
        "approvals": 0,
        "explorations": 0,
    }
    seen: set[tuple[object, ...]] = set()
    request_keys: set[tuple[object, ...]] = set()
    for index, event in enumerate(events):
        if index == _MAX_EVENTS:
            partial = True
            break
        kind, payload = event["type"], event["payload"]
        identity: tuple[object, ...] = (event.get("run_id"), kind, event.get("seq"))
        if (
            kind in {"model.started", "model.completed", "model.failed"}
            and payload.get("request_index") is not None
        ):
            identity = (
                event.get("run_id"),
                "request" if kind == "model.started" else "response",
                payload.get("purpose"),
                payload.get("exploration_id"),
                payload["request_index"],
            )
            request_keys.add((identity[0], *identity[2:]))
        elif kind == "tool.completed" and payload.get("operation_id"):
            identity = (event.get("run_id"), kind, payload["operation_id"])
        if identity[-1] is not None:
            if identity in seen:
                continue
            seen.add(identity)
        if kind == "plan.updated":
            details["plans"] += 1
        elif kind == "input.injected":
            in_gate_followup = False
        elif kind == "requirement_gate.reminded":
            in_gate_followup = True
            followup_stats["count"] += 1
        elif kind == "cache.prefix_diverged":
            if payload.get("divergence_kind") == "ephemeral_tail_refresh":
                tail_refreshes += 1
        elif kind == "approval.requested":
            details["approvals"] += 1
        elif kind == "tool.completed":
            details["tools"] += 1
            if in_gate_followup:
                followup_stats["tool_calls"] += 1
                if payload.get("status") == "ok" and payload.get("tool_name") in {
                    "create_file",
                    "edit_file",
                    "apply_patch",
                }:
                    followup_stats["substantive_edits"] += 1
            lsp=payload.get("direct_lsp") or (payload.get("data") or {}).get("direct_lsp")
            if isinstance(lsp,dict):
                from stellarweaver.web.direct_diagnostics import STATS
                summary=details.setdefault("direct_lsp",dict.fromkeys(STATS,0))
                for k in STATS:
                    if type(lsp.get(k)) is int and lsp[k]>=0:
                        summary[k]+=lsp[k]
            if payload.get("status") in {"denied", "cancelled"}:
                details[payload["status"]] += 1
            if payload.get("status") == "ok" and payload.get("tool_name") in {
                "create_file",
                "edit_file",
                "apply_patch",
            }:
                details["last_edit_at"] = event.get("timestamp")
        elif kind == "model.completed":
            for field in ("response_model", "system_fingerprint"):
                value = payload.get(field)
                if (
                    isinstance(value, str)
                    and value
                    and len(value) <= 128
                    and not value.startswith(("/", "sk-", "key-"))
                    and all(c.isalnum() or c in "-_." for c in value)
                ):
                    details[field] = value
        if kind == "model.started" and payload.get("exploration_id"):
            details["explorations"] += 1
        if kind == "run.settings" and settings is None:
            settings = payload
        if kind in counts:
            counts[kind] += 1
        if kind in {"model.completed", "model.failed"}:
            accounting.append(payload)
            if kind == "model.failed":
                source = "estimated" if payload.get("input_estimated", payload.get("estimated", True)) else "reported"
                failed_input[source] += _amount(payload.get("input_tokens")) or 0
            if in_gate_followup:
                in_tok = _amount(payload.get("input_tokens"))
                out_tok = _amount(payload.get("output_tokens"))
                hit_tok = _amount(payload.get("prompt_cache_hit_tokens"))
                if in_tok is not None:
                    followup_stats["input_tokens"] += in_tok
                if out_tok is not None:
                    followup_stats["output_tokens"] += out_tok
                if hit_tok is not None:
                    followup_stats["cache_hit_tokens"] += hit_tok
    if settings is None:
        return None
    requests = max(counts["model.started"], len(accounting), len(request_keys))
    cache_reported = 0
    cache_covered_input = 0
    cache_hit_total = 0
    for line in accounting:
        in_tok = _amount(line.get("input_tokens"))
        hit_tok = _amount(line.get("prompt_cache_hit_tokens"))
        if in_tok is not None and hit_tok is not None:
            cache_reported += 1
            cache_covered_input += in_tok
            cache_hit_total += hit_tok
    if counts["model.failed"]:
        details["failed_input"] = failed_input
    details["cache_efficiency"] = {
        "reported_requests": cache_reported,
        "total_requests": requests,
        "covered_input_tokens": cache_covered_input,
        "cache_hit_tokens": cache_hit_total,
        "hit_rate": (
            round(cache_hit_total / cache_covered_input, 4) if cache_covered_input > 0 else None
        ),
    }
    if followup_stats["count"] > 0:
        details["system_followups"] = followup_stats
    raw_selection = outcome.get("answer_selection")
    if isinstance(raw_selection, dict):
        details["answer_selection"] = _pick(
            raw_selection,
            "schema_version",
            "source",
            "mode",
            "reason",
            "trigger_source",
            "primary_seq",
            "reminded_seq",
            "followup_seq",
        )
    result = _pick(
        outcome,
        "run_status",
        "error_code",
        "failure_phase",
        "duration_ms",
        "verification_status",
        "unfinished_tools",
        "tool_calls",
    )
    reason = outcome.get("reason")
    if isinstance(reason, str):
        if outcome.get("run_status") == "budget_exceeded" and reason.startswith(
            (
                "Required context does not fit:",
                "Server context length exceeded;",
                "Output reserve and safety margin",
                "context_window_tokens",
            )
        ):
            result["error_code"] = "CONTEXT_WINDOW_EXCEEDED"
        elif reason.startswith("incomplete model response:"):
            result["stop_detail"] = (
                "output_limit"
                if reason.endswith((": length", ": max_tokens"))
                else "incomplete_response"
            )
        elif reason.endswith(" identical tool failures"):
            result["stop_detail"] = "repeated_tool_failure"
        elif reason.startswith("Task resource cleanup"):
            result["stop_detail"] = "cleanup_unconfirmed"
    return {
        "schema": _RECEIPT_SCHEMA,
        "inputs": {
            k.removeprefix("input."): v for k, v in counts.items() if k.startswith("input.")
        },
        "settings": settings,
        "result": result,
        "events_truncated": partial,
        "details": details,
        "activity": {
            "model_requests": requests,
            "model_failures": counts["model.failed"],
            "retries_scheduled": counts["model.retry_scheduled"],
            "output_continuations": counts["model.length_continuation"]
            + counts["model.truncated_thinking"],
            "context_compactions": counts["context.compacted"],
            "context_retries": counts["context.retry"],
            "cache_prefix_divergences": counts["cache.prefix_diverged"],
            "cache_tail_refreshes": tail_refreshes,
            "cache_unexpected_divergences": max(0, counts["cache.prefix_diverged"] - tail_refreshes),
        },
        "usage": {
            "input": _tokens(accounting, requests, "input_tokens", "input_estimated"),
            "output": _tokens(accounting, requests, "output_tokens", "output_estimated"),
            "cache_hit": _tokens(accounting, requests, "prompt_cache_hit_tokens"),
            "cache_miss": _tokens(accounting, requests, "prompt_cache_miss_tokens"),
        },
    }


def read_run_receipt(conn: Connection, run_id: str, outcome: JSONDict) -> JSONDict | None:
    rows = conn.execute(
        text("""
        SELECT CASE WHEN event->>'type'='tool.completed' THEN
            jsonb_build_object('type','tool.completed','timestamp',event->'timestamp','seq',seq,
                'payload',jsonb_build_object('operation_id',event->'payload'->'operation_id',
                'direct_lsp',event->'payload'->'data'->'direct_lsp','status',event->'payload'->'status','tool_name',event->'payload'->'tool_name'))
            ELSE event END FROM sw.events WHERE run_id=:run
          AND event->>'type' IN ('run.settings', 'model.started', 'model.completed', 'model.failed',
              'model.retry_scheduled', 'model.length_continuation', 'model.truncated_thinking',
              'context.compacted', 'context.retry', 'cache.prefix_diverged',
              'requirement_gate.reminded',
              'tool.completed','plan.updated','approval.requested',
              'input.injected','input.requested','input.scheduled','input.expired','input.paused')
        ORDER BY seq LIMIT :limit
    """),
        {"run": run_id, "limit": _MAX_EVENTS + 1},
    ).scalars()
    receipt = build_run_receipt(rows, outcome)
    if receipt is None:
        return None
    # Tail projections are independent of the bounded accounting scan.
    for event in conn.execute(
        text("""
        SELECT DISTINCT ON (event->>'type') event FROM sw.events WHERE run_id=:run
          AND event->>'type' IN ('acceptance.finalized','budget.progress','budget.updated')
        ORDER BY event->>'type',seq DESC
    """),
        {"run": run_id},
    ).scalars():
        kind = event["type"]
        data = public_receipt_event(kind, event["payload"]) or {}
        if kind == "acceptance.finalized":
            receipt["acceptance"] = _pick(
                data,
                "run_id",
                "revision",
                "verification",
                "total",
                "omitted",
                "counts",
                "coverage_incomplete",
                "candidate_id",
                "checks_omitted",
                "gap_codes",
                "pending",
                "proof",
            )
        elif kind == "budget.updated":
            receipt["budget_settings"] = data
        else:
            receipt["budget"] = data
    return receipt
