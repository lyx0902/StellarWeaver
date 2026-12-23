"""Single source of truth for StellarWeaver Web Workbench configuration.

All ``SW_WEB_*`` environment variables are parsed here into frozen Pydantic models.
Non-conflicting Web Agent capabilities are internalized (default ON for project runs,
lightweight for pure chat) while preserving emergency ``SW_WEB_*=0`` overrides.
Shared ``HarnessConfig`` defaults in ``stellarweaver.config`` remain untouched so
benchmark evaluation baselines are completely unaffected.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from stellarweaver.config import ContextConfig, HarnessConfig, RetryConfig


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def env_int_strict(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def env_str(name: str, default: str | None = None) -> str | None:
    raw = os.getenv(name)
    if raw is None:
        return default
    stripped = raw.strip()
    return stripped if stripped else default


class WebOperationalSettings(BaseModel):
    """Single source of truth for Web API / Worker operational thresholds."""

    model_config = ConfigDict(frozen=True)

    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_statement_timeout_ms: int = 5000
    sse_min_poll_seconds: float = 0.25
    sse_max_poll_seconds: float = 1.0
    sse_keepalive_seconds: float = 15.0
    sse_max_streams: int = 64
    auth_rate_limit_per_minute: int = 20
    stale_job_heartbeat_seconds: int = 300
    exploration_stall_rounds: int = 3

    @classmethod
    def from_env(cls) -> WebOperationalSettings:
        return cls(
            db_pool_size=env_int("SW_WEB_DB_POOL_SIZE", 10, minimum=2),
            db_max_overflow=env_int("SW_WEB_DB_MAX_OVERFLOW", 20, minimum=2),
            db_statement_timeout_ms=env_int("SW_WEB_DB_STATEMENT_TIMEOUT_MS", 5000, minimum=1000),
            sse_min_poll_seconds=env_float("SW_WEB_SSE_MIN_POLL_SECONDS", 0.25, minimum=0.05),
            sse_max_poll_seconds=env_float("SW_WEB_SSE_MAX_POLL_SECONDS", 1.0, minimum=0.1),
            sse_keepalive_seconds=env_float("SW_WEB_SSE_KEEPALIVE_SECONDS", 15.0, minimum=2.0),
            sse_max_streams=env_int("SW_WEB_SSE_MAX_STREAMS", 64, minimum=4),
            auth_rate_limit_per_minute=env_int("SW_WEB_AUTH_RATE_LIMIT_PER_MIN", 20, minimum=1),
            stale_job_heartbeat_seconds=env_int("SW_WEB_STALE_JOB_SECONDS", 300, minimum=30),
            exploration_stall_rounds=env_int("SW_WEB_EXPLORATION_STALL_ROUNDS", 3, minimum=2),
        )


class WebHarnessSettings(BaseModel):
    """Internalized Web Agent capabilities with optional ``SW_WEB_*`` overrides.

    Non-conflicting mature capabilities default ON for Web runs (project modes get
    full code-engineering capabilities; pure chat stays lightweight). Conflicting,
    superseded, or security-gated flags remain OFF unless explicitly opted in.
    """

    model_config = ConfigDict(frozen=True)

    # Always-on context, caching, streaming, and resilience defaults
    smart_tool_truncation: bool = True
    calibrated_context_budget: bool = True
    sticky_context_checkpoint: bool = True
    protect_fresh_tool_output: bool = True
    fresh_tool_rounds: int = 2
    stream_repetition_detection: bool = True
    max_length_continuations: int = 3
    repeated_failure_soft_threshold: int = 3
    repeated_failure_hard_threshold: int = 6
    max_retries: int = 4
    pipeline_metrics: bool = True

    # Project-mode capabilities (disabled automatically in pure chat to save tokens)
    issue_navigation: bool = True
    navigation_prefilter: bool = True
    import_aware_repomap: bool = True
    parallel_read_tools: bool = True
    task_plan_tool: bool = True
    subagent_exploration: bool = True
    exploration_max_model_calls: int = 20
    exploration_max_tool_calls: int = 60
    exploration_timeout_seconds: int = 300
    exploration_stall_rounds: int = 3

    # Project edit/repair capabilities (require repair=True and not chat)
    multi_edit_tools: bool = True
    multi_file_apply: bool = True
    post_edit_syntax_hook: bool = True
    post_edit_lsp_diagnostics: bool = True
    include_linter: bool = True
    scoped_test_grants: bool = True
    incremental_sandbox_snapshots: bool = True
    soft_test_failure_reminder: bool = True
    requirement_completion_gate: bool = True

    # Opt-in / conflicting / superseded capabilities (default OFF)
    repair_controller: Literal["off", "feedback", "enforce"] = "off"
    patch_staging: bool = False
    task_evidence: bool = False
    budget_guidance: bool = False

    @classmethod
    def from_env(cls) -> WebHarnessSettings:
        raw_rc = (os.getenv("SW_WEB_REPAIR_CONTROLLER") or "").strip()
        repair_controller: Literal["off", "feedback", "enforce"] = (
            "enforce" if raw_rc == "enforce" else "feedback" if raw_rc == "feedback" else "off"
        )
        return cls(
            smart_tool_truncation=env_bool("SW_WEB_SMART_TOOL_TRUNCATION", True),
            calibrated_context_budget=env_bool("SW_WEB_CALIBRATED_CONTEXT_BUDGET", True),
            sticky_context_checkpoint=env_bool("SW_WEB_STICKY_CONTEXT_CHECKPOINT", True),
            protect_fresh_tool_output=env_bool("SW_WEB_PROTECT_FRESH_TOOL_OUTPUT", True),
            fresh_tool_rounds=env_int_strict("SW_WEB_FRESH_TOOL_ROUNDS", 2),
            stream_repetition_detection=env_bool("SW_WEB_STREAM_REPETITION_DETECTION", True),
            max_length_continuations=env_int_strict("SW_WEB_MAX_LENGTH_CONTINUATIONS", 3),
            repeated_failure_soft_threshold=env_int_strict(
                "SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD", 3
            ),
            repeated_failure_hard_threshold=env_int_strict(
                "SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD", 6
            ),
            max_retries=env_int_strict("SW_WEB_MAX_RETRIES", 4),
            pipeline_metrics=env_bool("SW_WEB_PIPELINE_METRICS", True),
            issue_navigation=env_bool("SW_WEB_ISSUE_NAVIGATION", True),
            navigation_prefilter=env_bool("SW_WEB_NAVIGATION_PREFILTER", True),
            import_aware_repomap=env_bool("SW_WEB_IMPORT_AWARE_REPOMAP", True),
            parallel_read_tools=env_bool("SW_WEB_PARALLEL_READ_TOOLS", True),
            task_plan_tool=env_bool("SW_WEB_TASK_PLAN_TOOL", True),
            subagent_exploration=env_bool("SW_WEB_SUBAGENT_EXPLORATION", True),
            exploration_max_model_calls=env_int_strict("SW_WEB_EXPLORATION_MAX_MODEL_CALLS", 20),
            exploration_max_tool_calls=env_int_strict("SW_WEB_EXPLORATION_MAX_TOOL_CALLS", 60),
            exploration_timeout_seconds=env_int_strict("SW_WEB_EXPLORATION_TIMEOUT_SECONDS", 300),
            exploration_stall_rounds=env_int_strict("SW_WEB_EXPLORATION_STALL_ROUNDS", 3),
            multi_edit_tools=env_bool("SW_WEB_MULTI_EDIT_TOOLS", True),
            multi_file_apply=env_bool("SW_WEB_MULTI_FILE_APPLY", True),
            post_edit_syntax_hook=env_bool("SW_WEB_POST_EDIT_SYNTAX_HOOK", True),
            post_edit_lsp_diagnostics=env_bool("SW_WEB_POST_EDIT_LSP_DIAGNOSTICS", True),
            include_linter=env_bool("SW_WEB_INCLUDE_LINTER", True),
            scoped_test_grants=env_bool("SW_WEB_SCOPED_TEST_GRANTS", True),
            incremental_sandbox_snapshots=env_bool("SW_WEB_INCREMENTAL_SANDBOX_SNAPSHOTS", True),
            soft_test_failure_reminder=env_bool("SW_WEB_SOFT_TEST_FAILURE_REMINDER", True),
            requirement_completion_gate=env_bool("SW_WEB_REQUIREMENT_COMPLETION_GATE", True),
            repair_controller=repair_controller,
            patch_staging=env_bool("SW_WEB_PATCH_STAGING", False),
            task_evidence=env_bool("SW_WEB_TASK_EVIDENCE", False),
            budget_guidance=env_bool("SW_WEB_BUDGET_GUIDANCE", False),
        )

    def to_retry_config(self) -> RetryConfig:
        return RetryConfig(max_retries=self.max_retries)

    def to_context_config(self) -> ContextConfig:
        return ContextConfig(fresh_tool_rounds=self.fresh_tool_rounds)

    def to_harness_config(
        self,
        *,
        repair: bool,
        development_tools: bool,
        chat: bool = False,
    ) -> HarnessConfig:
        project_mode = not chat
        edit_mode = bool(repair and project_mode)
        return HarnessConfig(
            development_tools=bool(development_tools and edit_mode),
            issue_navigation=bool(project_mode and self.issue_navigation),
            patch_staging=bool(edit_mode and self.patch_staging),
            task_evidence=bool(project_mode and self.task_evidence),
            task_plan_tool=bool(project_mode and self.task_plan_tool),
            budget_guidance=bool(project_mode and self.budget_guidance),
            pipeline_metrics=self.pipeline_metrics,
            multi_edit_tools=bool(edit_mode and self.multi_edit_tools),
            post_edit_syntax_hook=bool(edit_mode and self.post_edit_syntax_hook),
            post_edit_lsp_diagnostics=bool(edit_mode and self.post_edit_lsp_diagnostics),
            smart_tool_truncation=self.smart_tool_truncation,
            navigation_prefilter=bool(project_mode and self.navigation_prefilter),
            multi_file_apply=bool(edit_mode and self.multi_file_apply),
            parallel_read_tools=bool(project_mode and self.parallel_read_tools),
            scoped_test_grants=bool(edit_mode and self.scoped_test_grants),
            incremental_sandbox_snapshots=bool(edit_mode and self.incremental_sandbox_snapshots),
            import_aware_repomap=bool(project_mode and self.import_aware_repomap),
            subagent_exploration=bool(project_mode and self.subagent_exploration),
            exploration_max_model_calls=self.exploration_max_model_calls,
            exploration_max_tool_calls=self.exploration_max_tool_calls,
            exploration_timeout_seconds=self.exploration_timeout_seconds,
            exploration_stall_rounds=self.exploration_stall_rounds,
            calibrated_context_budget=self.calibrated_context_budget,
            sticky_context_checkpoint=self.sticky_context_checkpoint,
            protect_fresh_tool_output=self.protect_fresh_tool_output,
            include_linter=bool(edit_mode and self.include_linter),
            soft_test_failure_reminder=bool(edit_mode and self.soft_test_failure_reminder),
            requirement_completion_gate=bool(edit_mode and self.requirement_completion_gate),
            max_length_continuations=self.max_length_continuations,
            repeated_failure_soft_threshold=self.repeated_failure_soft_threshold,
            repeated_failure_hard_threshold=self.repeated_failure_hard_threshold,
            stream_repetition_detection=self.stream_repetition_detection,
            repair_controller=self.repair_controller if edit_mode else "off",
        )


class WebModelSettings(BaseModel):
    """Web provider enablement, default thinking efforts, and window overrides."""

    model_config = ConfigDict(frozen=True)

    deepseek_enabled: bool = False
    gemini_enabled: bool = False
    deepseek_thinking: str | None = None
    deepseek_reasoning_effort: str | None = None
    gemini_reasoning_effort: str | None = None
    gemini_base_url: str | None = None
    context_window_tokens_raw: str | None = None

    @classmethod
    def from_env(cls) -> WebModelSettings:
        return cls(
            deepseek_enabled=os.getenv("SW_WEB_DEEPSEEK_ENABLED") == "1",
            gemini_enabled=os.getenv("SW_WEB_GEMINI_ENABLED") == "1",
            deepseek_thinking=env_str("SW_WEB_DEEPSEEK_THINKING"),
            deepseek_reasoning_effort=env_str("SW_WEB_DEEPSEEK_REASONING_EFFORT"),
            gemini_reasoning_effort=env_str("SW_WEB_GEMINI_REASONING_EFFORT"),
            gemini_base_url=env_str("SW_WEB_GEMINI_BASE_URL"),
            context_window_tokens_raw=os.getenv("SW_WEB_CONTEXT_WINDOW_TOKENS") or None,
        )


class WebDeploymentSettings(BaseModel):
    """Infrastructure, topology, auth/OIDC, isolation, and paths for Web processes."""

    model_config = ConfigDict(frozen=True)

    db_host: str | None = None
    db_password: str | None = None
    enable_repair: bool = False
    workspace_identity: str | None = None
    members_file: str | None = None
    projects_root: str | None = None
    projects_host_root: str | None = None
    local_owner_id: str | None = None
    local_pilot: bool = False
    allow_test_tokens: bool = False
    test_tokens_json: str = "{}"
    oidc_issuer: str | None = None
    oidc_origin: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_loopback_http: bool = False
    executor_url: str = ""
    executor_token: str = ""
    executor_slots: int = 2
    experiment_root: str | None = None
    agent_skills_root: str | None = None
    nested_skills_root: str | None = None
    codex_skills_root: str | None = None
    runner_image: str | None = None
    runner_namespace: str = "stellarweaver"
    verify_commands_json: str = '[["python","-m","unittest","-q"]]'
    development_tools: bool = False
    sandbox_profile: str = "sandbox-workspace"
    direct_enabled: bool = False
    public_port: int = 8787
    database_port: int = 55434
    writeback_enabled: bool = False
    tavily_enabled: bool = False
    preferences_key: str = Field(default="", repr=False)
    build_revision: str = ""

    @classmethod
    def from_env(cls) -> WebDeploymentSettings:
        return cls(
            db_host=os.getenv("SW_WEB_DB_HOST"),
            db_password=os.getenv("SW_WEB_DB_PASSWORD"),
            enable_repair=os.getenv("SW_WEB_ENABLE_REPAIR") == "1",
            workspace_identity=os.getenv("SW_WEB_WORKSPACE_IDENTITY"),
            members_file=os.getenv("SW_WEB_MEMBERS"),
            projects_root=os.getenv("SW_WEB_PROJECTS_ROOT"),
            projects_host_root=os.getenv("SW_WEB_PROJECTS_HOST_ROOT"),
            local_owner_id=os.getenv("SW_WEB_LOCAL_OWNER_ID"),
            local_pilot=os.getenv("SW_WEB_LOCAL_PILOT") == "1",
            allow_test_tokens=os.getenv("SW_WEB_ALLOW_TEST_TOKENS") == "1",
            test_tokens_json=os.getenv("SW_WEB_TEST_TOKENS") or "{}",
            oidc_issuer=os.getenv("SW_WEB_OIDC_ISSUER"),
            oidc_origin=os.getenv("SW_WEB_OIDC_ORIGIN", ""),
            oidc_client_id=os.getenv("SW_WEB_OIDC_CLIENT_ID", ""),
            oidc_client_secret=os.getenv("SW_WEB_OIDC_CLIENT_SECRET", ""),
            oidc_loopback_http=os.getenv("SW_WEB_OIDC_LOOPBACK_HTTP") == "1",
            executor_url=os.getenv("SW_WEB_EXECUTOR_URL", ""),
            executor_token=os.getenv("SW_WEB_EXECUTOR_TOKEN", ""),
            executor_slots=env_int_strict("SW_WEB_EXECUTOR_SLOTS", 2),
            experiment_root=os.getenv("SW_WEB_EXPERIMENT_ROOT"),
            agent_skills_root=os.getenv("SW_WEB_AGENT_SKILLS_ROOT"),
            nested_skills_root=os.getenv("SW_WEB_NESTED_SKILLS_ROOT"),
            codex_skills_root=os.getenv("SW_WEB_CODEX_SKILLS_ROOT"),
            runner_image=os.getenv("SW_WEB_RUNNER_IMAGE"),
            runner_namespace=os.getenv("SW_WEB_RUNNER_NAMESPACE", "stellarweaver"),
            verify_commands_json=os.getenv(
                "SW_WEB_VERIFY_COMMANDS", '[["python","-m","unittest","-q"]]'
            ),
            development_tools=os.getenv("SW_WEB_DEVELOPMENT_TOOLS", "0") == "1",
            sandbox_profile=os.getenv("SW_WEB_SANDBOX_PROFILE", "sandbox-workspace"),
            direct_enabled=env_bool("SW_WEB_DIRECT_EDIT",False),
            public_port=env_int("SW_WEB_PUBLIC_PORT",8787),
            database_port=env_int("SW_WEB_DATABASE_PORT",55434),
            writeback_enabled=env_bool("SW_WEB_WRITEBACK",False),
            tavily_enabled=env_bool("SW_WEB_TAVILY_ENABLED", False),
            preferences_key=os.getenv("SW_WEB_PREFERENCES_KEY", ""),
            build_revision=os.getenv("SW_WEB_BUILD_REVISION", ""),
        )


def _bool_str(val: bool) -> str:
    return "1" if val else "0"


def canonical_web_env_defaults() -> dict[str, str]:
    """Canonical string defaults for every ``SW_WEB_*`` variable with a default.

    Used by unit tests to guarantee zero drift between Python code and
    ``deploy/compose*.yaml`` files.
    """
    ops = WebOperationalSettings()
    harness = WebHarnessSettings()
    dep = WebDeploymentSettings()
    return {
        # Deployment / isolation / model defaults referenced in Compose
        "SW_WEB_ENABLE_REPAIR": _bool_str(dep.enable_repair),
        "SW_WEB_DEVELOPMENT_TOOLS": _bool_str(dep.development_tools),
        "SW_WEB_SANDBOX_PROFILE": dep.sandbox_profile,
        "SW_WEB_EXECUTOR_SLOTS": str(dep.executor_slots),
        "SW_WEB_ALLOW_TEST_TOKENS": _bool_str(dep.allow_test_tokens),
        "SW_WEB_OIDC_LOOPBACK_HTTP": _bool_str(dep.oidc_loopback_http),
        "SW_WEB_DEEPSEEK_THINKING": "enabled",
        "SW_WEB_DEEPSEEK_REASONING_EFFORT": "high",
        "SW_WEB_GEMINI_REASONING_EFFORT": "high",
        # Operational defaults
        "SW_WEB_DB_POOL_SIZE": str(ops.db_pool_size),
        "SW_WEB_DB_MAX_OVERFLOW": str(ops.db_max_overflow),
        "SW_WEB_DB_STATEMENT_TIMEOUT_MS": str(ops.db_statement_timeout_ms),
        "SW_WEB_SSE_MIN_POLL_SECONDS": str(ops.sse_min_poll_seconds),
        "SW_WEB_SSE_MAX_POLL_SECONDS": str(ops.sse_max_poll_seconds),
        "SW_WEB_SSE_KEEPALIVE_SECONDS": str(ops.sse_keepalive_seconds),
        "SW_WEB_SSE_MAX_STREAMS": str(ops.sse_max_streams),
        "SW_WEB_AUTH_RATE_LIMIT_PER_MIN": str(ops.auth_rate_limit_per_minute),
        "SW_WEB_STALE_JOB_SECONDS": str(ops.stale_job_heartbeat_seconds),
        # Internalized harness capability defaults
        "SW_WEB_SMART_TOOL_TRUNCATION": _bool_str(harness.smart_tool_truncation),
        "SW_WEB_CALIBRATED_CONTEXT_BUDGET": _bool_str(harness.calibrated_context_budget),
        "SW_WEB_STICKY_CONTEXT_CHECKPOINT": _bool_str(harness.sticky_context_checkpoint),
        "SW_WEB_PROTECT_FRESH_TOOL_OUTPUT": _bool_str(harness.protect_fresh_tool_output),
        "SW_WEB_FRESH_TOOL_ROUNDS": str(harness.fresh_tool_rounds),
        "SW_WEB_STREAM_REPETITION_DETECTION": _bool_str(harness.stream_repetition_detection),
        "SW_WEB_MAX_LENGTH_CONTINUATIONS": str(harness.max_length_continuations),
        "SW_WEB_REPEATED_FAILURE_SOFT_THRESHOLD": str(harness.repeated_failure_soft_threshold),
        "SW_WEB_REPEATED_FAILURE_HARD_THRESHOLD": str(harness.repeated_failure_hard_threshold),
        "SW_WEB_MAX_RETRIES": str(harness.max_retries),
        "SW_WEB_PIPELINE_METRICS": _bool_str(harness.pipeline_metrics),
        "SW_WEB_ISSUE_NAVIGATION": _bool_str(harness.issue_navigation),
        "SW_WEB_NAVIGATION_PREFILTER": _bool_str(harness.navigation_prefilter),
        "SW_WEB_IMPORT_AWARE_REPOMAP": _bool_str(harness.import_aware_repomap),
        "SW_WEB_PARALLEL_READ_TOOLS": _bool_str(harness.parallel_read_tools),
        "SW_WEB_TASK_PLAN_TOOL": _bool_str(harness.task_plan_tool),
        "SW_WEB_SUBAGENT_EXPLORATION": _bool_str(harness.subagent_exploration),
        "SW_WEB_EXPLORATION_MAX_MODEL_CALLS": str(harness.exploration_max_model_calls),
        "SW_WEB_EXPLORATION_MAX_TOOL_CALLS": str(harness.exploration_max_tool_calls),
        "SW_WEB_EXPLORATION_TIMEOUT_SECONDS": str(harness.exploration_timeout_seconds),
        "SW_WEB_EXPLORATION_STALL_ROUNDS": str(harness.exploration_stall_rounds),
        "SW_WEB_MULTI_EDIT_TOOLS": _bool_str(harness.multi_edit_tools),
        "SW_WEB_MULTI_FILE_APPLY": _bool_str(harness.multi_file_apply),
        "SW_WEB_POST_EDIT_SYNTAX_HOOK": _bool_str(harness.post_edit_syntax_hook),
        "SW_WEB_POST_EDIT_LSP_DIAGNOSTICS": _bool_str(harness.post_edit_lsp_diagnostics),
        "SW_WEB_INCLUDE_LINTER": _bool_str(harness.include_linter),
        "SW_WEB_SCOPED_TEST_GRANTS": _bool_str(harness.scoped_test_grants),
        "SW_WEB_INCREMENTAL_SANDBOX_SNAPSHOTS": _bool_str(harness.incremental_sandbox_snapshots),
        "SW_WEB_SOFT_TEST_FAILURE_REMINDER": _bool_str(harness.soft_test_failure_reminder),
        "SW_WEB_REQUIREMENT_COMPLETION_GATE": _bool_str(harness.requirement_completion_gate),
        "SW_WEB_REPAIR_CONTROLLER": harness.repair_controller,
        "SW_WEB_PATCH_STAGING": _bool_str(harness.patch_staging),
        "SW_WEB_TASK_EVIDENCE": _bool_str(harness.task_evidence),
        "SW_WEB_BUDGET_GUIDANCE": _bool_str(harness.budget_guidance),
    }
