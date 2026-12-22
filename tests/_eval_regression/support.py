"""Offline evaluation behavior regression harness, real-entrypoint drivers, wire normalizer, and diffing.

Zero production code is modified by this module. It drives the 5 real evaluation entrypoints
strictly offline:
  - Terminal-Bench 4.1 (`tb41_fast19`, `tb41_shared_shadow`, `tb41_shared_active`) via real
    `StellarWeaverHarborAgent.run(instruction, environment, context)`
  - SWE-bench Lite (`swe_baseline`, `swe_full`) via real `swebench.solve_task(...)` with
    `RunConfiguration.from_manifest()`, real frozen `policy.json`, and `register_fixed_tools()`

It freezes three independent layers:
  1. Effective behavior configuration baselines (`tests/fixtures/eval_regression/*.json`)
  2. Normalized outbound DeepSeek streaming HTTP wire payloads (`tests/fixtures/eval_regression/wire/*.json`)
  3. Exact context compaction outcomes & real-profile compaction thresholds
     (`tests/fixtures/eval_regression/context_compaction.json`)
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import json
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from openai import AsyncOpenAI

from stellarweaver.config import (
    AppConfig,
    ContextConfig,
    ExecutionConfig,
    HarnessConfig,
    LimitsConfig,
)
from stellarweaver.context.manager import ContextManager, estimate_tokens
from stellarweaver.domain import DEFAULT_CONTEXT_WINDOW_TOKENS, JSONDict, Message, ToolCall
from stellarweaver.evals import swebench
from stellarweaver.evals.provenance import canonical_json, digest
from stellarweaver.evals.swebench_pilot import register_fixed_tools
from stellarweaver.policy import WEB_SEARCH_TOOLS
from stellarweaver.providers.fake import FakeModel
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.critic import fresh_context_critic_fingerprints
from stellarweaver.runtime.loop import resolve_completion_evidence_reminder
from stellarweaver.runtime.service import build_agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.terminal import TerminalExecResult

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "eval_regression"
WIRE_FIXTURES_DIR = FIXTURES_DIR / "wire"
CONTEXT_COMPACTION_BASELINE_PATH = FIXTURES_DIR / "context_compaction.json"

EXPECTED_HARBOR_AGENT_NAME = "stellarweaver.evals.terminal_bench:StellarWeaverHarborAgent"

SCENARIO_IDS: tuple[str, ...] = (
    "tb41_fast19",
    "tb41_shared_shadow",
    "tb41_shared_active",
    "swe_baseline",
    "swe_full",
)

SCENARIO_LABELS: dict[str, str] = {
    "tb41_fast19": "TB41 / fast19",
    "tb41_shared_shadow": "TB41 / shared-shadow",
    "tb41_shared_active": "TB41 / shared-active",
    "swe_baseline": "SWE / baseline",
    "swe_full": "SWE / full",
}

HARBOR_YAML_BY_SCENARIO: dict[str, str] = {
    "tb41_fast19": "deploy/harbor-tb41-fast19.yaml",
    "tb41_shared_shadow": "deploy/harbor-tb41-critic-shared-shadow.yaml",
    "tb41_shared_active": "deploy/harbor-tb41-critic-shared-active.yaml",
}

FORBIDDEN_EVAL_TOOLS: frozenset[str] = frozenset(
    {
        "update_plan",
        "load_skill",
        *WEB_SEARCH_TOOLS,
    }
)

FORBIDDEN_DEEPSEEK_WIRE_KEYS: tuple[str, ...] = (
    "provider_extra",
    "extra_content",
    "googleSearch",
    "thinkingConfig",
)

SWE_CANONICAL_MANIFEST: JSONDict = {
    "context_window_tokens": DEFAULT_CONTEXT_WINDOW_TOKENS,
    "model": "deepseek-flash",
    "thinking": "enabled",
    "reasoning_effort": "high",
    "limits": dict(swebench.LIMITS),
}

SWE_CANONICAL_IMAGE = "sha256:" + ("a" * 64)
SWE_CANONICAL_GRADER = f"swebench/sweb.eval.x86_64.fixture@{SWE_CANONICAL_IMAGE}"
SWE_CANONICAL_INSTANCE_ID = "fixture__alpha-1"
SWE_CANONICAL_REPO = "fixture/alpha"
SWE_CANONICAL_BASE_COMMIT = "0" * 40
SWE_CANONICAL_PYTEST_ARGS: tuple[str, ...] = ("-q",)

SWE_CANONICAL_SANDBOX_ARGV: tuple[str, ...] = (
    "python",
    "-I",
    "-B",
    "-c",
    swebench.SANDBOX_PYTEST,
    "-p",
    "no:cacheprovider",
    *SWE_CANONICAL_PYTEST_ARGS,
)
SWE_CANONICAL_VISIBLE_ARGV: tuple[str, ...] = ("pytest", *SWE_CANONICAL_PYTEST_ARGS)

# Explicit classification of ALL non-boolean fields on HarnessConfig so no effective parameter
# can drift silently when a default value changes.
ALWAYS_FROZEN_HARNESS_PARAMS: frozenset[str] = frozenset(
    {
        "profile",
        "repair_controller",
        "max_length_continuations",
        "repeated_failure_soft_threshold",
        "repeated_failure_hard_threshold",
    }
)
CONDITIONAL_HARNESS_PARAM_GROUPS: dict[str, tuple[str, ...]] = {
    "completion_evidence_reminder": ("completion_evidence_reminder_version",),
    "stream_repetition_detection": ("stream_repetition_max_retries",),
    "subagent_exploration": (
        "exploration_max_model_calls",
        "exploration_max_tool_calls",
        "exploration_timeout_seconds",
        "exploration_stall_rounds",
    ),
    "fresh_context_critic": (
        "fresh_context_critic_mode",
        "fresh_context_critic_budget_mode",
        "fresh_context_critic_handoff_policy",
        "fresh_context_critic_max_rounds",
        "fresh_context_critic_stall_rounds",
    ),
    "fresh_context_critic_limited": (
        "fresh_context_critic_max_model_calls",
        "fresh_context_critic_max_tool_calls",
        "fresh_context_critic_timeout_seconds",
        "fresh_context_critic_max_input_tokens_total",
        "fresh_context_critic_max_output_tokens_total",
    ),
    "post_edit_lsp_diagnostics": (
        "post_edit_lsp_timeout_seconds",
        "post_edit_lsp_max_diagnostics",
    ),
    "wall_clock_convergence_reminder": ("wall_clock_convergence_ratio",),
}
KNOWN_NON_BOOL_HARNESS_PARAMS: frozenset[str] = ALWAYS_FROZEN_HARNESS_PARAMS | frozenset(
    param for group in CONDITIONAL_HARNESS_PARAM_GROUPS.values() for param in group
)

BASELINE_META_KEYS: frozenset[str] = frozenset({"baseline_meta"})

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_CRITIC_SCRATCH_RE = re.compile(r"/tmp/\.sw_critic_[0-9a-fA-F]+")
_OP_ID_JSON_RE = re.compile(r'"operation_id":\s*"[0-9a-f]{32}"')
_WALL_REMAINING_JSON_RE = re.compile(r'"wall_seconds_remaining":\s*\d+')
_WALL_ELAPSED_RE = re.compile(r"(wall(?:_seconds)?[:=]\s*)\d+(?:\.\d+)?s\b")
_BUDGET_WALL_RE = re.compile(r"\b\d+/\d+s wall\b")


@contextlib.contextmanager
def offline_litellm_env() -> Iterator[None]:
    """Temporarily prevent Harbor's LiteLLM import from probing GitHub, restoring env cleanly."""
    key = "LITELLM_LOCAL_MODEL_COST_MAP"
    had_key = key in os.environ
    previous = os.environ.get(key)
    if not had_key:
        os.environ[key] = "True"
    try:
        yield
    finally:
        if had_key:
            assert previous is not None
            os.environ[key] = previous
        else:
            os.environ.pop(key, None)


def import_terminal_bench() -> Any:
    """Import `stellarweaver.evals.terminal_bench` under scoped offline LiteLLM env isolation."""
    with offline_litellm_env():
        return importlib.import_module("stellarweaver.evals.terminal_bench")


@dataclass
class DummyHarborContext:
    """Offline stand-in for Harbor's `AgentContext` populated by `StellarWeaverHarborAgent.run()`."""

    n_input_tokens: int | None = None
    n_cache_tokens: int | None = None
    n_output_tokens: int | None = None
    cost_usd: float | None = None
    metadata: dict[str, Any] | None = None


class DeterministicTerminalEnv:
    """Offline stand-in for Harbor's `BaseEnvironment` with deterministic critic snapshot probes."""

    def __init__(
        self,
        outputs: Mapping[str, TerminalExecResult] | None = None,
        *,
        mutate_after_pre_probe: bool = False,
    ) -> None:
        self.outputs = dict(outputs or {})
        self.mutate_after_pre_probe = mutate_after_pre_probe
        self.commands: list[str] = []
        self.cleanup_commands: list[str] = []
        self.pre_probe_count = 0
        self.post_probe_count = 0

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
    ) -> TerminalExecResult:
        del cwd, env, timeout_sec
        if "__SW_CRITIC_SNAPSHOT_JSON__" in command:
            self.pre_probe_count += 1
            payload = json.dumps(
                {
                    "roots": ["/app"],
                    "files": {"/app/main.py": [10, 100, "a" * 64]},
                    "truncated": False,
                    "read_errors": 0,
                    "missing_roots": [],
                }
            )
            return TerminalExecResult(
                stdout=f"[git status --short]\n M main.py\n__SW_CRITIC_SNAPSHOT_JSON__\n{payload}\n",
                return_code=0,
            )
        if "__SW_POST__" in command:
            self.post_probe_count += 1
            digest_char = "b" if self.mutate_after_pre_probe else "a"
            size = 20 if self.mutate_after_pre_probe else 10
            payload = json.dumps(
                {
                    "roots": ["/app"],
                    "files": {"/app/main.py": [size, 100, digest_char * 64]},
                    "truncated": False,
                    "read_errors": 0,
                    "missing_roots": [],
                }
            )
            return TerminalExecResult(stdout=f"{payload}\n", return_code=0)
        if command.startswith("rm -rf /tmp/.sw_critic_"):
            self.cleanup_commands.append(command)
            return TerminalExecResult(stdout="", stderr="", return_code=0)
        self.commands.append(command)
        if command in self.outputs:
            return self.outputs[command]
        for prefix, result in self.outputs.items():
            if command.startswith(prefix):
                return result
        return TerminalExecResult(return_code=0, stdout="ok\n", stderr="")


@dataclass
class RecordingCommandRunner:
    """Authentic offline `CommandRunner` matching `execute_command()` return contract."""

    stdout: str = "1 passed in 0.01s\n"
    stderr: str = ""
    exit_code: int = 0
    calls: list[tuple[list[str], Path]] = field(default_factory=list)

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def __call__(
        self,
        argv: list[str],
        cwd: Path,
        *,
        config: ExecutionConfig | None = None,
        artifacts_dir: Path | None = None,
        timeout_seconds: float | None = None,
    ) -> JSONDict:
        del config, artifacts_dir, timeout_seconds
        self.calls.append((list(argv), cwd))
        status = "ok" if self.exit_code == 0 else "error"
        content = (
            f"exit_code={self.exit_code}; timed_out=False; cancelled=False\n"
            f"stdout:\n{self.stdout}\nstderr:\n{self.stderr}"
        )
        return {
            "status": status,
            "content": content,
            "data": {
                "argv": list(argv),
                "cwd": ".",
                "exit_code": self.exit_code,
                "stdout": self.stdout,
                "stderr": self.stderr,
                "timed_out": False,
                "cancelled": False,
                "output_incomplete": False,
                "backend": "linux_docker",
            },
            "artifact_ids": (),
        }


# ---------------------------------------------------------------------------
# Harbor YAML Loading (Strict Validation + Fallback Parity)
# ---------------------------------------------------------------------------


def _parse_scalar_yaml_value(raw: str) -> Any:
    value = raw.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    lower = value.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in {"null", "~"}:
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if re.fullmatch(r"-?\d+\.\d+", value):
        return float(value)
    return value


def _fallback_parse_harbor_agent(text: str) -> dict[str, Any]:
    """Minimal deterministic fallback parser for single-agent Harbor YAML when PyYAML is absent."""
    lines = text.splitlines()
    in_agents = False
    in_kwargs = False
    agent_count = 0
    agent_name: str | None = None
    model_name: str | None = None
    kwargs: dict[str, Any] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_agents = stripped == "agents:"
            in_kwargs = False
            continue
        if not in_agents:
            continue
        if stripped.startswith("- ") and indent <= 2:
            agent_count += 1
            in_kwargs = False
            after_dash = stripped[2:].strip()
            if after_dash.startswith("name:"):
                _, _, val = after_dash.partition(":")
                parsed = _parse_scalar_yaml_value(val)
                agent_name = str(parsed) if parsed is not None else None
            continue
        if stripped == "kwargs:":
            in_kwargs = True
            continue
        if in_kwargs:
            if indent <= 4:
                in_kwargs = False
            else:
                key, sep, val = stripped.partition(":")
                if sep:
                    kwargs[key.strip()] = _parse_scalar_yaml_value(val)
                continue
        if stripped.startswith("name:") and agent_name is None:
            _, _, val = stripped.partition(":")
            parsed = _parse_scalar_yaml_value(val)
            agent_name = str(parsed) if parsed is not None else None
        elif stripped.startswith("model_name:"):
            _, _, val = stripped.partition(":")
            parsed = _parse_scalar_yaml_value(val)
            model_name = str(parsed) if parsed is not None else None
    if agent_count != 1:
        raise ValueError(f"Expected exactly 1 Harbor agent entry, found {agent_count}")
    if agent_name != EXPECTED_HARBOR_AGENT_NAME:
        raise ValueError(
            f"Unexpected Harbor agent class: {agent_name!r} (expected {EXPECTED_HARBOR_AGENT_NAME!r})"
        )
    return {
        "agent_count": agent_count,
        "agent_name": agent_name,
        "model_name": model_name,
        "kwargs": kwargs,
    }


def load_harbor_agent_spec(yaml_path: Path) -> tuple[str | None, dict[str, Any], str]:
    """Load `(model_name, kwargs, parser_kind)` from a Harbor YAML and validate single agent class."""
    raw = yaml_path.read_text(encoding="utf-8")
    try:
        yaml_mod = importlib.import_module("yaml")
    except ModuleNotFoundError:
        parsed = _fallback_parse_harbor_agent(raw)
        return parsed["model_name"], dict(parsed["kwargs"]), "fallback"
    loaded = yaml_mod.safe_load(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"Harbor YAML must decode to a mapping: {yaml_path}")
    agents = loaded.get("agents")
    if not isinstance(agents, list) or len(agents) != 1 or not isinstance(agents[0], dict):
        raise ValueError(f"Harbor YAML must declare exactly 1 agent entry: {yaml_path}")
    entry = agents[0]
    agent_name = entry.get("name")
    if agent_name != EXPECTED_HARBOR_AGENT_NAME:
        raise ValueError(
            f"Harbor YAML agent class mismatch in {yaml_path}: "
            f"{agent_name!r} != {EXPECTED_HARBOR_AGENT_NAME!r}"
        )
    model_name = entry.get("model_name")
    kwargs = entry.get("kwargs") or {}
    if not isinstance(kwargs, dict):
        raise ValueError(f"Harbor YAML agents[0].kwargs must be a mapping: {yaml_path}")
    return (str(model_name) if model_name is not None else None), dict(kwargs), "pyyaml"


def build_harbor_agent_from_yaml(
    yaml_path: Path,
    logs_dir: Path,
    *,
    provider: Any = None,
    extra_kwargs: Mapping[str, Any] | None = None,
) -> Any:
    """Instantiate a real offline `StellarWeaverHarborAgent` from a repository Harbor YAML."""
    with offline_litellm_env():
        tb = import_terminal_bench()
        model_name, kwargs, _ = load_harbor_agent_spec(yaml_path)
        merged_kwargs = {**kwargs, **(dict(extra_kwargs) if extra_kwargs else {})}
        return tb.StellarWeaverHarborAgent(
            logs_dir=logs_dir,
            model_name=model_name,
            provider=provider,
            **merged_kwargs,
        )


def build_swe_run_configuration(
    profile: str, *, output_dir: Path | None = None, assets_dir: Path | None = None
) -> tuple[argparse.Namespace, swebench.RunConfiguration]:
    """Parse real SWE-bench CLI args and construct `(args, RunConfiguration.from_manifest())`."""
    cli = swebench.parser()
    args = cli.parse_args(
        [
            "run",
            "--harness-profile",
            profile,
            "--live",
            "--assets",
            str(assets_dir or REPO_ROOT),
            "--output",
            str(output_dir or (REPO_ROOT / ".validation" / "offline-regression")),
        ]
    )
    return args, swebench.RunConfiguration.from_manifest(args, dict(SWE_CANONICAL_MANIFEST))


# ---------------------------------------------------------------------------
# Layer 1 — Effective Behavior Configuration Snapshot Extraction (P1.2)
# ---------------------------------------------------------------------------


def active_harness_behavior(
    harness: HarnessConfig,
    *,
    sandbox_commands: bool | None = None,
    adaptive_round_retention: bool | None = None,
    enforce_exploration_caps: bool | None = None,
) -> JSONDict:
    """Project ALL active/effective Harness behavior explicitly (never hide active defaults).

    Default-False Web boolean flags are omitted so future off-by-default Web switches do not cause
    false-positive drift, while every enabled boolean flag and every active numeric/enum parameter
    is unconditionally frozen regardless of whether it matches current `HarnessConfig()` defaults.
    """
    current = harness.model_dump()
    enabled_bools = sorted(
        key for key, value in current.items() if isinstance(value, bool) and value is True
    )
    active_non_bool_keys: set[str] = set(ALWAYS_FROZEN_HARNESS_PARAMS)
    for toggle_name, params in CONDITIONAL_HARNESS_PARAM_GROUPS.items():
        if toggle_name == "fresh_context_critic_limited":
            if (
                current.get("fresh_context_critic") is True
                and current.get("fresh_context_critic_budget_mode") == "limited"
            ):
                active_non_bool_keys.update(params)
        elif current.get(toggle_name) is True:
            active_non_bool_keys.update(params)

    # Any future non-boolean field not in known disabled-feature groups is ALSO frozen so no new
    # unclassified parameter can silently escape detection.
    for key, value in current.items():
        if isinstance(value, bool):
            continue
        if key not in KNOWN_NON_BOOL_HARNESS_PARAMS:
            active_non_bool_keys.add(key)

    non_bool_params: JSONDict = {
        key: current[key] for key in sorted(active_non_bool_keys) if key in current
    }
    result: JSONDict = {
        "enabled_flags": enabled_bools,
        "parameters": non_bool_params,
    }
    if sandbox_commands is not None:
        result["sandbox_commands"] = sandbox_commands
    if adaptive_round_retention is not None:
        result["adaptive_round_retention"] = adaptive_round_retention
    if enforce_exploration_caps is not None:
        result["enforce_exploration_caps"] = enforce_exploration_caps
    return result


def build_scenario_snapshot(scenario_id: str, tmp_path: Path) -> JSONDict:
    """Build the real evaluation Agent for `scenario_id` offline and return its behavior snapshot."""
    if scenario_id not in SCENARIO_IDS:
        raise ValueError(f"Unknown regression scenario: {scenario_id}")

    work = tmp_path / scenario_id / "workspace"
    work.mkdir(parents=True, exist_ok=True)
    (work / "main.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    state_dir = tmp_path / scenario_id / "state"

    if scenario_id in HARBOR_YAML_BY_SCENARIO:
        tb = import_terminal_bench()
        yaml_rel = HARBOR_YAML_BY_SCENARIO[scenario_id]
        yaml_path = REPO_ROOT / yaml_rel
        harbor_agent = build_harbor_agent_from_yaml(
            yaml_path, tmp_path / scenario_id / "harbor_logs", provider=FakeModel([])
        )
        cfg = harbor_agent.config
        env = DeterministicTerminalEnv()
        effective_stream = bool(harbor_agent._stream and cfg.model.supports_streaming)
        with SessionStore(work, data_dir=state_dir) as store:
            agent = tb.build_terminal_agent(
                cfg,
                FakeModel([]),
                store,
                env,
                stream=effective_stream,
                command_boundary="harbor:OfflineRegressionEnv",
            )
            return _extract_agent_snapshot(
                scenario_id=scenario_id,
                entrypoint="harbor",
                source_config=yaml_rel,
                cfg=cfg,
                agent=agent,
                effective_stream=effective_stream,
                sandbox_commands=None,
                adaptive_round_retention=agent.adaptive_round_retention,
                enforce_exploration_caps=None,
            )

    profile = "baseline" if scenario_id == "swe_baseline" else "full"
    _, run_cfg = build_swe_run_configuration(profile)
    cfg = run_cfg.app
    harness = cfg.harness
    argv = SWE_CANONICAL_SANDBOX_ARGV if run_cfg.sandbox_commands else SWE_CANONICAL_VISIBLE_ARGV
    runner = RecordingCommandRunner()
    policy_path = tmp_path / scenario_id / "policy.json"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    swebench.save(
        policy_path,
        {"workspace": str(work), "grants": [{"tool": "run_command", "argv": list(argv), "cwd": "."}]},
    )
    with SessionStore(work, data_dir=state_dir) as store:
        agent = build_agent(
            cfg,
            FakeModel([]),
            store,
            interactive=False,
            policy_file=policy_path,
            command_runner=runner if run_cfg.sandbox_commands else None,
            command_boundary="offline-regression-recipe" if run_cfg.sandbox_commands else None,
            allow_sandbox_development=bool(run_cfg.sandbox_commands and harness.development_tools),
            sandbox_commands=(argv,) if run_cfg.sandbox_commands else None,
            adaptive_round_retention=run_cfg.adaptive_round_retention,
            allow_benchmark_staging=harness.patch_staging,
            enforce_exploration_caps=True,
        )
        register_fixed_tools(
            agent.registry,
            runner,
            {"run_visible_tests": ("Run configured tests in the isolated container.", argv)},
        )
        effective_stream = bool(agent.stream and cfg.model.supports_streaming)
        return _extract_agent_snapshot(
            scenario_id=scenario_id,
            entrypoint="swebench",
            source_config=f"swebench:RunConfiguration.from_manifest(profile={profile})",
            cfg=cfg,
            agent=agent,
            effective_stream=effective_stream,
            sandbox_commands=run_cfg.sandbox_commands,
            adaptive_round_retention=run_cfg.adaptive_round_retention,
            enforce_exploration_caps=True,
        )


def _extract_agent_snapshot(
    *,
    scenario_id: str,
    entrypoint: str,
    source_config: str,
    cfg: AppConfig,
    agent: Any,
    effective_stream: bool,
    sandbox_commands: bool | None,
    adaptive_round_retention: bool | None,
    enforce_exploration_caps: bool | None,
) -> JSONDict:
    schemas = agent.registry.schemas()
    tool_names = [schema["function"]["name"] for schema in schemas]
    reminder_version, reminder_text = resolve_completion_evidence_reminder(agent.harness_config)
    critic_enabled = bool(agent.harness_config.fresh_context_critic)
    critic_fp = fresh_context_critic_fingerprints() if critic_enabled else None
    critic_limited_caps: JSONDict | None = None
    if critic_enabled and agent.harness_config.fresh_context_critic_budget_mode == "limited":
        critic_limited_caps = {
            "max_model_calls": agent.harness_config.fresh_context_critic_max_model_calls,
            "max_tool_calls": agent.harness_config.fresh_context_critic_max_tool_calls,
            "timeout_seconds": agent.harness_config.fresh_context_critic_timeout_seconds,
            "max_input_tokens_total": agent.harness_config.fresh_context_critic_max_input_tokens_total,
            "max_output_tokens_total": agent.harness_config.fresh_context_critic_max_output_tokens_total,
        }

    return {
        "schema_version": 2,
        "scenario": scenario_id,
        "entrypoint": entrypoint,
        "source_config": source_config,
        "model": {
            "provider": cfg.model.provider,
            "model": cfg.model.model,
            "thinking": cfg.model.thinking,
            "reasoning_effort": cfg.model.reasoning_effort,
            "context_window_tokens": cfg.model.context_window_tokens,
            "max_output_tokens": cfg.model.max_output_tokens,
            "request_timeout_seconds": cfg.model.request_timeout_seconds,
            "supports_streaming": cfg.model.supports_streaming,
            "effective_stream": effective_stream,
            "supports_tools": cfg.model.supports_tools,
        },
        "policy": {
            "preset": cfg.policy.preset,
        },
        "execution": cfg.execution.model_dump(),
        "tools": {
            "names": tool_names,
            "count": len(tool_names),
            "schema_sha256": digest(canonical_json(schemas)),
        },
        "prompts": {
            "system_prompt_sha256": digest(agent.system_prompt.encode("utf-8")),
            "preamble_tokens_estimated": estimate_tokens(
                {"system": agent.system_prompt, "tools": schemas}
            ),
            "completion_evidence_reminder_version": reminder_version,
            "completion_evidence_reminder_sha256": (
                digest(reminder_text.encode("utf-8")) if reminder_text is not None else None
            ),
        },
        "context": {
            **cfg.context.model_dump(),
            "adaptive_round_retention": agent.adaptive_round_retention,
            "smart_tool_truncation": agent._context.smart_tool_truncation,
            "protect_fresh_tool_output": agent._context.protect_fresh_tool_output,
            "calibrated_context_budget": agent.harness_config.calibrated_context_budget,
            "sticky_context_checkpoint": agent.harness_config.sticky_context_checkpoint,
        },
        "limits": cfg.limits.model_dump(),
        "retry": cfg.retry.model_dump(),
        "harness_active": active_harness_behavior(
            agent.harness_config,
            sandbox_commands=sandbox_commands,
            adaptive_round_retention=adaptive_round_retention,
            enforce_exploration_caps=enforce_exploration_caps,
        ),
        "critic": {
            "enabled": critic_enabled,
            "mode": agent.harness_config.fresh_context_critic_mode,
            "budget_mode": agent.harness_config.fresh_context_critic_budget_mode,
            "handoff_policy": agent.harness_config.fresh_context_critic_handoff_policy,
            "max_rounds": agent.harness_config.fresh_context_critic_max_rounds,
            "stall_rounds": (
                agent.harness_config.fresh_context_critic_stall_rounds if critic_enabled else None
            ),
            "limited_caps": critic_limited_caps,
            "fingerprints": critic_fp,
        },
        "isolation": {
            "steering_attached": agent.steering is not None,
            "lsp_attached": agent.registry.lsp_diagnostics is not None,
            "web_search_enabled": agent._enable_web_search,
            "task_plan_tool": agent.harness_config.task_plan_tool,
            "post_edit_lsp_diagnostics": agent.harness_config.post_edit_lsp_diagnostics,
            "requirement_completion_gate": agent.harness_config.requirement_completion_gate,
            "forbidden_tools_present": sorted(set(tool_names) & FORBIDDEN_EVAL_TOOLS),
        },
    }


# ---------------------------------------------------------------------------
# Real Evaluation Entrypoint Offline Drivers (P0.1 & P0.2)
# ---------------------------------------------------------------------------


@dataclass
class HarborOfflineRunResult:
    report: JSONDict
    manifest: JSONDict
    context: DummyHarborContext
    captured_requests: list[JSONDict]
    events: list[Any]
    env: DeterministicTerminalEnv
    logs_dir: Path


async def run_harbor_trial_offline(
    tmp_path: Path,
    *,
    scenario_id: str,
    instruction: str,
    sse_queue: Sequence[httpx.Response],
    env_outputs: Mapping[str, TerminalExecResult] | None = None,
    mutate_workspace: bool = False,
    extra_harbor_kwargs: Mapping[str, Any] | None = None,
    config_updater: Any = None,
) -> HarborOfflineRunResult:
    """Execute a REAL `StellarWeaverHarborAgent.run()` offline against an HTTP SSE mock."""
    yaml_path = REPO_ROOT / HARBOR_YAML_BY_SCENARIO[scenario_id]
    logs_dir = tmp_path / f"{scenario_id}_logs"
    # First parse config so OpenAICompatibleChatProvider uses the exact YAML-resolved ModelConfig.
    probe_agent = build_harbor_agent_from_yaml(
        yaml_path, logs_dir, extra_kwargs=extra_harbor_kwargs
    )
    cfg = probe_agent.config
    if config_updater is not None:
        cfg = config_updater(cfg)

    captured_requests: list[JSONDict] = []
    queue = list(sse_queue)

    def handle(request: httpx.Request) -> httpx.Response:
        captured_requests.append(json.loads(request.content))
        assert queue, f"Unexpected extra model HTTP request #{len(captured_requests)}"
        return queue.pop(0)

    env = DeterministicTerminalEnv(env_outputs, mutate_after_pre_probe=mutate_workspace)
    ctx = DummyHarborContext()

    async with AsyncOpenAI(
        api_key="deepseek-offline-fixture",
        base_url=cfg.model.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        provider = OpenAICompatibleChatProvider(cfg.model, "deepseek-offline-fixture", client=client)
        harbor_agent = build_harbor_agent_from_yaml(
            yaml_path, logs_dir, provider=provider, extra_kwargs=extra_harbor_kwargs
        )
        if config_updater is not None:
            harbor_agent.config = config_updater(harbor_agent.config)
        with offline_litellm_env():
            report = await harbor_agent.run(instruction, env, ctx)

    assert not queue, f"Unused mock SSE responses remaining: {len(queue)}"
    manifest_path = logs_dir / "manifest.json"
    assert manifest_path.is_file(), f"Harbor manifest.json was not persisted: {manifest_path}"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # P1-A: Verify trial-report.json was actually persisted on disk and matches return value.
    report_path = logs_dir / "trial-report.json"
    assert report_path.is_file(), f"Harbor trial-report.json was not persisted: {report_path}"
    persisted_report = json.loads(report_path.read_text(encoding="utf-8"))
    expected_report = json.loads(json.dumps(report))
    assert persisted_report == expected_report, (
        "Persisted trial-report.json diverged from Harbor.run() return value"
    )
    assert persisted_report["session_id"] == manifest["session_id"]
    assert persisted_report["config_sha256"] == manifest["config_sha256"]
    for required_key in (
        "outcome",
        "completed_model_calls",
        "reported_input_tokens",
        "reported_output_tokens",
        "estimated_input_tokens",
        "estimated_output_tokens",
        "critic_run_state",
        "critic_model_calls",
        "critic_tool_calls",
        "critic_reported_input_tokens",
        "critic_reported_output_tokens",
    ):
        assert required_key in persisted_report, f"trial-report.json missing key {required_key!r}"

    session_dir = logs_dir / "sw"
    with SessionStore.open(persisted_report["session_id"], data_dir=session_dir) as store:
        events = store.load_events()
    return HarborOfflineRunResult(
        report=persisted_report,
        manifest=manifest,
        context=ctx,
        captured_requests=captured_requests,
        events=events,
        env=env,
        logs_dir=logs_dir,
    )


@dataclass
class SweOfflineRunResult:
    report: JSONDict
    captured_requests: list[JSONDict]
    events: list[Any]
    runner: RecordingCommandRunner
    workspace: Path
    attempt_dir: Path
    policy_grants: list[JSONDict]


async def run_swebench_solve_task_offline(
    tmp_path: Path,
    *,
    profile: str,
    sse_queue: Sequence[httpx.Response],
    repo_files: Mapping[str, str] | None = None,
    problem_statement: str = "Inspect mod.py and run visible tests.",
    runner: RecordingCommandRunner | None = None,
) -> SweOfflineRunResult:
    """Execute REAL `swebench.solve_task()` offline with frozen policy.json & SSE HTTP mock."""
    root = tmp_path / f"swe_{profile}"
    case_dir = root / "cases" / SWE_CANONICAL_INSTANCE_ID
    attempt_dir = case_dir / "attempt-1"
    assets_dir = root / "assets"
    case_dir.mkdir(parents=True, exist_ok=True)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    task = swebench.Task(
        instance_id=SWE_CANONICAL_INSTANCE_ID,
        repo=SWE_CANONICAL_REPO,
        base_commit=SWE_CANONICAL_BASE_COMMIT,
        problem_statement=problem_statement,
    )
    recipe = swebench.Recipe(
        image=SWE_CANONICAL_IMAGE,
        pytest_args=list(SWE_CANONICAL_PYTEST_ARGS),
        grader_image=SWE_CANONICAL_GRADER,
    )
    swebench.save(case_dir / "task.json", task.model_dump())
    swebench.save(case_dir / "recipe.json", recipe.model_dump())

    args, run_cfg = build_swe_run_configuration(profile, output_dir=root, assets_dir=assets_dir)
    config_sha256 = swebench.run_config_sha256(run_cfg.settings())

    # The frozen SWE repo-map and tool evidence hashes include the original CRLF bytes.
    files = dict(repo_files or {"mod.py": "VALUE = 1\r\n"})
    cmd_runner = runner or RecordingCommandRunner()
    captured_requests: list[JSONDict] = []
    queue = list(sse_queue)

    def handle(request: httpx.Request) -> httpx.Response:
        captured_requests.append(json.loads(request.content))
        assert queue, f"Unexpected extra model HTTP request #{len(captured_requests)}"
        return queue.pop(0)

    def fake_git_base(t: Any, a: Path, destination: Path) -> None:
        del t, a
        destination.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))

    def fake_git(ws: Path, *git_args: str) -> bytes:
        del ws, git_args
        return b""

    def fake_docker_runner(*_args: Any, **_kwargs: Any) -> RecordingCommandRunner:
        return cmd_runner

    def fake_visible_runner(*_args: Any, **_kwargs: Any) -> RecordingCommandRunner:
        return cmd_runner

    orig_local_image = swebench.local_image
    orig_git_base = swebench.git_base
    orig_git = swebench.git
    orig_docker_runner = swebench.DockerRunner
    orig_visible_runner = swebench.visible_runner
    orig_build_provider = swebench.build_provider

    async with AsyncOpenAI(
        api_key="deepseek-offline-fixture",
        base_url=run_cfg.app.model.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:

        def fake_build_provider(
            config: AppConfig,
            workspace: Path,
            provider_name: str,
            script: Any,
            env_file: Any,
            *,
            stream: bool = True,
        ) -> OpenAICompatibleChatProvider:
            del workspace, script, env_file
            assert provider_name == "deepseek"
            assert stream is True
            return OpenAICompatibleChatProvider(
                config.model, "deepseek-offline-fixture", client=client
            )

        swebench.local_image = lambda _image: None  # type: ignore[assignment]
        swebench.git_base = fake_git_base  # type: ignore[assignment]
        swebench.git = fake_git  # type: ignore[assignment]
        swebench.DockerRunner = fake_docker_runner  # type: ignore[assignment,misc]
        swebench.visible_runner = fake_visible_runner  # type: ignore[assignment]
        swebench.build_provider = fake_build_provider  # type: ignore[assignment]
        try:
            await swebench.solve_task(case_dir, attempt_dir, args, run_cfg, config_sha256)
        finally:
            swebench.local_image = orig_local_image
            swebench.git_base = orig_git_base
            swebench.git = orig_git
            swebench.DockerRunner = orig_docker_runner
            swebench.visible_runner = orig_visible_runner
            swebench.build_provider = orig_build_provider

    assert not queue, f"Unused mock SSE responses remaining: {len(queue)}"
    report = json.loads((attempt_dir / "agent-report.json").read_text(encoding="utf-8"))
    policy_doc = json.loads((attempt_dir / "policy.json").read_text(encoding="utf-8"))
    workspace = attempt_dir / "checkout"
    with SessionStore.open(report["session_id"], data_dir=attempt_dir / "state") as store:
        events = store.load_events()
    return SweOfflineRunResult(
        report=report,
        captured_requests=captured_requests,
        events=events,
        runner=cmd_runner,
        workspace=workspace,
        attempt_dir=attempt_dir,
        policy_grants=list(policy_doc.get("grants", [])),
    )


# ---------------------------------------------------------------------------
# Layer 2 — DeepSeek Wire Normalization & Canonical Frozen Scenarios (P0.3)
# ---------------------------------------------------------------------------


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_dynamic_text(text: str, *, workspace_paths: Sequence[Path] = ()) -> str:
    result = text
    for path in workspace_paths:
        raw = str(path)
        posix = path.as_posix()
        resolved = str(path.resolve())
        resolved_posix = path.resolve().as_posix()
        for variant in dict.fromkeys((resolved, resolved_posix, raw, posix)):
            if variant:
                result = result.replace(variant, "<WORKSPACE>")
    result = _CRITIC_SCRATCH_RE.sub("/tmp/.sw_critic_<SCRATCH_ID>", result)
    result = _OP_ID_JSON_RE.sub('"operation_id": "<OP_ID>"', result)
    result = _WALL_REMAINING_JSON_RE.sub('"wall_seconds_remaining": "<WALL_REMAINING>"', result)
    result = _UUID_RE.sub("<UUID>", result)
    result = _WALL_ELAPSED_RE.sub(r"\1<WALL_S>s", result)
    result = _BUDGET_WALL_RE.sub("<WALL_S> wall", result)
    return result


def _normalize_tool_content(content: str, *, workspace_paths: Sequence[Path] = ()) -> Any:
    """Normalize only strictly dynamic fields (`operation_id`, `duration_ms`, temp paths) in tool JSON."""
    try:
        parsed = json.loads(content)
    except ValueError:
        return _normalize_dynamic_text(content, workspace_paths=workspace_paths)
    if not isinstance(parsed, dict):
        return parsed

    def _clean(value: Any, key_name: str = "") -> Any:
        if key_name == "operation_id" and isinstance(value, str):
            return "<OP_ID>"
        if key_name == "duration_ms" and isinstance(value, (int, float)):
            return "<DURATION_MS>"
        if isinstance(value, str):
            return _normalize_dynamic_text(value, workspace_paths=workspace_paths)
        if isinstance(value, dict):
            return {k: _clean(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [_clean(item) for item in value]
        return value

    return _clean(parsed)


def _normalize_json_value(value: Any, *, workspace_paths: Sequence[Path] = ()) -> Any:
    """Recursively preserve exact keys and types while normalizing only dynamic substrings."""
    if isinstance(value, str):
        return _normalize_dynamic_text(value, workspace_paths=workspace_paths)
    if isinstance(value, dict):
        return {
            key: _normalize_json_value(val, workspace_paths=workspace_paths)
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [_normalize_json_value(item, workspace_paths=workspace_paths) for item in value]
    return value


def normalize_wire_requests(
    captured_requests: Sequence[JSONDict],
    *,
    workspace_paths: Sequence[Path] = (),
) -> list[JSONDict]:
    """Produce a deterministic, cross-version-diffable representation of outbound DeepSeek HTTP requests.

    Preserves EVERY top-level key, EVERY message (including primary & dynamic system messages),
    `reasoning_content`, `tool_calls`, tool payloads, completion reminders, and critic handoffs,
    while normalizing only truly non-deterministic values (UUIDs, durations, temp paths, scratch IDs).
    """
    normalized_reqs: list[JSONDict] = []
    for idx, req in enumerate(captured_requests, start=1):
        norm_req: JSONDict = {
            "request_index": idx,
            "top_level_keys": sorted(req.keys()),
        }
        for key in sorted(req.keys()):
            val = req[key]
            if key == "tools":
                norm_req["tools"] = {
                    "names": [t["function"]["name"] for t in val] if isinstance(val, list) else val,
                    "count": len(val) if isinstance(val, list) else 0,
                    "schema_sha256": digest(canonical_json(val)),
                }
            elif key == "messages":
                norm_msgs: list[JSONDict] = []
                for msg in val:
                    role = msg.get("role")
                    entry: JSONDict = {"keys": sorted(msg.keys()), "role": role}
                    for mk in sorted(msg.keys()):
                        if mk == "role":
                            continue
                        mv = msg[mk]
                        if mk == "content" and isinstance(mv, str):
                            if role == "tool":
                                entry["content"] = _normalize_tool_content(
                                    mv, workspace_paths=workspace_paths
                                )
                            elif role == "system":
                                clean = _normalize_dynamic_text(mv, workspace_paths=workspace_paths)
                                entry["content_sha256"] = _sha256_text(clean)
                                entry["content_len"] = len(clean)
                                # Keep full text for compact dynamic system blocks (e.g. task_evidence /
                                # budget_guidance), and head/tail preview + full SHA-256 for large base prompts.
                                if len(clean) <= 1500:
                                    entry["content"] = clean
                                else:
                                    entry["content_head"] = clean[:120]
                                    entry["content_tail"] = clean[-120:]
                            else:
                                entry["content"] = _normalize_dynamic_text(
                                    mv, workspace_paths=workspace_paths
                                )
                        elif mk == "tool_calls" and isinstance(mv, list):
                            # P1-C: Preserve every nested key & type inside tool_calls and function
                            # (never drop unknown nested fields or coerce missing/non-str arguments).
                            entry["tool_calls"] = [
                                _normalize_json_value(tc, workspace_paths=workspace_paths)
                                for tc in mv
                            ]
                        elif isinstance(mv, str):
                            entry[mk] = _normalize_dynamic_text(mv, workspace_paths=workspace_paths)
                        else:
                            entry[mk] = _normalize_json_value(mv, workspace_paths=workspace_paths)
                    norm_msgs.append(entry)
                norm_req["messages"] = norm_msgs
            else:
                norm_req[key] = _normalize_json_value(val, workspace_paths=workspace_paths)
        normalized_reqs.append(norm_req)
    return normalized_reqs


def make_critic_finding(
    *,
    fid: str = "F1",
    severity: str = "blocking",
    excerpt: str = "ASSERT_FAIL_EDGE_CASE",
    call_ids: list[str] | None = None,
    exit_code: int = 1,
    requirement: str = "Handle edge case boundary",
    expected: str = "Exit 0 with boundary output",
    location: str = "main.py:12",
    fix_direction: str = "Fix boundary check in main.py",
) -> dict[str, Any]:
    return {
        "id": fid,
        "severity": severity,
        "requirement": requirement,
        "expected": expected,
        "observed_excerpt": excerpt,
        "observed_exit_code": exit_code,
        "location": location,
        "minimal_fix_direction": fix_direction,
        "evidence_call_ids": call_ids if call_ids is not None else ["critic_b1"],
    }


def parent_and_critic_sse_sequence(
    *,
    critique_payload: JSONDict,
    probe_commands: Sequence[tuple[str, str]] = (("critic_b1", "python3 probe.py"),),
    parent_followup_replies: Sequence[httpx.Response] = (),
    extra_critic_turns: Sequence[httpx.Response] = (),
) -> list[httpx.Response]:
    seq: list[httpx.Response] = [
        make_deepseek_sse_response(
            reasoning_chunks=["Done implementing."],
            content_chunks=["Candidate deliverable ready."],
            finish_reason="stop",
            usage={"prompt_tokens": 300, "completion_tokens": 20, "total_tokens": 320},
        ),
    ]
    for idx, (call_id, cmd) in enumerate(probe_commands):
        seq.append(
            make_deepseek_sse_response(
                reasoning_chunks=[f"Run independent probe #{idx + 1}."],
                tool_calls=[(call_id, "bash", [json.dumps({"command": cmd})])],
                finish_reason="tool_calls",
                usage={
                    "prompt_tokens": 400 + idx * 50,
                    "completion_tokens": 25,
                    "total_tokens": 425 + idx * 50,
                },
            )
        )
    seq.append(
        make_deepseek_sse_response(
            reasoning_chunks=["Submitting verdict."],
            tool_calls=[("critic_sc1", "submit_critique", [json.dumps(critique_payload)])],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 500, "completion_tokens": 45, "total_tokens": 545},
        )
    )
    seq.extend(extra_critic_turns)
    seq.extend(parent_followup_replies)
    return seq


async def capture_canonical_wire_snapshot(scenario_id: str, tmp_path: Path) -> JSONDict:
    """Run the canonical real-entrypoint offline trace for `scenario_id` and return its wire snapshot."""
    if scenario_id == "tb41_fast19":
        responses = [
            make_deepseek_sse_response(
                reasoning_chunks=["Checking ", "workspace files first."],
                tool_calls=[("call_tb_1", "bash", ['{"com', 'mand":"echo hello"}'])],
                finish_reason="tool_calls",
                usage={
                    "prompt_tokens": 500,
                    "completion_tokens": 40,
                    "total_tokens": 540,
                    "prompt_cache_hit_tokens": 0,
                    "completion_tokens_details": {"reasoning_tokens": 20},
                },
            ),
            make_deepseek_sse_response(
                reasoning_chunks=["Running verification command."],
                tool_calls=[("call_tb_2", "bash", ['{"command":"python3 -c \'print(42)\'"}'])],
                finish_reason="tool_calls",
                usage={
                    "prompt_tokens": 620,
                    "completion_tokens": 35,
                    "total_tokens": 655,
                    "prompt_cache_hit_tokens": 500,
                    "completion_tokens_details": {"reasoning_tokens": 18},
                },
            ),
            make_deepseek_sse_response(
                reasoning_chunks=["All checks passed; finalizing."],
                content_chunks=["Initial ", "answer ready."],
                finish_reason="stop",
                usage={
                    "prompt_tokens": 740,
                    "completion_tokens": 30,
                    "total_tokens": 770,
                    "prompt_cache_hit_tokens": 620,
                },
            ),
            make_deepseek_sse_response(
                reasoning_chunks=["Re-checked evidence; confirmed complete."],
                content_chunks=["Verified final answer: 42."],
                finish_reason="stop",
                usage={
                    "prompt_tokens": 900,
                    "completion_tokens": 25,
                    "total_tokens": 925,
                    "prompt_cache_hit_tokens": 740,
                },
            ),
        ]
        res = await run_harbor_trial_offline(
            tmp_path / "wire_tb41_fast19",
            scenario_id="tb41_fast19",
            instruction="Print 42 and confirm output.",
            sse_queue=responses,
            env_outputs={
                "echo hello": TerminalExecResult(return_code=0, stdout="hello\n", stderr=""),
                "python3 -c 'print(42)'": TerminalExecResult(return_code=0, stdout="42\n", stderr=""),
            },
        )
        return {
            "schema_version": 1,
            "scenario": scenario_id,
            "entrypoint": "StellarWeaverHarborAgent.run",
            "request_count": len(res.captured_requests),
            "requests": normalize_wire_requests(
                res.captured_requests, workspace_paths=(res.logs_dir,)
            ),
        }

    if scenario_id == "tb41_shared_shadow":
        payload: JSONDict = {
            "status": "fail",
            "summary": "Shadow verdict fail",
            "findings": [make_critic_finding(fid="B1", severity="blocking")],
            "verified_requirements": ["checked edge case"],
            "unverified_risks": [],
        }
        res = await run_harbor_trial_offline(
            tmp_path / "wire_tb41_shared_shadow",
            scenario_id="tb41_shared_shadow",
            instruction="Implement main.py edge case handling.",
            sse_queue=parent_and_critic_sse_sequence(critique_payload=payload),
            env_outputs={
                "python3 probe.py": TerminalExecResult(
                    stdout="ASSERT_FAIL_EDGE_CASE\n", stderr="", return_code=1
                )
            },
        )
        return {
            "schema_version": 1,
            "scenario": scenario_id,
            "entrypoint": "StellarWeaverHarborAgent.run",
            "request_count": len(res.captured_requests),
            "requests": normalize_wire_requests(
                res.captured_requests, workspace_paths=(res.logs_dir,)
            ),
        }

    if scenario_id == "tb41_shared_active":
        warning = make_critic_finding(
            fid="W1",
            severity="warning",
            excerpt="BOUNDARY_WARN_OBSERVED",
            call_ids=["critic_b1", "critic_b2"],
            exit_code=0,
        )
        payload = {
            "status": "pass",
            "summary": "Pass with one verified warning.",
            "findings": [warning],
            "verified_requirements": ["baseline passed"],
            "unverified_risks": [],
        }
        parent_followup = [
            make_deepseek_sse_response(
                reasoning_chunks=["Inspecting advisory warning from critic."],
                content_chunks=["Reviewed warning and confirmed deliverable."],
                finish_reason="stop",
                usage={"prompt_tokens": 900, "completion_tokens": 30, "total_tokens": 930},
            )
        ]
        res = await run_harbor_trial_offline(
            tmp_path / "wire_tb41_shared_active",
            scenario_id="tb41_shared_active",
            instruction="Implement main.py edge case handling.",
            sse_queue=parent_and_critic_sse_sequence(
                critique_payload=payload,
                probe_commands=(
                    ("critic_b1", "python3 probe.py"),
                    ("critic_b2", "echo noise"),
                ),
                parent_followup_replies=parent_followup,
            ),
            env_outputs={
                "python3 probe.py": TerminalExecResult(
                    stdout="BOUNDARY_WARN_OBSERVED\n", stderr="", return_code=0
                ),
                "echo noise": TerminalExecResult(
                    stdout="UNRELATED_NOISE_999\n", stderr="", return_code=0
                ),
            },
        )
        return {
            "schema_version": 1,
            "scenario": scenario_id,
            "entrypoint": "StellarWeaverHarborAgent.run",
            "request_count": len(res.captured_requests),
            "requests": normalize_wire_requests(
                res.captured_requests, workspace_paths=(res.logs_dir,)
            ),
        }

    if scenario_id in {"swe_baseline", "swe_full"}:
        profile = "baseline" if scenario_id == "swe_baseline" else "full"
        responses = [
            make_deepseek_sse_response(
                reasoning_chunks=["Read mod.py first."],
                tool_calls=[("swe_c1", "read_file", ['{"path":', '"mod.py"}'])],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 1200, "completion_tokens": 30, "total_tokens": 1230},
            ),
            make_deepseek_sse_response(
                reasoning_chunks=["Run visible tests to confirm baseline."],
                tool_calls=[("swe_c2", "run_visible_tests", ["{}"])],
                finish_reason="tool_calls",
                usage={
                    "prompt_tokens": 1350,
                    "completion_tokens": 28,
                    "total_tokens": 1378,
                    "prompt_cache_hit_tokens": 1200,
                },
            ),
            make_deepseek_sse_response(
                reasoning_chunks=["Tests passed; ready to respond."],
                content_chunks=["Inspected mod.py and ran visible tests."],
                finish_reason="stop",
                usage={
                    "prompt_tokens": 1500,
                    "completion_tokens": 22,
                    "total_tokens": 1522,
                    "prompt_cache_hit_tokens": 1350,
                },
            ),
        ]
        swe_res = await run_swebench_solve_task_offline(
            tmp_path / f"wire_{scenario_id}",
            profile=profile,
            sse_queue=responses,
        )
        assert swe_res.runner.call_count == 1, f"{scenario_id} run_visible_tests did not execute!"
        return {
            "schema_version": 1,
            "scenario": scenario_id,
            "entrypoint": f"swebench.solve_task(profile={profile})",
            "request_count": len(swe_res.captured_requests),
            "requests": normalize_wire_requests(
                swe_res.captured_requests,
                workspace_paths=(swe_res.workspace, swe_res.attempt_dir),
            ),
        }

    raise ValueError(f"Unknown wire scenario: {scenario_id}")


# ---------------------------------------------------------------------------
# Layer 3 — Frozen Context Compaction Snapshot Builder (P1.1)
# ---------------------------------------------------------------------------


def build_20_bash_messages(payload_chars: int = 17433) -> list[Message]:
    messages = [Message("system", "s"), Message("user", "q")]
    for i in range(20):
        call = ToolCall(str(i), "bash", '{"command":"pwd"}')
        messages.extend(
            [
                Message("assistant", "", (call,)),
                Message("tool", '{"output":"' + ("t" * payload_chars) + '"}', tool_call_id=str(i)),
            ]
        )
    return messages


def retained_tool_ids(messages: Sequence[Message]) -> list[str]:
    return [m.tool_call_id for m in messages if m.role == "tool" and m.tool_call_id is not None]


def projection_digest(messages: Sequence[Message]) -> str:
    return digest(canonical_json([m.recorded() for m in messages]))


def _build_real_profile_agent_for_context(scenario_id: str, tmp_path: Path) -> tuple[AppConfig, Any]:
    work = tmp_path / f"ctx_{scenario_id}" / "workspace"
    work.mkdir(parents=True, exist_ok=True)
    (work / "main.py").write_text("x = 1\n", encoding="utf-8")
    state_dir = tmp_path / f"ctx_{scenario_id}" / "state"

    if scenario_id in HARBOR_YAML_BY_SCENARIO:
        tb = import_terminal_bench()
        yaml_path = REPO_ROOT / HARBOR_YAML_BY_SCENARIO[scenario_id]
        harbor_agent = build_harbor_agent_from_yaml(
            yaml_path, tmp_path / f"ctx_{scenario_id}" / "logs", provider=FakeModel([])
        )
        env = DeterministicTerminalEnv()
        store = SessionStore(work, data_dir=state_dir)
        agent = tb.build_terminal_agent(
            harbor_agent.config,
            FakeModel([]),
            store,
            env,
            stream=True,
            command_boundary="harbor:OfflineRegressionEnv",
        )
        return harbor_agent.config, (agent, store)

    profile = "baseline" if scenario_id == "swe_baseline" else "full"
    _, run_cfg = build_swe_run_configuration(profile)
    cfg = run_cfg.app
    argv = SWE_CANONICAL_SANDBOX_ARGV if run_cfg.sandbox_commands else SWE_CANONICAL_VISIBLE_ARGV
    runner = RecordingCommandRunner()
    store = SessionStore(work, data_dir=state_dir)
    agent = build_agent(
        cfg,
        FakeModel([]),
        store,
        interactive=False,
        command_runner=runner if run_cfg.sandbox_commands else None,
        command_boundary="offline-regression-recipe" if run_cfg.sandbox_commands else None,
        allow_sandbox_development=bool(run_cfg.sandbox_commands and cfg.harness.development_tools),
        sandbox_commands=(argv,) if run_cfg.sandbox_commands else None,
        adaptive_round_retention=run_cfg.adaptive_round_retention,
        allow_benchmark_staging=cfg.harness.patch_staging,
        enforce_exploration_caps=True,
    )
    register_fixed_tools(
        agent.registry,
        runner,
        {"run_visible_tests": ("Run configured tests in the isolated container.", argv)},
    )
    return cfg, (agent, store)


def build_context_compaction_snapshot(tmp_path: Path) -> JSONDict:
    """Compute the exact frozen context-compaction outcomes for cd1ca7c & 3 real eval profiles."""
    mgr = ContextManager(smart_tool_truncation=True, protect_fresh_tool_output=True)
    ctx_cfg = ContextConfig()
    base_msgs = build_20_bash_messages(17433)
    res_base = mgr.build(base_msgs, [], 65536, 512000, ctx_cfg)

    limit_tokens = int((512000 - 65536 - 2048) * 0.80)  # 355532
    pad = limit_tokens - res_base.before.tokens
    at_limit_msgs = list(base_msgs)
    at_limit_msgs[1] = Message("user", "q" + ("u" * pad))
    res_at = mgr.build(at_limit_msgs, [], 65536, 512000, ctx_cfg)

    over_msgs = list(base_msgs)
    over_msgs[1] = Message("user", "q" + ("u" * (pad + 1)))
    res_over = mgr.build(over_msgs, [], 65536, 512000, ctx_cfg)
    over_retained = retained_tool_ids(res_over.messages)
    over_dropped = [str(i) for i in range(20) if str(i) not in set(over_retained)]

    real_profiles: JSONDict = {}
    for scenario_id in ("tb41_fast19", "swe_baseline", "swe_full"):
        cfg, (agent, store) = _build_real_profile_agent_for_context(scenario_id, tmp_path)
        try:
            schemas = agent.registry.schemas()
            sys_prompt = agent.system_prompt
            prof_ctx = cfg.context
            available = (
                cfg.model.context_window_tokens
                - cfg.model.max_output_tokens
                - prof_ctx.reserve_tokens
            )
            trigger_limit = int(available * prof_ctx.trigger_ratio)
            # Construct 16 deterministic tool rounds sized cleanly below trigger_limit, then pad user prompt
            # to hit exact `trigger_limit` (no compaction) vs `trigger_limit + 1` (compacted).
            per_round_chars = max(500, int((trigger_limit * 0.72) // 16))
            tool_name = "bash" if scenario_id.startswith("tb41") else "read_file"
            tool_args = '{"command":"pwd"}' if tool_name == "bash" else '{"path":"main.py"}'
            msgs: list[Message] = [Message("system", sys_prompt), Message("user", "task")]
            for i in range(16):
                cid = f"r{i}"
                msgs.extend(
                    [
                        Message("assistant", "", (ToolCall(cid, tool_name, tool_args),)),
                        Message(
                            "tool",
                            '{"status":"ok","output":"' + ("x" * per_round_chars) + '"}',
                            tool_call_id=cid,
                        ),
                    ]
                )
            probe = agent._context.build(
                msgs,
                schemas,
                cfg.model.max_output_tokens,
                cfg.model.context_window_tokens,
                prof_ctx,
            )
            assert not probe.compacted, f"{scenario_id} seed fixture unexpectedly compacted"
            delta = trigger_limit - probe.before.tokens
            assert delta >= 0, f"{scenario_id} seed fixture exceeded trigger_limit ({probe.before.tokens} > {trigger_limit})"

            at_msgs = list(msgs)
            at_msgs[1] = Message("user", "task" + ("p" * delta))
            prof_at = agent._context.build(
                at_msgs,
                schemas,
                cfg.model.max_output_tokens,
                cfg.model.context_window_tokens,
                prof_ctx,
            )

            cross_msgs = list(msgs)
            cross_msgs[1] = Message("user", "task" + ("p" * (delta + 1)))
            prof_cross = agent._context.build(
                cross_msgs,
                schemas,
                cfg.model.max_output_tokens,
                cfg.model.context_window_tokens,
                prof_ctx,
            )
            prof_retained = retained_tool_ids(prof_cross.messages)
            prof_dropped = [f"r{i}" for i in range(16) if f"r{i}" not in set(prof_retained)]
            real_profiles[scenario_id] = {
                "preamble_tokens_estimated": estimate_tokens(
                    {"system": sys_prompt, "tools": schemas}
                ),
                "trigger_limit_tokens": trigger_limit,
                "at_limit_before_tokens": prof_at.before.tokens,
                "at_limit_compacted": prof_at.compacted,
                "crossing_before_tokens": prof_cross.before.tokens,
                "crossing_after_tokens": prof_cross.size.tokens,
                "crossing_compacted": prof_cross.compacted,
                "crossing_retained_tool_ids": prof_retained,
                "crossing_dropped_tool_ids": prof_dropped,
                "crossing_projection_sha256": projection_digest(prof_cross.messages),
            }
        finally:
            store.close()

    return {
        "schema_version": 1,
        "cd1ca7c_20_bash": {
            "uncompacted_tokens": res_base.before.tokens,
            "uncompacted_message_count": len(res_base.messages),
            "at_limit_tokens": res_at.before.tokens,
            "at_limit_compacted": res_at.compacted,
            "crossing_before_tokens": res_over.before.tokens,
            "crossing_after_tokens": res_over.size.tokens,
            "crossing_compacted": res_over.compacted,
            "crossing_retained_tool_ids": over_retained,
            "crossing_dropped_tool_ids": over_dropped,
            "crossing_projection_sha256": projection_digest(res_over.messages),
        },
        "real_profiles": real_profiles,
    }


# ---------------------------------------------------------------------------
# Baseline Loaders, Diffing & SSE Builder
# ---------------------------------------------------------------------------


def load_baseline(scenario_id: str) -> JSONDict:
    return json.loads((FIXTURES_DIR / f"{scenario_id}.json").read_text(encoding="utf-8"))


def load_wire_baseline(scenario_id: str) -> JSONDict:
    return json.loads((WIRE_FIXTURES_DIR / f"{scenario_id}.json").read_text(encoding="utf-8"))


def load_context_compaction_baseline() -> JSONDict:
    return json.loads(CONTEXT_COMPACTION_BASELINE_PATH.read_text(encoding="utf-8"))


def diff_snapshots(expected: Any, actual: Any, prefix: str = "") -> list[tuple[str, Any, Any]]:
    """Return sorted list of `(dotted_path, expected_value, actual_value)` mismatches."""
    diffs: list[tuple[str, Any, Any]] = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        keys = sorted((set(expected) | set(actual)) - (BASELINE_META_KEYS if not prefix else set()))
        for key in keys:
            path = f"{prefix}.{key}" if prefix else key
            if key not in expected:
                diffs.append((path, "<missing>", actual[key]))
            elif key not in actual:
                diffs.append((path, expected[key], "<missing>"))
            else:
                diffs.extend(diff_snapshots(expected[key], actual[key], path))
        return diffs
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for idx, (exp_item, act_item) in enumerate(zip(expected, actual, strict=True)):
            diffs.extend(diff_snapshots(exp_item, act_item, f"{prefix}[{idx}]"))
        return diffs
    if expected != actual:
        diffs.append((prefix or "<root>", expected, actual))
    return diffs


def assert_matches_baseline(label: str, expected: Any, actual: Any) -> None:
    """Reusable assertion helper for normal regression tests AND fault-injection checks."""
    diffs = diff_snapshots(expected, actual)
    assert not diffs, format_regression_report([(label, diffs)])


def format_regression_report(
    results: Sequence[tuple[str, list[tuple[str, Any, Any]]]],
) -> str:
    """Format a readable multi-scenario evaluation regression report."""
    lines = ["Evaluation Regression Check", ""]
    for scenario_id, diffs in results:
        label = SCENARIO_LABELS.get(scenario_id, scenario_id)
        status = "PASS" if not diffs else "FAIL"
        lines.append(f"{label:<32} {status}")
    failing = [(sid, diffs) for sid, diffs in results if diffs]
    if failing:
        lines.extend(["", "Detected changes"])
        for scenario_id, diffs in failing:
            label = SCENARIO_LABELS.get(scenario_id, scenario_id)
            lines.extend(["", f"[{label}]"])
            for field_path, exp_val, act_val in diffs:
                lines.append(f"{field_path}")
                lines.append(f"  expected: {json.dumps(exp_val, ensure_ascii=False)}")
                lines.append(f"  actual:   {json.dumps(act_val, ensure_ascii=False)}")
    return "\n".join(lines)


def make_deepseek_sse_response(
    *,
    model: str = "deepseek-flash",
    content_chunks: Sequence[str] = (),
    reasoning_chunks: Sequence[str] = (),
    tool_calls: Sequence[tuple[str, str, Sequence[str]]] = (),
    finish_reason: str = "stop",
    usage: JSONDict | None = None,
) -> httpx.Response:
    """Build an authentic OpenAI/DeepSeek `text/event-stream` SSE response for `stream=True` tests."""
    events: list[JSONDict] = []
    chunk_id = "chatcmpl-eval-regression"

    def _chunk(
        delta: JSONDict, finish: str | None = None, chunk_usage: JSONDict | None = None
    ) -> JSONDict:
        body: JSONDict = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if chunk_usage is not None:
            body["usage"] = chunk_usage
        return body

    for idx, piece in enumerate(reasoning_chunks):
        delta: JSONDict = {"reasoning_content": piece}
        if idx == 0:
            delta["role"] = "assistant"
        events.append(_chunk(delta))

    for idx, piece in enumerate(content_chunks):
        delta = {"content": piece}
        if idx == 0 and not reasoning_chunks:
            delta["role"] = "assistant"
        events.append(_chunk(delta))

    for tool_index, (call_id, name, arg_chunks) in enumerate(tool_calls):
        pieces = list(arg_chunks) or ["{}"]
        for part_idx, arg_piece in enumerate(pieces):
            tc: JSONDict = {
                "index": tool_index,
                "function": {"arguments": arg_piece},
            }
            if part_idx == 0:
                tc["id"] = call_id
                tc["type"] = "function"
                tc["function"]["name"] = name
            delta = {"tool_calls": [tc]}
            if tool_index == 0 and part_idx == 0 and not reasoning_chunks and not content_chunks:
                delta["role"] = "assistant"
            events.append(_chunk(delta))

    events.append(_chunk({}, finish=finish_reason))
    if usage is not None:
        events.append(
            {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": 0,
                "model": model,
                "choices": [],
                "usage": usage,
            }
        )

    lines: list[str] = [f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events]
    lines.append("data: [DONE]\n\n")
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content="".join(lines).encode("utf-8"),
    )


def assert_prefix_monotonic(captured_requests: Sequence[JSONDict]) -> None:
    """Assert that every consecutive non-compacted request strictly extends the prior message prefix."""
    for idx in range(1, len(captured_requests)):
        prev_msgs = captured_requests[idx - 1]["messages"]
        curr_msgs = captured_requests[idx]["messages"]
        assert len(curr_msgs) >= len(prev_msgs), (
            f"Request #{idx + 1} shrank message list from {len(prev_msgs)} to {len(curr_msgs)}"
        )
        assert curr_msgs[: len(prev_msgs)] == prev_msgs, (
            f"Prefix cache divergence between request #{idx} and #{idx + 1}"
        )


def iter_forbidden_keys(payload: Any, forbidden: Iterable[str], prefix: str = "") -> list[str]:
    """Recursively find any forbidden key names anywhere inside a JSON-serializable payload."""
    bad = set(forbidden)
    hits: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if key in bad:
                hits.append(path)
            hits.extend(iter_forbidden_keys(value, bad, path))
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            hits.extend(iter_forbidden_keys(item, bad, f"{prefix}[{idx}]"))
    return hits


def assert_multi_finding_16_handoff_receipts(
    handoff_msg: str, *, max_chars: int = 3600
) -> list[str]:
    """P1-B: Parse and verify every shown finding block & omitted-count invariant for the 16-finding HTTP test."""
    assert len(handoff_msg) <= max_chars, f"Handoff exceeded max chars: {len(handoff_msg)} > {max_chars}"
    assert "critic_noise" not in handoff_msg
    assert "unmatched_noise_xyz" not in handoff_msg

    start_marker = "Blocking findings (with verified command receipts):\n"
    end_marker = "\n\nInstructions for final verification"
    assert start_marker in handoff_msg and end_marker in handoff_msg
    section = handoff_msg.split(start_marker, 1)[1].split(end_marker, 1)[0]

    omission_match = re.search(
        r"^(\d+) finding\(s\) omitted for handoff budget\.$", section, re.MULTILINE
    )
    assert omission_match is not None, "Expected omission notice line in bounded 16-finding handoff"
    omitted_count = int(omission_match.group(1))
    findings_body = section[: omission_match.start()].rstrip("\n")

    header_re = re.compile(r"^(\d+)\.\s+\[(B\d{2})\]\s+\(blocking\)\s", re.MULTILINE)
    matches = list(header_re.finditer(findings_body))
    assert 0 < len(matches) < 16, f"Expected partial bounded list of findings, got {len(matches)}"

    shown_ids: list[str] = []
    for idx, match in enumerate(matches):
        ordinal = int(match.group(1))
        fid = match.group(2)
        assert ordinal == idx + 1, f"Non-sequential finding ordinal {ordinal} at position {idx + 1}"
        block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(findings_body)
        block = findings_body[match.start() : block_end]
        shown_ids.append(fid)

        num = int(fid[1:])
        is_even = num % 2 == 0
        expected_cid = "critic_b1" if is_even else "critic_b2"
        wrong_cid = "critic_b2" if is_even else "critic_b1"
        expected_cmd = "python3 probe_a.py" if is_even else "python3 probe_b.py"
        expected_token = f"FAIL_TOKEN_{num:02d}_{'A' if is_even else 'B'}"

        assert "   - verified_receipts:" in block, f"{fid} missing verified_receipts section"
        assert f"    - receipt [{expected_cid}] exit_code=1 cmd=`{expected_cmd}`" in block, (
            f"{fid} missing matched receipt line for {expected_cid}: {block!r}"
        )
        assert f"      output_excerpt: {expected_token}" in block, (
            f"{fid} missing exact matched output_excerpt {expected_token}: {block!r}"
        )
        assert wrong_cid not in block, f"{fid} leaked mismatched probe receipt {wrong_cid}"
        assert "critic_noise" not in block, f"{fid} leaked unmatched noise receipt"
        # Ensure no other finding's token leaked into this finding's isolated block.
        other_tokens = [
            tok
            for tok in re.findall(r"FAIL_TOKEN_\d{2}_[AB]", block)
            if tok != expected_token
        ]
        assert not other_tokens, f"{fid} block contained foreign token(s): {other_tokens}"

    assert len(shown_ids) == len(set(shown_ids)), f"Duplicate finding IDs in handoff: {shown_ids}"
    assert omitted_count == 16 - len(shown_ids), (
        f"Omitted count mismatch: reported {omitted_count}, expected {16 - len(shown_ids)}"
    )

    shown_set = set(shown_ids)
    for num in range(1, 17):
        fid = f"B{num:02d}"
        if fid not in shown_set:
            assert f"[{fid}]" not in handoff_msg, f"Omitted finding {fid} left stray header"
            assert f"FAIL_TOKEN_{num:02d}_" not in handoff_msg, (
                f"Omitted finding {fid} left orphan excerpt token in handoff"
            )
    return shown_ids


def with_limits_override(max_model_calls: int) -> Any:
    """Return a config updater overriding only `limits.max_model_calls` for tight-budget tests."""

    def _update(cfg: AppConfig) -> AppConfig:
        return cfg.model_copy(
            update={
                "limits": LimitsConfig(
                    max_model_calls=max_model_calls,
                    max_tool_calls=cfg.limits.max_tool_calls,
                    max_wall_seconds=cfg.limits.max_wall_seconds,
                    max_input_tokens_total=cfg.limits.max_input_tokens_total,
                    max_output_tokens_total=cfg.limits.max_output_tokens_total,
                )
            }
        )

    return _update
