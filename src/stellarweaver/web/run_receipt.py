"""Credential-free execution settings and measured run evidence for the Workbench."""

import os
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
) -> JSONDict:
    is_agent = purpose == "agent"
    is_online = is_agent and config.model.provider != "fake"
    revision = os.getenv("SW_WEB_BUILD_REVISION", "")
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
            "messages_shrunk",
        )
    if kind == "model.retry_scheduled":
        return _pick(payload, "after_request_index", "delay_seconds", "next_retry_index", "purpose")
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
    for index, event in enumerate(events):
        if index == _MAX_EVENTS:
            partial = True
            break
        kind, payload = event["type"], event["payload"]
        if kind == "run.settings" and settings is None:
            settings = payload
        if kind in counts:
            counts[kind] += 1
        if kind in {"model.completed", "model.failed"}:
            accounting.append(payload)
    if settings is None:
        return None
    requests = max(counts["model.started"], len(accounting))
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
        "inputs": {k.removeprefix("input."): v for k, v in counts.items() if k.startswith("input.")},
        "settings": settings,
        "result": result,
        "events_truncated": partial,
        "activity": {
            "model_requests": requests,
            "model_failures": counts["model.failed"],
            "retries_scheduled": counts["model.retry_scheduled"],
            "output_continuations": counts["model.length_continuation"]
            + counts["model.truncated_thinking"],
            "context_compactions": counts["context.compacted"],
            "context_retries": counts["context.retry"],
            "cache_prefix_divergences": counts["cache.prefix_diverged"],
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
        SELECT event FROM sw.events WHERE run_id=:run
          AND event->>'type' IN ('run.settings', 'model.started', 'model.completed', 'model.failed',
              'model.retry_scheduled', 'model.length_continuation', 'model.truncated_thinking',
              'context.compacted', 'context.retry', 'cache.prefix_diverged',
              'input.injected','input.requested','input.scheduled','input.expired','input.paused')
        ORDER BY seq LIMIT :limit
    """),
        {"run": run_id, "limit": _MAX_EVENTS + 1},
    ).scalars()
    return build_run_receipt(rows, outcome)
