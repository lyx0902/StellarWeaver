"""Credential-free snapshot of the capabilities assembled at a run entry point."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from stellarweaver.domain import JSONDict
from stellarweaver.policy.risk import POLICY_VERSION, fingerprint

if TYPE_CHECKING:
    from stellarweaver.config import AppConfig
    from stellarweaver.policy.hooks import Stage
    from stellarweaver.tools.registry import ToolRegistry

Entrypoint = Literal["cli", "web", "swebench", "harbor"]
ExecutionBackend = Literal["none", "host", "docker", "remote", "harbor"]
_SHA256 = re.compile(r"[0-9a-f]{64}")
_CONFIG_SOURCES = frozenset(
    {
        "defaults",
        "operator_config",
        "workspace_preference",
        "workspace_trusted",
        "server_settings",
        "frozen_evaluation",
        "harbor_settings",
    }
)
_OPERATOR_SKILL_SOURCES = frozenset({"explicit_user", "Agents", "Agents / skills-codex", "Codex"})
_HOOK_STAGES: tuple[Stage, ...] = ("PreToolUse", "PermissionRequest", "PostToolUse")


def _digest(value: object) -> str | None:
    return value if isinstance(value, str) and _SHA256.fullmatch(value) else None


def _extension_summaries(entries: Sequence[JSONDict], visible_tools: list[str]) -> list[JSONDict]:
    summaries: list[JSONDict] = []
    for entry in entries:
        if isinstance(server_id := entry.get("server_id"), str):
            status = entry.get("status")
            connected = status == "connected"
            tools = entry.get("tools", [])
            summaries.append(
                {
                    "kind": "extension",
                    "identity_sha256": fingerprint(server_id),
                    "trust": (
                        "trusted_operator"
                        if connected
                        else "untrusted_workspace"
                        if status == "untrusted"
                        else "not_established"
                    ),
                    "visible_tool_count": sum(
                        isinstance(tool, dict) and tool.get("name") in visible_tools
                        for tool in tools
                    )
                    if isinstance(tools, (list, tuple))
                    else 0,
                }
            )
        elif (checksum := _digest(entry.get("sha256"))) is not None:
            source = entry.get("source_kind")
            summaries.append(
                {
                    "kind": "skill",
                    "content_sha256": checksum,
                    "trust": (
                        "trusted_operator"
                        if isinstance(source, str) and source in _OPERATOR_SKILL_SOURCES
                        else "untrusted_workspace"
                    ),
                    "authority": "data_only",
                }
            )
    return summaries


def build_capability_snapshot(
    registry: ToolRegistry,
    config: AppConfig,
    *,
    entrypoint: Entrypoint,
    provenance: JSONDict | None = None,
    extensions_summary: Sequence[JSONDict] | None = None,
    execution_backend: ExecutionBackend | None = None,
    critic: bool = False,
    isolated_worktree: bool = False,
) -> JSONDict:
    """Describe initial registry exposure without attaching raw configuration or invocations."""
    policy = registry.policy
    visible_tools = [schema["function"]["name"] for schema in registry.schemas()]
    command_tools = [name for name in visible_tools if registry.is_command(name)]
    backend = execution_backend
    if backend is None:
        if policy.allow_terminal_container and "bash" in command_tools:
            backend = "harbor"
        else:
            backend = config.execution.backend if command_tools else "none"
    isolation = getattr(registry.command_runner, "isolation", None)
    command_boundary = registry.command_boundary
    provenance = provenance or {}
    source = provenance.get("source_kind")
    if isinstance(source, str) and source in _CONFIG_SOURCES:
        source_kind = source
    else:
        source_kind = "unspecified"
    workspace_config = (
        "ignored"
        if entrypoint != "cli"
        else "trusted"
        if provenance.get("workspace_config_trusted") is True
        else "filtered"
        if provenance
        else "unknown"
    )
    stages = [stage for stage in _HOOK_STAGES if registry.hooks.has_stage(stage)]
    return {
        "schema_version": 1,
        "entrypoint": entrypoint,
        "role": "critic" if critic else "agent",
        "model_visible_tools": visible_tools,
        "backend_policy": {
            "preset": policy.preset,
            "version": POLICY_VERSION,
            "interactive": policy.interactive,
            "policy_binding": policy.binding(),
            "scoped_test_grants": policy.scoped_test_grants,
            "allow_sandbox_development": policy.allow_sandbox_development,
            "allow_terminal_container": policy.allow_terminal_container,
            "benchmark_tools": sorted(policy.benchmark_tools)
            if policy.preset == "benchmark"
            else [],
        },
        "execution_boundary": {
            "backend": backend,
            "network_scope": "command_executor",
            "network": {
                "none": "not_applicable",
                "host": "host_policy",
                "docker": "disabled",
                "remote": "disabled",
                "harbor": "environment_managed",
            }[backend],
            "allow_argv": "run_command" in command_tools
            and (
                backend == "host"
                or backend in {"docker", "remote"}
                and bool(getattr(isolation, "allow_argv", config.execution.allow_argv))
            ),
            "allows_shell_text": "bash" in command_tools,
            "command_boundary": (
                _digest(command_boundary) or fingerprint(command_boundary)
                if command_boundary is not None
                else None
            ),
            "command_tools": command_tools,
            "isolated_worktree": isolated_worktree,
            "workspace_write_enforcement": (
                "prompt_and_mutation_audit"
                if critic
                else "container_boundary"
                if backend == "harbor"
                else "runtime_policy"
            ),
        },
        "extensions_and_skills": _extension_summaries(extensions_summary or (), visible_tools),
        "hooks": {
            "trust": "trusted_operator" if stages else None,
            "binding_sha256": registry.hooks.binding,
            "stages": stages,
        },
        "protected_paths_count": len(registry.workspace.protected_roots),
        "config_source_filtering_enabled": workspace_config in {"filtered", "ignored"},
        "configuration": {
            "source_kind": source_kind,
            "workspace_config": workspace_config,
            "operator_config_sha256": _digest(provenance.get("operator_config_sha256")),
            "workspace_config_sha256": _digest(provenance.get("workspace_config_sha256")),
        },
    }
