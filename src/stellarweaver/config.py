"""Strict configuration, with API credentials kept outside serializable settings."""

import hashlib
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

from stellarweaver.domain import DEFAULT_CONTEXT_WINDOW_TOKENS, JSONDict

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_DEFAULT_MODEL = "gemini-4-neon"


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _default_output_tokens(data: dict[str, object]) -> int:
    if data.get("provider") == "gemini":
        return 16384
    if data.get("provider") == "deepseek" and data.get("thinking") == "enabled":
        return 16384
    return 4096


def _default_request_timeout(data: dict[str, object]) -> int:
    if data.get("provider") == "gemini":
        return 240
    if data.get("provider") == "deepseek" and data.get("thinking") == "enabled":
        return 240
    return 90


class ModelConfig(StrictConfig):
    provider: Literal["fake", "deepseek", "gemini", "openai-compatible-chat"] = "fake"
    base_url: str = Field(default_factory=lambda data: (
        GEMINI_OPENAI_BASE_URL if data.get("provider") == "gemini" else "https://api.deepseek.com"
    ))
    model: str = Field(default_factory=lambda data: (
        GEMINI_DEFAULT_MODEL if data.get("provider") == "gemini" else "deepseek-flash"
    ))
    api_key_env: str = Field(default_factory=lambda data: (
        "GEMINI_API_KEY" if data.get("provider") == "gemini" else "STELLARWEAVER_API_KEY"
    ))
    thinking: Literal["enabled", "disabled"] = "enabled"
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh", "max"] = "high"
    context_window_tokens: int = Field(default=DEFAULT_CONTEXT_WINDOW_TOKENS, ge=2048)
    max_output_tokens: int = Field(default_factory=_default_output_tokens, ge=1)
    request_timeout_seconds: int = Field(default_factory=_default_request_timeout, ge=1, le=900)
    supports_streaming: bool = False
    supports_tools: bool = True

    @model_validator(mode="after")
    def output_fits_context(self) -> "ModelConfig":
        if self.provider == "deepseek" and self.reasoning_effort == "minimal":
            raise ValueError("DeepSeek does not support minimal reasoning_effort")
        if self.provider == "gemini" and (
            self.model.lower().startswith("deepseek-")
            or urlsplit(self.base_url).hostname == "api.deepseek.com"
        ):
            raise ValueError("Gemini cannot use a DeepSeek model or endpoint")
        if self.provider == "deepseek" and (
            self.model.lower().startswith("gemini-")
            or urlsplit(self.base_url).hostname == "generativelanguage.googleapis.com"
        ):
            raise ValueError("DeepSeek cannot use a Gemini model or endpoint")
        if self.max_output_tokens >= self.context_window_tokens:
            raise ValueError("max_output_tokens must be smaller than context_window_tokens")
        parsed_url = urlsplit(self.base_url)
        host = (parsed_url.hostname or "").lower()
        is_local_http = (
            parsed_url.scheme == "http"
            and host in {"localhost", "127.0.0.1", "::1"}
            and parsed_url.username is None
            and parsed_url.password is None
        )
        if not host or (parsed_url.scheme != "https" and not is_local_http):
            raise ValueError("base_url must use HTTPS (HTTP is allowed for local testing)")
        return self


class LimitsConfig(StrictConfig):
    max_model_calls: int | None = Field(default=30, ge=1)
    max_tool_calls: int = Field(default=100, ge=1)
    max_wall_seconds: int = Field(default=900, ge=1)
    max_input_tokens_total: int = Field(default=1_000_000, ge=1)
    max_output_tokens_total: int = Field(default=30000, ge=1)


class ExecutionConfig(StrictConfig):
    backend: Literal["host", "docker"] = "host"
    image: str | None = None
    profile: Literal["sandbox-workspace", "sandbox-read-only"] = "sandbox-workspace"
    allow_argv: bool = False
    default_timeout_seconds: int = Field(default=60, ge=1, le=1800)
    max_timeout_seconds: int = Field(default=300, ge=1, le=1800)
    max_output_bytes_per_stream: int = Field(default=1048576, ge=1024)

    @model_validator(mode="after")
    def timeout_order(self) -> "ExecutionConfig":
        if self.default_timeout_seconds > self.max_timeout_seconds:
            raise ValueError("default_timeout_seconds must not exceed max_timeout_seconds")
        if self.backend == "docker" and (
            self.image is None
            or not re.fullmatch(r"(?:[a-z0-9._:/-]+@)?sha256:[a-f0-9]{64}", self.image)
        ):
            raise ValueError("Docker execution requires a pinned image ID or repository digest")
        return self


PolicyPreset = Literal["ask", "read-only", "workspace-edit", "auto", "benchmark"]


class PolicyConfig(StrictConfig):
    preset: PolicyPreset = "ask"


class ContextConfig(StrictConfig):
    trigger_ratio: float = Field(default=0.80, gt=0, lt=1)
    target_ratio: float = Field(default=0.55, gt=0, lt=1)
    reserve_tokens: int = Field(default=2048, ge=0)
    recent_complete_rounds: int = Field(default=6, ge=1)
    fresh_tool_rounds: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def threshold_order(self) -> "ContextConfig":
        if self.target_ratio >= self.trigger_ratio:
            raise ValueError("target_ratio must be smaller than trigger_ratio")
        return self


class RetryConfig(StrictConfig):
    max_retries: int = Field(default=2, ge=0, le=8)
    base_delay_seconds: float = Field(default=0.5, ge=0, le=30)
    max_delay_seconds: float = Field(default=30.0, gt=0, le=120)


HarnessProfile = Literal["custom", "swe-python", "terminal-minimal"]
CompletionEvidenceReminderVersion = Literal["v1", "v2"]
FreshContextCriticMode = Literal["active", "shadow"]
FreshContextCriticBudgetMode = Literal["limited", "shared"]
FreshContextCriticHandoffPolicy = Literal[
    "blocking_only", "verified_warnings", "always_report"
]


class HarnessConfig(StrictConfig):
    profile: HarnessProfile = "custom"
    development_tools: bool = False
    issue_navigation: bool = False
    repair_controller: Literal["off", "feedback", "enforce"] = "off"
    patch_staging: bool = False
    task_evidence: bool = False
    task_plan_tool: bool = False
    budget_guidance: bool = False
    pipeline_metrics: bool = False
    multi_edit_tools: bool = False
    post_edit_syntax_hook: bool = False
    post_edit_lsp_diagnostics: bool = False
    post_edit_lsp_timeout_seconds: float = Field(default=4.0, ge=0.5, le=30.0)
    post_edit_lsp_max_diagnostics: int = Field(default=10, ge=1, le=50)
    smart_tool_truncation: bool = False
    navigation_prefilter: bool = False
    multi_file_apply: bool = False
    parallel_read_tools: bool = False
    scoped_test_grants: bool = False
    incremental_sandbox_snapshots: bool = False
    import_aware_repomap: bool = False
    subagent_exploration: bool = False
    exploration_max_model_calls: int = Field(default=20, ge=1)
    exploration_max_tool_calls: int = Field(default=60, ge=1)
    exploration_timeout_seconds: int = Field(default=300, ge=1)
    exploration_stall_rounds: int = Field(default=3, ge=2)
    calibrated_context_budget: bool = False
    sticky_context_checkpoint: bool = False
    protect_fresh_tool_output: bool = False
    include_linter: bool = True
    soft_test_failure_reminder: bool = False
    requirement_completion_gate: bool = False
    terminal_verification_gate: bool = False
    completion_evidence_reminder: bool = False
    completion_evidence_reminder_version: CompletionEvidenceReminderVersion = "v1"
    fresh_context_critic: bool = False
    fresh_context_critic_mode: FreshContextCriticMode = "shadow"
    fresh_context_critic_budget_mode: FreshContextCriticBudgetMode = "limited"
    fresh_context_critic_handoff_policy: FreshContextCriticHandoffPolicy = "blocking_only"
    fresh_context_critic_anti_anchoring: bool = False
    fresh_context_critic_max_rounds: int = Field(default=1, ge=1, le=2)
    fresh_context_critic_max_model_calls: int = Field(default=12, ge=2, le=40)
    fresh_context_critic_max_tool_calls: int = Field(default=18, ge=1, le=60)
    fresh_context_critic_timeout_seconds: int = Field(default=300, ge=30, le=900)
    fresh_context_critic_max_input_tokens_total: int = Field(default=2_000_000, ge=10_000)
    fresh_context_critic_max_output_tokens_total: int = Field(default=120_000, ge=4096)
    fresh_context_critic_stall_rounds: int = Field(default=3, ge=2, le=6)
    wall_clock_convergence_reminder: bool = False
    wall_clock_convergence_ratio: float = Field(default=0.80, gt=0.0, lt=1.0)
    max_length_continuations: int = Field(default=0, ge=0, le=10)
    repeated_failure_soft_threshold: int = Field(default=3, ge=1, le=20)
    repeated_failure_hard_threshold: int = Field(default=3, ge=1, le=20)
    benchmark_allow_denied_tool_continue: bool = False
    stream_repetition_detection: bool = False
    stream_repetition_max_retries: int = Field(default=2, ge=0, le=5)

    @model_validator(mode="after")
    def failure_threshold_order(self) -> "HarnessConfig":
        if self.repeated_failure_hard_threshold < self.repeated_failure_soft_threshold:
            raise ValueError(
                "repeated_failure_hard_threshold must not be smaller than repeated_failure_soft_threshold"
            )
        if self.fresh_context_critic and self.completion_evidence_reminder:
            raise ValueError(
                "fresh_context_critic and completion_evidence_reminder are mutually exclusive"
            )
        return self


class AppConfig(StrictConfig):
    model: ModelConfig = Field(default_factory=ModelConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)


def public_config(config: AppConfig) -> JSONDict:
    """Project typed settings for receipts without credentials in the endpoint URL."""
    public = config.model_dump(mode="json")
    endpoint = urlsplit(config.model.base_url)
    hostname = endpoint.hostname or ""
    if ":" in hostname:
        hostname = f"[{hostname}]"
    if endpoint.port is not None:
        hostname += f":{endpoint.port}"
    public["model"]["base_url"] = urlunsplit((endpoint.scheme, hostname, endpoint.path, "", ""))
    return public


WORKSPACE_CONFIG = "stellarweaver.toml"


@dataclass(frozen=True)
class ConfigProvenance:
    source_kind: Literal["defaults", "operator_config", "workspace_preference", "workspace_trusted"]
    operator_config_path: str | None = None
    operator_config_sha256: str | None = None
    workspace_config_path: str | None = None
    workspace_config_sha256: str | None = None
    workspace_config_trusted: bool = False
    applied_workspace_fields: tuple[str, ...] = ()
    ignored_security_fields: tuple[str, ...] = ()
    cli_overrides: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LoadedConfig:
    config: AppConfig
    provenance: ConfigProvenance


# Every current field affects execution, data handling, or resource use. Add only
# reviewed, inert preferences here when the configuration model supports them.
_WORKSPACE_PREFERENCES: frozenset[str] = frozenset()
_TRUST_GUIDANCE = "Review the file and use --config PATH to select it explicitly."


def _config_fields(data: dict[str, Any]) -> tuple[str, ...]:
    """Name known settings without echoing repository-controlled values or arbitrary keys."""
    fields: set[str] = set()
    for section, values in data.items():
        schema = AppConfig.model_fields.get(section)
        if schema is None:
            fields.add("<unknown setting>")
        elif isinstance(values, dict) and values:
            model = schema.annotation
            assert isinstance(model, type) and issubclass(model, StrictConfig)
            for name in values:
                fields.add(f"{section}.{name}" if name in model.model_fields else f"{section}.*")
        else:
            fields.add(section)
    return tuple(sorted(fields))


def load_config_with_provenance(
    workspace: Path, config_path: Path | None = None, *, trust_workspace: bool = False
) -> LoadedConfig:
    """Resolve the launch configuration from one trusted source or safe project preferences."""
    if config_path is not None:
        path = config_path.expanduser().absolute()
        if not path.is_file():
            raise FileNotFoundError(f"Configuration file does not exist: {path}")
        raw = path.read_bytes()
        return LoadedConfig(
            AppConfig.model_validate(tomllib.loads(raw.decode("utf-8"))),
            ConfigProvenance(
                "operator_config",
                operator_config_path=str(path),
                operator_config_sha256=hashlib.sha256(raw).hexdigest(),
            ),
        )

    path = workspace.resolve() / WORKSPACE_CONFIG
    if not path.is_symlink() and not path.is_file():
        return LoadedConfig(AppConfig(), ConfigProvenance("defaults"))
    if path.is_symlink():
        if trust_workspace:
            raise ValueError(
                f"Implicit {WORKSPACE_CONFIG} must not be a symbolic link. {_TRUST_GUIDANCE}"
            )
        return LoadedConfig(
            AppConfig(),
            ConfigProvenance(
                "workspace_preference",
                workspace_config_path=str(path),
                warnings=(f"Ignored symbolic-link workspace configuration. {_TRUST_GUIDANCE}",),
            ),
        )

    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        if trust_workspace:
            raise ValueError("Trusted workspace configuration is not valid UTF-8 TOML.") from None
        return LoadedConfig(
            AppConfig(),
            ConfigProvenance(
                "workspace_preference",
                workspace_config_path=str(path),
                workspace_config_sha256=digest,
                warnings=(f"Ignored unreadable workspace configuration. {_TRUST_GUIDANCE}",),
            ),
        )
    fields = _config_fields(data)
    if trust_workspace:
        return LoadedConfig(
            AppConfig.model_validate(data),
            ConfigProvenance(
                "workspace_trusted",
                workspace_config_path=str(path),
                workspace_config_sha256=digest,
                workspace_config_trusted=True,
                applied_workspace_fields=fields,
            ),
        )

    preferences: dict[str, dict[str, Any]] = {}
    applied = tuple(field for field in fields if field in _WORKSPACE_PREFERENCES)
    for field in applied:
        section, name = field.split(".", 1)
        preferences.setdefault(section, {})[name] = data[section][name]
    ignored = tuple(field for field in fields if field not in _WORKSPACE_PREFERENCES)
    return LoadedConfig(
        AppConfig.model_validate(preferences),
        ConfigProvenance(
            "workspace_preference",
            workspace_config_path=str(path),
            workspace_config_sha256=digest,
            applied_workspace_fields=applied,
            ignored_security_fields=ignored,
            warnings=(
                (f"Ignored untrusted workspace settings ({', '.join(ignored)}). {_TRUST_GUIDANCE}",)
                if ignored
                else ()
            ),
        ),
    )


def swe_python_harness(*, include_linter: bool = False, **overrides: Any) -> HarnessConfig:
    """Named profile for Python repository benchmarks (SWE-bench / SWE-bench Pro)."""
    defaults: dict[str, Any] = {
        "profile": "swe-python",
        "development_tools": True,
        "issue_navigation": True,
        "repair_controller": "feedback",
        "patch_staging": True,
        "task_evidence": True,
        "budget_guidance": True,
        "pipeline_metrics": True,
        "multi_edit_tools": True,
        "post_edit_syntax_hook": True,
        "smart_tool_truncation": True,
        "navigation_prefilter": True,
        "multi_file_apply": True,
        "parallel_read_tools": True,
        "scoped_test_grants": True,
        "incremental_sandbox_snapshots": True,
        "import_aware_repomap": True,
        "subagent_exploration": True,
        "calibrated_context_budget": True,
        "sticky_context_checkpoint": True,
        "protect_fresh_tool_output": True,
        "include_linter": include_linter,
        "soft_test_failure_reminder": True,
        "max_length_continuations": 3,
        "repeated_failure_soft_threshold": 3,
        "repeated_failure_hard_threshold": 6,
        "benchmark_allow_denied_tool_continue": True,
        "stream_repetition_detection": True,
        "stream_repetition_max_retries": 2,
    }
    defaults.update(overrides)
    return HarnessConfig.model_validate(defaults)


def terminal_minimal_harness(**overrides: Any) -> HarnessConfig:
    """Named profile for isolated persistent containers (Harbor / Terminal-Bench 4.1)."""
    defaults: dict[str, Any] = {
        "profile": "terminal-minimal",
        "development_tools": False,
        "issue_navigation": False,
        "repair_controller": "feedback",
        "patch_staging": False,
        "task_evidence": False,
        "budget_guidance": False,
        "pipeline_metrics": True,
        "multi_edit_tools": False,
        "post_edit_syntax_hook": False,
        "smart_tool_truncation": True,
        "navigation_prefilter": False,
        "multi_file_apply": False,
        "parallel_read_tools": True,
        "scoped_test_grants": False,
        "incremental_sandbox_snapshots": False,
        "import_aware_repomap": False,
        "subagent_exploration": False,
        "calibrated_context_budget": True,
        "sticky_context_checkpoint": True,
        "protect_fresh_tool_output": True,
        "include_linter": False,
        "soft_test_failure_reminder": False,
        "max_length_continuations": 3,
        "repeated_failure_soft_threshold": 3,
        "repeated_failure_hard_threshold": 6,
        "benchmark_allow_denied_tool_continue": True,
        "stream_repetition_detection": True,
        "stream_repetition_max_retries": 2,
    }
    defaults.update(overrides)
    return HarnessConfig.model_validate(defaults)


def long_horizon_deepseek_flash(
    *,
    context_window_tokens: int = 512_000,
    max_output_tokens: int = 65_536,
    max_wall_seconds: int = 10800,
    policy_preset: PolicyPreset = "benchmark",
    harness_profile: Literal["swe-python", "terminal-minimal"] = "swe-python",
) -> AppConfig:
    """Preset for long-horizon DeepSeek-Flash-1017 runs (probed: max_tokens=65536, effort=max)."""
    harness = (
        terminal_minimal_harness()
        if harness_profile == "terminal-minimal"
        else swe_python_harness(include_linter=False)
    )
    execution = (
        ExecutionConfig(default_timeout_seconds=120, max_timeout_seconds=1800)
        if harness_profile == "terminal-minimal"
        else ExecutionConfig()
    )
    return AppConfig(
        model=ModelConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-flash",
            thinking="enabled",
            reasoning_effort="max",
            context_window_tokens=context_window_tokens,
            max_output_tokens=max_output_tokens,
            request_timeout_seconds=240,
            supports_streaming=True,
            supports_tools=True,
        ),
        limits=LimitsConfig(
            max_model_calls=None,
            max_tool_calls=2000,
            max_wall_seconds=max_wall_seconds,
            max_input_tokens_total=300_000_000,
            max_output_tokens_total=3_000_000,
        ),
        execution=execution,
        policy=PolicyConfig(preset=policy_preset),
        retry=RetryConfig(max_retries=5, base_delay_seconds=1.0, max_delay_seconds=60.0),
        harness=harness,
    )


def load_config(workspace: Path, config_path: Path | None = None) -> AppConfig:
    return load_config_with_provenance(workspace, config_path).config


def env_file_path(workspace: Path, env_path: Path | None = None) -> Path:
    """Prefer the launcher directory so target workspaces need not hold credentials."""
    if env_path is not None:
        return env_path.resolve()
    launcher_env = Path.cwd() / ".env"
    return launcher_env if launcher_env.is_file() else workspace / ".env"


def get_api_key(config: ModelConfig, workspace: Path, env_path: Path | None = None) -> str | None:
    """Resolve a referenced key without exporting .env into child-process environments."""
    value = os.environ.get(config.api_key_env)
    if value:
        return value
    path = env_file_path(workspace, env_path)
    if env_path is not None and not path.is_file():
        raise FileNotFoundError(f"Environment file does not exist: {path}")
    if path.is_file():
        value = dotenv_values(path, interpolate=False).get(config.api_key_env)
        if value:
            return value
    return None
