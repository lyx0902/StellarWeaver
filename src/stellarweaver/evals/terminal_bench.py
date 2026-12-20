"""Harbor native Agent adapter for Terminal-Bench 4.1 (Phase 3a single-bash MVP).

Delegates container execution and lifecycle strictly to Harbor's BaseEnvironment.exec().
Does NOT orchestrate `docker run` containers or implement task verifiers.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import importlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from stellarweaver.cli import build_provider
from stellarweaver.config import (
    AppConfig,
    CompletionEvidenceReminderVersion,
    FreshContextCriticBudgetMode,
    FreshContextCriticHandoffPolicy,
    FreshContextCriticMode,
    HarnessConfig,
    LimitsConfig,
    get_api_key,
    long_horizon_deepseek_flash,
    terminal_minimal_harness,
)
from stellarweaver.context import estimate_tokens
from stellarweaver.domain import AgentEvent, JSONDict
from stellarweaver.evals.provenance import canonical_json
from stellarweaver.evals.swebench import execution_fingerprint, save
from stellarweaver.evals.swebench_pilot import digest
from stellarweaver.policy import PolicyEngine
from stellarweaver.policy.exposure import build_capability_snapshot
from stellarweaver.providers.base import ModelProvider
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.critic import (
    capture_candidate_manifest,
    fresh_context_critic_fingerprints,
    run_fresh_context_critic,
)
from stellarweaver.runtime.critic_always_report import (
    ALWAYS_REPORT_PROTOCOL_VERSION,
    ALWAYS_REPORT_SCHEMA_VERSION,
    ALWAYS_REPORT_SUPPORTED_PROTOCOLS,
    ALWAYS_REPORT_V2_PROTOCOL_VERSION,
    ALWAYS_REPORT_V2_SCHEMA_VERSION,
    AlwaysReportCriticOptions,
    CriticReviewProfile,
    CriticSourceIsolation,
    TrialCriticState,
    atomic_write_json,
    classify_candidate_scope,
    compare_candidate_scope,
    freeze_target_plan_and_scope,
)
from stellarweaver.runtime.critic_evidence_v2 import classify_candidate_change
from stellarweaver.runtime.loop import (
    COMPLETION_EVIDENCE_REMINDERS,
    Agent,
    CompletionCritic,
    CriticHandoff,
    DeltaSink,
    EventSink,
    resolve_completion_evidence_reminder,
)
from stellarweaver.session.journal import RunJournal
from stellarweaver.session.store import SessionStore
from stellarweaver.session.store import _readonly as _open_readonly_session_db
from stellarweaver.tools.plan import register_plan_tool
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.terminal import TerminalExecutor, register_terminal_tools


class _FallbackHarborBaseAgent:
    """Lightweight offline fallback matching Harbor's BaseAgent constructor contract."""

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        extra_env: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.logs_dir = Path(logs_dir)
        self.model_name = model_name
        self._extra_env: dict[str, str] = dict(extra_env) if extra_env else {}
        self.extra_kwargs = kwargs


if TYPE_CHECKING:
    HARBOR_INSTALLED = False
    _HarborBaseAgent = _FallbackHarborBaseAgent
    _HARBOR_CAPABILITIES: Any = None
    _HarborModelUsage: Any = None
    _HarborTrialLock: Any = None
    _harbor_policy_for: Any = None
else:
    try:
        _HarborBaseAgent = importlib.import_module("harbor.agents.base").BaseAgent
        _agent_caps = importlib.import_module("harbor.agents.capabilities").AgentCapabilities
        _HARBOR_CAPABILITIES = _agent_caps(reasoning_effort=True)
        _HarborModelUsage = importlib.import_module("harbor.models.agent.context").ModelUsage
        _HarborTrialLock = importlib.import_module("harbor.models.job.lock").TrialLock
        _harbor_policy_for = importlib.import_module("harbor.models.trial.error_policy").policy_for
        HARBOR_INSTALLED = True
    except ImportError:
        _HarborBaseAgent = _FallbackHarborBaseAgent
        _HARBOR_CAPABILITIES = None
        _HarborModelUsage = None
        _HarborTrialLock = None
        _harbor_policy_for = None
        HARBOR_INSTALLED = False


_REWARD_VALID_EXCEPTIONS = frozenset(
    {
        "AgentTimeoutError",
        "ContextWindowExceededError",
        "OutputTokenExceededError",
        "ContextLengthExceededError",
        "OutputLengthExceededError",
        "AgentSafetyRefusalError",
    }
)
_TIMEOUT_EXCEPTIONS = frozenset({"AgentTimeoutError", "VerifierTimeoutError"})


TERMINAL_MINIMAL_SYSTEM_PROMPT = """\
You are StellarWeaver running inside an isolated persistent Linux task container.
Use the `bash` tool to inspect the environment, edit files, install packages, start required
background services, and verify your work thoroughly before finishing.
For long compilations, builds, or test suites, pass an appropriate `timeout_seconds` (up to 1800).
Verify every requirement with real container commands and report concise, factual results."""

TERMINAL_MINIMAL_PLAN_GUIDANCE = (
    "\nFor multi-step tasks, use `update_plan` to maintain a concise checklist of requirements "
    "and milestones (1-12 steps, at most one `in_progress`), updating it as steps complete so no "
    "requirement is missed."
)


@dataclass
class HarborAgentContext:
    """Offline-compatible mirror of Harbor's AgentContext telemetry fields."""

    n_input_tokens: int | None = None
    n_cache_tokens: int | None = None
    n_output_tokens: int | None = None
    cost_usd: float | None = None
    model_usage: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _package_version(name: str = "stellarweaver") -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0" if name == "stellarweaver" else None


def _strip_provider_prefix(model_name: str) -> str:
    return model_name.split("/", 1)[1] if "/" in model_name else model_name


def _estimate_deepseek_cost_usd(
    *,
    input_tokens: int,
    cached_input_tokens: int | None,
    output_tokens: int,
    off_peak: bool = False,
) -> float:
    """Estimate USD cost using published DeepSeek API rates (standard or 50% off-peak)."""
    hit = cached_input_tokens if cached_input_tokens is not None else 0
    miss = max(0, input_tokens - hit)
    # Standard rates: $0.006/1M cache hit, $0.30/1M cache miss, $1.20/1M output (off-peak: 50%).
    factor = 0.5 if off_peak else 1.0
    return round(
        factor * (hit * 0.006 + miss * 0.30 + output_tokens * 1.20) / 1_000_000,
        6,
    )


def build_terminal_agent(
    config: AppConfig,
    model: ModelProvider,
    store: RunJournal,
    executor: TerminalExecutor,
    *,
    on_event: EventSink | None = None,
    on_delta: DeltaSink | None = None,
    stream: bool = True,
    command_boundary: str = "harbor-container-exec",
    system_prompt: str | None = None,
    enforce_run_budget: bool = True,
    completion_critic: CompletionCritic | None = None,
) -> Agent:
    """Compose a `terminal-minimal` Agent with ONLY the container `bash` tool."""
    harness = (
        config.harness
        if config.harness.profile == "terminal-minimal"
        else terminal_minimal_harness()
    )
    engine = PolicyEngine(
        "benchmark",
        workspace=store.workspace,
        allow_terminal_container=True,
        allow_terminal_plan=harness.task_plan_tool,
    )
    registry = ToolRegistry(
        store.workspace,
        engine,
        execution=config.execution,
        artifacts_dir=store.artifacts_dir,
        builtins=False,
        command_boundary=command_boundary,
        harness=harness,
    )
    register_terminal_tools(registry, executor)
    if harness.task_plan_tool:
        register_plan_tool(registry)
    resolved_system_prompt = (
        system_prompt
        if system_prompt is not None
        else (
            TERMINAL_MINIMAL_SYSTEM_PROMPT + TERMINAL_MINIMAL_PLAN_GUIDANCE
            if harness.task_plan_tool
            else TERMINAL_MINIMAL_SYSTEM_PROMPT
        )
    )
    return Agent(
        model,
        registry,
        limits=config.limits,
        context_config=config.context,
        harness_config=harness,
        store=store,
        on_event=on_event,
        on_delta=on_delta,
        stream=stream,
        max_retries=config.retry.max_retries,
        retry_base_seconds=config.retry.base_delay_seconds,
        max_retry_delay_seconds=config.retry.max_delay_seconds,
        max_output_tokens=config.model.max_output_tokens,
        completion_critic=completion_critic,
        system_prompt=resolved_system_prompt,
        project_context=False,
        capture_host_changes=False,
        enable_web_search=False,
        enforce_run_budget=enforce_run_budget,
        adaptive_round_retention=True,
    )


def _parse_bool_flag(value: bool | str) -> bool:
    if isinstance(value, bool):
        return value
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean flag value: {value!r}")


def _parse_int_flag(value: int | str, name: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer value for {name}: {value!r}") from exc
    raise ValueError(f"Invalid integer value for {name}: {value!r}")


def _parse_float_flag(value: float | int | str, name: str) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError(f"Invalid float value for {name}: {value!r}")
        return parsed
    if isinstance(value, str):
        try:
            parsed = float(value.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid float value for {name}: {value!r}") from exc
        if not math.isfinite(parsed):
            raise ValueError(f"Invalid float value for {name}: {value!r}")
        return parsed
    raise ValueError(f"Invalid float value for {name}: {value!r}")


def _parse_critic_mode(value: str) -> FreshContextCriticMode:
    normalized = value.strip().lower()
    if normalized not in {"active", "shadow"}:
        raise ValueError(
            f"Invalid fresh_context_critic_mode: {value!r} (expected 'active' or 'shadow')"
        )
    return cast(FreshContextCriticMode, normalized)


def _parse_critic_budget_mode(value: str) -> FreshContextCriticBudgetMode:
    normalized = value.strip().lower()
    if normalized not in {"limited", "shared"}:
        raise ValueError(
            f"Invalid fresh_context_critic_budget_mode: {value!r} (expected 'limited' or 'shared')"
        )
    return cast(FreshContextCriticBudgetMode, normalized)


def _parse_critic_handoff_policy(value: str) -> FreshContextCriticHandoffPolicy:
    normalized = value.strip().lower()
    if normalized not in {"blocking_only", "verified_warnings", "always_report"}:
        raise ValueError(
            f"Invalid fresh_context_critic_handoff_policy: {value!r} "
            "(expected 'blocking_only', 'verified_warnings', or 'always_report')"
        )
    return cast(FreshContextCriticHandoffPolicy, normalized)


def _parse_critic_source_isolation(value: str) -> CriticSourceIsolation:
    normalized = value.strip().lower()
    if normalized not in {"off", "provenance"}:
        raise ValueError(
            f"Invalid fresh_context_critic_source_isolation: {value!r} "
            "(expected 'off' or 'provenance')"
        )
    return cast(CriticSourceIsolation, normalized)


def _parse_critic_review_profile(value: str) -> CriticReviewProfile:
    normalized = value.strip().lower()
    if normalized != "evidence_v2":
        raise ValueError(
            f"Invalid fresh_context_critic_review_profile: {value!r} "
            "(expected 'evidence_v2')"
        )
    return "evidence_v2"


def _parse_reminder_version(value: str) -> CompletionEvidenceReminderVersion:
    normalized = value.strip().lower()
    if normalized not in COMPLETION_EVIDENCE_REMINDERS:
        valid = ", ".join(sorted(COMPLETION_EVIDENCE_REMINDERS))
        raise ValueError(f"Invalid completion_evidence_reminder_version: {value!r} (expected one of: {valid})")
    return cast(CompletionEvidenceReminderVersion, normalized)


def _relative_posix(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _safe_execution_fingerprint() -> JSONDict:
    """Capture code_sha and source_sha256 without failing if `git` is absent from PATH."""
    try:
        return execution_fingerprint()
    except (OSError, Exception):
        package = Path(__file__).resolve().parents[1]
        root = package.parents[1]
        revision: str | None = None
        head_file = root / ".git" / "HEAD"
        if head_file.is_file():
            head_text = head_file.read_text(encoding="utf-8", errors="ignore").strip()
            if head_text.startswith("ref: "):
                ref_path = root / ".git" / head_text[5:].strip()
                if ref_path.is_file():
                    revision = ref_path.read_text(encoding="utf-8", errors="ignore").strip()
            elif len(head_text) == 40:
                revision = head_text
        return {
            "code_sha": revision,
            "source_sha256": {
                path.relative_to(package).as_posix(): digest(path.read_bytes())
                for path in sorted(package.rglob("*.py"))
            },
        }


def _classify_event_input_source(payload: JSONDict) -> Literal["reported", "estimated", "unknown"]:
    input_est = payload.get("input_estimated")
    est = payload.get("estimated")
    if input_est is False or (input_est is None and est is False):
        return "reported"
    if input_est is True:
        return "estimated"
    usage = payload.get("usage")
    if isinstance(usage, dict):
        raw_prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        if type(raw_prompt) is int and raw_prompt >= 0:
            return "reported"
    return "unknown"


def _classify_event_output_source(payload: JSONDict) -> Literal["reported", "estimated", "unknown"]:
    output_est = payload.get("output_estimated")
    if output_est is False:
        return "reported"
    if output_est is True:
        return "estimated"
    est = payload.get("estimated")
    if est is False:
        return "reported"
    input_est = payload.get("input_estimated")
    if input_est is False and est is True:
        return "estimated"
    usage = payload.get("usage")
    if isinstance(usage, dict):
        raw_comp = usage.get("completion_tokens", usage.get("output_tokens"))
        if type(raw_comp) is int and raw_comp >= 0:
            return "reported"
    return "unknown"


def _summarize_usage_events(
    events: Sequence[AgentEvent], *, source: str = "events"
) -> JSONDict:
    """Summarize usage strictly by per-field provenance (reported vs estimated vs unknown)."""
    reported_input_tokens = 0
    reported_output_tokens = 0
    reported_cached_input_tokens = 0
    reported_input_requests = 0
    reported_output_requests = 0
    reported_cache_requests = 0

    estimated_input_tokens = 0
    estimated_output_tokens = 0
    estimated_input_requests = 0
    estimated_output_requests = 0

    failed_estimated_input_tokens = 0
    failed_estimated_output_tokens = 0
    completed_estimated_input_requests = 0
    completed_estimated_output_requests = 0

    unknown_input_tokens = 0
    unknown_output_tokens = 0
    unknown_input_requests = 0
    unknown_output_requests = 0
    completed_unknown_input_requests = 0
    completed_unknown_output_requests = 0

    completed_calls = 0
    failed_calls = 0
    post_compaction_uncached_inputs: list[int] = []
    awaiting_post_compaction = False
    response_models: set[str] = set()
    system_fingerprints: set[str] = set()
    seen_failed_requests: set[int] = set()

    for event in events:
        if event.type == "context.compacted":
            awaiting_post_compaction = True
            continue
        if event.type not in {"model.completed", "model.failed", "critic.model_cancelled"}:
            continue
        payload = event.payload
        is_failed = event.type in {"model.failed", "critic.model_cancelled"}
        is_parent_request = payload.get("purpose") is None
        if is_failed:
            req_idx = payload.get("request_index")
            if type(req_idx) is int:
                if req_idx in seen_failed_requests:
                    continue
                seen_failed_requests.add(req_idx)
            failed_calls += 1
        else:
            completed_calls += 1
            if (model_id := payload.get("response_model")) is not None:
                response_models.add(str(model_id))
            if (fp := payload.get("system_fingerprint")) is not None:
                system_fingerprints.add(str(fp))

        inp = payload.get("input_tokens")
        inp_val = inp if type(inp) is int and inp >= 0 else None
        in_source = _classify_event_input_source(payload) if inp_val is not None else "unknown"
        if in_source == "reported" and inp_val is not None:
            reported_input_tokens += inp_val
            reported_input_requests += 1
            cache_hit = payload.get("prompt_cache_hit_tokens")
            if type(cache_hit) is int and cache_hit >= 0:
                reported_cached_input_tokens += cache_hit
                reported_cache_requests += 1
            if not is_failed and awaiting_post_compaction and is_parent_request:
                if type(cache_hit) is int and cache_hit >= 0:
                    post_compaction_uncached_inputs.append(max(0, inp_val - cache_hit))
                awaiting_post_compaction = False
        elif in_source == "estimated" and inp_val is not None:
            estimated_input_tokens += inp_val
            estimated_input_requests += 1
            if is_failed:
                failed_estimated_input_tokens += inp_val
            else:
                completed_estimated_input_requests += 1
                if is_parent_request:
                    awaiting_post_compaction = False
        else:
            if inp_val is not None:
                unknown_input_tokens += inp_val
            unknown_input_requests += 1
            if not is_failed:
                completed_unknown_input_requests += 1
                if is_parent_request:
                    awaiting_post_compaction = False

        out = payload.get("output_tokens")
        out_val = out if type(out) is int and out >= 0 else None
        out_source = _classify_event_output_source(payload) if out_val is not None else "unknown"
        if out_source == "reported" and out_val is not None:
            reported_output_tokens += out_val
            reported_output_requests += 1
        elif out_source == "estimated" and out_val is not None:
            estimated_output_tokens += out_val
            estimated_output_requests += 1
            if is_failed:
                failed_estimated_output_tokens += out_val
            else:
                completed_estimated_output_requests += 1
        else:
            if out_val is not None:
                unknown_output_tokens += out_val
            unknown_output_requests += 1
            if not is_failed:
                completed_unknown_output_requests += 1

    total_requests = completed_calls + failed_calls
    input_usage_complete = (
        completed_estimated_input_requests == 0
        and completed_unknown_input_requests == 0
        and (reported_input_requests > 0 or total_requests == 0)
    )
    output_usage_complete = (
        completed_estimated_output_requests == 0
        and completed_unknown_output_requests == 0
        and (reported_output_requests > 0 or total_requests == 0)
    )
    cache_usage_complete = (
        input_usage_complete
        and reported_input_requests > 0
        and reported_cache_requests == reported_input_requests
    )
    cache_hit_ratio = (
        round(reported_cached_input_tokens / reported_input_tokens, 4)
        if cache_usage_complete and reported_input_tokens > 0
        else None
    )
    cache_consistent_for_cost = reported_cache_requests in {0, reported_input_requests}
    reported_cost_usd: float | None = (
        _estimate_deepseek_cost_usd(
            input_tokens=reported_input_tokens,
            cached_input_tokens=(reported_cached_input_tokens if cache_usage_complete else 0),
            output_tokens=reported_output_tokens,
        )
        if input_usage_complete and output_usage_complete and cache_consistent_for_cost
        else None
    )
    failed_estimated_cost_usd = _estimate_deepseek_cost_usd(
        input_tokens=failed_estimated_input_tokens,
        cached_input_tokens=0,
        output_tokens=failed_estimated_output_tokens,
    )
    return {
        "usage_accounting_version": 2,
        "usage_accounting_source": source,
        "response_models": sorted(response_models),
        "system_fingerprints": sorted(system_fingerprints),
        "completed_model_calls": completed_calls,
        "failed_model_calls": failed_calls,
        "reported_input_tokens": reported_input_tokens,
        "reported_output_tokens": reported_output_tokens,
        "reported_cached_input_tokens": (
            reported_cached_input_tokens if reported_cache_requests > 0 else None
        ),
        "reported_estimated_cost_usd": reported_cost_usd,
        "input_usage_complete": input_usage_complete,
        "output_usage_complete": output_usage_complete,
        "cache_usage_complete": cache_usage_complete,
        "usage_coverage": {
            "total_requests": total_requests,
            "reported_input_requests": reported_input_requests,
            "estimated_input_requests": estimated_input_requests,
            "unknown_input_requests": unknown_input_requests,
            "reported_cache_requests": reported_cache_requests,
            "reported_output_requests": reported_output_requests,
            "estimated_output_requests": estimated_output_requests,
            "unknown_output_requests": unknown_output_requests,
        },
        "estimated_input_tokens": estimated_input_tokens,
        "estimated_output_tokens": estimated_output_tokens,
        "failed_estimated_input_tokens": failed_estimated_input_tokens,
        "failed_estimated_output_tokens": failed_estimated_output_tokens,
        "failed_estimated_cost_usd": failed_estimated_cost_usd,
        "unknown_input_tokens": unknown_input_tokens,
        "unknown_output_tokens": unknown_output_tokens,
        "post_compaction_uncached_input_tokens": sum(post_compaction_uncached_inputs),
        "post_compaction_first_request_count": len(post_compaction_uncached_inputs),
        "cached_input_tokens": (reported_cached_input_tokens if cache_usage_complete else None),
        "cache_hit_ratio": cache_hit_ratio,
        "estimated_cost_usd": reported_cost_usd,
    }


def _extract_outcome_run_id(outcome: JSONDict | None) -> str | None:
    if not isinstance(outcome, dict):
        return None
    val = outcome.get("run_id")
    return val if isinstance(val, str) and val else None


class StellarWeaverHarborAgent(_HarborBaseAgent):
    """Harbor-native Agent wrapping StellarWeaver in `terminal-minimal` single-`bash` mode."""

    if _HARBOR_CAPABILITIES is not None:
        capabilities = _HARBOR_CAPABILITIES

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        config: AppConfig | None = None,
        provider: ModelProvider | None = None,
        env_file: Path | str | None = None,
        profile: Literal["terminal-minimal"] = "terminal-minimal",
        reasoning_effort: Literal["low", "high", "max"] | None = None,
        max_wall_seconds: int | str | None = None,
        stream: bool | str = True,
        completion_evidence_reminder: bool | str | None = None,
        completion_evidence_reminder_version: str | None = None,
        task_plan_tool: bool | str | None = None,
        terminal_verification_gate: bool | str | None = None,
        wall_clock_convergence_reminder: bool | str | None = None,
        wall_clock_convergence_ratio: float | int | str | None = None,
        fresh_context_critic: bool | str | None = None,
        fresh_context_critic_mode: str | None = None,
        fresh_context_critic_budget_mode: str | None = None,
        fresh_context_critic_handoff_policy: str | None = None,
        fresh_context_critic_anti_anchoring: bool | str | None = None,
        fresh_context_critic_require_candidate_change: bool | str | None = None,
        fresh_context_critic_source_isolation: str | None = None,
        fresh_context_critic_independent_verification: bool | str | None = None,
        fresh_context_critic_review_profile: str | None = None,
        fresh_context_critic_max_rounds: int | str | None = None,
        fresh_context_critic_max_model_calls: int | str | None = None,
        fresh_context_critic_max_tool_calls: int | str | None = None,
        fresh_context_critic_timeout_seconds: int | str | None = None,
        fresh_context_critic_max_input_tokens_total: int | str | None = None,
        fresh_context_critic_max_output_tokens_total: int | str | None = None,
        fresh_context_critic_stall_rounds: int | str | None = None,
        **kwargs: Any,
    ) -> None:
        unknown_critic_kwargs = sorted(
            key for key in kwargs if key.startswith("fresh_context_critic")
        )
        if unknown_critic_kwargs:
            raise ValueError(
                f"Unknown or misspelled fresh_context_critic parameter(s): {unknown_critic_kwargs}"
            )
        init_kwargs = dict(kwargs)
        if reasoning_effort is not None:
            init_kwargs["reasoning_effort"] = reasoning_effort
        super().__init__(logs_dir=logs_dir, model_name=model_name, **init_kwargs)
        self.logs_dir = Path(logs_dir)
        self.model_name = model_name
        self.profile = profile
        self._injected_provider = provider
        self._env_file = Path(env_file) if env_file is not None else None
        self._stream = _parse_bool_flag(stream)
        base_config = (
            config
            if config is not None
            else long_horizon_deepseek_flash(harness_profile="terminal-minimal")
        )
        if max_wall_seconds is not None:
            limits = LimitsConfig.model_validate({
                **base_config.limits.model_dump(),
                "max_wall_seconds": _parse_int_flag(max_wall_seconds, "max_wall_seconds"),
            })
            base_config = base_config.model_copy(update={"limits": limits})
        if config is None:
            model_updates: dict[str, Any] = {}
            if model_name is not None:
                model_updates["model"] = _strip_provider_prefix(model_name)
            if reasoning_effort is not None:
                model_updates["reasoning_effort"] = reasoning_effort
            if model_updates:
                base_config = base_config.model_copy(
                    update={"model": base_config.model.model_copy(update=model_updates)}
                )
        if base_config.harness.profile != "terminal-minimal":
            base_config = base_config.model_copy(
                update={"harness": terminal_minimal_harness()}
            )
        harness_updates: dict[str, Any] = {}
        if completion_evidence_reminder is not None:
            harness_updates["completion_evidence_reminder"] = _parse_bool_flag(
                completion_evidence_reminder
            )
        if completion_evidence_reminder_version is not None:
            harness_updates["completion_evidence_reminder_version"] = _parse_reminder_version(
                completion_evidence_reminder_version
            )
        if task_plan_tool is not None:
            harness_updates["task_plan_tool"] = _parse_bool_flag(task_plan_tool)
        if terminal_verification_gate is not None:
            harness_updates["terminal_verification_gate"] = _parse_bool_flag(
                terminal_verification_gate
            )
        if wall_clock_convergence_reminder is not None:
            harness_updates["wall_clock_convergence_reminder"] = _parse_bool_flag(
                wall_clock_convergence_reminder
            )
        if wall_clock_convergence_ratio is not None:
            harness_updates["wall_clock_convergence_ratio"] = _parse_float_flag(
                wall_clock_convergence_ratio, "wall_clock_convergence_ratio"
            )
        if fresh_context_critic is not None:
            harness_updates["fresh_context_critic"] = _parse_bool_flag(fresh_context_critic)
        if fresh_context_critic_mode is not None:
            harness_updates["fresh_context_critic_mode"] = _parse_critic_mode(
                fresh_context_critic_mode
            )
        if fresh_context_critic_budget_mode is not None:
            harness_updates["fresh_context_critic_budget_mode"] = _parse_critic_budget_mode(
                fresh_context_critic_budget_mode
            )
        if fresh_context_critic_handoff_policy is not None:
            harness_updates["fresh_context_critic_handoff_policy"] = _parse_critic_handoff_policy(
                fresh_context_critic_handoff_policy
            )
        if fresh_context_critic_anti_anchoring is not None:
            harness_updates["fresh_context_critic_anti_anchoring"] = _parse_bool_flag(
                fresh_context_critic_anti_anchoring
            )
        for field_name, raw_val in (
            ("fresh_context_critic_max_rounds", fresh_context_critic_max_rounds),
            ("fresh_context_critic_max_model_calls", fresh_context_critic_max_model_calls),
            ("fresh_context_critic_max_tool_calls", fresh_context_critic_max_tool_calls),
            ("fresh_context_critic_timeout_seconds", fresh_context_critic_timeout_seconds),
            (
                "fresh_context_critic_max_input_tokens_total",
                fresh_context_critic_max_input_tokens_total,
            ),
            (
                "fresh_context_critic_max_output_tokens_total",
                fresh_context_critic_max_output_tokens_total,
            ),
            ("fresh_context_critic_stall_rounds", fresh_context_critic_stall_rounds),
        ):
            if raw_val is not None:
                harness_updates[field_name] = _parse_int_flag(raw_val, field_name)
        if harness_updates:
            validated_harness = HarnessConfig.model_validate(
                {**base_config.harness.model_dump(), **harness_updates}
            )
            base_config = base_config.model_copy(update={"harness": validated_harness})
        self._always_report_options: AlwaysReportCriticOptions | None = None
        any_always_opt_passed = any(
            v is not None
            for v in (
                fresh_context_critic_require_candidate_change,
                fresh_context_critic_source_isolation,
                fresh_context_critic_independent_verification,
                fresh_context_critic_review_profile,
            )
        )
        effective_harness = base_config.harness
        if effective_harness.fresh_context_critic_handoff_policy == "always_report":
            if not effective_harness.fresh_context_critic:
                raise ValueError(
                    "fresh_context_critic_handoff_policy='always_report' requires fresh_context_critic=True"
                )
            if effective_harness.profile != "terminal-minimal":
                raise ValueError(
                    "fresh_context_critic_handoff_policy='always_report' requires profile='terminal-minimal'"
                )
            if effective_harness.fresh_context_critic_mode != "active":
                raise ValueError(
                    "fresh_context_critic_handoff_policy='always_report' requires fresh_context_critic_mode='active'"
                )
            if effective_harness.fresh_context_critic_budget_mode != "shared":
                raise ValueError(
                    "fresh_context_critic_handoff_policy='always_report' requires fresh_context_critic_budget_mode='shared'"
                )
            if effective_harness.completion_evidence_reminder:
                raise ValueError(
                    "fresh_context_critic_handoff_policy='always_report' is mutually exclusive with completion_evidence_reminder"
                )
            if effective_harness.fresh_context_critic_anti_anchoring:
                raise ValueError(
                    "fresh_context_critic_anti_anchoring cannot be combined with always_report "
                    "(use fresh_context_critic_source_isolation='provenance')"
                )
            req_change = (
                True
                if fresh_context_critic_require_candidate_change is None
                else _parse_bool_flag(fresh_context_critic_require_candidate_change)
            )
            source_iso: CriticSourceIsolation = (
                "provenance"
                if fresh_context_critic_source_isolation is None
                else _parse_critic_source_isolation(fresh_context_critic_source_isolation)
            )
            indep_verify = (
                True
                if fresh_context_critic_independent_verification is None
                else _parse_bool_flag(fresh_context_critic_independent_verification)
            )
            review_prof: CriticReviewProfile | None = (
                None
                if fresh_context_critic_review_profile is None
                else _parse_critic_review_profile(fresh_context_critic_review_profile)
            )
            if effective_harness.fresh_context_critic_max_rounds >= 2 and not req_change:
                raise ValueError(
                    "fresh_context_critic_require_candidate_change=False is forbidden when "
                    "fresh_context_critic_max_rounds >= 2"
                )
            if review_prof == "evidence_v2":
                if source_iso != "provenance":
                    raise ValueError(
                        "fresh_context_critic_review_profile='evidence_v2' requires "
                        "fresh_context_critic_source_isolation='provenance'"
                    )
                if not indep_verify:
                    raise ValueError(
                        "fresh_context_critic_review_profile='evidence_v2' requires "
                        "fresh_context_critic_independent_verification=True"
                    )
                if not req_change:
                    raise ValueError(
                        "fresh_context_critic_review_profile='evidence_v2' requires "
                        "fresh_context_critic_require_candidate_change=True"
                    )
                if not (1 <= effective_harness.fresh_context_critic_max_rounds <= 2):
                    raise ValueError(
                        "fresh_context_critic_review_profile='evidence_v2' requires "
                        "1 <= fresh_context_critic_max_rounds <= 2"
                    )
            self._always_report_options = AlwaysReportCriticOptions(
                require_candidate_change=req_change,
                source_isolation=source_iso,
                independent_verification=indep_verify,
                review_profile=review_prof,
            )
        elif any_always_opt_passed:
            raise ValueError(
                "fresh_context_critic_require_candidate_change, fresh_context_critic_source_isolation, "
                "fresh_context_critic_independent_verification, and fresh_context_critic_review_profile "
                "are only valid when fresh_context_critic_handoff_policy='always_report'"
            )
        self.config = base_config

    @staticmethod
    def name() -> str:
        return "stellarweaver"

    def version(self) -> str | None:
        return _package_version("stellarweaver")

    async def setup(self, environment: TerminalExecutor) -> None:
        """No host or container pre-installation required for the single-bash MVP."""
        return None

    def _resolve_provider(self, session_dir: Path) -> ModelProvider:
        if self._injected_provider is not None:
            return self._injected_provider
        model_cfg = self.config.model.model_copy(
            update={"supports_streaming": self._stream and self.config.model.supports_streaming}
        )
        if model_cfg.provider == "fake":
            return build_provider(
                self.config,
                session_dir,
                "fake",
                None,
                env_file=self._env_file,
                stream=self._stream,
            )
        extra_env: dict[str, str] = getattr(self, "_extra_env", {}) or {}
        api_key = (
            extra_env.get(model_cfg.api_key_env)
            or get_api_key(model_cfg, session_dir, self._env_file)
            or (
                extra_env.get("DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
                if model_cfg.provider == "deepseek"
                else None
            )
        )
        if api_key:
            return OpenAICompatibleChatProvider(model_cfg, api_key)
        return build_provider(
            self.config,
            session_dir,
            model_cfg.provider,
            None,
            env_file=self._env_file,
            stream=self._stream,
        )

    def _persist_report_and_context(
        self,
        *,
        store: SessionStore,
        agent: Agent,
        context: Any,
        tool_names: list[str],
        tools_sha256: str,
        preamble_tokens: int,
        config_sha256: str,
        harbor_version: str | None,
        started: float,
        started_ns: int | None = None,
        outcome_dict: JSONDict | None,
        capability_snapshot: JSONDict | None = None,
        always_report_state: TrialCriticState | None = None,
    ) -> JSONDict:
        ended_ns = time.monotonic_ns()
        events = store.load_events()
        run_id = _extract_outcome_run_id(outcome_dict) or store.run_id
        run_events = [e for e in events if not e.run_id or e.run_id == run_id]
        usage_summary = _summarize_usage_events(run_events, source="events")
        failed_requests = [e for e in run_events if e.type == "model.failed"]

        if outcome_dict is None:
            input_tokens = (
                int(usage_summary["reported_input_tokens"])
                + int(usage_summary["estimated_input_tokens"])
                + int(usage_summary["unknown_input_tokens"])
            )
            output_tokens = (
                int(usage_summary["reported_output_tokens"])
                + int(usage_summary["estimated_output_tokens"])
                + int(usage_summary["unknown_output_tokens"])
            )
            outcome_dict = {
                "run_status": "cancelled",
                "task_assessment": "unknown",
                "verification_status": "not_run",
                "evidence": (),
                "final_text": "",
                "reason": "Harbor trial cancelled or timed out",
                "model_calls": (
                    int(usage_summary["completed_model_calls"])
                    + int(usage_summary["failed_model_calls"])
                ),
                "tool_calls": len(agent.results),
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "usage_estimated": not (
                    usage_summary["input_usage_complete"]
                    and usage_summary["output_usage_complete"]
                ),
                "duration_ms": int((time.monotonic() - started) * 1000),
                "session_id": store.session_id,
                "run_id": store.run_id,
                "state_path": str(store.path),
                "usage_incomplete": bool(failed_requests),
            }

        compactions = sum(1 for e in run_events if e.type == "context.compacted")
        length_continuations = sum(
            1 for e in run_events if e.type == "model.length_continuation"
        )
        truncated_thinking = sum(1 for e in run_events if e.type == "model.truncated_thinking")
        soft_guidance_events = sum(1 for e in run_events if e.type == "repair.soft_guidance")
        plan_updates = sum(1 for e in run_events if e.type == "plan.updated")
        terminal_verification_gate_reminders = sum(
            1 for e in run_events if e.type == "terminal_verification_gate.reminded"
        )
        wall_clock_convergence_reminders = sum(
            1 for e in run_events if e.type == "convergence.wall_clock_reminder"
        )
        repetition_retries = sum(
            1
            for e in failed_requests
            if "repetitive generation loop" in str(e.payload.get("message", "")).lower()
        )
        unexpected_prefix_divergences = sum(
            1 for e in run_events if e.type == "cache.prefix_diverged"
        )
        reminder = next(
            (event for event in run_events if event.type == "completion_evidence.reminded"), None
        )
        after_reminder = (
            [event for event in run_events if event.seq > reminder.seq] if reminder else []
        )
        reminder_usage = {
            "completion_evidence_reminders": int(reminder is not None),
            "post_reminder_model_calls": sum(
                event.type in {"model.completed", "model.failed"} for event in after_reminder
            ),
            "post_reminder_tool_calls": sum(event.type == "tool.completed" for event in after_reminder),
            "post_reminder_wall_seconds": (
                round((ended_ns - int(reminder.payload["monotonic_ns"])) / 1_000_000_000, 3)
                if reminder
                else 0.0
            ),
        }
        if reminder is not None:
            store.append_event(
                "completion_evidence.finished", {**reminder_usage, "reminder_seq": reminder.seq}
            )

        critic_started_events = [e for e in run_events if e.type == "critic.started"]
        critic_completed_events = [e for e in run_events if e.type == "critic.completed"]
        critic_skipped_events = [e for e in run_events if e.type == "critic.skipped"]
        critic_cancelled_events = [e for e in run_events if e.type == "critic.cancelled"]
        critic_cleanup_failed_events = [e for e in run_events if e.type == "critic.cleanup_failed"]
        critic_handoffs = [e for e in run_events if e.type == "critic.handoff_injected"]
        critic_model_events = [
            e
            for e in run_events
            if e.type in {"model.completed", "model.failed", "critic.model_cancelled"}
            and e.payload.get("purpose") == "fresh_critic"
        ]
        critic_usage = _summarize_usage_events(critic_model_events, source="events")
        first_handoff = critic_handoffs[0] if critic_handoffs else None
        after_handoff = (
            [event for event in run_events if event.seq > first_handoff.seq]
            if first_handoff is not None
            else []
        )

        if critic_cancelled_events:
            critic_run_state = "cancelled"
        elif len(critic_started_events) > len(critic_completed_events):
            critic_run_state = "interrupted"
        elif critic_completed_events:
            critic_run_state = "completed"
        elif critic_skipped_events:
            critic_run_state = "skipped"
        else:
            critic_run_state = "not_run"

        raw_audit_statuses = [
            str(e.payload.get("workspace_audit_status") or "unverified")
            for e in critic_completed_events
        ]
        if critic_cancelled_events or len(critic_started_events) > len(critic_completed_events):
            raw_audit_statuses.append("unverified")
        if not raw_audit_statuses:
            critic_audit_status = "not_run"
            critic_workspace_mutated: bool | None = None
        elif "mutated" in raw_audit_statuses:
            critic_audit_status = "mutated"
            critic_workspace_mutated = True
        elif "unverified" in raw_audit_statuses:
            critic_audit_status = "unverified"
            critic_workspace_mutated = None
        else:
            critic_audit_status = "unchanged"
            critic_workspace_mutated = False

        if critic_cleanup_failed_events:
            critic_cleanup_ok: bool | None = False
        elif critic_cancelled_events:
            critic_cleanup_ok = all(
                bool(e.payload.get("cleanup_ok")) for e in critic_cancelled_events
            )
        elif critic_completed_events:
            critic_cleanup_ok = all(
                bool(e.payload.get("cleanup_ok")) for e in critic_completed_events
            )
        else:
            critic_cleanup_ok = None

        critic_audited_cleanly = (
            critic_run_state == "completed"
            and critic_audit_status == "unchanged"
            and critic_cleanup_ok is True
        )
        if critic_run_state in {"not_run", "skipped"}:
            critic_comparison_valid: bool | None = None
        else:
            critic_comparison_valid = critic_audited_cleanly

        critic_blocked_reasons = [
            str(reason)
            for e in critic_completed_events
            if isinstance(reason := e.payload.get("handoff_blocked_reason"), str) and reason
        ]
        critic_snapshot_hashes = [
            str(sha)
            for e in critic_completed_events
            if isinstance(sha := e.payload.get("candidate_snapshot_sha256"), str) and sha
        ]

        critic_usage_fields: JSONDict = {
            "critic_enabled": bool(agent.harness_config.fresh_context_critic),
            "critic_mode": (
                agent.harness_config.fresh_context_critic_mode
                if agent.harness_config.fresh_context_critic
                else None
            ),
            "critic_budget_mode": (
                agent.harness_config.fresh_context_critic_budget_mode
                if agent.harness_config.fresh_context_critic
                else None
            ),
            "critic_handoff_policy": (
                agent.harness_config.fresh_context_critic_handoff_policy
                if agent.harness_config.fresh_context_critic
                else None
            ),
            "critic_run_state": critic_run_state,
            "critic_rounds": len(critic_completed_events),
            "critic_verdicts": [e.payload.get("status") for e in critic_completed_events],
            "critic_stop_reasons": [e.payload.get("stop_reason") for e in critic_completed_events],
            "critic_blocking_findings": sum(
                int(e.payload.get("blocking_findings", 0) or 0)
                for e in critic_completed_events
            ),
            "critic_warning_findings": sum(
                int(e.payload.get("warning_findings", 0) or 0)
                for e in critic_completed_events
            ),
            "critic_verified_warning_findings": sum(
                int(e.payload.get("verified_warning_findings", 0) or 0)
                for e in critic_completed_events
            ),
            "critic_handoff_triggered": any(
                e.payload.get("handoff_triggered") is True for e in critic_completed_events
            ),
            "critic_skipped_reasons": [
                str(e.payload.get("reason", "")) for e in critic_skipped_events
            ],
            "critic_workspace_audit_status": critic_audit_status,
            "critic_workspace_audit_statuses": raw_audit_statuses,
            "critic_workspace_mutated": critic_workspace_mutated,
            "critic_cleanup_ok": critic_cleanup_ok,
            "critic_audited_cleanly": critic_audited_cleanly,
            "critic_comparison_valid": critic_comparison_valid,
            "critic_handoff_blocked_reasons": critic_blocked_reasons,
            "critic_candidate_snapshot_sha256s": critic_snapshot_hashes,
            "critic_prefix_divergences": sum(
                1 for e in run_events if e.type == "critic.prefix_diverged"
            ),
            "critic_context_resets": sum(1 for e in run_events if e.type == "critic.context_reset"),
            "critic_compactions": sum(
                1 for e in run_events if e.type == "critic.compacted"
            ),
            "critic_model_calls": int(critic_usage["completed_model_calls"]),
            "critic_failed_model_calls": int(critic_usage["failed_model_calls"]),
            "critic_tool_calls": sum(
                1
                for e in run_events
                if e.type == "critic.tool" and e.payload.get("event") == "tool.completed"
            ),
            "critic_reported_input_tokens": int(critic_usage["reported_input_tokens"]),
            "critic_reported_cached_input_tokens": critic_usage["reported_cached_input_tokens"],
            "critic_reported_output_tokens": int(critic_usage["reported_output_tokens"]),
            "critic_failed_estimated_input_tokens": int(
                critic_usage["failed_estimated_input_tokens"]
            ),
            "critic_failed_estimated_output_tokens": int(
                critic_usage["failed_estimated_output_tokens"]
            ),
            "critic_estimated_cost_usd": critic_usage["reported_estimated_cost_usd"],
            "critic_wall_seconds": round(
                sum(float(e.payload.get("wall_seconds", 0.0) or 0.0) for e in critic_completed_events),
                3,
            ),
            "post_critic_parent_model_calls": sum(
                1
                for event in after_handoff
                if event.type in {"model.completed", "model.failed"}
                and event.payload.get("purpose") != "fresh_critic"
            ),
            "post_critic_parent_tool_calls": sum(
                1
                for event in after_handoff
                if event.type == "tool.completed"
                and event.payload.get("purpose") != "fresh_critic"
            ),
            "post_critic_parent_compactions": sum(
                1 for event in after_handoff if event.type == "context.compacted"
            ),
            "post_critic_parent_wall_seconds": (
                round((ended_ns - int(first_handoff.payload["monotonic_ns"])) / 1_000_000_000, 3)
                if first_handoff is not None
                else 0.0
            ),
        }

        always_report_fields: JSONDict = {}
        if always_report_state is not None:
            # Build disjoint, reconciled per-round critic + post-handoff parent windows (P1.2).
            parent_model_events = [
                e
                for e in run_events
                if e.type in {"model.completed", "model.failed"}
                and e.payload.get("purpose") != "fresh_critic"
            ]
            parent_tool_events = [
                e
                for e in run_events
                if e.type == "tool.completed" and e.payload.get("purpose") != "fresh_critic"
            ]
            first_critic_seq = critic_started_events[0].seq if critic_started_events else None
            pre_critic_model = [
                e
                for e in parent_model_events
                if first_critic_seq is None or e.seq < first_critic_seq
            ]
            pre_critic_tools = [
                e
                for e in parent_tool_events
                if first_critic_seq is None or e.seq < first_critic_seq
            ]
            pre_critic_usage = _summarize_usage_events(pre_critic_model, source="events")

            round_started_by_num: dict[int, AgentEvent] = {}
            duplicate_round_events: list[str] = []
            for e in critic_started_events:
                rk = int(e.payload.get("critic_round", 0) or 0)
                if rk in round_started_by_num:
                    duplicate_round_events.append(f"duplicate_critic_started:r{rk}")
                else:
                    round_started_by_num[rk] = e
            round_not_started_by_num: dict[int, AgentEvent] = {}
            for e in run_events:
                if e.type == "critic.round_not_started":
                    rk = int(e.payload.get("critic_round", 0) or 0)
                    if rk in round_not_started_by_num:
                        duplicate_round_events.append(f"duplicate_round_not_started:r{rk}")
                    elif rk in round_started_by_num:
                        duplicate_round_events.append(f"conflicting_started_and_not_started:r{rk}")
                    else:
                        round_not_started_by_num[rk] = e
            round_completed_by_num = {
                int(e.payload.get("critic_round", 0) or 0): e for e in critic_completed_events
            }
            round_injected_by_num = {
                int(e.payload.get("round", 0) or 0): e for e in critic_handoffs
            }
            round_handoff_skipped_by_num = {
                int(e.payload.get("round", 0) or 0): e
                for e in run_events
                if e.type == "critic.handoff_skipped"
            }

            delivery_rounds: list[JSONDict] = []
            round_ledgers: list[JSONDict] = []
            interval_bounds_ns: list[tuple[str, int, int]] = []
            accounted_parent_model_seqs = {e.seq for e in pre_critic_model}
            accounted_critic_model_seqs: set[int] = set()
            sorted_rounds = sorted(
                set(round_started_by_num) | set(round_completed_by_num) | set(round_injected_by_num)
            )
            outcome_cancelled = (
                isinstance(outcome_dict, dict) and outcome_dict.get("run_status") == "cancelled"
            )
            for idx_pos, r_num in enumerate(sorted_rounds):
                next_r_start_event: AgentEvent | None = None
                for later_r in sorted_rounds[idx_pos + 1 :]:
                    if later_r in round_started_by_num:
                        next_r_start_event = round_started_by_num[later_r]
                        break
                next_not_started_event: AgentEvent | None = None
                for later_r in sorted(round_not_started_by_num):
                    if later_r > r_num:
                        next_not_started_event = round_not_started_by_num[later_r]
                        break
                # Pick whichever next admission boundary occurred earliest (started OR declined; L4!).
                next_boundary_event: AgentEvent | None = next_r_start_event
                if next_not_started_event is not None and (
                    next_boundary_event is None or next_not_started_event.seq < next_boundary_event.seq
                ):
                    next_boundary_event = next_not_started_event
                next_r_start_seq = (
                    next_boundary_event.seq if next_boundary_event is not None else None
                )
                r_critic_models = [
                    e
                    for e in critic_model_events
                    if int(e.payload.get("critic_round", 0) or 0) == r_num
                ]
                accounted_critic_model_seqs.update(e.seq for e in r_critic_models)
                r_critic_usage = _summarize_usage_events(r_critic_models, source="events")
                r_critic_tools = sum(
                    1
                    for e in run_events
                    if e.type == "critic.tool"
                    and e.payload.get("event") == "tool.completed"
                    and int(e.payload.get("critic_round", 0) or 0) == r_num
                )
                r_comp = round_completed_by_num.get(r_num)
                r_inj = round_injected_by_num.get(r_num)
                r_skip = round_handoff_skipped_by_num.get(r_num)
                r_report_id = (
                    str(r_comp.payload.get("report_id"))
                    if r_comp is not None and isinstance(r_comp.payload.get("report_id"), str)
                    else (
                        str(r_inj.payload.get("report_id"))
                        if r_inj is not None and isinstance(r_inj.payload.get("report_id"), str)
                        else None
                    )
                )

                if r_inj is not None:
                    post_models = [
                        e
                        for e in parent_model_events
                        if e.seq > r_inj.seq
                        and (next_r_start_seq is None or e.seq < next_r_start_seq)
                    ]
                    post_tools = [
                        e
                        for e in parent_tool_events
                        if e.seq > r_inj.seq
                        and (next_r_start_seq is None or e.seq < next_r_start_seq)
                    ]
                    accounted_parent_model_seqs.update(e.seq for e in post_models)
                    post_usage = _summarize_usage_events(post_models, source="events")
                    # L4 / P1.2: Exact disjoint monotonic window [R_k.injected_ns, next_admission_started_ns]
                    # covering BOTH started next rounds AND declined R2 admissions!
                    inj_ns = int(r_inj.payload["monotonic_ns"])
                    if next_boundary_event is not None:
                        next_adm_ns = next_boundary_event.payload.get("admission_started_ns")
                        next_start_ns = next_boundary_event.payload.get("monotonic_ns")
                        if isinstance(next_adm_ns, int):
                            window_end_ns = next_adm_ns
                        elif isinstance(next_start_ns, int):
                            window_end_ns = next_start_ns
                        else:
                            window_end_ns = ended_ns
                    else:
                        window_end_ns = ended_ns
                    interval_bounds_ns.append((f"r{r_num}_post_handoff_parent", inj_ns, window_end_ns))
                    post_wall_s = round(max(0.0, (window_end_ns - inj_ns) / 1_000_000_000), 3)
                else:
                    post_models = []
                    post_tools = []
                    post_usage = _summarize_usage_events([], source="events")
                    post_wall_s = 0.0

                dispatched_reqs = [
                    int(e.payload["request_index"])
                    for e in run_events
                    if e.type == "model.started"
                    and e.payload.get("purpose") != "fresh_critic"
                    and r_report_id is not None
                    and e.payload.get("critic_report_id") == r_report_id
                    and isinstance(e.payload.get("request_index"), int)
                ]
                responded = any(
                    e.type == "model.completed"
                    and e.payload.get("purpose") != "fresh_critic"
                    and r_report_id is not None
                    and e.payload.get("critic_report_id") == r_report_id
                    for e in run_events
                )
                req_failed = (not responded) and any(
                    e.type == "model.failed"
                    and e.payload.get("purpose") != "fresh_critic"
                    and r_report_id is not None
                    and e.payload.get("critic_report_id") == r_report_id
                    for e in run_events
                )
                r_comparison_valid = (
                    bool(r_comp.payload.get("comparison_valid"))
                    if r_comp is not None and "comparison_valid" in r_comp.payload
                    else None
                )
                delivery_rounds.append(
                    {
                        "round": r_num,
                        "report_id": r_report_id,
                        "comparison_valid": r_comparison_valid,
                        "recommended": bool(
                            r_comp is not None and r_comp.payload.get("handoff_triggered") is True
                        ),
                        "injected": r_inj is not None,
                        "skip_reason": (
                            str(r_skip.payload.get("reason"))
                            if r_skip is not None and r_skip.payload.get("reason")
                            else (
                                str(r_comp.payload.get("handoff_blocked_reason"))
                                if r_comp is not None and r_comp.payload.get("handoff_blocked_reason")
                                else None
                            )
                        ),
                        "dispatched_request_indices": dispatched_reqs,
                        "parent_responded": responded,
                        "parent_request_failed": req_failed,
                        "parent_cancelled": bool(
                            r_inj is not None and not responded and not req_failed and outcome_cancelled
                        ),
                    }
                )
                r_start_evt = round_started_by_num.get(r_num)
                r_adm_wall_s = (
                    round(max(0.0, float(r_start_evt.payload.get("admission_wall_seconds", 0.0) or 0.0)), 3)
                    if r_start_evt is not None
                    else 0.0
                )
                round_ledgers.append(
                    {
                        "round": r_num,
                        "report_id": r_report_id,
                        "admission_wall_seconds": r_adm_wall_s,
                        "critic": {
                            "completed_model_calls": int(r_critic_usage["completed_model_calls"]),
                            "failed_model_calls": int(r_critic_usage["failed_model_calls"]),
                            "tool_calls": r_critic_tools,
                            "reported_input_tokens": int(r_critic_usage["reported_input_tokens"]),
                            "reported_cached_input_tokens": r_critic_usage["reported_cached_input_tokens"],
                            "reported_output_tokens": int(r_critic_usage["reported_output_tokens"]),
                            "estimated_input_tokens": int(r_critic_usage["estimated_input_tokens"]),
                            "estimated_output_tokens": int(r_critic_usage["estimated_output_tokens"]),
                            "failed_estimated_input_tokens": int(
                                r_critic_usage["failed_estimated_input_tokens"]
                            ),
                            "failed_estimated_output_tokens": int(
                                r_critic_usage["failed_estimated_output_tokens"]
                            ),
                            "reported_estimated_cost_usd": r_critic_usage["reported_estimated_cost_usd"],
                            "wall_seconds": (
                                float(r_comp.payload.get("wall_seconds", 0.0) or 0.0)
                                if r_comp is not None
                                else 0.0
                            ),
                        },
                        "post_handoff_parent": {
                            "completed_model_calls": int(post_usage["completed_model_calls"]),
                            "failed_model_calls": int(post_usage["failed_model_calls"]),
                            "tool_calls": len(post_tools),
                            "reported_input_tokens": int(post_usage["reported_input_tokens"]),
                            "reported_cached_input_tokens": post_usage["reported_cached_input_tokens"],
                            "reported_output_tokens": int(post_usage["reported_output_tokens"]),
                            "estimated_input_tokens": int(post_usage["estimated_input_tokens"]),
                            "estimated_output_tokens": int(post_usage["estimated_output_tokens"]),
                            "failed_estimated_input_tokens": int(
                                post_usage["failed_estimated_input_tokens"]
                            ),
                            "failed_estimated_output_tokens": int(
                                post_usage["failed_estimated_output_tokens"]
                            ),
                            "reported_estimated_cost_usd": post_usage["reported_estimated_cost_usd"],
                            "wall_seconds": post_wall_s,
                        },
                    }
                )

            other_parent_models = [
                e for e in parent_model_events if e.seq not in accounted_parent_model_seqs
            ]
            other_critic_models = [
                e for e in critic_model_events if e.seq not in accounted_critic_model_seqs
            ]
            other_usage = _summarize_usage_events(
                [*other_parent_models, *other_critic_models], source="events"
            )

            # Reconciliation against trial-wide usage_summary.
            def _sum_bucket(field_name: str) -> int:
                total = int(pre_critic_usage[field_name]) + int(other_usage[field_name])
                for rl in round_ledgers:
                    total += int(rl["critic"][field_name]) + int(
                        rl["post_handoff_parent"][field_name]
                    )
                return total

            reconciliation_ok = all(
                _sum_bucket(k) == int(usage_summary[k])
                for k in (
                    "completed_model_calls",
                    "failed_model_calls",
                    "reported_input_tokens",
                    "reported_output_tokens",
                    "estimated_input_tokens",
                    "estimated_output_tokens",
                    "failed_estimated_input_tokens",
                    "failed_estimated_output_tokens",
                )
            )

            # Wall-time reconciliation across disjoint monotonic intervals (L4 / P1.2 / P1.5).
            wall_recon_errors: list[str] = list(duplicate_round_events)
            first_critic_boundary_ns: int | None = None
            first_boundary_candidates: list[AgentEvent] = []
            if critic_started_events:
                first_boundary_candidates.append(critic_started_events[0])
            if round_not_started_by_num:
                first_boundary_candidates.append(
                    min(round_not_started_by_num.values(), key=lambda ev: ev.seq)
                )
            if first_boundary_candidates:
                fc_evt = min(first_boundary_candidates, key=lambda ev: ev.seq)
                fc_adm = fc_evt.payload.get("admission_started_ns")
                fc_st = fc_evt.payload.get("monotonic_ns")
                if isinstance(fc_adm, int):
                    first_critic_boundary_ns = fc_adm
                elif isinstance(fc_st, int):
                    first_critic_boundary_ns = fc_st
            if started_ns is not None:
                total_trial_wall_s = round(max(0.0, (ended_ns - started_ns) / 1_000_000_000), 3)
                pre_end_ns = first_critic_boundary_ns if first_critic_boundary_ns is not None else ended_ns
                if pre_end_ns < started_ns:
                    wall_recon_errors.append("inverted_pre_critic_window")
                interval_bounds_ns.append(("pre_critic_parent", started_ns, pre_end_ns))
                pre_critic_wall_s = round(max(0.0, (pre_end_ns - started_ns) / 1_000_000_000), 3)
            else:
                total_trial_wall_s = round(max(0.0, time.monotonic() - started), 3)
                pre_critic_wall_s = 0.0

            for r_num in sorted_rounds:
                rs = round_started_by_num.get(r_num)
                if rs is not None:
                    a_s = rs.payload.get("admission_started_ns")
                    r_s = rs.payload.get("monotonic_ns")
                    if isinstance(a_s, int) and isinstance(r_s, int):
                        interval_bounds_ns.append((f"r{r_num}_admission", a_s, r_s))

            declined_admissions: list[JSONDict] = []
            for r_num in sorted(round_not_started_by_num):
                ev = round_not_started_by_num[r_num]
                a_s = ev.payload.get("admission_started_ns")
                a_e = ev.payload.get("admission_ended_ns")
                adm_s = round(max(0.0, float(ev.payload.get("admission_wall_seconds", 0.0) or 0.0)), 3)
                if isinstance(a_s, int) and isinstance(a_e, int):
                    if a_e < a_s:
                        wall_recon_errors.append(f"inverted_declined_admission:r{r_num}")
                    interval_bounds_ns.append((f"r{r_num}_declined_admission", a_s, a_e))
                    adm_s = round(max(0.0, (a_e - a_s) / 1_000_000_000), 3)
                declined_admissions.append(
                    {
                        "round": r_num,
                        "reason": ev.payload.get("reason"),
                        "outcome": ev.payload.get("outcome") or "declined",
                        "admission_started_ns": a_s if isinstance(a_s, int) else None,
                        "admission_ended_ns": a_e if isinstance(a_e, int) else None,
                        "admission_wall_seconds": adm_s,
                    }
                )

            # Verify nanosecond monotonicity, non-negativity, and mutual exclusion (L4).
            for lbl, b_start, b_end in interval_bounds_ns:
                if b_end < b_start:
                    wall_recon_errors.append(f"negative_interval:{lbl}")
            ordered_bounds = sorted(interval_bounds_ns, key=lambda x: (x[1], x[2]))
            for prev_b, next_b in zip(ordered_bounds, ordered_bounds[1:], strict=False):
                if next_b[1] < prev_b[2]:
                    wall_recon_errors.append(f"overlapping_intervals:{prev_b[0]}:{next_b[0]}")

            declined_wall_s = sum(
                float(da["admission_wall_seconds"]) for da in declined_admissions
            )
            sum_round_wall_s = round(
                pre_critic_wall_s
                + declined_wall_s
                + sum(
                    float(rl.get("admission_wall_seconds", 0.0) or 0.0)
                    + float(rl["critic"]["wall_seconds"])
                    + float(rl["post_handoff_parent"]["wall_seconds"])
                    for rl in round_ledgers
                ),
                3,
            )
            unattributed_wall_s = round(total_trial_wall_s - sum_round_wall_s, 3)
            if sum_round_wall_s > total_trial_wall_s + 0.5:
                wall_recon_errors.append(
                    f"accounted_exceeds_total:{sum_round_wall_s:.3f}>{total_trial_wall_s:.3f}"
                )
            if unattributed_wall_s < -0.5:
                wall_recon_errors.append(
                    f"negative_unattributed_wall:{unattributed_wall_s:.3f}"
                )
            # P1.5: Strict absolute cap on unexplained wall-time gap (NO loose 15% loophole!).
            if started_ns is not None and interval_bounds_ns and unattributed_wall_s > 5.0:
                wall_recon_errors.append(
                    f"unattributed_gap_exceeded:{unattributed_wall_s:.3f}s"
                )
            wall_seconds_reconciliation_ok = (
                len(wall_recon_errors) == 0
                and all(
                    float(rl.get("admission_wall_seconds", 0.0) or 0.0) >= 0.0
                    and float(rl["critic"]["wall_seconds"]) >= 0.0
                    and float(rl["post_handoff_parent"]["wall_seconds"]) >= 0.0
                    for rl in round_ledgers
                )
            )
            r1_comp_evt = round_completed_by_num.get(1)
            r1_comparison_valid = (
                bool(r1_comp_evt.payload.get("comparison_valid"))
                if r1_comp_evt is not None and "comparison_valid" in r1_comp_evt.payload
                else None
            )

            # Persist unified trial critic index atomically (`critic/index.json`).
            active_proto_ver = always_report_state.options.protocol_version
            active_schema_ver = always_report_state.options.schema_version
            if always_report_state.options.is_evidence_v2:
                always_report_state.dispute_followup_count = int(
                    getattr(agent, "_critic_dispute_followup_count", 0) or 0
                )
                raw_disp_by_round = getattr(agent, "_critic_parent_dispositions_by_round", {})
                if isinstance(raw_disp_by_round, dict):
                    flat_disps: list[JSONDict] = []
                    for r_k in sorted(raw_disp_by_round):
                        items_r = raw_disp_by_round.get(r_k)
                        if isinstance(items_r, list):
                            for d_item in items_r:
                                if isinstance(d_item, dict):
                                    flat_disps.append({"round": r_k, **d_item})
                    always_report_state.parent_dispositions = flat_disps
            index_relpath = "critic/index.json"
            index_sha256: str | None = None
            index_payload: JSONDict = {
                "schema_version": active_schema_ver,
                "protocol_version": active_proto_ver,
                "session_id": store.session_id,
                "run_id": run_id,
                "config_sha256": config_sha256,
                "options": always_report_state.options.to_dict(),
                "task_scope": always_report_state.task_scope.to_dict(),
                "t0": (
                    always_report_state.t0_manifest.summary_dict()
                    if always_report_state.t0_manifest is not None
                    else None
                ),
                "candidate_lifecycle": {
                    "reviewed_candidate_sha256s": list(
                        always_report_state.reviewed_candidate_sha256s
                    ),
                    "last_attempted_candidate_sha256": (
                        always_report_state.last_attempted_candidate_sha256
                    ),
                    "last_valid_reviewed_candidate_sha256": (
                        always_report_state.last_valid_reviewed_candidate_sha256
                    ),
                    "last_reviewed_candidate_sha256": (
                        always_report_state.last_valid_reviewed_candidate_sha256
                    ),
                    "final_candidate_sha256": always_report_state.final_candidate_sha256,
                    "final_candidate_reviewed": always_report_state.final_candidate_reviewed,
                    "r2_attempted": always_report_state.r2_attempted,
                    "r2_started": always_report_state.r2_started,
                    "r2_not_started_reason": always_report_state.r2_not_started_reason,
                    "r2_candidate_changed": always_report_state.r2_candidate_changed,
                    "candidate_scope": always_report_state.last_scope_classification,
                    **(
                        {
                            "r2_change_classification": always_report_state.r2_change_classification,
                            "final_candidate_change_classification": (
                                always_report_state.final_candidate_change_classification
                            ),
                        }
                        if always_report_state.options.is_evidence_v2
                        else {}
                    ),
                },
                "reports": list(always_report_state.persisted_reports),
                "delivery": delivery_rounds,
                **(
                    {
                        "parent_dispositions": list(always_report_state.parent_dispositions),
                        "dispute_followup_count": always_report_state.dispute_followup_count,
                        "r2_budget_plan": always_report_state.r2_budget_plan,
                        "r1_evidence_usage": always_report_state.r1_evidence_usage,
                    }
                    if always_report_state.options.is_evidence_v2
                    else {}
                ),
                "persistence_errors": list(always_report_state.persistence_errors),
                "reconciliation_ok": reconciliation_ok,
                "wall_seconds_reconciliation_ok": wall_seconds_reconciliation_ok,
            }
            try:
                index_sha256 = atomic_write_json(
                    always_report_state.report_dir / "index.json", index_payload
                )
            except OSError as exc:
                always_report_state.persistence_errors.append(
                    f"index:{type(exc).__name__}: {exc}"
                )

            all_reports_persisted = (
                len(always_report_state.persistence_errors) == 0
                and index_sha256 is not None
                and all(
                    bool(entry.get("persistence_ok"))
                    for entry in always_report_state.persisted_reports
                )
                and len(always_report_state.persisted_reports) == len(critic_completed_events)
            )
            recommended_rounds = [d for d in delivery_rounds if d["recommended"]]
            delivery_complete = all(
                bool(d["injected"]) and bool(d["parent_responded"]) for d in recommended_rounds
            ) if recommended_rounds else (len(critic_completed_events) == 0)

            last_scope = always_report_state.last_scope_classification or {}
            always_report_fields = {
                "critic_report_protocol_version": active_proto_ver,
                "critic_always_report_options": always_report_state.options.to_dict(),
                "critic_ablation_source_isolation_off": (
                    always_report_state.options.source_isolation == "off"
                ),
                "critic_max_rounds": agent.harness_config.fresh_context_critic_max_rounds,
                "critic_r1_comparison_valid": r1_comparison_valid,
                "critic_t0_probe_count": always_report_state.t0_probe_count,
                "critic_t0_probe_wall_seconds": always_report_state.t0_probe_wall_seconds,
                "critic_t0_complete": (
                    always_report_state.t0_manifest.complete
                    if always_report_state.t0_manifest is not None
                    else None
                ),
                "critic_t0_sha256": (
                    always_report_state.t0_manifest.candidate_sha256
                    if always_report_state.t0_manifest is not None
                    else None
                ),
                "critic_candidate_probe_count": always_report_state.candidate_probe_count,
                "critic_candidate_probe_wall_seconds": (
                    always_report_state.candidate_probe_wall_seconds
                ),
                "critic_rounds_attempted": agent._critic_rounds_attempted,
                "critic_rounds_started": len(critic_started_events),
                "critic_rounds_completed": len(critic_completed_events),
                "critic_rounds_injected": len(critic_handoffs),
                "critic_rounds_parent_responded": sum(
                    1 for d in delivery_rounds if d["parent_responded"]
                ),
                "critic_r2_attempted": always_report_state.r2_attempted,
                "critic_r2_started": always_report_state.r2_started,
                "critic_r2_not_started_reason": always_report_state.r2_not_started_reason,
                "critic_r2_candidate_changed": always_report_state.r2_candidate_changed,
                "critic_last_attempted_candidate_sha256": (
                    always_report_state.last_attempted_candidate_sha256
                ),
                "critic_last_valid_reviewed_candidate_sha256": (
                    always_report_state.last_valid_reviewed_candidate_sha256
                ),
                "critic_last_reviewed_candidate_sha256": (
                    always_report_state.last_valid_reviewed_candidate_sha256
                ),
                "critic_final_candidate_sha256": always_report_state.final_candidate_sha256,
                "critic_final_candidate_reviewed": always_report_state.final_candidate_reviewed,
                "candidate_scope_status": last_scope.get("candidate_scope_status"),
                "candidate_scope_reason": last_scope.get("candidate_scope_reason"),
                "deliverable_paths": last_scope.get("deliverable_paths", []),
                "auxiliary_paths": last_scope.get("auxiliary_paths", []),
                "unknown_paths": last_scope.get("unknown_paths", []),
                "critic_report_files": [
                    {
                        "round": item["round"],
                        "critic_id": item["critic_id"],
                        "report_id": item["report_id"],
                        "relpath": item["relpath"],
                        "sha256": item["sha256"],
                        "candidate_sha256": item["candidate_sha256"],
                        "schema_version": item["schema_version"],
                        "persistence_ok": item["persistence_ok"],
                    }
                    for item in always_report_state.persisted_reports
                ],
                "critic_index_relpath": index_relpath,
                "critic_index_sha256": index_sha256,
                "critic_report_persistence_ok": all_reports_persisted,
                "critic_report_persistence_errors": list(always_report_state.persistence_errors),
                "critic_delivery_rounds": delivery_rounds,
                "critic_delivery_complete": delivery_complete,
                "critic_round_ledgers": {
                    "pre_critic_parent": {
                        "completed_model_calls": int(pre_critic_usage["completed_model_calls"]),
                        "failed_model_calls": int(pre_critic_usage["failed_model_calls"]),
                        "tool_calls": len(pre_critic_tools),
                        "reported_input_tokens": int(pre_critic_usage["reported_input_tokens"]),
                        "reported_cached_input_tokens": pre_critic_usage[
                            "reported_cached_input_tokens"
                        ],
                        "reported_output_tokens": int(pre_critic_usage["reported_output_tokens"]),
                        "estimated_input_tokens": int(pre_critic_usage["estimated_input_tokens"]),
                        "estimated_output_tokens": int(pre_critic_usage["estimated_output_tokens"]),
                        "failed_estimated_input_tokens": int(
                            pre_critic_usage["failed_estimated_input_tokens"]
                        ),
                        "failed_estimated_output_tokens": int(
                            pre_critic_usage["failed_estimated_output_tokens"]
                        ),
                        "reported_estimated_cost_usd": pre_critic_usage[
                            "reported_estimated_cost_usd"
                        ],
                        "wall_seconds": pre_critic_wall_s,
                    },
                    "rounds": round_ledgers,
                    "r1_admission_wall_seconds": always_report_state.r1_admission_wall_seconds,
                    "r2_admission_wall_seconds": always_report_state.r2_admission_wall_seconds,
                    "declined_admissions": declined_admissions,
                    "accounted_wall_seconds": sum_round_wall_s,
                    "unattributed_wall_seconds": unattributed_wall_s,
                    "total_trial_wall_seconds": total_trial_wall_s,
                    "reconciliation_ok": reconciliation_ok,
                    "wall_seconds_reconciliation_ok": wall_seconds_reconciliation_ok,
                    "wall_seconds_reconciliation_errors": wall_recon_errors,
                },
                **(
                    {
                        "critic_parent_dispositions": list(always_report_state.parent_dispositions),
                        "critic_dispute_followup_count": always_report_state.dispute_followup_count,
                        "critic_r2_change_classification": (
                            always_report_state.r2_change_classification
                        ),
                        "critic_r2_budget_plan": always_report_state.r2_budget_plan,
                        "critic_final_candidate_change_classification": (
                            always_report_state.final_candidate_change_classification
                        ),
                    }
                    if always_report_state.options.is_evidence_v2
                    else {}
                ),
            }
            pr_sec, pr_basis, adm_sec = _compute_disjoint_parent_review_wall_seconds(
                {**critic_usage_fields, **always_report_fields, "wall_seconds": total_trial_wall_s}
            )
            always_report_fields["post_critic_parent_review_wall_seconds"] = pr_sec
            always_report_fields["post_critic_parent_review_wall_seconds_basis"] = pr_basis
            always_report_fields["critic_admission_wall_seconds"] = adm_sec

        report: JSONDict = {
            "agent": self.name(),
            "version": self.version(),
            "harbor_version": harbor_version,
            "profile": agent.harness_config.profile,
            "tools": tool_names,
            "tools_sha256": tools_sha256,
            "config_sha256": config_sha256,
            **(
                {"capability_snapshot": capability_snapshot}
                if capability_snapshot is not None
                else {}
            ),
            "critic_capability_snapshots": [
                event.payload for event in run_events if event.type == "critic.capability_snapshot"
            ],
            "preamble_tokens_estimated": preamble_tokens,
            "session_id": store.session_id,
            "run_id": run_id,
            "session_db_relpath": _relative_posix(store.path, self.logs_dir),
            "artifacts_relpath": _relative_posix(store.artifacts_dir, self.logs_dir),
            "model": self.config.model.model,
            "outcome": outcome_dict,
            "tools_invoked": [asdict(tool) for tool in agent.results],
            **usage_summary,
            **reminder_usage,
            **critic_usage_fields,
            **always_report_fields,
            "compactions": compactions,
            "length_continuations": length_continuations,
            "truncated_thinking": truncated_thinking,
            "soft_guidance_events": soft_guidance_events,
            "plan_updates": plan_updates,
            "terminal_verification_gate_reminders": terminal_verification_gate_reminders,
            "wall_clock_convergence_reminders": wall_clock_convergence_reminders,
            "repetition_retries": repetition_retries,
            "unexpected_prefix_divergences": unexpected_prefix_divergences,
            "wall_seconds": round(time.monotonic() - started, 3),
        }
        save(self.logs_dir / "trial-report.json", report)
        self._populate_context_from_report(
            context, report, model_name=self.config.model.model
        )
        return report

    async def run(
        self,
        instruction: str,
        environment: TerminalExecutor,
        context: Any = None,
    ) -> JSONDict:
        """Execute one Harbor trial inside `environment` and record structured telemetry."""
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        # Keep archive directory name short to avoid Windows MAX_PATH nesting issues.
        session_dir = self.logs_dir / "sw"
        session_dir.mkdir(parents=True, exist_ok=True)

        owns_provider = self._injected_provider is None
        model: ModelProvider = self._resolve_provider(session_dir)
        harbor_version = _package_version("harbor")
        started = time.monotonic()
        started_ns = time.monotonic_ns()
        try:
            with SessionStore(session_dir, data_dir=session_dir) as store:
                always_report_state_box: list[TrialCriticState | None] = [None]
                completion_critic: CompletionCritic | None = None
                if self.config.harness.fresh_context_critic:

                    async def _critic_callback(
                        parent_agent: Agent,
                        round_index: int,
                        prior_findings: tuple[JSONDict, ...],
                    ) -> CriticHandoff:
                        return await run_fresh_context_critic(
                            parent_agent,
                            environment,
                            logs_dir=session_dir,
                            round_index=round_index,
                            prior_findings=prior_findings,
                            always_report_state=always_report_state_box[0],
                        )

                    completion_critic = _critic_callback

                agent = build_terminal_agent(
                    self.config,
                    model,
                    store,
                    environment,
                    stream=self._stream and self.config.model.supports_streaming,
                    command_boundary=f"harbor:{type(environment).__name__}",
                    completion_critic=completion_critic,
                )
                schemas = agent.registry.schemas()
                tool_names = [schema["function"]["name"] for schema in schemas]
                tools_sha256 = digest(canonical_json(schemas))
                preamble_tokens = estimate_tokens(
                    {"system": agent.system_prompt, "tools": schemas}
                )
                reminder_version, reminder_text = resolve_completion_evidence_reminder(
                    agent.harness_config
                )
                critic_fp = (
                    fresh_context_critic_fingerprints(
                        anti_anchoring=agent.harness_config.fresh_context_critic_anti_anchoring,
                        always_report_options=self._always_report_options,
                    )
                    if agent.harness_config.fresh_context_critic
                    else None
                )
                manifest_core: JSONDict = {
                    "agent": self.name(),
                    "version": self.version(),
                    "harbor_version": harbor_version,
                    "profile": agent.harness_config.profile,
                    "tools": tool_names,
                    "tools_sha256": tools_sha256,
                    "system_prompt_sha256": digest(agent.system_prompt.encode("utf-8")),
                    "preamble_tokens_estimated": preamble_tokens,
                    "provider": self.config.model.provider,
                    "model": self.config.model.model,
                    "thinking": self.config.model.thinking,
                    "reasoning_effort": self.config.model.reasoning_effort,
                    "context_window_tokens": self.config.model.context_window_tokens,
                    "max_output_tokens": self.config.model.max_output_tokens,
                    "context": self.config.context.model_dump(),
                    "retry": self.config.retry.model_dump(),
                    "limits": self.config.limits.model_dump(),
                    "execution": self.config.execution.model_dump(),
                    "harness": agent.harness_config.model_dump(),
                    "completion_evidence_reminder_version": reminder_version,
                    "completion_evidence_reminder_sha256": (
                        digest(reminder_text.encode("utf-8"))
                        if reminder_text is not None
                        else None
                    ),
                    "fresh_context_critic_schema_version": (
                        critic_fp["schema_version"] if critic_fp else None
                    ),
                    "fresh_context_critic_prompt_sha256": (
                        critic_fp["prompt_sha256"] if critic_fp else None
                    ),
                    "fresh_context_critic_handoff_template_sha256": (
                        critic_fp["handoff_template_sha256"] if critic_fp else None
                    ),
                    "fresh_context_critic_advisory_handoff_template_sha256": (
                        critic_fp["advisory_handoff_template_sha256"] if critic_fp else None
                    ),
                }
                if self._always_report_options is not None and critic_fp is not None:
                    manifest_core["fresh_context_critic_protocol_version"] = critic_fp[
                        "protocol_version"
                    ]
                    manifest_core["fresh_context_critic_always_report_options"] = (
                        self._always_report_options.to_dict()
                    )
                    manifest_core["fresh_context_critic_submit_schema_sha256"] = critic_fp[
                        "submit_schema_sha256"
                    ]
                    manifest_core["fresh_context_critic_finalize_prompt_sha256"] = critic_fp[
                        "finalize_prompt_sha256"
                    ]
                    manifest_core["fresh_context_critic_provenance_rules_sha256"] = critic_fp[
                        "provenance_rules_sha256"
                    ]
                config_sha256 = digest(canonical_json(manifest_core))
                capability_snapshot = build_capability_snapshot(
                    agent.registry,
                    self.config,
                    entrypoint="harbor",
                    provenance={"source_kind": "harbor_settings"},
                    execution_backend="harbor",
                )
                manifest: JSONDict = {
                    **manifest_core,
                    "config_sha256": config_sha256,
                    "capability_snapshot": capability_snapshot,
                    "session_id": store.session_id,
                    "session_db_relpath": _relative_posix(store.path, self.logs_dir),
                    "artifacts_relpath": _relative_posix(store.artifacts_dir, self.logs_dir),
                    **_safe_execution_fingerprint(),
                }
                save(self.logs_dir / "manifest.json", manifest)

                if self._always_report_options is not None:
                    task_scope, target_plan = freeze_target_plan_and_scope(
                        instruction,
                        review_profile=self._always_report_options.review_profile,
                    )
                    ar_state = TrialCriticState(
                        options=self._always_report_options,
                        config_sha256=config_sha256,
                        report_dir=self.logs_dir / "critic",
                        task_scope=task_scope,
                        target_plan=target_plan,
                    )
                    if self._always_report_options.source_isolation == "provenance":
                        t0_manifest, t0_elapsed = await capture_candidate_manifest(
                            environment,
                            task_scope=task_scope,
                            target_plan=target_plan,
                            review_profile=self._always_report_options.review_profile,
                        )
                        ar_state.t0_manifest = t0_manifest
                        ar_state.t0_probe_count = 1
                        ar_state.t0_probe_wall_seconds = t0_elapsed
                    always_report_state_box[0] = ar_state
                    if self._always_report_options.is_evidence_v2:

                        async def _classify_post_handoff_change() -> str | None:
                            st = always_report_state_box[0]
                            if st is None or st.last_valid_manifest is None:
                                return None
                            cur_tools = len(agent.results)
                            cached = st.cached_post_handoff_capture
                            if cached is not None and cached[0] == cur_tools:
                                cap_m, cap_s = cached[1], cached[2]
                            else:
                                cap_m, cap_elapsed = await capture_candidate_manifest(
                                    environment,
                                    task_scope=st.task_scope,
                                    target_plan=st.target_plan,
                                    review_profile=st.options.review_profile,
                                )
                                st.candidate_probe_count += 1
                                st.candidate_probe_wall_seconds = round(
                                    st.candidate_probe_wall_seconds + cap_elapsed, 3
                                )
                                cap_s = classify_candidate_scope(
                                    st.t0_manifest,
                                    cap_m,
                                    st.task_scope,
                                    review_profile=st.options.review_profile,
                                )
                                st.cached_post_handoff_capture = (cur_tools, cap_m, cap_s)
                            return classify_candidate_change(
                                st.last_valid_manifest,
                                cap_m,
                                st.last_valid_scope_classification,
                                cap_s,
                                before_signatures=st.last_valid_manifest.static_signatures,
                                after_signatures=cap_m.static_signatures,
                                explicit_doc_deliverables=st.task_scope.explicit_paths,
                            ).category

                        agent._v2_candidate_change_classifier = _classify_post_handoff_change

                try:
                    outcome = await agent.run(instruction)
                except asyncio.CancelledError:
                    self._persist_report_and_context(
                        store=store,
                        agent=agent,
                        context=context,
                        tool_names=tool_names,
                        tools_sha256=tools_sha256,
                        preamble_tokens=preamble_tokens,
                        config_sha256=config_sha256,
                        capability_snapshot=capability_snapshot,
                        harbor_version=harbor_version,
                        started=started,
                        started_ns=started_ns,
                        outcome_dict=None,
                        always_report_state=always_report_state_box[0],
                    )
                    raise

                # Capture final candidate state after post-review parent tool edits (P0.1 / P1.2 / C12).
                ar_done = always_report_state_box[0]
                if (
                    ar_done is not None
                    and ar_done.last_round_completed
                    and ar_done.final_candidate_reviewed is None
                ):
                    if not ar_done.last_round_comparison_valid:
                        # P1.2: Never inherit an invalid-audit round as final_candidate_reviewed=True!
                        if len(agent.results) > ar_done.last_round_parent_tool_count_at_end:
                            final_manifest, final_elapsed = await capture_candidate_manifest(
                                environment,
                                task_scope=ar_done.task_scope,
                                target_plan=ar_done.target_plan,
                                review_profile=ar_done.options.review_profile,
                            )
                            ar_done.candidate_probe_count += 1
                            ar_done.candidate_probe_wall_seconds = round(
                                ar_done.candidate_probe_wall_seconds + final_elapsed, 3
                            )
                            final_scope = classify_candidate_scope(
                                ar_done.t0_manifest,
                                final_manifest,
                                ar_done.task_scope,
                                review_profile=ar_done.options.review_profile,
                            )
                            ar_done.last_scope_classification = final_scope.to_dict()
                            if (
                                final_manifest.complete
                                and final_scope.deliverable_sha256 is not None
                                and ar_done.last_valid_reviewed_candidate_sha256 is not None
                                and final_scope.deliverable_sha256
                                != ar_done.last_valid_reviewed_candidate_sha256
                            ):
                                ar_done.final_candidate_sha256 = final_scope.deliverable_sha256
                                ar_done.final_candidate_reviewed = False
                            else:
                                ar_done.final_candidate_sha256 = (
                                    final_scope.deliverable_sha256
                                    if final_manifest.complete
                                    else None
                                )
                                ar_done.final_candidate_reviewed = "unknown"
                        else:
                            ar_done.final_candidate_sha256 = None
                            ar_done.final_candidate_reviewed = "unknown"
                    elif len(agent.results) > ar_done.last_round_parent_tool_count_at_end:
                        cached_fin = ar_done.cached_post_handoff_capture
                        if (
                            cached_fin is not None
                            and cached_fin[0] == len(agent.results)
                            and ar_done.options.is_evidence_v2
                        ):
                            final_manifest, final_scope = cached_fin[1], cached_fin[2]
                            ar_done.cached_post_handoff_capture = None
                        else:
                            final_manifest, final_elapsed = await capture_candidate_manifest(
                                environment,
                                task_scope=ar_done.task_scope,
                                target_plan=ar_done.target_plan,
                                review_profile=ar_done.options.review_profile,
                            )
                            ar_done.candidate_probe_count += 1
                            ar_done.candidate_probe_wall_seconds = round(
                                ar_done.candidate_probe_wall_seconds + final_elapsed, 3
                            )
                            final_scope = classify_candidate_scope(
                                ar_done.t0_manifest,
                                final_manifest,
                                ar_done.task_scope,
                                review_profile=ar_done.options.review_profile,
                            )
                        ar_done.last_scope_classification = final_scope.to_dict()
                        # P0.3: Unified comparator shared with R2 admission!
                        cmp_final = compare_candidate_scope(
                            ar_done.last_valid_scope_classification, final_scope
                        )
                        if cmp_final.outcome in {"INCOMPLETE", "AMBIGUOUS"}:
                            ar_done.final_candidate_sha256 = None
                            ar_done.final_candidate_reviewed = "unknown"
                        elif cmp_final.outcome == "DELIVERABLE_CHANGED":
                            ar_done.final_candidate_sha256 = final_scope.deliverable_sha256
                            ar_done.final_candidate_reviewed = False
                        else:
                            ar_done.final_candidate_sha256 = final_scope.deliverable_sha256
                            ar_done.final_candidate_reviewed = True
                        if ar_done.options.is_evidence_v2:
                            ar_done.final_candidate_change_classification = classify_candidate_change(
                                ar_done.last_valid_manifest,
                                final_manifest,
                                ar_done.last_valid_scope_classification,
                                final_scope,
                                before_signatures=(
                                    ar_done.last_valid_manifest.static_signatures
                                    if ar_done.last_valid_manifest is not None
                                    else None
                                ),
                                after_signatures=final_manifest.static_signatures,
                                explicit_doc_deliverables=ar_done.task_scope.explicit_paths,
                            ).to_dict()
                    elif (
                        ar_done.last_valid_scope_classification is not None
                        and ar_done.last_valid_scope_classification.candidate_scope_status == "determined"
                        and ar_done.last_valid_reviewed_candidate_sha256 is not None
                    ):
                        ar_done.final_candidate_sha256 = ar_done.last_valid_reviewed_candidate_sha256
                        ar_done.final_candidate_reviewed = True
                        if ar_done.options.is_evidence_v2:
                            ar_done.final_candidate_change_classification = classify_candidate_change(
                                ar_done.last_valid_manifest,
                                ar_done.last_valid_manifest,
                                ar_done.last_valid_scope_classification,
                                ar_done.last_valid_scope_classification,
                            ).to_dict()
                    else:
                        ar_done.final_candidate_reviewed = "unknown"
                        if ar_done.options.is_evidence_v2:
                            ar_done.final_candidate_change_classification = classify_candidate_change(
                                None, None, None, None
                            ).to_dict()
                elif (
                    ar_done is not None
                    and ar_done.options.is_evidence_v2
                    and ar_done.last_round_completed
                    and ar_done.final_candidate_change_classification is None
                ):
                    if ar_done.r2_change_classification is not None:
                        ar_done.final_candidate_change_classification = dict(
                            ar_done.r2_change_classification
                        )
                    elif ar_done.final_candidate_reviewed is True:
                        ar_done.final_candidate_change_classification = classify_candidate_change(
                            ar_done.last_valid_manifest,
                            ar_done.last_valid_manifest,
                            ar_done.last_valid_scope_classification,
                            ar_done.last_valid_scope_classification,
                        ).to_dict()
                    else:
                        ar_done.final_candidate_change_classification = classify_candidate_change(
                            None, None, None, None
                        ).to_dict()

                report = self._persist_report_and_context(
                    store=store,
                    agent=agent,
                    context=context,
                    tool_names=tool_names,
                    tools_sha256=tools_sha256,
                    preamble_tokens=preamble_tokens,
                    config_sha256=config_sha256,
                    capability_snapshot=capability_snapshot,
                    harbor_version=harbor_version,
                    started=started,
                    started_ns=started_ns,
                    outcome_dict=asdict(outcome),
                    always_report_state=ar_done,
                )
                if outcome.run_status == "cancelled":
                    # Propagate cancellation so Harbor's asyncio.wait_for records AgentTimeoutError.
                    raise asyncio.CancelledError("Harbor trial cancelled or timed out")
                return report
        finally:
            if owns_provider and isinstance(model, OpenAICompatibleChatProvider):
                await model.aclose()

    def populate_context_post_run(self, context: Any) -> None:
        """Backfill Harbor AgentContext from persisted trial-report.json if empty."""
        report_path = self.logs_dir / "trial-report.json"
        if context is None or not report_path.is_file():
            return
        report = _read_json_dict(report_path)
        if not report:
            return
        if report.get("usage_accounting_version") != 2:
            report = _enrich_legacy_agent_report(self.logs_dir, report)
        self._populate_context_from_report(
            context,
            report,
            model_name=str(report.get("model") or self.config.model.model),
        )

    @classmethod
    def _populate_context_from_report(
        cls,
        context: Any,
        report: JSONDict,
        *,
        model_name: str,
    ) -> None:
        if report.get("usage_accounting_source") == "legacy_mixed_unverified":
            input_tokens: int | None = None
            cached_input_tokens: int | None = None
            output_tokens: int | None = None
            cost_usd: float | None = None
        else:
            raw_in = report.get("reported_input_tokens")
            raw_out = report.get("reported_output_tokens")
            raw_cached = report.get("reported_cached_input_tokens")
            raw_cost = report.get("reported_estimated_cost_usd")
            input_tokens = raw_in if report.get("input_usage_complete") and type(raw_in) is int else None
            output_tokens = (
                raw_out if report.get("output_usage_complete") and type(raw_out) is int else None
            )
            cached_input_tokens = (
                raw_cached if report.get("cache_usage_complete") and type(raw_cached) is int else None
            )
            cost_usd = (
                float(raw_cost)
                if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool)
                else None
            )
        cls._populate_context(
            context,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            model_name=model_name,
            report=report,
        )

    @staticmethod
    def _populate_context(
        context: Any,
        *,
        input_tokens: int | None,
        cached_input_tokens: int | None,
        output_tokens: int | None,
        cost_usd: float | None,
        model_name: str,
        report: JSONDict,
    ) -> None:
        if context is None:
            return
        outcome = _as_dict(report.get("outcome"))
        for attr, value in (
            ("n_input_tokens", input_tokens),
            ("n_cache_tokens", cached_input_tokens),
            ("n_output_tokens", output_tokens),
            ("cost_usd", cost_usd),
        ):
            if hasattr(context, attr):
                setattr(context, attr, value)
        if hasattr(context, "model_usage") and _HarborModelUsage is not None:
            if input_tokens is not None and output_tokens is not None:
                context.model_usage = {
                    model_name: _HarborModelUsage(
                        n_input_tokens=input_tokens,
                        n_cache_tokens=cached_input_tokens or 0,
                        n_output_tokens=output_tokens,
                        cost_usd=cost_usd,
                    )
                }
            else:
                context.model_usage = None
        if hasattr(context, "metadata"):
            existing = context.metadata
            meta = dict(existing) if isinstance(existing, dict) else {}
            meta.update(
                {
                    "profile": report.get("profile"),
                    "run_status": outcome.get("run_status"),
                    "model_calls": outcome.get("model_calls"),
                    "tool_calls": outcome.get("tool_calls"),
                    "failed_model_calls": report.get("failed_model_calls"),
                    "compactions": report.get("compactions"),
                    "length_continuations": report.get("length_continuations"),
                    "truncated_thinking": report.get("truncated_thinking"),
                    "soft_guidance_events": report.get("soft_guidance_events"),
                    "repetition_retries": report.get("repetition_retries"),
                    "unexpected_prefix_divergences": report.get("unexpected_prefix_divergences"),
                    "cached_input_tokens": cached_input_tokens,
                    "cache_hit_ratio": report.get("cache_hit_ratio"),
                    "usage_accounting_source": report.get("usage_accounting_source"),
                    "input_usage_complete": report.get("input_usage_complete"),
                    "output_usage_complete": report.get("output_usage_complete"),
                    "cache_usage_complete": report.get("cache_usage_complete"),
                }
            )
            context.metadata = meta


def _exception_allows_valid_reward(exception_type: str) -> bool:
    if _harbor_policy_for is not None:
        return bool(_harbor_policy_for(exception_type).reward_valid)
    return exception_type in _REWARD_VALID_EXCEPTIONS


def _extract_primary_reward(rewards: Any) -> float | None:
    if not isinstance(rewards, dict) or not rewards:
        return None
    preferred = rewards.get("reward")
    if isinstance(preferred, (int, float)) and not isinstance(preferred, bool):
        return float(preferred)
    for value in rewards.values():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _classify_harbor_verdict(
    result_data: JSONDict,
) -> tuple[Literal["passed", "failed", "timeout", "unscored"], bool | None, float | None, bool, str | None]:
    """Classify Harbor TrialResult per Harbor 0.25.0 reward_valid semantics.

    Priority:
      1. reward_valid and reward >= 1.0 -> ("passed", True)  (still preserves exception_type)
      2. AgentTimeoutError / VerifierTimeoutError -> ("timeout", False)
      3. reward_valid and reward < 1.0 -> ("failed", False)
      4. Otherwise -> ("unscored", None)
    """
    recorded_exceptions: list[str] = []
    top_exc = result_data.get("exception_info")
    if isinstance(top_exc, dict) and isinstance(top_exc.get("exception_type"), str):
        recorded_exceptions.append(top_exc["exception_type"])
    for step in result_data.get("step_results") or []:
        if isinstance(step, dict):
            step_exc = step.get("exception_info")
            if isinstance(step_exc, dict) and isinstance(step_exc.get("exception_type"), str):
                recorded_exceptions.append(step_exc["exception_type"])

    primary_exception = recorded_exceptions[0] if recorded_exceptions else None
    verifier = result_data.get("verifier_result")
    rewards = verifier.get("rewards") if isinstance(verifier, dict) else None
    reward = _extract_primary_reward(rewards)
    reward_valid = bool(
        isinstance(rewards, dict)
        and bool(rewards)
        and reward is not None
        and all(_exception_allows_valid_reward(exc) for exc in recorded_exceptions)
    )

    if reward_valid and reward is not None and reward >= 1.0:
        return "passed", True, reward, True, primary_exception
    if any(exc in _TIMEOUT_EXCEPTIONS for exc in recorded_exceptions):
        return "timeout", False, reward, reward_valid, primary_exception
    if reward_valid and reward is not None and reward < 1.0:
        return "failed", False, reward, True, primary_exception
    return "unscored", None, reward, reward_valid, primary_exception


def _read_json_dict(path: Path) -> JSONDict:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _read_json_object_strict(path: Path) -> tuple[JSONDict, str | None]:
    """Strict JSON object reader distinguishing missing, empty, invalid, non-object, empty-object (L3)."""
    if not path.exists():
        return {}, "missing_file"
    if not path.is_file():
        return {}, "not_a_file"
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}, "unreadable_file"
    if not raw.strip():
        return {}, "empty_file"
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}, "invalid_json"
    if not isinstance(loaded, dict):
        return {}, "not_json_object"
    if len(loaded) == 0:
        return {}, "empty_object"
    return loaded, None


def _as_dict(value: Any) -> JSONDict:
    return value if isinstance(value, dict) else {}


def _harbor_trial_lock(entry: JSONDict) -> Any | None:
    if _HarborTrialLock is None or not entry:
        return None
    try:
        return _HarborTrialLock.model_validate(entry)
    except Exception:
        return None


def _parse_ctrf_summary(trial_path: Path) -> JSONDict | None:
    """Optionally parse `verifier/ctrf.json` test counts as diagnostic metadata."""
    payload = _read_json_dict(trial_path / "verifier" / "ctrf.json")
    results = payload.get("results")
    if not isinstance(results, dict):
        return None
    summary = results.get("summary")
    if not isinstance(summary, dict):
        return None
    tests = summary.get("tests")
    passed = summary.get("passed")
    if type(tests) is not int or type(passed) is not int:
        return None
    failed = summary.get("failed")
    skipped = summary.get("skipped")
    return {
        "total": tests,
        "passed": passed,
        "failed": failed if type(failed) is int else max(0, tests - passed),
        "skipped": skipped if type(skipped) is int else 0,
    }


def _mark_legacy_mixed_unverified(agent_report: JSONDict) -> JSONDict:
    outcome = _as_dict(agent_report.get("outcome"))
    return {
        **agent_report,
        "usage_accounting_source": "legacy_mixed_unverified",
        "reported_input_tokens": None,
        "reported_output_tokens": None,
        "reported_cached_input_tokens": None,
        "reported_estimated_cost_usd": None,
        "input_usage_complete": False,
        "output_usage_complete": False,
        "cache_usage_complete": False,
        "cached_input_tokens": None,
        "cache_hit_ratio": None,
        "estimated_cost_usd": None,
        "legacy_mixed_input_tokens": int(outcome.get("input_tokens") or 0),
        "legacy_mixed_output_tokens": int(outcome.get("output_tokens") or 0),
        "legacy_mixed_cached_input_tokens": (
            agent_report.get("cached_input_tokens")
            if type(agent_report.get("cached_input_tokens")) is int
            else None
        ),
        "legacy_mixed_cost_usd": (
            float(cost)
            if isinstance(cost := agent_report.get("estimated_cost_usd"), (int, float))
            and not isinstance(cost, bool)
            else None
        ),
    }


def _enrich_legacy_agent_report(
    logs_dir: Path, agent_report: JSONDict, *, confined_root: Path | None = None
) -> JSONDict:
    """Safely rebuild per-field usage from confined WAL-safe SQLite events when verifiable."""
    relpath = agent_report.get("session_db_relpath")
    if not isinstance(relpath, str) or not relpath or Path(relpath).is_absolute():
        return _mark_legacy_mixed_unverified(agent_report)
    root_resolved = (confined_root if confined_root is not None else logs_dir).resolve()
    try:
        candidate = (logs_dir / relpath).resolve()
    except OSError:
        return _mark_legacy_mixed_unverified(agent_report)
    if not candidate.is_relative_to(root_resolved) or not candidate.is_file():
        return _mark_legacy_mixed_unverified(agent_report)

    expected_sid = agent_report.get("session_id")
    expected_rid = agent_report.get("run_id") or _extract_outcome_run_id(
        _as_dict(agent_report.get("outcome"))
    )
    try:
        with contextlib.closing(_open_readonly_session_db(candidate)) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version == 1:
                row = conn.execute("SELECT DISTINCT session_id FROM runs").fetchone()
                db_sid = row[0] if row is not None else None
            else:
                row = conn.execute("SELECT session_id FROM sessions").fetchone()
                db_sid = row[0] if row is not None else None
            if isinstance(expected_sid, str) and expected_sid and db_sid != expected_sid:
                return _mark_legacy_mixed_unverified(agent_report)
            if isinstance(expected_rid, str) and expected_rid:
                run_row = conn.execute(
                    "SELECT 1 FROM runs WHERE run_id=? LIMIT 1", (expected_rid,)
                ).fetchone()
                if run_row is None:
                    return _mark_legacy_mixed_unverified(agent_report)
            events = [
                AgentEvent(**json.loads(ev_row[0]))
                for ev_row in conn.execute("SELECT event_json FROM events ORDER BY seq")
            ]
    except Exception:
        return _mark_legacy_mixed_unverified(agent_report)

    if isinstance(expected_rid, str) and expected_rid:
        matching_events = [e for e in events if not e.run_id or e.run_id == expected_rid]
    else:
        matching_events = events
    if not any(e.type in {"model.completed", "model.failed"} for e in matching_events):
        return _mark_legacy_mixed_unverified(agent_report)
    rebuilt = _summarize_usage_events(matching_events, source="legacy_sqlite_rebuilt")
    return {**agent_report, **rebuilt}


@dataclass(frozen=True)
class _TrialMatchFields:
    task_name: str | None
    task_digest: str | None
    agent_name: str | None
    model_name: str | None
    kwargs_json: str | None
    env_type: str | None
    env_force_build: bool | None
    env_delete: bool | None
    verifier_disable: bool | None
    verifier_env_mode: str | None


def _extract_fields_from_lock_entry(entry: JSONDict) -> _TrialMatchFields:
    task = _as_dict(entry.get("task"))
    agent = _as_dict(entry.get("agent"))
    env = _as_dict(entry.get("environment"))
    verifier = _as_dict(entry.get("verifier"))
    raw_task_name = task.get("name")
    raw_digest = task.get("digest") or task.get("ref")
    raw_agent_name = agent.get("name")
    raw_model_name = agent.get("model_name")
    raw_kwargs = agent.get("kwargs") if "kwargs" in agent else None
    raw_env_type = env.get("type")
    raw_force_build = env.get("force_build")
    raw_delete = env.get("delete")
    raw_v_disable = verifier.get("disable")
    raw_v_mode = verifier.get("environment_mode")
    return _TrialMatchFields(
        task_name=str(raw_task_name) if isinstance(raw_task_name, str) and raw_task_name else None,
        task_digest=str(raw_digest) if isinstance(raw_digest, str) and raw_digest else None,
        agent_name=str(raw_agent_name) if isinstance(raw_agent_name, str) and raw_agent_name else None,
        model_name=str(raw_model_name) if isinstance(raw_model_name, str) and raw_model_name else None,
        kwargs_json=(
            canonical_json(raw_kwargs).decode("utf-8") if isinstance(raw_kwargs, dict) else None
        ),
        env_type=str(raw_env_type) if isinstance(raw_env_type, str) and raw_env_type else None,
        env_force_build=raw_force_build if type(raw_force_build) is bool else None,
        env_delete=raw_delete if type(raw_delete) is bool else None,
        verifier_disable=raw_v_disable if type(raw_v_disable) is bool else None,
        verifier_env_mode=str(raw_v_mode) if isinstance(raw_v_mode, str) and raw_v_mode else None,
    )


def _extract_fields_from_disk_trial(
    result_data: JSONDict, agent_manifest: JSONDict
) -> _TrialMatchFields:
    config = _as_dict(result_data.get("config"))
    cfg_task = _as_dict(config.get("task"))
    cfg_agent = _as_dict(config.get("agent"))
    cfg_env = _as_dict(config.get("environment"))
    cfg_verifier = _as_dict(config.get("verifier"))
    task_id = _as_dict(result_data.get("task_id"))
    agent_info = _as_dict(result_data.get("agent_info"))
    model_info = _as_dict(agent_info.get("model_info"))

    raw_task_name = result_data.get("task_name") or cfg_task.get("name")
    raw_digest = cfg_task.get("ref") or cfg_task.get("digest") or task_id.get("ref")
    raw_agent_name = cfg_agent.get("name") or agent_info.get("name") or agent_manifest.get("agent")
    raw_model_name = cfg_agent.get("model_name") or model_info.get("name") or agent_manifest.get("model")
    raw_kwargs = cfg_agent.get("kwargs") if "kwargs" in cfg_agent else None
    raw_env_type = cfg_env.get("type")
    raw_force_build = cfg_env.get("force_build")
    raw_delete = cfg_env.get("delete")
    raw_v_disable = cfg_verifier.get("disable")
    raw_v_mode = cfg_verifier.get("environment_mode")
    return _TrialMatchFields(
        task_name=str(raw_task_name) if isinstance(raw_task_name, str) and raw_task_name else None,
        task_digest=str(raw_digest) if isinstance(raw_digest, str) and raw_digest else None,
        agent_name=str(raw_agent_name) if isinstance(raw_agent_name, str) and raw_agent_name else None,
        model_name=str(raw_model_name) if isinstance(raw_model_name, str) and raw_model_name else None,
        kwargs_json=(
            canonical_json(raw_kwargs).decode("utf-8") if isinstance(raw_kwargs, dict) else None
        ),
        env_type=str(raw_env_type) if isinstance(raw_env_type, str) and raw_env_type else None,
        env_force_build=raw_force_build if type(raw_force_build) is bool else None,
        env_delete=raw_delete if type(raw_delete) is bool else None,
        verifier_disable=raw_v_disable if type(raw_v_disable) is bool else None,
        verifier_env_mode=str(raw_v_mode) if isinstance(raw_v_mode, str) and raw_v_mode else None,
    )


@dataclass(frozen=True)
class _CriticSettings:
    enabled: bool | None
    mode: FreshContextCriticMode | None = None
    budget_mode: FreshContextCriticBudgetMode | None = None
    handoff_policy: FreshContextCriticHandoffPolicy | None = None
    max_rounds: int | None = None
    require_candidate_change: bool | None = None
    source_isolation: CriticSourceIsolation | None = None
    independent_verification: bool | None = None
    review_profile: Literal["legacy_v1", "evidence_v2"] | None = None
    review_profile_invalid: bool = False
    protocol_version: str | None = None
    protocol_conflict: bool = False

    def conflicts_with(self, other: _CriticSettings) -> bool:
        if self.review_profile_invalid or other.review_profile_invalid:
            return True
        if self.protocol_conflict or other.protocol_conflict:
            return True
        if self.enabled is None or other.enabled is None:
            return False
        if self.enabled != other.enabled or not self.enabled:
            return self.enabled != other.enabled
        base_pairs: tuple[tuple[Any, Any], ...] = (
            (self.mode, other.mode),
            (self.budget_mode, other.budget_mode),
            (self.handoff_policy, other.handoff_policy),
        )
        if any(left is not None and right is not None and left != right for left, right in base_pairs):
            return True
        if self.handoff_policy == "always_report" or other.handoff_policy == "always_report":
            ar_pairs: tuple[tuple[Any, Any], ...] = (
                (self.max_rounds, other.max_rounds),
                (self.require_candidate_change, other.require_candidate_change),
                (self.source_isolation, other.source_isolation),
                (self.independent_verification, other.independent_verification),
                (self.review_profile, other.review_profile),
                (self.protocol_version, other.protocol_version),
            )
            if any(
                left is not None and right is not None and left != right
                for left, right in ar_pairs
            ):
                return True
        return False


def _critic_settings(
    enabled: Any,
    mode: Any,
    budget_mode: Any,
    handoff_policy: Any = None,
    *,
    max_rounds: Any = None,
    require_candidate_change: Any = None,
    source_isolation: Any = None,
    independent_verification: Any = None,
    review_profile: Any = None,
    review_profile_present: bool = False,
    protocol_version: Any = None,
    protocol_version_present: bool = False,
) -> _CriticSettings:
    if not isinstance(enabled, (bool, str)):
        return _CriticSettings(None)
    try:
        is_enabled = _parse_bool_flag(enabled)
    except ValueError:
        return _CriticSettings(None)
    if not is_enabled:
        return _CriticSettings(False)
    parsed_mode: FreshContextCriticMode | None = None
    parsed_budget: FreshContextCriticBudgetMode | None = None
    parsed_handoff: FreshContextCriticHandoffPolicy | None = None
    parsed_max_rounds: int | None = None
    parsed_req_change: bool | None = None
    parsed_source_iso: CriticSourceIsolation | None = None
    parsed_indep: bool | None = None
    parsed_profile: Literal["legacy_v1", "evidence_v2"] | None = None
    profile_invalid = False
    parsed_proto: str | None = None
    proto_conflict = False
    if isinstance(mode, str) and mode.strip().lower() in {"active", "shadow"}:
        parsed_mode = _parse_critic_mode(mode)
    if isinstance(budget_mode, str) and budget_mode.strip().lower() in {"limited", "shared"}:
        parsed_budget = _parse_critic_budget_mode(budget_mode)
    if (
        isinstance(handoff_policy, str)
        and handoff_policy.strip().lower() in {"blocking_only", "verified_warnings", "always_report"}
    ):
        parsed_handoff = _parse_critic_handoff_policy(handoff_policy)
    if isinstance(max_rounds, (int, str)) and not isinstance(max_rounds, bool):
        try:
            mr = _parse_int_flag(max_rounds, "fresh_context_critic_max_rounds")
            if 1 <= mr <= 2:
                parsed_max_rounds = mr
        except ValueError:
            pass
    if isinstance(require_candidate_change, (bool, str)):
        try:
            parsed_req_change = _parse_bool_flag(require_candidate_change)
        except ValueError:
            pass
    if isinstance(source_isolation, str) and source_isolation.strip().lower() in {"off", "provenance"}:
        parsed_source_iso = _parse_critic_source_isolation(source_isolation)
    if isinstance(independent_verification, (bool, str)):
        try:
            parsed_indep = _parse_bool_flag(independent_verification)
        except ValueError:
            pass

    if parsed_handoff == "always_report":
        if review_profile is None:
            parsed_profile = "legacy_v1"
        elif isinstance(review_profile, str):
            norm_prof = review_profile.strip().lower()
            if not norm_prof:
                parsed_profile = "legacy_v1"
            elif norm_prof == "evidence_v2":
                parsed_profile = "evidence_v2"
            else:
                profile_invalid = True
        else:
            profile_invalid = True

        if protocol_version_present:
            if (
                isinstance(protocol_version, str)
                and protocol_version in ALWAYS_REPORT_SUPPORTED_PROTOCOLS
            ):
                parsed_proto = protocol_version
            else:
                proto_conflict = True
        if parsed_proto == ALWAYS_REPORT_V2_PROTOCOL_VERSION and parsed_profile == "legacy_v1":
            proto_conflict = True
        elif parsed_proto == ALWAYS_REPORT_PROTOCOL_VERSION and parsed_profile == "evidence_v2":
            proto_conflict = True
        elif parsed_proto is None and not protocol_version_present and parsed_profile is not None:
            parsed_proto = (
                ALWAYS_REPORT_V2_PROTOCOL_VERSION
                if parsed_profile == "evidence_v2"
                else ALWAYS_REPORT_PROTOCOL_VERSION
            )
    elif review_profile_present and review_profile is not None:
        # Setting review_profile on non-always_report policy is invalid!
        profile_invalid = True

    return _CriticSettings(
        True,
        parsed_mode,
        parsed_budget,
        parsed_handoff,
        max_rounds=parsed_max_rounds,
        require_candidate_change=parsed_req_change,
        source_isolation=parsed_source_iso,
        independent_verification=parsed_indep,
        review_profile=parsed_profile,
        review_profile_invalid=profile_invalid,
        protocol_version=parsed_proto,
        protocol_conflict=proto_conflict,
    )


def _locked_critic_settings(entry: JSONDict) -> _CriticSettings:
    kwargs = _as_dict(_as_dict(entry.get("agent")).get("kwargs"))
    policy_raw = kwargs.get("fresh_context_critic_handoff_policy", "blocking_only")
    is_ar = isinstance(policy_raw, str) and policy_raw.strip().lower() == "always_report"
    has_profile_key = "fresh_context_critic_review_profile" in kwargs
    raw_profile = kwargs.get("fresh_context_critic_review_profile")
    return _critic_settings(
        kwargs.get("fresh_context_critic", False),
        kwargs.get("fresh_context_critic_mode", HarnessConfig().fresh_context_critic_mode),
        kwargs.get("fresh_context_critic_budget_mode", "limited"),
        policy_raw,
        max_rounds=(
            kwargs.get("fresh_context_critic_max_rounds", 1) if is_ar else None
        ),
        require_candidate_change=(
            kwargs.get("fresh_context_critic_require_candidate_change", True) if is_ar else None
        ),
        source_isolation=(
            kwargs.get("fresh_context_critic_source_isolation", "provenance") if is_ar else None
        ),
        independent_verification=(
            kwargs.get("fresh_context_critic_independent_verification", True) if is_ar else None
        ),
        review_profile=raw_profile if (is_ar or has_profile_key) else None,
        review_profile_present=has_profile_key,
    )


_HEX64_RE_TB = re.compile(r"^[0-9a-fA-F]{64}$")


def _verify_always_report_artifacts(
    agent_dir: Path,
    agent_report: JSONDict,
    agent_manifest: JSONDict,
    *,
    manifest_load_error: str | None = None,
) -> tuple[bool, list[str]]:
    """Verify persisted always_report per-round JSON files, digests, identity, and index consistency (L3)."""
    errors: list[str] = []
    proto_ver = agent_report.get("critic_report_protocol_version")
    if not isinstance(proto_ver, str) or proto_ver not in ALWAYS_REPORT_SUPPORTED_PROTOCOLS:
        errors.append(f"invalid_report_protocol_version:{proto_ver!r}")
        expected_proto = ALWAYS_REPORT_PROTOCOL_VERSION
    else:
        expected_proto = proto_ver
    expected_schema = (
        ALWAYS_REPORT_V2_SCHEMA_VERSION
        if expected_proto == ALWAYS_REPORT_V2_PROTOCOL_VERSION
        else ALWAYS_REPORT_SCHEMA_VERSION
    )
    is_v2_proto = expected_proto == ALWAYS_REPORT_V2_PROTOCOL_VERSION

    # L3: Strictly verify manifest presence, non-emptiness, protocol, session_id, and config_sha256.
    manifest_usable = False
    if manifest_load_error is not None:
        errors.append(f"manifest_{manifest_load_error}")
    elif not isinstance(agent_manifest, dict):
        errors.append("manifest_not_json_object")
    elif len(agent_manifest) == 0:
        errors.append("manifest_empty_object")
    else:
        manifest_usable = True
        manifest_proto = agent_manifest.get("fresh_context_critic_protocol_version")
        if manifest_proto != expected_proto:
            errors.append(f"invalid_manifest_protocol_version:{manifest_proto!r}")
        manifest_ar_opts_chk = _as_dict(agent_manifest.get("fresh_context_critic_always_report_options"))
        manifest_prof = manifest_ar_opts_chk.get("review_profile")
        if is_v2_proto and manifest_prof != "evidence_v2":
            errors.append(f"invalid_manifest_review_profile:{manifest_prof!r}")
        elif not is_v2_proto and manifest_prof is not None:
            errors.append(f"unexpected_v1_manifest_review_profile:{manifest_prof!r}")

    if agent_report.get("critic_report_persistence_ok") is False:
        errors.append("report_persistence_failed")

    raw_files = agent_report.get("critic_report_files")
    expected_rounds = _int_or_zero(agent_report.get("critic_rounds"))
    if not isinstance(raw_files, list):
        if expected_rounds > 0:
            errors.append("missing_critic_report_files")
        raw_files = []
    elif len(raw_files) != expected_rounds:
        errors.append(f"round_report_count_mismatch:{len(raw_files)}!={expected_rounds}")

    # L3: Always-report protocol strictly requires non-empty `session_id` and `config_sha256` on BOTH report & manifest.
    expected_session_id = agent_report.get("session_id")
    expected_config_sha = agent_report.get("config_sha256")
    if "session_id" not in agent_report or expected_session_id is None:
        errors.append("missing_report_session_id")
        expected_session_id = None
    elif not isinstance(expected_session_id, str):
        errors.append("invalid_report_session_id_type")
        expected_session_id = None
    elif not expected_session_id.strip():
        errors.append("missing_report_session_id")
        expected_session_id = None

    if "config_sha256" not in agent_report or expected_config_sha is None:
        errors.append("missing_report_config_sha256")
        expected_config_sha = None
    elif not isinstance(expected_config_sha, str):
        errors.append("invalid_report_config_sha256_type")
        expected_config_sha = None
    elif not expected_config_sha.strip():
        errors.append("missing_report_config_sha256")
        expected_config_sha = None
    elif is_v2_proto and not _HEX64_RE_TB.match(expected_config_sha):
        errors.append("invalid_report_config_sha256_format")

    if manifest_usable:
        manifest_config_sha = agent_manifest.get("config_sha256")
        if "config_sha256" not in agent_manifest or manifest_config_sha is None:
            errors.append("missing_manifest_config_sha256")
        elif not isinstance(manifest_config_sha, str):
            errors.append("invalid_manifest_config_sha256_type")
        elif not manifest_config_sha.strip():
            errors.append("missing_manifest_config_sha256")
        elif is_v2_proto and not _HEX64_RE_TB.match(manifest_config_sha):
            errors.append("invalid_manifest_config_sha256_format")
        elif expected_config_sha is not None and expected_config_sha != manifest_config_sha:
            errors.append("manifest_report_config_sha256_mismatch")

        manifest_session_id = agent_manifest.get("session_id")
        if "session_id" not in agent_manifest or manifest_session_id is None:
            errors.append("missing_manifest_session_id")
        elif not isinstance(manifest_session_id, str):
            errors.append("invalid_manifest_session_id_type")
        elif not manifest_session_id.strip():
            errors.append("blank_manifest_session_id")
        elif expected_session_id is not None and manifest_session_id != expected_session_id:
            errors.append("manifest_report_session_id_mismatch")

    expected_run_id = agent_report.get("run_id") if isinstance(agent_report.get("run_id"), str) else None

    seen_rounds: set[int] = set()
    seen_report_ids: set[str] = set()
    seen_critic_ids: set[str] = set()
    seen_relpaths: set[str] = set()
    verified_by_round: dict[int, JSONDict] = {}

    agent_root = agent_dir.resolve()
    for entry in raw_files:
        if not isinstance(entry, dict):
            errors.append("invalid_report_file_entry")
            continue
        if entry.get("persistence_ok") is not True:
            errors.append(f"round_{entry.get('round')}_persistence_not_ok")
            continue
        entry_round = entry.get("round")
        if not isinstance(entry_round, int) or isinstance(entry_round, bool) or entry_round < 1:
            errors.append(f"invalid_entry_round:{entry_round!r}")
            continue
        if entry_round in seen_rounds:
            errors.append(f"duplicate_round:{entry_round}")
            continue
        seen_rounds.add(entry_round)

        relpath = entry.get("relpath")
        expected_sha = entry.get("sha256")
        if not isinstance(relpath, str) or not relpath or not isinstance(expected_sha, str):
            errors.append(f"round_{entry_round}_missing_relpath_or_sha")
            continue
        if relpath in seen_relpaths:
            errors.append(f"duplicate_relpath:{relpath}")
            continue
        seen_relpaths.add(relpath)

        entry_report_id = entry.get("report_id")
        if not isinstance(entry_report_id, str) or not entry_report_id:
            errors.append(f"round_{entry_round}_missing_report_id")
            continue
        if entry_report_id in seen_report_ids:
            errors.append(f"duplicate_report_id:{entry_report_id}")
            continue
        seen_report_ids.add(entry_report_id)

        candidate_path = agent_root / relpath
        try:
            if candidate_path.is_symlink():
                errors.append(f"symlink_report:{relpath}")
                continue
            resolved = candidate_path.resolve(strict=True)
            resolved.relative_to(agent_root)
        except (OSError, ValueError):
            errors.append(f"missing_report_file:{relpath}")
            continue
        try:
            raw_bytes = resolved.read_bytes()
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            if actual_sha != expected_sha:
                errors.append(f"corrupt_report_sha:{relpath}")
                continue
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            errors.append(f"unreadable_report_json:{relpath}")
            continue
        if not isinstance(parsed, dict) or parsed.get("schema_version") != expected_schema:
            errors.append(f"schema_version_mismatch:{relpath}")
            continue
        if is_v2_proto and "protocol_version" in parsed and parsed.get("protocol_version") != expected_proto:
            errors.append(f"protocol_version_mismatch:{relpath}")
            continue

        identity = parsed.get("identity")
        if not isinstance(identity, dict):
            errors.append(f"missing_identity_block:{relpath}")
            continue
        if identity.get("round") != entry_round:
            errors.append(f"round_identity_mismatch:{relpath}")
            continue
        if identity.get("report_id") != entry_report_id:
            errors.append(f"report_id_identity_mismatch:{relpath}")
            continue
        disk_critic_id = identity.get("critic_id")
        if not isinstance(disk_critic_id, str) or not disk_critic_id:
            errors.append(f"missing_critic_id:{relpath}")
            continue
        if disk_critic_id in seen_critic_ids:
            errors.append(f"duplicate_critic_id:{disk_critic_id}")
            continue
        seen_critic_ids.add(disk_critic_id)
        if "critic_id" in entry and entry.get("critic_id") != disk_critic_id:
            errors.append(f"critic_id_entry_mismatch:{relpath}")
            continue
        disk_session_id = identity.get("session_id")
        if not isinstance(disk_session_id, str) or not disk_session_id.strip():
            errors.append(f"missing_disk_session_id:{relpath}")
            continue
        if expected_session_id is not None and disk_session_id != expected_session_id:
            errors.append(f"session_id_mismatch:{relpath}")
            continue
        disk_config_sha = identity.get("config_sha256")
        if not isinstance(disk_config_sha, str) or not disk_config_sha.strip():
            errors.append(f"missing_disk_config_sha256:{relpath}")
            continue
        if expected_config_sha is not None and disk_config_sha != expected_config_sha:
            errors.append(f"config_sha256_mismatch:{relpath}")
            continue
        if "candidate_sha256" in entry and identity.get("candidate_sha256") != entry.get(
            "candidate_sha256"
        ):
            errors.append(f"candidate_sha256_mismatch:{relpath}")
            continue

        verified_by_round[entry_round] = {
            "round": entry_round,
            "report_id": entry_report_id,
            "critic_id": disk_critic_id,
            "relpath": relpath,
            "sha256": actual_sha,
            "candidate_sha256": identity.get("candidate_sha256"),
        }

    expected_round_set = set(range(1, expected_rounds + 1))
    if seen_rounds != expected_round_set:
        errors.append(
            f"incomplete_round_set:{sorted(seen_rounds)}!={sorted(expected_round_set)}"
        )

    index_rel = agent_report.get("critic_index_relpath")
    index_sha = agent_report.get("critic_index_sha256")
    if isinstance(index_rel, str) and index_rel:
        idx_path = agent_root / index_rel
        try:
            if idx_path.is_symlink():
                errors.append(f"symlink_index:{index_rel}")
            else:
                resolved_idx = idx_path.resolve(strict=True)
                resolved_idx.relative_to(agent_root)
                raw_idx = resolved_idx.read_bytes()
                if not isinstance(index_sha, str) or hashlib.sha256(raw_idx).hexdigest() != index_sha:
                    errors.append("corrupt_index_sha")
                else:
                    idx_obj = json.loads(raw_idx.decode("utf-8"))
                    if (
                        not isinstance(idx_obj, dict)
                        or idx_obj.get("schema_version") != expected_schema
                        or (
                            "protocol_version" in idx_obj
                            and idx_obj.get("protocol_version") != expected_proto
                        )
                    ):
                        errors.append("index_schema_version_mismatch")
                    else:
                        if is_v2_proto:
                            idx_opts = _as_dict(idx_obj.get("options"))
                            if idx_opts.get("review_profile") != "evidence_v2":
                                errors.append("index_review_profile_mismatch")
                            if idx_obj.get("protocol_version") != expected_proto:
                                errors.append("index_protocol_version_mismatch")
                        else:
                            idx_opts = _as_dict(idx_obj.get("options"))
                            if idx_opts.get("review_profile") is not None:
                                errors.append("index_unexpected_v1_review_profile")
                        if is_v2_proto and expected_run_id:
                            idx_run_id = idx_obj.get("run_id")
                            if not isinstance(idx_run_id, str) or idx_run_id != expected_run_id:
                                errors.append("index_run_id_mismatch")
                        idx_session_id = idx_obj.get("session_id")
                        if not isinstance(idx_session_id, str) or not idx_session_id.strip():
                            errors.append("missing_index_session_id")
                        elif expected_session_id is not None and idx_session_id != expected_session_id:
                            errors.append("index_session_id_mismatch")
                        idx_config_sha = idx_obj.get("config_sha256")
                        if not isinstance(idx_config_sha, str) or not idx_config_sha.strip():
                            errors.append("missing_index_config_sha256")
                        elif expected_config_sha is not None and idx_config_sha != expected_config_sha:
                            errors.append("index_config_sha256_mismatch")
                        idx_reports = idx_obj.get("reports")
                        if not isinstance(idx_reports, list) or len(idx_reports) != expected_rounds:
                            errors.append("index_reports_count_mismatch")
                        else:
                            idx_by_round: dict[int, JSONDict] = {}
                            for item in idx_reports:
                                if not isinstance(item, dict) or not isinstance(item.get("round"), int):
                                    errors.append("index_report_entry_invalid")
                                    continue
                                r_key = int(item["round"])
                                if r_key in idx_by_round:
                                    errors.append(f"index_duplicate_round:{r_key}")
                                    continue
                                idx_by_round[r_key] = item
                            for r_key, verified in verified_by_round.items():
                                idx_item = idx_by_round.get(r_key)
                                if idx_item is None:
                                    errors.append(f"index_missing_round:{r_key}")
                                    continue
                                for fld in (
                                    "report_id",
                                    "critic_id",
                                    "relpath",
                                    "sha256",
                                    "candidate_sha256",
                                ):
                                    if idx_item.get(fld) != verified.get(fld):
                                        errors.append(f"index_mismatch_r{r_key}_{fld}")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            errors.append(f"missing_or_unreadable_index:{index_rel}")
    elif expected_rounds > 0:
        errors.append("missing_critic_index")

    return (len(errors) == 0), errors


def merge_harbor_trial(trial_dir: Path) -> JSONDict:
    """Merge Harbor's `<trial_dir>/result.json` with StellarWeaver's `agent/trial-report.json`."""
    trial_path = Path(trial_dir)
    result_path = trial_path / "result.json"
    agent_report_path = trial_path / "agent" / "trial-report.json"
    agent_manifest_path = trial_path / "agent" / "manifest.json"
    trial_lock_path = trial_path / "lock.json"

    result_data = _read_json_dict(result_path)
    agent_report = _read_json_dict(agent_report_path)
    agent_manifest, agent_manifest_load_error = _read_json_object_strict(agent_manifest_path)
    trial_lock = _read_json_dict(trial_lock_path)
    if agent_report and agent_report.get("usage_accounting_version") != 2:
        agent_report = _enrich_legacy_agent_report(
            trial_path / "agent", agent_report, confined_root=trial_path
        )

    ctrf = _parse_ctrf_summary(trial_path)
    fields = (
        _extract_fields_from_lock_entry(trial_lock)
        if trial_lock
        else _extract_fields_from_disk_trial(result_data, agent_manifest)
    )

    verdict, resolved, reward, reward_valid, exception_type = _classify_harbor_verdict(result_data)
    result_present = result_path.is_file()
    report_present = agent_report_path.is_file()
    receipt_status = "present" if result_present and report_present else "partial"
    harness = _as_dict(agent_manifest.get("harness"))
    manifest_ar_opts = _as_dict(agent_manifest.get("fresh_context_critic_always_report_options"))
    report_ar_opts = _as_dict(agent_report.get("critic_always_report_options"))
    manifest_critic = _critic_settings(
        harness.get("fresh_context_critic"),
        harness.get("fresh_context_critic_mode"),
        harness.get("fresh_context_critic_budget_mode"),
        harness.get("fresh_context_critic_handoff_policy"),
        max_rounds=harness.get("fresh_context_critic_max_rounds"),
        require_candidate_change=manifest_ar_opts.get("require_candidate_change"),
        source_isolation=manifest_ar_opts.get("source_isolation"),
        independent_verification=manifest_ar_opts.get("independent_verification"),
        review_profile=manifest_ar_opts.get("review_profile"),
        review_profile_present="review_profile" in manifest_ar_opts,
        protocol_version=agent_manifest.get("fresh_context_critic_protocol_version"),
        protocol_version_present="fresh_context_critic_protocol_version" in agent_manifest,
    )
    report_critic = _critic_settings(
        agent_report.get("critic_enabled"),
        agent_report.get("critic_mode"),
        agent_report.get("critic_budget_mode"),
        agent_report.get("critic_handoff_policy"),
        max_rounds=agent_report.get("critic_max_rounds"),
        require_candidate_change=report_ar_opts.get("require_candidate_change"),
        source_isolation=report_ar_opts.get("source_isolation"),
        independent_verification=report_ar_opts.get("independent_verification"),
        review_profile=report_ar_opts.get("review_profile"),
        review_profile_present="review_profile" in report_ar_opts,
        protocol_version=agent_report.get("critic_report_protocol_version"),
        protocol_version_present="critic_report_protocol_version" in agent_report,
    )
    actual_enabled = (
        report_critic.enabled if report_critic.enabled is not None else manifest_critic.enabled
    )
    actual_mode = (report_critic.mode or manifest_critic.mode) if actual_enabled else None
    actual_budget = (report_critic.budget_mode or manifest_critic.budget_mode) if actual_enabled else None
    actual_handoff = (
        (report_critic.handoff_policy or manifest_critic.handoff_policy) if actual_enabled else None
    )
    actual_max_rounds = (
        (report_critic.max_rounds if report_critic.max_rounds is not None else manifest_critic.max_rounds)
        if actual_enabled
        else None
    )
    actual_req_change = (
        (
            report_critic.require_candidate_change
            if report_critic.require_candidate_change is not None
            else manifest_critic.require_candidate_change
        )
        if actual_enabled
        else None
    )
    actual_source_iso = (
        (report_critic.source_isolation or manifest_critic.source_isolation)
        if actual_enabled
        else None
    )
    actual_indep = (
        (
            report_critic.independent_verification
            if report_critic.independent_verification is not None
            else manifest_critic.independent_verification
        )
        if actual_enabled
        else None
    )
    invalid_budget = actual_enabled is True and (
        ("critic_budget_mode" in agent_report and report_critic.budget_mode is None)
        or ("fresh_context_critic_budget_mode" in harness and manifest_critic.budget_mode is None)
    )
    invalid_handoff = actual_enabled is True and (
        ("critic_handoff_policy" in agent_report and report_critic.handoff_policy is None)
        or (
            "fresh_context_critic_handoff_policy" in harness
            and manifest_critic.handoff_policy is None
        )
    )
    if actual_enabled and actual_budget is None and not invalid_budget:
        # Both artifacts predate the setting, so the only historical mode was limited.
        actual_budget = "limited"
    if actual_enabled and actual_handoff is None and not invalid_handoff:
        # Both artifacts predate the setting, so the only historical policy was blocking_only.
        actual_handoff = "blocking_only"
    actual_review_profile = (
        (
            report_critic.review_profile
            if report_critic.review_profile is not None
            else manifest_critic.review_profile
        )
        if actual_enabled and actual_handoff == "always_report"
        else None
    )
    actual_protocol_version = (
        (
            report_critic.protocol_version
            if report_critic.protocol_version is not None
            else manifest_critic.protocol_version
        )
        if actual_enabled and actual_handoff == "always_report"
        else None
    )
    observed_critic = _CriticSettings(
        actual_enabled,
        actual_mode,
        actual_budget,
        actual_handoff,
        max_rounds=actual_max_rounds,
        require_candidate_change=actual_req_change,
        source_isolation=actual_source_iso,
        independent_verification=actual_indep,
        review_profile=actual_review_profile,
        review_profile_invalid=(
            report_critic.review_profile_invalid or manifest_critic.review_profile_invalid
        ),
        protocol_version=actual_protocol_version,
        protocol_conflict=(
            report_critic.protocol_conflict or manifest_critic.protocol_conflict
        ),
    )
    result_config = _as_dict(result_data.get("config"))
    result_critic = (
        _locked_critic_settings(result_config) if result_config.get("agent") else _CriticSettings(None)
    )
    trial_critic = _locked_critic_settings(trial_lock) if trial_lock else _CriticSettings(None)

    is_always_report_trial = actual_enabled is True and actual_handoff == "always_report"
    ar_artifacts_valid: bool | None = None
    ar_artifact_errors: list[str] = []
    ar_missing_options = False
    if is_always_report_trial:
        ar_artifacts_valid, ar_artifact_errors = _verify_always_report_artifacts(
            trial_path / "agent",
            agent_report,
            agent_manifest,
            manifest_load_error=agent_manifest_load_error,
        )
        if None in (actual_max_rounds, actual_req_change, actual_source_iso, actual_indep):
            ar_missing_options = True
            ar_artifact_errors.append("missing_always_report_options")
            ar_artifacts_valid = False
    config_mismatch = (
        manifest_critic.conflicts_with(report_critic)
        or result_critic.conflicts_with(observed_critic)
        or trial_critic.conflicts_with(observed_critic)
        or result_critic.conflicts_with(trial_critic)
        or observed_critic.review_profile_invalid
        or observed_critic.protocol_conflict
    )
    config_unverified = invalid_budget or invalid_handoff or ar_missing_options
    ar_protocol_valid: bool | None = (
        (bool(ar_artifacts_valid) and not config_mismatch and not config_unverified)
        if is_always_report_trial
        else None
    )
    ar_candidate_verifiable: bool | None = (
        (
            agent_report.get(
                "critic_last_valid_reviewed_candidate_sha256",
                agent_report.get("critic_last_reviewed_candidate_sha256"),
            )
            is not None
            and agent_report.get("critic_final_candidate_reviewed") != "unknown"
        )
        if is_always_report_trial and _int_or_zero(agent_report.get("critic_rounds")) > 0
        else None
    )
    pr_review_sec, pr_review_basis, critic_adm_sec = _compute_disjoint_parent_review_wall_seconds(
        agent_report
    )
    final_change_obj = _as_dict(agent_report.get("critic_final_candidate_change_classification"))
    final_change_cat = (
        str(final_change_obj["category"])
        if isinstance(final_change_obj.get("category"), str) and final_change_obj["category"].strip()
        else None
    )
    merged: JSONDict = {
        **agent_report,
        "post_critic_parent_review_wall_seconds": pr_review_sec,
        "post_critic_parent_review_wall_seconds_basis": pr_review_basis,
        "critic_admission_wall_seconds": critic_adm_sec,
        **(
            {"critic_final_candidate_change_category": final_change_cat}
            if final_change_cat is not None
            else {}
        ),
        "trial_dir": trial_path.name,
        "trial_id": result_data.get("id"),
        "trial_name": result_data.get("trial_name") or trial_path.name,
        "task_name": result_data.get("task_name") or fields.task_name,
        "task_id": result_data.get("task_id"),
        "task_digest": fields.task_digest,
        "task_checksum": result_data.get("task_checksum"),
        "planned_agent": fields.agent_name,
        "planned_model": fields.model_name,
        "verifier_result": result_data.get("verifier_result"),
        "ctrf_summary": ctrf,
        "ctrf_passed": ctrf["passed"] if ctrf is not None else None,
        "ctrf_total": ctrf["total"] if ctrf is not None else None,
        "ctrf_skipped": ctrf["skipped"] if ctrf is not None else None,
        "exception_type": exception_type,
        "exception_info": result_data.get("exception_info"),
        "reward": reward,
        "reward_valid": reward_valid,
        "verdict": verdict,
        "resolved": resolved,
        "harbor_result_present": result_present,
        "agent_report_present": report_present,
        "receipt_status": receipt_status,
        "critic_enabled": actual_enabled,
        "critic_mode": actual_mode,
        "critic_budget_mode": actual_budget,
        "critic_handoff_policy": actual_handoff,
        "critic_requested": result_critic.enabled is True or trial_critic.enabled is True,
        "critic_config_mismatch": config_mismatch,
        "critic_config_unverified": config_unverified,
        **(
            {
                "critic_protocol_valid": ar_protocol_valid,
                "critic_report_artifacts_valid": ar_artifacts_valid,
                "critic_report_artifact_errors": ar_artifact_errors,
                "critic_candidate_verifiable": ar_candidate_verifiable,
            }
            if is_always_report_trial
            else {}
        ),
    }
    if agent_manifest and "code_sha" not in merged:
        merged["code_sha"] = agent_manifest.get("code_sha")
    if "outcome" not in merged:
        agent_res = _as_dict(result_data.get("agent_result"))
        inp = int(agent_res.get("n_input_tokens") or 0)
        out = int(agent_res.get("n_output_tokens") or 0)
        merged["outcome"] = {"input_tokens": inp, "output_tokens": out}
        if "cached_input_tokens" not in merged and isinstance(agent_res.get("n_cache_tokens"), int):
            merged["cached_input_tokens"] = agent_res["n_cache_tokens"]
        if "estimated_cost_usd" not in merged and isinstance(agent_res.get("cost_usd"), (int, float)):
            merged["estimated_cost_usd"] = float(agent_res["cost_usd"])
        if inp > 0 or out > 0:
            merged = _mark_legacy_mixed_unverified(merged)
    return merged


def _build_missing_planned_report(
    *,
    planned_index: int,
    fields: _TrialMatchFields,
    job_pending_trials: int | None,
    critic_plan: _CriticSettings,
) -> JSONDict:
    return {
        "planned": True,
        "planned_index": planned_index,
        "trial_dir": None,
        "trial_id": None,
        "trial_name": None,
        "task_name": fields.task_name,
        "task_id": None,
        "task_digest": fields.task_digest,
        "planned_agent": fields.agent_name,
        "planned_model": fields.model_name,
        "verifier_result": None,
        "ctrf_summary": None,
        "ctrf_passed": None,
        "ctrf_total": None,
        "ctrf_skipped": None,
        "exception_type": None,
        "exception_info": None,
        "reward": None,
        "reward_valid": False,
        "verdict": "unscored",
        "resolved": None,
        "harbor_result_present": False,
        "agent_report_present": False,
        "receipt_status": "missing_receipt",
        "critic_expected": critic_plan.enabled,
        "critic_expected_mode": critic_plan.mode,
        "critic_expected_budget_mode": critic_plan.budget_mode,
        "critic_expected_handoff_policy": critic_plan.handoff_policy,
        "job_pending_trials": job_pending_trials,
        "outcome": {"input_tokens": 0, "output_tokens": 0},
        "usage_accounting_version": 2,
        "usage_accounting_source": "not_executed",
        "completed_model_calls": 0,
        "failed_model_calls": 0,
        "reported_input_tokens": 0,
        "reported_output_tokens": 0,
        "reported_cached_input_tokens": None,
        "reported_estimated_cost_usd": 0.0,
        "input_usage_complete": True,
        "output_usage_complete": True,
        "cache_usage_complete": True,
        "estimated_input_tokens": 0,
        "estimated_output_tokens": 0,
        "failed_estimated_input_tokens": 0,
        "failed_estimated_output_tokens": 0,
        "failed_estimated_cost_usd": 0.0,
        "unknown_input_tokens": 0,
        "unknown_output_tokens": 0,
        "post_compaction_uncached_input_tokens": 0,
        "post_compaction_first_request_count": 0,
        "cached_input_tokens": None,
        "estimated_cost_usd": 0.0,
    }


def _nonneg_float_strict(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval


def _compute_disjoint_parent_review_wall_seconds(
    agent_report: Mapping[str, Any],
) -> tuple[float | None, str, float | None]:
    """Compute disjoint parent-review wall seconds strictly from reconciled round ledgers (P1.3).

    Returns `(review_wall_seconds, basis, admission_wall_seconds)` while leaving legacy
    `post_critic_parent_wall_seconds` completely untouched.
    """
    ledgers = _as_dict(agent_report.get("critic_round_ledgers"))
    legacy_post = _nonneg_float_strict(agent_report.get("post_critic_parent_wall_seconds"))
    r2_attempted = agent_report.get("critic_r2_attempted") is True
    r2_started = agent_report.get("critic_r2_started") is True

    if ledgers:
        # P1.5: Strictly require EXPLICIT True on both reconciliation flags (never trust missing flags!).
        if (
            ledgers.get("reconciliation_ok") is not True
            or ledgers.get("wall_seconds_reconciliation_ok") is not True
        ):
            return None, "unreconciled", None

        if r2_attempted and not r2_started and "declined_admissions" not in ledgers:
            return None, "legacy_skipped_r2_boundary_unknown", None

        report_wall = _nonneg_float_strict(agent_report.get("wall_seconds"))
        ledger_total_wall = _nonneg_float_strict(ledgers.get("total_trial_wall_seconds"))
        outcome_dur_ms = _nonneg_float_strict(_as_dict(agent_report.get("outcome")).get("duration_ms"))
        outcome_wall = round(outcome_dur_ms / 1000.0, 3) if outcome_dur_ms is not None else None
        if (
            report_wall is not None
            and ledger_total_wall is not None
            and abs(report_wall - ledger_total_wall) > 1.5
        ):
            return None, "unreconciled", None
        total_wall = (
            report_wall
            if report_wall is not None
            else (ledger_total_wall if ledger_total_wall is not None else outcome_wall)
        )
        if total_wall is None:
            return None, "unreconciled", None

        # Older ledgers lack these totals. For newer records verify the split
        # against its component windows, even if both stored flags are True.
        accounted = _nonneg_float_strict(ledgers.get("accounted_wall_seconds"))
        if "accounted_wall_seconds" in ledgers or "unattributed_wall_seconds" in ledgers:
            gap = ledgers.get("unattributed_wall_seconds")
            if (
                accounted is None or ledger_total_wall is None
                or isinstance(gap, bool) or not isinstance(gap, (int, float))
                or not -0.5 <= gap <= 5.0
                or abs(accounted + gap - ledger_total_wall) > 0.002
            ):
                return None, "unreconciled", None

        adm_parts: list[float] = []
        r1_adm = _nonneg_float_strict(ledgers.get("r1_admission_wall_seconds"))
        if r1_adm is not None:
            adm_parts.append(r1_adm)
        r2_adm = _nonneg_float_strict(ledgers.get("r2_admission_wall_seconds"))
        if r2_adm is not None and (
            r2_started
            or isinstance(ledgers.get("declined_admissions"), list)
            or r2_adm > 0.0
        ):
            adm_parts.append(r2_adm)
        admission_wall = round(sum(adm_parts), 3) if adm_parts else None

        rounds = ledgers.get("rounds")
        if isinstance(rounds, list) and len(rounds) > 0:
            vals: list[float] = []
            critic_vals: list[float] = []
            seen_round_nums: set[int] = set()
            for rl in rounds:
                if not isinstance(rl, dict):
                    return None, "unreconciled", admission_wall
                r_num = rl.get("round")
                if isinstance(r_num, int) and not isinstance(r_num, bool):
                    if r_num in seen_round_nums:
                        return None, "unreconciled", admission_wall
                    seen_round_nums.add(r_num)
                if "admission_wall_seconds" in rl and rl.get("admission_wall_seconds") is not None:
                    if _nonneg_float_strict(rl.get("admission_wall_seconds")) is None:
                        return None, "unreconciled", admission_wall
                crit_b = _as_dict(rl.get("critic"))
                cw = _nonneg_float_strict(crit_b.get("wall_seconds"))
                if cw is not None:
                    critic_vals.append(cw)
                elif "wall_seconds" in crit_b:
                    return None, "unreconciled", admission_wall
                post_b = _as_dict(rl.get("post_handoff_parent"))
                w = _nonneg_float_strict(post_b.get("wall_seconds"))
                if w is None:
                    return None, "unreconciled", admission_wall
                vals.append(w)

            review_sum = round(sum(vals), 3)
            critic_sum = round(sum(critic_vals), 3)
            adm_sum = admission_wall or 0.0
            pre_b = _as_dict(ledgers.get("pre_critic_parent"))
            pre_wall = _nonneg_float_strict(pre_b.get("wall_seconds")) or 0.0
            if accounted is not None:
                declined = ledgers.get("declined_admissions")
                if (
                    not isinstance(declined, list) or len(critic_vals) != len(rounds)
                    or _nonneg_float_strict(pre_b.get("wall_seconds")) is None
                ):
                    return None, "unreconciled", None
                window_admission = 0.0
                for window in [*rounds, *declined]:
                    seconds = _nonneg_float_strict(_as_dict(window).get("admission_wall_seconds"))
                    if seconds is None:
                        return None, "unreconciled", None
                    window_admission += seconds
                if abs(pre_wall + review_sum + critic_sum + window_admission - accounted) > 0.005:
                    return None, "unreconciled", None
            # P1.5: Cross-check ledger totals against trial total wall_seconds!
            if review_sum > total_wall + 0.5:
                return None, "unreconciled", admission_wall
            if review_sum + critic_sum + adm_sum > total_wall + 1.0:
                return None, "unreconciled", admission_wall
            if pre_wall + review_sum + critic_sum + adm_sum > total_wall + 1.5:
                return None, "unreconciled", admission_wall
            return review_sum, "ledger_disjoint", admission_wall
        return None, "no_handoff", admission_wall

    if legacy_post is not None:
        return None, "legacy_first_handoff_to_end", None
    return None, "unavailable", None


def _task_slug(task_name: str) -> str:
    return task_name.rsplit("/", 1)[-1] if "/" in task_name else task_name


def _strict_locks_equal(
    p_entry: JSONDict,
    p_lock: Any | None,
    d_entry: JSONDict,
    d_lock: Any | None,
) -> bool:
    if p_lock is not None and d_lock is not None:
        return bool(p_lock == d_lock)
    return canonical_json(p_entry) == canonical_json(d_entry)


def _compatible_without_trial_lock(
    planned: _TrialMatchFields,
    actual: _TrialMatchFields,
    *,
    allow_slug: bool = False,
) -> bool:
    if not planned.task_name or not actual.task_name:
        return False
    if allow_slug:
        if _task_slug(planned.task_name) != _task_slug(actual.task_name):
            return False
    elif planned.task_name != actual.task_name:
        return False
    for attr in (
        "task_digest",
        "agent_name",
        "model_name",
        "kwargs_json",
        "env_type",
        "env_force_build",
        "env_delete",
        "verifier_disable",
        "verifier_env_mode",
    ):
        p_val = getattr(planned, attr)
        a_val = getattr(actual, attr)
        if p_val is not None and a_val is not None and p_val != a_val:
            return False
    return True


def _lock_entry_has_identity(entry: JSONDict) -> bool:
    task_obj = entry.get("task")
    if isinstance(task_obj, dict):
        name = task_obj.get("name")
        if isinstance(name, str) and name.strip():
            return True
    top_name = entry.get("task_name")
    return isinstance(top_name, str) and bool(top_name.strip())


def _read_lock_file_strict(
    lock_path: Path,
) -> tuple[Literal["absent", "valid", "corrupt"], list[JSONDict], str | None]:
    if not lock_path.exists():
        return "absent", [], "job root lock.json is missing"
    if not lock_path.is_file():
        return "corrupt", [], "job root lock.json is not a regular file"
    try:
        loaded = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return "corrupt", [], f"invalid JSON in lock.json ({type(exc).__name__})"
    if not isinstance(loaded, dict):
        return "corrupt", [], "lock.json root must be a JSON object"
    trials = loaded.get("trials")
    if not isinstance(trials, list) or len(trials) == 0:
        return "corrupt", [], "lock.json trials list is missing or empty"
    if any(not isinstance(item, dict) or not _lock_entry_has_identity(item) for item in trials):
        return "corrupt", [], "lock.json contains a trial entry without valid task identity"
    return "valid", list(trials), None


def _read_optional_lock_dict(lock_path: Path) -> tuple[bool, bool, JSONDict]:
    """Return (exists, corrupt, payload)."""
    if not lock_path.exists():
        return False, False, {}
    if not lock_path.is_file():
        return True, True, {}
    try:
        loaded = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return True, True, {}
    if not isinstance(loaded, dict):
        return True, True, {}
    return True, False, loaded


def collect_harbor_job_reports(job_dir: Path) -> list[JSONDict]:
    """Discover Harbor trial directories under `job_dir`, strictly anchored to `lock.json`."""
    root = Path(job_dir)
    agent_dir = root / "agent"
    if agent_dir.is_dir() and (
        (root / "result.json").is_file() or (agent_dir / "trial-report.json").is_file()
    ):
        return [
            {
                **merge_harbor_trial(root),
                "lock_status": "absent",
                "lock_reason": "single trial selected; use the Harbor job directory to verify the batch",
                "planned": None,
            }
        ]

    job_result = _read_json_dict(root / "result.json")
    stats = _as_dict(job_result.get("stats"))
    pending_raw = stats.get("n_pending_trials")
    job_pending_trials: int | None = (
        pending_raw if isinstance(pending_raw, int) and not isinstance(pending_raw, bool) else None
    )

    trial_dirs = [
        child
        for child in sorted(root.iterdir())
        if child.is_dir()
        and ((child / "result.json").is_file() or (child / "agent" / "trial-report.json").is_file())
    ]

    lock_status, planned_entries, lock_reason = _read_lock_file_strict(root / "lock.json")
    if lock_status == "corrupt":
        corrupt_reports: list[JSONDict] = []
        for trial_dir in trial_dirs:
            merged = dict(merge_harbor_trial(trial_dir))
            merged["lock_status"] = "corrupt"
            merged["lock_reason"] = lock_reason
            merged["planned"] = None
            merged["receipt_status"] = "lock_unverifiable"
            merged["job_pending_trials"] = job_pending_trials
            corrupt_reports.append(merged)
        if not corrupt_reports:
            corrupt_reports.append(
                {
                    "lock_status": "corrupt",
                    "lock_reason": lock_reason,
                    "planned": None,
                    "planned_index": None,
                    "trial_dir": None,
                    "task_name": None,
                    "verdict": "unscored",
                    "resolved": None,
                    "reward": None,
                    "reward_valid": False,
                    "receipt_status": "lock_unverifiable",
                    "job_pending_trials": job_pending_trials,
                    "outcome": {"input_tokens": 0, "output_tokens": 0},
                }
            )
        return corrupt_reports

    if lock_status == "absent":
        absent_reports: list[JSONDict] = []
        for trial_dir in trial_dirs:
            merged = dict(merge_harbor_trial(trial_dir))
            merged["lock_status"] = "absent"
            merged["lock_reason"] = lock_reason
            merged["planned"] = None
            merged["receipt_status"] = "lock_absent"
            merged["job_pending_trials"] = job_pending_trials
            absent_reports.append(merged)
        if not absent_reports:
            absent_reports.append(
                {
                    "lock_status": "absent",
                    "lock_reason": lock_reason,
                    "planned": None,
                    "planned_index": None,
                    "trial_dir": None,
                    "task_name": None,
                    "verdict": "unscored",
                    "resolved": None,
                    "reward": None,
                    "reward_valid": False,
                    "receipt_status": "lock_absent",
                    "job_pending_trials": job_pending_trials,
                    "outcome": {"input_tokens": 0, "output_tokens": 0},
                }
            )
        return absent_reports

    planned_items = [
        (entry, _harbor_trial_lock(entry), _extract_fields_from_lock_entry(entry))
        for entry in planned_entries
    ]
    disk_items: list[
        tuple[bool, bool, JSONDict, Any | None, _TrialMatchFields, JSONDict]
    ] = []
    for trial_dir in trial_dirs:
        has_lock, lock_corrupt, d_lock_dict = _read_optional_lock_dict(trial_dir / "lock.json")
        d_lock = _harbor_trial_lock(d_lock_dict) if (has_lock and not lock_corrupt) else None
        result_data = _read_json_dict(trial_dir / "result.json")
        agent_manifest = _read_json_dict(trial_dir / "agent" / "manifest.json")
        d_fields = (
            _extract_fields_from_lock_entry(d_lock_dict)
            if (has_lock and not lock_corrupt)
            else _extract_fields_from_disk_trial(result_data, agent_manifest)
        )
        disk_items.append(
            (has_lock, lock_corrupt, d_lock_dict, d_lock, d_fields, merge_harbor_trial(trial_dir))
        )

    matched_disk: list[int | None] = [None] * len(planned_items)
    used_disk: set[int] = set()

    # Pass 1: Strict TrialLock equality when both planned entry and `<trial_dir>/lock.json` exist.
    for p_idx, (p_entry, p_lock, _) in enumerate(planned_items):
        for d_idx, (has_lock, lock_corrupt, d_entry, d_lock, _, _) in enumerate(disk_items):
            if d_idx in used_disk or not has_lock or lock_corrupt:
                continue
            if _strict_locks_equal(p_entry, p_lock, d_entry, d_lock):
                matched_disk[p_idx] = d_idx
                used_disk.add(d_idx)
                break

    # Pass 2: Only when `<trial_dir>/lock.json` is absent: conflict-free & unambiguous fallback.
    for allow_slug in (False, True):
        for d_idx, (has_lock, _, _, _, d_fields, _) in enumerate(disk_items):
            if d_idx in used_disk or has_lock:
                continue
            candidates = [
                p_idx
                for p_idx, (_, _, p_fields) in enumerate(planned_items)
                if matched_disk[p_idx] is None
                and _compatible_without_trial_lock(p_fields, d_fields, allow_slug=allow_slug)
            ]
            if not candidates:
                continue
            distinct_sigs = {canonical_json(planned_items[p_idx][0]) for p_idx in candidates}
            if len(distinct_sigs) == 1:
                chosen = candidates[0]
                matched_disk[chosen] = d_idx
                used_disk.add(d_idx)

    reports: list[JSONDict] = []
    for p_idx, (p_entry, _, p_fields) in enumerate(planned_items):
        critic_plan = _locked_critic_settings(p_entry)
        matched_idx = matched_disk[p_idx]
        if matched_idx is not None:
            report = dict(disk_items[matched_idx][5])
            report["lock_status"] = "valid"
            report["planned"] = True
            report["planned_index"] = p_idx
            report["job_pending_trials"] = job_pending_trials
            report["critic_expected"] = critic_plan.enabled
            report["critic_expected_mode"] = critic_plan.mode
            report["critic_expected_budget_mode"] = critic_plan.budget_mode
            report["critic_expected_handoff_policy"] = critic_plan.handoff_policy
            report_opts = _as_dict(report.get("critic_always_report_options"))
            observed = _critic_settings(
                report.get("critic_enabled"),
                report.get("critic_mode"),
                report.get("critic_budget_mode"),
                report.get("critic_handoff_policy"),
                max_rounds=report.get("critic_max_rounds"),
                require_candidate_change=report_opts.get("require_candidate_change"),
                source_isolation=report_opts.get("source_isolation"),
                independent_verification=report_opts.get("independent_verification"),
                review_profile=report_opts.get("review_profile"),
                review_profile_present="review_profile" in report_opts,
                protocol_version=report.get("critic_report_protocol_version"),
                protocol_version_present="critic_report_protocol_version" in report,
            )
            report["critic_expected_review_profile"] = (
                "evidence_v2" if critic_plan.review_profile == "evidence_v2" else None
            )
            report["critic_config_mismatch"] = (
                report.get("critic_config_mismatch") is True
                or critic_plan.conflicts_with(observed)
                or critic_plan.review_profile_invalid
                or observed.review_profile_invalid
                or observed.protocol_conflict
            )
            missing_config = observed.enabled is None or (
                observed.enabled is True
                and None
                in (
                    critic_plan.mode,
                    observed.mode,
                    critic_plan.budget_mode,
                    observed.budget_mode,
                    critic_plan.handoff_policy,
                    observed.handoff_policy,
                )
            )
            if critic_plan.handoff_policy == "always_report" or observed.handoff_policy == "always_report":
                if None in (
                    observed.max_rounds,
                    observed.require_candidate_change,
                    observed.source_isolation,
                    observed.independent_verification,
                ):
                    missing_config = True
            report["critic_config_unverified"] = (
                report.get("critic_config_unverified") is True
                or (critic_plan.enabled is True and missing_config)
            )
            if (
                critic_plan.handoff_policy == "always_report"
                or observed.handoff_policy == "always_report"
            ):
                if report.get("critic_config_mismatch") or report.get("critic_config_unverified"):
                    report["critic_protocol_valid"] = False
            reports.append(report)
            continue
        missing = _build_missing_planned_report(
            planned_index=p_idx,
            fields=p_fields,
            job_pending_trials=job_pending_trials,
            critic_plan=critic_plan,
        )
        missing["lock_status"] = "valid"
        reports.append(missing)

    for d_idx, (_, _, _, _, _, report) in enumerate(disk_items):
        if d_idx not in used_disk:
            extra = dict(report)
            extra["lock_status"] = "valid"
            extra["planned"] = False
            extra["receipt_status"] = "unplanned"
            extra["job_pending_trials"] = job_pending_trials
            reports.append(extra)
    return reports


def _item_verdict(item: JSONDict) -> Literal["passed", "failed", "timeout", "unscored"]:
    verdict = item.get("verdict")
    if verdict == "passed":
        return "passed"
    if verdict == "failed":
        return "failed"
    if verdict == "timeout":
        return "timeout"
    if verdict == "unscored":
        return "unscored"
    if item.get("resolved") is True:
        return "passed"
    if item.get("resolved") is False:
        return "failed"
    return "unscored"


def _int_or_zero(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _float_or_none(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _is_sentinel_report(item: JSONDict) -> bool:
    return (
        item.get("trial_dir") is None
        and item.get("task_name") is None
        and item.get("receipt_status") in {"lock_unverifiable", "lock_absent"}
    )


def aggregate_trial_reports(reports: Sequence[JSONDict]) -> JSONDict:
    """Aggregate planned Terminal-Bench trials cleanly, excluding `unplanned` receipts from metrics."""
    lock_corrupt = any(item.get("lock_status") == "corrupt" for item in reports)
    lock_absent = (not lock_corrupt) and any(item.get("lock_status") == "absent" for item in reports)
    lock_status: Literal["valid", "absent", "corrupt"] = (
        "corrupt" if lock_corrupt else ("absent" if lock_absent else "valid")
    )
    planned_denominator_verifiable = lock_status == "valid"
    lock_reason = next(
        (str(reason) for item in reports if isinstance(reason := item.get("lock_reason"), str) and reason),
        None,
    )
    planned_reports = [
        item for item in reports if item.get("planned") is not False and not _is_sentinel_report(item)
    ]
    unplanned_reports = [item for item in reports if item.get("planned") is False]

    pending_values = [
        val
        for item in reports
        if type(val := item.get("job_pending_trials")) is int
    ]
    job_pending_trials = pending_values[0] if pending_values else None

    total_planned = len(planned_reports) if planned_denominator_verifiable else None
    counts = {"passed": 0, "failed": 0, "timeout": 0, "unscored": 0}
    missing_receipt = 0
    observed_receipts = 0
    unexpected_prefix_divergences = 0
    for item in planned_reports:
        counts[_item_verdict(item)] += 1
        if item.get("receipt_status") == "missing_receipt":
            missing_receipt += 1
        elif item.get("receipt_status") != "not_started":
            observed_receipts += 1
            unexpected_prefix_divergences += _int_or_zero(item.get("unexpected_prefix_divergences"))

    resolved = counts["passed"]
    resolved_rate: float | None = (
        (round(resolved / total_planned, 4) if total_planned else 0.0)
        if planned_denominator_verifiable and total_planned is not None
        else None
    )
    batch_complete = (
        planned_denominator_verifiable
        and missing_receipt == 0
        and job_pending_trials in {None, 0}
    )

    total_reported_input = 0
    total_reported_output = 0
    total_reported_cached = 0
    reported_cached_trials = 0
    total_reported_cost = 0.0

    total_estimated_input = 0
    total_estimated_output = 0
    total_failed_estimated_input = 0
    total_failed_estimated_output = 0
    total_failed_estimated_cost = 0.0
    total_unknown_input = 0
    total_unknown_output = 0
    total_post_compaction_uncached = 0

    legacy_mixed_trials = 0
    total_legacy_mixed_input = 0
    total_legacy_mixed_output = 0
    total_legacy_mixed_cached = 0
    legacy_cached_complete = True
    total_legacy_mixed_cost = 0.0
    critic_expected_trials = 0
    critic_requested_or_enabled = False
    critic_audited_trials = 0
    critic_audited_clean_trials = 0
    critic_skipped_trials = 0
    critic_cancelled_trials = 0
    raw_critic_not_run_trials = 0
    raw_critic_missing_agent_report_trials = 0
    missing_verifier_results = 0
    invalid_verifier_results = 0
    critic_config_mismatch_trials = 0
    critic_config_unverified_trials = 0
    critic_comparison_invalid_trials = 0
    critic_protocol_invalid_trials = 0
    critic_mutated_trials = 0
    critic_unverified_audit_trials = 0
    critic_cleanup_failed_trials = 0
    always_report_trials: list[JSONDict] = []

    all_input_complete = True
    all_output_complete = True
    all_cache_complete = True
    all_cost_complete = True
    has_executed_verified = False

    for item in planned_reports:
        if item.get("critic_expected") is True:
            critic_expected_trials += 1
        critic_requested_or_enabled |= (
            item.get("critic_requested") is True or item.get("critic_enabled") is True
        )
        reward = _float_or_none(item.get("reward"))
        if item.get("harbor_result_present") is not True:
            missing_verifier_results += 1
        elif item.get("reward_valid") is not True or reward is None or not math.isfinite(reward):
            invalid_verifier_results += 1
        if item.get("critic_config_mismatch") is True:
            critic_config_mismatch_trials += 1
        if item.get("critic_config_unverified") is True:
            critic_config_unverified_trials += 1
        if item.get("critic_protocol_valid") is False:
            critic_protocol_invalid_trials += 1
        if (
            item.get("critic_handoff_policy") == "always_report"
            or item.get("critic_expected_handoff_policy") == "always_report"
        ):
            always_report_trials.append(item)
        has_agent_report = (
            item.get("receipt_status") not in {"missing_receipt", "not_started"}
            and item.get("agent_report_present") is not False
            and item.get("critic_run_state") is not None
        )
        if not has_agent_report:
            raw_critic_missing_agent_report_trials += 1
        else:
            c_state = item.get("critic_run_state")
            if c_state in {"completed", "cancelled", "interrupted"}:
                critic_audited_trials += 1
            elif c_state == "skipped":
                critic_skipped_trials += 1
            elif c_state == "not_run":
                raw_critic_not_run_trials += 1
            if c_state in {"cancelled", "interrupted"}:
                critic_cancelled_trials += 1
            if item.get("critic_audited_cleanly") is True:
                critic_audited_clean_trials += 1
            if item.get("critic_workspace_audit_status") == "mutated":
                critic_mutated_trials += 1
            elif item.get("critic_workspace_audit_status") == "unverified":
                critic_unverified_audit_trials += 1
            if item.get("critic_cleanup_ok") is False:
                critic_cleanup_failed_trials += 1
            if item.get("critic_comparison_valid") is False:
                critic_comparison_invalid_trials += 1
        if item.get("receipt_status") in {"missing_receipt", "not_started"}:
            continue
        is_legacy_mixed = item.get("usage_accounting_source") == "legacy_mixed_unverified" or (
            item.get("usage_accounting_version") != 2
            and item.get("reported_input_tokens") is None
            and "input_usage_complete" not in item
        )
        if is_legacy_mixed:
            legacy_mixed_trials += 1
            all_input_complete = False
            all_output_complete = False
            all_cache_complete = False
            all_cost_complete = False
            outcome = _as_dict(item.get("outcome"))
            leg_in = _int_or_zero(item.get("legacy_mixed_input_tokens", outcome.get("input_tokens")))
            leg_out = _int_or_zero(
                item.get("legacy_mixed_output_tokens", outcome.get("output_tokens"))
            )
            leg_cached = item.get(
                "legacy_mixed_cached_input_tokens", item.get("cached_input_tokens")
            )
            leg_cost = _float_or_none(
                item.get("legacy_mixed_cost_usd", item.get("estimated_cost_usd"))
            )
            total_legacy_mixed_input += leg_in
            total_legacy_mixed_output += leg_out
            if type(leg_cached) is int:
                total_legacy_mixed_cached += leg_cached
            elif leg_in > 0:
                legacy_cached_complete = False
            if leg_cost is not None:
                total_legacy_mixed_cost += leg_cost
            continue

        has_executed_verified = True
        total_reported_input += _int_or_zero(item.get("reported_input_tokens"))
        total_reported_output += _int_or_zero(item.get("reported_output_tokens"))
        if type(rep_cached := item.get("reported_cached_input_tokens")) is int:
            total_reported_cached += rep_cached
            reported_cached_trials += 1

        total_estimated_input += _int_or_zero(item.get("estimated_input_tokens"))
        total_estimated_output += _int_or_zero(item.get("estimated_output_tokens"))
        total_failed_estimated_input += _int_or_zero(item.get("failed_estimated_input_tokens"))
        total_failed_estimated_output += _int_or_zero(item.get("failed_estimated_output_tokens"))
        if (f_cost := _float_or_none(item.get("failed_estimated_cost_usd"))) is not None:
            total_failed_estimated_cost += f_cost
        total_unknown_input += _int_or_zero(item.get("unknown_input_tokens"))
        total_unknown_output += _int_or_zero(item.get("unknown_output_tokens"))
        total_post_compaction_uncached += _int_or_zero(
            item.get("post_compaction_uncached_input_tokens")
        )

        if item.get("input_usage_complete") is False:
            all_input_complete = False
        if item.get("output_usage_complete") is False:
            all_output_complete = False
        if item.get("cache_usage_complete") is False:
            all_cache_complete = False
        if (rep_cost := _float_or_none(item.get("reported_estimated_cost_usd"))) is not None:
            total_reported_cost += rep_cost
        else:
            all_cost_complete = False

    reported_cached_out: int | None = (
        total_reported_cached if (all_cache_complete and reported_cached_trials > 0) else None
    )
    reported_cost_out: float | None = (
        round(total_reported_cost, 4) if (all_cost_complete and has_executed_verified) else (
            0.0 if not has_executed_verified and legacy_mixed_trials == 0 else None
        )
    )
    cache_ratio: float | None = (
        round(total_reported_cached / total_reported_input, 4)
        if all_cache_complete and reported_cached_trials > 0 and total_reported_input > 0
        else None
    )

    # Legacy fallback aliases ONLY when pure legacy unverified archive has 0 v2 reported trials.
    legacy_only = legacy_mixed_trials > 0 and not has_executed_verified
    alias_input = total_legacy_mixed_input if legacy_only else total_reported_input
    alias_output = total_legacy_mixed_output if legacy_only else total_reported_output
    alias_cached: int | None = (
        (total_legacy_mixed_cached if legacy_cached_complete else None)
        if legacy_only
        else reported_cached_out
    )
    alias_cache_ratio = (
        round(alias_cached / alias_input, 4)
        if legacy_only and alias_cached is not None and alias_input > 0
        else cache_ratio
    )
    alias_cost: float | None = (
        round(total_legacy_mixed_cost, 4) if legacy_only else reported_cost_out
    )

    is_critic_batch = (
        critic_expected_trials > 0
        or critic_requested_or_enabled
        or critic_audited_trials > 0
        or critic_skipped_trials > 0
    )
    critic_not_run_trials = raw_critic_not_run_trials if is_critic_batch else 0
    critic_missing_agent_report_trials = (
        raw_critic_missing_agent_report_trials if is_critic_batch else 0
    )
    observed_ar_protocols = sorted(
        {
            str(item.get("critic_report_protocol_version"))
            for item in always_report_trials
            if isinstance(item.get("critic_report_protocol_version"), str)
            and item.get("critic_report_protocol_version")
        }
    )
    mixed_ar_protocols = len(observed_ar_protocols) > 1
    critic_batch_comparison_valid: bool | None
    if not is_critic_batch:
        critic_batch_comparison_valid = None
    else:
        critic_batch_comparison_valid = (
            planned_denominator_verifiable
            and all(item.get("lock_status") == "valid" for item in planned_reports)
            and batch_complete
            and total_planned is not None
            and total_planned > 0
            and critic_expected_trials == total_planned
            and critic_audited_clean_trials == total_planned
            and missing_verifier_results == 0
            and invalid_verifier_results == 0
            and critic_config_mismatch_trials == 0
            and critic_config_unverified_trials == 0
            and critic_comparison_invalid_trials == 0
            and critic_protocol_invalid_trials == 0
            and critic_skipped_trials == 0
            and critic_not_run_trials == 0
            and critic_missing_agent_report_trials == 0
            and not mixed_ar_protocols
        )

    always_report_metrics: JSONDict | None = None
    if always_report_trials:
        inj_num = 0
        inj_den = 0
        skip_budget = 0
        skip_context = 0
        skip_other = 0
        resp_num = 0
        resp_den = 0
        resp_failed = 0
        resp_cancelled = 0
        r2_num = 0
        r2_den = 0
        r2_reasons: dict[str, int] = {}
        cand_num = 0
        cand_den = 0
        cand_unknown = 0
        final_unreviewed = 0

        def _empty_usage_bucket() -> JSONDict:
            return {
                "completed_model_calls": 0,
                "failed_model_calls": 0,
                "tool_calls": 0,
                "reported_input_tokens": 0,
                "reported_cached_input_tokens": 0,
                "reported_cached_complete": True,
                "reported_output_tokens": 0,
                "failed_estimated_input_tokens": 0,
                "failed_estimated_output_tokens": 0,
                "reported_estimated_cost_usd": 0.0,
                "cost_complete": True,
                "wall_seconds": 0.0,
            }

        def _add_bucket(acc: JSONDict, src: JSONDict) -> None:
            acc["completed_model_calls"] += _int_or_zero(src.get("completed_model_calls"))
            acc["failed_model_calls"] += _int_or_zero(src.get("failed_model_calls"))
            acc["tool_calls"] += _int_or_zero(src.get("tool_calls"))
            acc["reported_input_tokens"] += _int_or_zero(src.get("reported_input_tokens"))
            acc["reported_output_tokens"] += _int_or_zero(src.get("reported_output_tokens"))
            acc["failed_estimated_input_tokens"] += _int_or_zero(
                src.get("failed_estimated_input_tokens")
            )
            acc["failed_estimated_output_tokens"] += _int_or_zero(
                src.get("failed_estimated_output_tokens")
            )
            rc = src.get("reported_cached_input_tokens")
            if type(rc) is int:
                acc["reported_cached_input_tokens"] += rc
            elif _int_or_zero(src.get("reported_input_tokens")) > 0:
                acc["reported_cached_complete"] = False
            cost = _float_or_none(src.get("reported_estimated_cost_usd"))
            if cost is not None:
                acc["reported_estimated_cost_usd"] = round(
                    float(acc["reported_estimated_cost_usd"]) + cost, 6
                )
            elif _int_or_zero(src.get("completed_model_calls")) > 0:
                acc["cost_complete"] = False
            ws = _float_or_none(src.get("wall_seconds"))
            if ws is not None:
                acc["wall_seconds"] = round(float(acc["wall_seconds"]) + ws, 3)

        def _finalize_bucket(acc: JSONDict) -> JSONDict:
            return {
                "completed_model_calls": acc["completed_model_calls"],
                "failed_model_calls": acc["failed_model_calls"],
                "tool_calls": acc["tool_calls"],
                "reported_input_tokens": acc["reported_input_tokens"],
                "reported_cached_input_tokens": (
                    acc["reported_cached_input_tokens"]
                    if acc["reported_cached_complete"]
                    else None
                ),
                "reported_output_tokens": acc["reported_output_tokens"],
                "failed_estimated_input_tokens": acc["failed_estimated_input_tokens"],
                "failed_estimated_output_tokens": acc["failed_estimated_output_tokens"],
                "reported_estimated_cost_usd": (
                    round(float(acc["reported_estimated_cost_usd"]), 4)
                    if acc["cost_complete"]
                    else None
                ),
                "wall_seconds": acc["wall_seconds"],
            }

        pre_parent_acc = _empty_usage_bucket()
        r1_critic_acc = _empty_usage_bucket()
        r1_parent_acc = _empty_usage_bucket()
        r2_critic_acc = _empty_usage_bucket()
        r2_parent_acc = _empty_usage_bucket()
        all_reconciled = True
        final_change_categories: dict[str, int] = {}

        for item in always_report_trials:
            deliv = item.get("critic_delivery_rounds")
            if isinstance(deliv, list):
                for dr in deliv:
                    if not isinstance(dr, dict):
                        continue
                    if dr.get("recommended") is True:
                        inj_den += 1
                        if dr.get("injected") is True:
                            inj_num += 1
                            resp_den += 1
                            if dr.get("parent_responded") is True:
                                resp_num += 1
                            elif dr.get("parent_request_failed") is True:
                                resp_failed += 1
                            elif dr.get("parent_cancelled") is True:
                                resp_cancelled += 1
                        else:
                            sr = str(dr.get("skip_reason") or "other")
                            if "context" in sr.lower():
                                skip_context += 1
                            elif "budget" in sr.lower() or "token" in sr.lower() or "wall" in sr.lower():
                                skip_budget += 1
                            else:
                                skip_other += 1

            max_r = _int_or_zero(item.get("critic_max_rounds"))
            r1_dr = (
                next(
                    (
                        dr
                        for dr in deliv
                        if isinstance(dr, dict) and dr.get("round") == 1
                    ),
                    None,
                )
                if isinstance(deliv, list)
                else None
            )
            r1_injected = (
                r1_dr is not None
                and r1_dr.get("recommended") is True
                and r1_dr.get("injected") is True
            )
            # P1.5: R2 trigger-rate denominator uses R1's own validity, NOT trial-wide validity
            # (so an R2 audit failure cannot retroactively remove an already-started R2 from metrics).
            if r1_dr is not None and isinstance(r1_dr.get("comparison_valid"), bool):
                r1_valid = r1_dr["comparison_valid"] is True
            elif isinstance(item.get("critic_r1_comparison_valid"), bool):
                r1_valid = item["critic_r1_comparison_valid"] is True
            else:
                r1_valid = item.get("critic_comparison_valid") is True

            if max_r >= 2 and r1_injected and r1_valid:
                r2_den += 1
                if item.get("critic_r2_started") is True:
                    r2_num += 1
                else:
                    reason = str(item.get("critic_r2_not_started_reason") or "unknown")
                    r2_reasons[reason] = r2_reasons.get(reason, 0) + 1

            r2_changed = item.get("critic_r2_candidate_changed")
            if isinstance(r2_changed, bool):
                cand_den += 1
                if r2_changed:
                    cand_num += 1
            elif item.get("critic_r2_attempted") is True or item.get("critic_final_candidate_reviewed") == "unknown":
                cand_unknown += 1
            if item.get("critic_final_candidate_reviewed") is False:
                final_unreviewed += 1
            fc_cls = _as_dict(item.get("critic_final_candidate_change_classification"))
            fc_cat = fc_cls.get("category") or item.get("critic_final_candidate_change_category")
            if isinstance(fc_cat, str) and fc_cat.strip():
                final_change_categories[fc_cat] = final_change_categories.get(fc_cat, 0) + 1

            ledgers = _as_dict(item.get("critic_round_ledgers"))
            if ledgers:
                if ledgers.get("reconciliation_ok") is False:
                    all_reconciled = False
                _add_bucket(pre_parent_acc, _as_dict(ledgers.get("pre_critic_parent")))
                rounds_list = ledgers.get("rounds")
                if isinstance(rounds_list, list):
                    for rl in rounds_list:
                        if not isinstance(rl, dict):
                            continue
                        rno = rl.get("round")
                        if rno == 1:
                            _add_bucket(r1_critic_acc, _as_dict(rl.get("critic")))
                            _add_bucket(r1_parent_acc, _as_dict(rl.get("post_handoff_parent")))
                        elif rno == 2:
                            _add_bucket(r2_critic_acc, _as_dict(rl.get("critic")))
                            _add_bucket(r2_parent_acc, _as_dict(rl.get("post_handoff_parent")))

        always_report_metrics = {
            "trials": len(always_report_trials),
            "report_injection_rate": {
                "rate": round(inj_num / inj_den, 4) if inj_den > 0 else None,
                "numerator": inj_num,
                "denominator": inj_den,
                "skipped_budget": skip_budget,
                "skipped_context": skip_context,
                "skipped_other": skip_other,
            },
            "parent_response_rate": {
                "rate": round(resp_num / resp_den, 4) if resp_den > 0 else None,
                "numerator": resp_num,
                "denominator": resp_den,
                "failed_requests": resp_failed,
                "cancelled": resp_cancelled,
            },
            "r2_trigger_rate": {
                "rate": round(r2_num / r2_den, 4) if r2_den > 0 else None,
                "numerator": r2_num,
                "denominator": r2_den,
                "not_started_reasons": r2_reasons,
            },
            "candidate_change_rate": {
                "rate": round(cand_num / cand_den, 4) if cand_den > 0 else None,
                "numerator": cand_num,
                "denominator": cand_den,
                "unknown_count": cand_unknown,
                "final_candidate_unreviewed_count": final_unreviewed,
                **(
                    {"final_candidate_change_categories": final_change_categories}
                    if final_change_categories
                    else {}
                ),
            },
            "per_round_usage": {
                "pre_critic_parent": _finalize_bucket(pre_parent_acc),
                "r1_critic": _finalize_bucket(r1_critic_acc),
                "r1_post_handoff_parent": _finalize_bucket(r1_parent_acc),
                "r2_critic": _finalize_bucket(r2_critic_acc),
                "r2_post_handoff_parent": _finalize_bucket(r2_parent_acc),
                "all_trials_reconciled": all_reconciled,
            },
            "adoption_assessment": "unknown",
        }

    disjoint_review_vals: list[float] = []
    legacy_post_vals: list[float] = []
    admission_vals: list[float] = []
    review_basis_counts: dict[str, int] = {}
    for item in planned_reports:
        pr_val = _nonneg_float_strict(item.get("post_critic_parent_review_wall_seconds"))
        pr_basis = item.get("post_critic_parent_review_wall_seconds_basis")
        if pr_basis is None:
            pr_val, pr_basis, adm_val = _compute_disjoint_parent_review_wall_seconds(item)
        else:
            adm_val = _nonneg_float_strict(item.get("critic_admission_wall_seconds"))
        if isinstance(pr_basis, str) and pr_basis:
            review_basis_counts[pr_basis] = review_basis_counts.get(pr_basis, 0) + 1
        if pr_basis == "ledger_disjoint" and pr_val is not None:
            disjoint_review_vals.append(pr_val)
        lp_val = _nonneg_float_strict(item.get("post_critic_parent_wall_seconds"))
        if lp_val is not None:
            legacy_post_vals.append(lp_val)
        if adm_val is not None:
            admission_vals.append(adm_val)

    has_non_disjoint_parent_window = any(
        review_basis_counts.get(k, 0) > 0
        for k in (
            "legacy_first_handoff_to_end",
            "legacy_skipped_r2_boundary_unknown",
            "unreconciled",
        )
    )
    if disjoint_review_vals:
        batch_review_basis = "mixed" if has_non_disjoint_parent_window else "ledger_disjoint"
    elif legacy_post_vals:
        batch_review_basis = "legacy_only"
    else:
        batch_review_basis = "unavailable"

    return {
        "tasks": total_planned,
        "observed_receipts": observed_receipts,
        "batch_complete": batch_complete,
        "planned_denominator_verifiable": planned_denominator_verifiable,
        "lock_status": lock_status,
        "lock_reason": lock_reason,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "timeout": counts["timeout"],
        "unscored": counts["unscored"],
        "missing_receipt": missing_receipt,
        "unplanned": len(unplanned_reports),
        "job_pending_trials": job_pending_trials,
        "resolved": resolved,
        "resolved_rate": resolved_rate,
        "unexpected_prefix_divergences": unexpected_prefix_divergences,
        "input_usage_complete": all_input_complete and has_executed_verified,
        "output_usage_complete": all_output_complete and has_executed_verified,
        "cache_usage_complete": all_cache_complete and reported_cached_trials > 0,
        "total_reported_input_tokens": total_reported_input,
        "total_reported_cached_input_tokens": reported_cached_out,
        "total_reported_output_tokens": total_reported_output,
        "total_reported_estimated_cost_usd": reported_cost_out,
        "total_estimated_input_tokens": total_estimated_input,
        "total_estimated_output_tokens": total_estimated_output,
        "total_failed_estimated_input_tokens": total_failed_estimated_input,
        "total_failed_estimated_output_tokens": total_failed_estimated_output,
        "total_failed_estimated_cost_usd": round(total_failed_estimated_cost, 4),
        "total_unknown_input_tokens": total_unknown_input,
        "total_unknown_output_tokens": total_unknown_output,
        "total_post_compaction_uncached_input_tokens": total_post_compaction_uncached,
        "legacy_mixed_trials": legacy_mixed_trials,
        "total_legacy_mixed_input_tokens": total_legacy_mixed_input,
        "total_legacy_mixed_output_tokens": total_legacy_mixed_output,
        "total_legacy_mixed_cached_input_tokens": (
            total_legacy_mixed_cached if legacy_mixed_trials > 0 and legacy_cached_complete else None
        ),
        "total_legacy_mixed_cost_usd": round(total_legacy_mixed_cost, 4),
        "total_input_tokens": alias_input,
        "total_cached_input_tokens": alias_cached,
        "cache_hit_ratio": alias_cache_ratio,
        "total_output_tokens": alias_output,
        "total_estimated_cost_usd": alias_cost,
        "critic_batch_comparison_valid": critic_batch_comparison_valid,
        "critic_expected_trials": critic_expected_trials,
        "critic_audited_trials": critic_audited_trials,
        "critic_audited_clean_trials": critic_audited_clean_trials,
        "critic_skipped_trials": critic_skipped_trials,
        "critic_cancelled_trials": critic_cancelled_trials,
        "critic_not_run_trials": critic_not_run_trials,
        "critic_missing_agent_report_trials": critic_missing_agent_report_trials,
        "critic_missing_verifier_result_trials": missing_verifier_results if is_critic_batch else 0,
        "critic_invalid_verifier_result_trials": invalid_verifier_results if is_critic_batch else 0,
        "critic_config_mismatch_trials": critic_config_mismatch_trials if is_critic_batch else 0,
        "critic_config_unverified_trials": critic_config_unverified_trials if is_critic_batch else 0,
        "critic_comparison_invalid_trials": critic_comparison_invalid_trials,
        "critic_protocol_invalid_trials": critic_protocol_invalid_trials if is_critic_batch else 0,
        "critic_mutated_trials": critic_mutated_trials,
        "critic_unverified_audit_trials": critic_unverified_audit_trials,
        "critic_cleanup_failed_trials": critic_cleanup_failed_trials,
        "post_critic_parent_wall_seconds": (
            round(sum(legacy_post_vals), 3) if legacy_post_vals else None
        ),
        "post_critic_parent_review_wall_seconds": (
            round(sum(disjoint_review_vals), 3) if disjoint_review_vals else None
        ),
        "post_critic_parent_review_wall_seconds_basis": batch_review_basis,
        "post_critic_parent_review_wall_seconds_covered_trials": len(disjoint_review_vals),
        "post_critic_parent_review_wall_seconds_basis_counts": review_basis_counts,
        "critic_admission_wall_seconds": (
            round(sum(admission_vals), 3) if admission_vals else None
        ),
        "critic_admission_wall_seconds_covered_trials": len(admission_vals),
        **(
            {"critic_always_report_metrics": always_report_metrics}
            if always_report_metrics is not None
            else {}
        ),
    }


def render_markdown_summary(reports: Sequence[JSONDict], *, agg: JSONDict | None = None) -> str:
    """Render a compact Markdown summary table compatible with docs/TB4.1_EVAL.md."""
    summary = agg if agg is not None else aggregate_trial_reports(reports)
    cached_val = summary["total_reported_cached_input_tokens"]
    if (
        cached_val is None
        and summary["legacy_mixed_trials"] > 0
        and summary["total_reported_input_tokens"] == 0
    ):
        cached_val = summary["total_cached_input_tokens"]
    cached_text = str(cached_val) if cached_val is not None else "incomplete"
    ratio_val = summary["cache_hit_ratio"]
    ratio_text = f"{ratio_val * 100:.2f}%" if ratio_val is not None else "incomplete"
    lock_status = summary.get("lock_status", "valid")
    if lock_status == "corrupt":
        denominator_label = "unverifiable (corrupt lock.json)"
        resolved_line = f"{summary['passed']} (unverifiable)"
    elif lock_status == "absent":
        denominator_label = "unverifiable (missing lock.json)"
        resolved_line = f"{summary['passed']} observed (rate unknown; missing lock.json)"
    else:
        denominator_label = "valid"
        resolved_line = (
            f"{summary['passed']} (unverifiable)"
            if summary["resolved_rate"] is None
            else f"{summary['passed']} ({summary['resolved_rate'] * 100:.1f}%)"
        )
    tasks_text = "unknown" if summary["tasks"] is None else str(summary["tasks"])
    observed_text = (
        f"{summary['observed_receipts']} / {summary['tasks']}"
        if summary["tasks"] is not None
        else str(summary["observed_receipts"])
    )
    reported_cost_text = (
        f"${summary['total_reported_estimated_cost_usd']:.4f}"
        if summary["total_reported_estimated_cost_usd"] is not None
        else "incomplete"
    )
    lines = [
        "| Metric | Value |",
        "| --- | --- |",
        f"| Planned Denominator | {denominator_label} |",
    ]
    if summary.get("lock_reason"):
        lines.append(f"| Lock Reason | {summary['lock_reason']} |")
    lines.extend(
        [
            f"| Tasks | {tasks_text} |",
            f"| Observed Receipts | {observed_text} |",
            f"| Batch Complete | {'yes' if summary['batch_complete'] else 'no'} |",
            f"| Resolved (Passed) | {resolved_line} |",
            f"| Failed | {summary['failed']} |",
            f"| Timeout | {summary['timeout']} |",
            f"| Unscored | {summary['unscored']} |",
            f"| Missing Receipt | {summary['missing_receipt']} |",
            f"| Unplanned | {summary['unplanned']} |",
        ]
    )
    if summary["job_pending_trials"] is not None:
        lines.append(f"| Job Pending Trials | {summary['job_pending_trials']} |")
    if summary.get("unexpected_prefix_divergences"):
        lines.append(
            f"| Unexpected Prefix Divergences | {summary['unexpected_prefix_divergences']} |"
        )
    lines.extend(
        [
            f"| Reported Input Tokens | {summary['total_reported_input_tokens']:,} |",
            f"| Cached Input Tokens | {cached_text} |",
            f"| Cache Hit Ratio | {ratio_text} |",
            f"| Reported Output Tokens | {summary['total_reported_output_tokens']:,} |",
            f"| Reported Estimated Cost (USD) | {reported_cost_text} |",
            f"| Failed Estimated Input Tokens | {summary['total_failed_estimated_input_tokens']:,} |",
            f"| Failed Estimated Output Tokens | {summary['total_failed_estimated_output_tokens']:,} |",
            f"| Failed Estimated Cost (USD) | ${summary['total_failed_estimated_cost_usd']:.4f} |",
        ]
    )
    if summary["total_unknown_input_tokens"] > 0:
        lines.append(f"| Unknown Input Tokens | {summary['total_unknown_input_tokens']:,} |")
    if summary["total_unknown_output_tokens"] > 0:
        lines.append(f"| Unknown Output Tokens | {summary['total_unknown_output_tokens']:,} |")
    if summary["legacy_mixed_trials"] > 0:
        lines.append(f"| Legacy Mixed Trials | {summary['legacy_mixed_trials']} |")
        lines.append(
            f"| Legacy Mixed Input Tokens | {summary['total_legacy_mixed_input_tokens']:,} |"
        )
        lines.append(
            f"| Legacy Mixed Output Tokens | {summary['total_legacy_mixed_output_tokens']:,} |"
        )
        lines.append(f"| Legacy Mixed Cost (USD) | ${summary['total_legacy_mixed_cost_usd']:.4f} |")
    if summary["total_post_compaction_uncached_input_tokens"] > 0:
        lines.append(
            f"| Post-Compaction Uncached Input Tokens | {summary['total_post_compaction_uncached_input_tokens']:,} |"
        )
    if summary.get("critic_batch_comparison_valid") is not None:
        lines.append(
            f"| Critic Batch Comparison | valid={summary['critic_batch_comparison_valid']} "
            f"(expected={summary.get('critic_expected_trials', 0)}, "
            f"audited={summary.get('critic_audited_trials', 0)}, "
            f"clean={summary.get('critic_audited_clean_trials', 0)}, "
            f"skipped={summary.get('critic_skipped_trials', 0)}, "
            f"cancelled={summary.get('critic_cancelled_trials', 0)}, "
            f"not_run={summary.get('critic_not_run_trials', 0)}, "
            f"missing_agent_report={summary.get('critic_missing_agent_report_trials', 0)}, "
            f"invalid={summary.get('critic_comparison_invalid_trials', 0)}) |"
        )
        if any(
            summary.get(field)
            for field in (
                "critic_missing_verifier_result_trials",
                "critic_invalid_verifier_result_trials",
                "critic_config_mismatch_trials",
                "critic_config_unverified_trials",
                "critic_protocol_invalid_trials",
            )
        ):
            lines.append(
                "| Critic Comparison Blockers | "
                f"missing_verifier_result={summary.get('critic_missing_verifier_result_trials', 0)}, "
                f"invalid_verifier_result={summary.get('critic_invalid_verifier_result_trials', 0)}, "
                f"config_mismatch={summary.get('critic_config_mismatch_trials', 0)}, "
                f"config_unverified={summary.get('critic_config_unverified_trials', 0)}, "
                f"protocol_invalid={summary.get('critic_protocol_invalid_trials', 0)} |"
            )
        ar_metrics = summary.get("critic_always_report_metrics")
        if isinstance(ar_metrics, dict):
            inj = _as_dict(ar_metrics.get("report_injection_rate"))
            resp = _as_dict(ar_metrics.get("parent_response_rate"))
            r2m = _as_dict(ar_metrics.get("r2_trigger_rate"))
            cand = _as_dict(ar_metrics.get("candidate_change_rate"))
            lines.append(
                "| Always-Report Delivery | "
                f"injected={inj.get('numerator', 0)}/{inj.get('denominator', 0)}, "
                f"parent_responded={resp.get('numerator', 0)}/{resp.get('denominator', 0)}, "
                f"r2_triggered={r2m.get('numerator', 0)}/{r2m.get('denominator', 0)}, "
                f"candidate_changed={cand.get('numerator', 0)}/{cand.get('denominator', 0)} "
                f"(unknown={cand.get('unknown_count', 0)}) |"
            )
    if summary.get("critic_comparison_invalid_trials", 0) > 0:
        lines.append(
            f"| Critic Comparison-Invalid Trials | {summary['critic_comparison_invalid_trials']} "
            f"(mutated={summary.get('critic_mutated_trials', 0)}, "
            f"unverified={summary.get('critic_unverified_audit_trials', 0)}, "
            f"cleanup_failed={summary.get('critic_cleanup_failed_trials', 0)}) |"
        )
    return "\n".join(lines) + "\n"


def summarize_harbor_job(job_dir: Path) -> JSONDict:
    """Collect, aggregate, and render a Harbor job directory from one unified root-lock summary."""
    reports = collect_harbor_job_reports(job_dir)
    summary = aggregate_trial_reports(reports)
    return {
        "job_dir": str(job_dir),
        "lock_status": summary["lock_status"],
        "lock_reason": summary["lock_reason"],
        "planned_denominator_verifiable": summary["planned_denominator_verifiable"],
        "batch_complete": summary["batch_complete"],
        "summary": summary,
        "markdown": render_markdown_summary(reports, agg=summary),
        "trials": reports,
    }


FAST19_RESOURCE_MANIFEST: dict[str, JSONDict] = {
    "terminal-bench/atrx-vep-crispr": {
        "digest": "sha256:81050619444198001d1b40ff2415d4043283433c8d4efd70e8e160af99f57620",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/cad-model": {
        "digest": "sha256:75264fb8e309eda38c1f25c31d8757385caa944a9a44252d7ec59d448f5e7eae",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/cargo-flight-dispatch": {
        "digest": "sha256:a5ee048cbb791bbebc7e71652f26faf4438bf86c9ca2f231a50ba859a7e423ed",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/fin-saccr-rwa": {
        "digest": "sha256:38095e449bc3eccc2bdc0b61c0899f0d6dad547d3705951c054d9d65ba732e74",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/gsea-proteomics": {
        "digest": "sha256:e35f61b7e319fa7eaabaf52636dd2ec0b102bd16e69a13665d1c19d92b7b510e",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/hof-topology-interpenetration": {
        "digest": "sha256:46353b47672f2ac6c7e3cbf66a9cddc78c92d63e6bf4c5ffe1baca67c1c08bd0",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/html-js-filter": {
        "digest": "sha256:7dbe36e64d4fdf1d8206bad74aa3fffefd66a01b3508b983bc8156f09d642ff1",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/mvcc-lsm-compaction": {
        "digest": "sha256:a72c20ba467d6cd8e855ca0cfb00512dc53464ea02d26042e9eb4adc1cb276ce",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/photonic-waveguide-routing": {
        "digest": "sha256:a4801300795de243b36566833ed1f6ea5bbbbeb9645db0c9ed91dde36bb9444c",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/production-planning": {
        "digest": "sha256:7f7237a15a5a8a677a9ddee8d13e5c1576839f3a06202c45f745d1ffada447da",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/react-lead-form": {
        "digest": "sha256:1127f3bf27b4b15441623eb07a28e4f4007f8115f8764e4289d10f1bcd894779",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/satb-audio-transcription": {
        "digest": "sha256:134c71221d0ee432bd8c9235242f4727ca55a1cc960adb34538dd8f07f2e9adc",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/session-window-debug": {
        "digest": "sha256:2f1a6389c24ab58d0ca4765031fe7c8799ba31284f0af9c7fcd203ad652bfa45",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/sound-change-cascade": {
        "digest": "sha256:65d43e3fe13768e8983f31bf7b9d265d1a15c4d6a721e5cff469c39cbebf2367",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/telecom-entity-resolution": {
        "digest": "sha256:fd037ff5d13efd33dceb4f23f621122ff1f1b0dda8fe9d75dfe5e3164a9e7e20",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/vba-userform-port": {
        "digest": "sha256:bb2c3e8769cb334b52b69b0cb0dcf964e10cf13eb1d0c2f15d74e407e62be651",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/vllm-deepseek-streaming": {
        "digest": "sha256:5b64c30e3d43e6b138351df02858d09f795f6af4cc48f80d25113fe46f7c499b",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
    "terminal-bench/vpp-loss-divergence": {
        "digest": "sha256:8c4071ec1b7ff23009b572515d7eb4f10216d3b5c8b9c3c955f9274413b16109",
        "agent_memory_mb": 8192,
        "verifier_memory_mb": 8192,
        "verifier_mode": "separate",
    },
    "terminal-bench/wal-recovery-ordering": {
        "digest": "sha256:79ba48ef2fcf2a9f06243b66ae332eafa93b929a2475a2c6203e71708b41c6e5",
        "agent_memory_mb": 4096,
        "verifier_memory_mb": 4096,
        "verifier_mode": "separate",
    },
}


def _normalize_digest(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower().removeprefix("sha256:")
    return f"sha256:{cleaned}" if cleaned else None


def get_docker_mem_total_bytes() -> int:
    """Query local Docker engine MemTotal in bytes via `docker info`."""
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.MemTotal}}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except OSError as exc:
        raise RuntimeError(f"Docker CLI unavailable: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"docker info failed (exit {proc.returncode}): {detail}")
    raw = proc.stdout.strip()
    try:
        mem_bytes = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Unexpected MemTotal output from docker info: {raw!r}") from exc
    if mem_bytes <= 0:
        raise RuntimeError(f"Docker MemTotal must be positive, got {mem_bytes}")
    return mem_bytes


def _extract_toml_memory_spec(toml_path: Path, *, digest_hex: str) -> JSONDict:
    parsed = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    env_cfg = _as_dict(parsed.get("environment"))
    ver_cfg = _as_dict(parsed.get("verifier"))
    ver_env = _as_dict(ver_cfg.get("environment"))
    ver_mode = str(ver_cfg.get("environment_mode") or "shared")
    agent_mb = env_cfg.get("memory_mb")
    verifier_mb = ver_env.get("memory_mb") if ver_mode == "separate" else agent_mb
    return {
        "status": "verified",
        "source": "local_cache",
        "digest": f"sha256:{digest_hex}",
        "agent_memory_mb": int(agent_mb) if type(agent_mb) is int else None,
        "verifier_memory_mb": int(verifier_mb) if type(verifier_mb) is int else None,
        "verifier_mode": ver_mode,
        "toml_path": str(toml_path),
    }


def resolve_task_memory_spec(
    task_name: str,
    *,
    expected_digest: str | None = None,
    cache_root: Path | None = None,
    manifest: Mapping[str, JSONDict] | None = None,
) -> JSONDict:
    """Resolve Agent & Verifier memory requirements from local Harbor cache or digest-verified manifest."""
    normalized_expected = _normalize_digest(expected_digest)
    cache_base = (
        cache_root
        if cache_root is not None
        else Path.home() / ".cache" / "harbor" / "tasks" / "packages"
    )
    parts = [part for part in task_name.strip().split("/") if part]
    if len(parts) == 2:
        org, slug = parts
        task_cache_dir = cache_base / org / slug
        if task_cache_dir.is_dir():
            if normalized_expected is not None:
                digest_hex = normalized_expected.removeprefix("sha256:")
                candidate = task_cache_dir / digest_hex / "task.toml"
                if candidate.is_file():
                    return _extract_toml_memory_spec(candidate, digest_hex=digest_hex)
            else:
                cached_tomls = sorted(task_cache_dir.glob("*/task.toml"))
                if cached_tomls:
                    latest = cached_tomls[-1]
                    return _extract_toml_memory_spec(latest, digest_hex=latest.parent.name)

    resource_manifest = FAST19_RESOURCE_MANIFEST if manifest is None else manifest
    entry = resource_manifest.get(task_name)
    if entry is not None:
        manifest_digest = _normalize_digest(
            str(entry["digest"]) if entry.get("digest") is not None else None
        )
        if (
            normalized_expected is not None
            and manifest_digest is not None
            and normalized_expected != manifest_digest
        ):
            return {
                "status": "unverified",
                "reason": "digest_mismatch",
                "expected_digest": normalized_expected,
                "manifest_digest": manifest_digest,
                "agent_memory_mb": None,
                "verifier_memory_mb": None,
                "verifier_mode": None,
            }
        agent_mb = entry.get("agent_memory_mb")
        ver_mb = entry.get("verifier_memory_mb")
        return {
            "status": "verified",
            "source": "pinned_manifest",
            "digest": manifest_digest,
            "agent_memory_mb": int(agent_mb) if type(agent_mb) is int else None,
            "verifier_memory_mb": int(ver_mb) if type(ver_mb) is int else None,
            "verifier_mode": str(entry.get("verifier_mode") or "separate"),
        }

    return {
        "status": "unverified",
        "reason": "metadata_unavailable",
        "expected_digest": normalized_expected,
        "agent_memory_mb": None,
        "verifier_memory_mb": None,
        "verifier_mode": None,
    }


def _load_yaml_dict(config_path: Path) -> JSONDict:
    yaml_mod = importlib.import_module("yaml")
    loaded = yaml_mod.safe_load(config_path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _extract_selected_tasks(job_cfg: JSONDict) -> list[tuple[str, str | None]]:
    selected: list[tuple[str, str | None]] = []
    for ds in job_cfg.get("datasets") or []:
        if not isinstance(ds, dict):
            continue
        for raw_name in ds.get("task_names") or []:
            if isinstance(raw_name, str) and raw_name.strip():
                selected.append((raw_name.strip(), None))
    for task_entry in job_cfg.get("tasks") or []:
        if not isinstance(task_entry, dict):
            continue
        name = task_entry.get("name")
        digest_val = task_entry.get("digest")
        if isinstance(name, str) and name.strip():
            selected.append(
                (name.strip(), str(digest_val) if isinstance(digest_val, str) else None)
            )
    return selected


def validate_harbor_job_config(job_cfg: Mapping[str, Any]) -> list[str]:
    """Validate StellarWeaverHarborAgent kwargs locally before creating models or containers."""
    errors: list[str] = []
    agents = job_cfg.get("agents")
    if not isinstance(agents, list):
        return errors
    for idx, entry in enumerate(agents):
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "")
        if "StellarWeaverHarborAgent" not in name:
            continue
        raw_kwargs = entry.get("kwargs")
        if raw_kwargs is None:
            kwargs_dict: dict[str, Any] = {}
        elif isinstance(raw_kwargs, Mapping):
            kwargs_dict = dict(raw_kwargs)
        else:
            errors.append(f"agents[{idx}].kwargs must be a mapping")
            continue
        model_name = entry.get("model_name")
        try:
            StellarWeaverHarborAgent(
                logs_dir=Path("."),
                model_name=str(model_name) if model_name is not None else None,
                **kwargs_dict,
            )
        except Exception as exc:
            errors.append(f"agents[{idx}]: {exc}")
    return errors


def run_docker_memory_preflight(
    config_path: Path,
    *,
    docker_mem_bytes_fn: Callable[[], int] = get_docker_mem_total_bytes,
    cache_root: Path | None = None,
    manifest: Mapping[str, JSONDict] | None = None,
    task_digests: Mapping[str, str] | None = None,
    headroom_warning_mb: int = 1024,
) -> JSONDict:
    """Validate Harbor agent config & Docker VM MemTotal against selected task specs."""
    cfg_path = Path(config_path)
    job_cfg = _load_yaml_dict(cfg_path)
    config_errors = validate_harbor_job_config(job_cfg)
    env_cfg = _as_dict(job_cfg.get("environment"))
    env_type = str(env_cfg.get("type") or "docker")
    n_concurrent = int(job_cfg.get("n_concurrent_trials") or 1)
    selected_tasks = _extract_selected_tasks(job_cfg)

    if config_errors:
        return {
            "ok": False,
            "skipped": False,
            "config_path": str(cfg_path),
            "tasks_checked": len(selected_tasks),
            "docker_reachable": None,
            "docker_mem_bytes": None,
            "docker_mem_gib": None,
            "n_concurrent_trials": n_concurrent,
            "exceeded": [],
            "unverified": [],
            "warnings": [],
            "config_errors": config_errors,
            "error": "; ".join(config_errors),
        }

    if env_type != "docker":
        return {
            "ok": True,
            "skipped": True,
            "reason": f"environment.type={env_type!r} does not use local Docker",
            "config_path": str(cfg_path),
            "tasks_checked": len(selected_tasks),
            "docker_reachable": None,
            "docker_mem_bytes": None,
            "docker_mem_gib": None,
            "n_concurrent_trials": n_concurrent,
            "exceeded": [],
            "unverified": [],
            "warnings": [],
        }

    try:
        docker_mem_bytes = docker_mem_bytes_fn()
    except Exception as exc:
        return {
            "ok": False,
            "skipped": False,
            "config_path": str(cfg_path),
            "tasks_checked": len(selected_tasks),
            "docker_reachable": False,
            "error": str(exc),
            "docker_mem_bytes": None,
            "docker_mem_gib": None,
            "n_concurrent_trials": n_concurrent,
            "exceeded": [],
            "unverified": [],
            "warnings": [],
        }

    available_mb = round(docker_mem_bytes / (1024 * 1024), 1)
    docker_mem_gib = round(docker_mem_bytes / (1024**3), 2)
    exceeded: list[JSONDict] = []
    unverified: list[JSONDict] = []
    warnings: list[str] = []
    max_required_mb = 0

    for task_name, inline_digest in selected_tasks:
        expected_digest = (
            task_digests.get(task_name) if task_digests is not None else inline_digest
        )
        spec = resolve_task_memory_spec(
            task_name,
            expected_digest=expected_digest,
            cache_root=cache_root,
            manifest=manifest,
        )
        if spec.get("status") != "verified":
            unverified.append(
                {
                    "task": task_name,
                    "reason": spec.get("reason", "unknown"),
                }
            )
            continue
        agent_mb = spec.get("agent_memory_mb")
        ver_mb = spec.get("verifier_memory_mb")
        sides: list[str] = []
        side_reqs: list[int] = []
        if type(agent_mb) is int:
            side_reqs.append(agent_mb)
            if agent_mb * 1024 * 1024 > docker_mem_bytes:
                sides.append("agent")
        if type(ver_mb) is int:
            side_reqs.append(ver_mb)
            if ver_mb * 1024 * 1024 > docker_mem_bytes:
                sides.append("verifier")
        task_max_mb = max(side_reqs) if side_reqs else 0
        if task_max_mb > max_required_mb:
            max_required_mb = task_max_mb
        if sides:
            exceeded.append(
                {
                    "task": task_name,
                    "sides": sides,
                    "agent_memory_mb": agent_mb,
                    "verifier_memory_mb": ver_mb,
                    "required_mb": task_max_mb,
                    "available_mb": available_mb,
                    "source": spec.get("source"),
                }
            )

    if not exceeded and max_required_mb > 0:
        headroom_mb = available_mb - max_required_mb
        if headroom_mb < headroom_warning_mb:
            warnings.append(
                f"Low Docker memory headroom: peak container {max_required_mb} MiB vs Docker VM "
                f"{available_mb:.1f} MiB (headroom {headroom_mb:.1f} MiB < {headroom_warning_mb} MiB)."
            )
        if n_concurrent > 1 and n_concurrent * max_required_mb * 1024 * 1024 > docker_mem_bytes:
            warnings.append(
                f"Concurrency warning: n_concurrent_trials={n_concurrent} with {max_required_mb} MiB "
                f"tasks can demand {n_concurrent * max_required_mb} MiB > Docker VM {available_mb:.1f} MiB."
            )

    return {
        "ok": len(exceeded) == 0,
        "skipped": False,
        "config_path": str(cfg_path),
        "tasks_checked": len(selected_tasks),
        "docker_reachable": True,
        "docker_mem_bytes": docker_mem_bytes,
        "docker_mem_gib": docker_mem_gib,
        "docker_mem_mb": available_mb,
        "max_required_mb": max_required_mb,
        "n_concurrent_trials": n_concurrent,
        "exceeded": exceeded,
        "unverified": unverified,
        "warnings": warnings,
    }


def format_preflight_report(report: JSONDict) -> str:
    config_errors = report.get("config_errors") or []
    if config_errors:
        lines = ["PREFLIGHT FAILED: invalid Harbor agent configuration:"]
        for err in config_errors:
            lines.append(f"  - {err}")
        return "\n".join(lines)
    if report.get("skipped"):
        return f"Preflight skipped: {report.get('reason')}"
    if not report.get("docker_reachable"):
        return f"PREFLIGHT FAILED: Docker unreachable ({report.get('error')})"
    lines = [
        (
            f"Docker VM Memory: {report['docker_mem_gib']} GiB "
            f"({report['docker_mem_mb']} MiB) | Tasks checked: {report['tasks_checked']} | "
            f"Peak container spec: {report['max_required_mb']} MiB | "
            f"n_concurrent_trials: {report['n_concurrent_trials']}"
        )
    ]
    exceeded = report.get("exceeded") or []
    if exceeded:
        lines.append(
            f"PREFLIGHT FAILED: {len(exceeded)} task(s) exceed available Docker VM memory:"
        )
        for item in exceeded:
            lines.append(
                f"  - {item['task']} ({', '.join(item['sides'])}): requires {item['required_mb']} MiB > "
                f"Docker {item['available_mb']} MiB [{item['source']}]"
            )
    else:
        lines.append("PREFLIGHT PASSED: every verified task fits inside Docker VM memory.")
    for item in report.get("unverified") or []:
        lines.append(f"WARNING [unverified task metadata]: {item['task']} ({item['reason']})")
    for warn in report.get("warnings") or []:
        lines.append(f"WARNING: {warn}")
    return "\n".join(lines)


def _resolve_harbor_executable(harbor_bin: str | None = None) -> str:
    if harbor_bin:
        return harbor_bin
    sibling = Path(sys.executable).resolve().with_name(
        "harbor.exe" if os.name == "nt" else "harbor"
    )
    if sibling.is_file():
        return str(sibling)
    found = shutil.which("harbor")
    return found or str(sibling)


def launch_harbor_with_preflight(
    config_path: Path,
    *,
    env_file: Path | None = None,
    harbor_bin: str | None = None,
    extra_args: Sequence[str] = (),
    preflight_fn: Callable[[Path], JSONDict] = run_docker_memory_preflight,
    runner_fn: Callable[..., Any] = subprocess.run,
) -> int:
    """Run Docker memory preflight before invoking Harbor; abort with code 2 if preflight fails."""
    report = preflight_fn(Path(config_path))
    print(format_preflight_report(report))
    if not report.get("ok"):
        return 2
    cmd = [_resolve_harbor_executable(harbor_bin), "run", "--config", str(config_path)]
    if env_file is not None:
        cmd.extend(["--env-file", str(env_file)])
    cmd.extend(extra_args)
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    completed = runner_fn(cmd, env=env, check=False)
    return int(getattr(completed, "returncode", 0))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m stellarweaver.evals.terminal_bench",
        description="Terminal-Bench 4.1 Harbor preflight, launcher, and root-lock summarizer.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    pre = sub.add_parser("preflight", help="Check Docker VM memory against selected task specs.")
    pre.add_argument("--config", required=True, type=Path, help="Harbor YAML configuration path.")
    pre.add_argument("--json", action="store_true", help="Emit structured JSON report.")

    run_p = sub.add_parser("run", help="Run Docker memory preflight, then launch Harbor.")
    run_p.add_argument("--config", required=True, type=Path, help="Harbor YAML configuration path.")
    run_p.add_argument("--env-file", type=Path, default=None, help="Optional .env file path.")
    run_p.add_argument("--harbor-bin", default=None, help="Optional path to harbor executable.")
    run_p.add_argument("extra_args", nargs="*", help="Additional arguments passed to harbor run.")

    sum_p = sub.add_parser("summarize", help="Summarize a Harbor job directory.")
    sum_p.add_argument("job_dir", type=Path, help="Harbor job directory containing lock.json / trials.")
    sum_p.add_argument("--json", action="store_true", help="Emit unified JSON summary & trials.")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "preflight":
        report = run_docker_memory_preflight(args.config)
        print(
            json.dumps(report, indent=2, ensure_ascii=False)
            if args.json
            else format_preflight_report(report)
        )
        return 0 if report.get("ok") else 2
    if args.command == "run":
        return launch_harbor_with_preflight(
            args.config,
            env_file=args.env_file,
            harbor_bin=args.harbor_bin,
            extra_args=args.extra_args,
        )
    if args.command == "summarize":
        summary = summarize_harbor_job(args.job_dir)
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(summary["markdown"], end="")
        return 0 if summary["planned_denominator_verifiable"] else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
