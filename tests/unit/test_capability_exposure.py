import json
from pathlib import Path

import pytest

from stellarweaver.config import AppConfig, PolicyConfig, PolicyPreset
from stellarweaver.domain import AssistantReply
from stellarweaver.evals.terminal_bench import StellarWeaverHarborAgent
from stellarweaver.policy import PolicyEngine
from stellarweaver.policy.exposure import build_capability_snapshot
from stellarweaver.policy.hooks import HookManager, TrustedHook
from stellarweaver.providers.fake import FakeModel
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.web.isolation import DockerRunner, Isolation
from stellarweaver.web.run_receipt import run_settings


@pytest.mark.parametrize("preset", ["read-only", "auto"])
def test_snapshot_reflects_policy_and_does_not_expose_sensitive_configuration(
    tmp_path: Path, preset: PolicyPreset
) -> None:
    async def hook(event):
        return "deny"

    config = AppConfig(policy=PolicyConfig(preset=preset))
    policy = PolicyEngine(preset, workspace=tmp_path, interactive=True, scoped_test_grants=True)
    runner = DockerRunner(
        tmp_path,
        Isolation("private-image", (("test", "private-argv"),), "private-namespace"),
    )
    registry = ToolRegistry(
        tmp_path,
        policy,
        command_runner=runner,
        command_boundary="private-transport",
        hooks=HookManager([TrustedHook("guard", "private-hook-source", "v1", "PreToolUse", hook)]),
    )
    registry.workspace.protect(tmp_path / "private-root")
    snapshot = build_capability_snapshot(
        registry,
        config,
        entrypoint="web",
        provenance={"source_kind": "server_settings", "workspace_config_path": "private-config"},
        extensions_summary=(
            {
                "source_kind": "项目",
                "source_path": "private-skill",
                "name": "private-skill-name",
                "sha256": "a" * 64,
            },
            {"server_id": "private-server", "status": "untrusted", "command": "private-mcp"},
        ),
        execution_backend="docker",
        isolated_worktree=True,
    )
    visible = snapshot["model_visible_tools"]
    assert visible == [schema["function"]["name"] for schema in registry.schemas()]
    assert ("run_command" in visible) is (preset == "auto")
    assert snapshot["backend_policy"]["preset"] == preset
    assert snapshot["backend_policy"]["interactive"] is True
    assert snapshot["backend_policy"]["scoped_test_grants"] is True
    assert snapshot["execution_boundary"]["network"] == "disabled"
    assert snapshot["execution_boundary"]["allow_argv"] is False
    assert snapshot["execution_boundary"]["isolated_worktree"] is True
    assert snapshot["protected_paths_count"] == 1
    assert snapshot["configuration"]["workspace_config"] == "ignored"
    assert snapshot["hooks"]["stages"] == ["PreToolUse"]
    assert snapshot["extensions_and_skills"][0] == {
        "kind": "skill",
        "content_sha256": "a" * 64,
        "trust": "untrusted_workspace",
        "authority": "data_only",
    }
    assert snapshot["extensions_and_skills"][1]["trust"] == "untrusted_workspace"
    assert "private-" not in json.dumps(snapshot)


def test_snapshot_reports_cli_host_argv_and_filtered_config(tmp_path: Path) -> None:
    config = AppConfig()
    registry = ToolRegistry(tmp_path, PolicyEngine(workspace=tmp_path))
    snapshot = build_capability_snapshot(
        registry,
        config,
        entrypoint="cli",
        provenance={"source_kind": "workspace_preference", "workspace_config_sha256": "b" * 64},
    )
    assert snapshot["config_source_filtering_enabled"] is True
    assert snapshot["configuration"]["workspace_config_sha256"] == "b" * 64
    assert snapshot["execution_boundary"]["backend"] == "host"
    assert snapshot["execution_boundary"]["network"] == "host_policy"
    assert snapshot["execution_boundary"]["allow_argv"] is True


async def test_harbor_snapshot_is_archived_with_manifest_and_report(tmp_path: Path) -> None:
    class UnusedExecutor:
        async def exec(self, *args, **kwargs):
            raise AssertionError("The fake model did not request container execution")

    adapter = StellarWeaverHarborAgent(
        tmp_path,
        provider=FakeModel([AssistantReply("Complete")]),
        stream=False,
    )
    report = await adapter.run("Offline fixture", UnusedExecutor())
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    snapshot = report["capability_snapshot"]
    assert manifest["capability_snapshot"] == snapshot
    assert manifest["config_sha256"] == report["config_sha256"]
    assert snapshot["model_visible_tools"] == ["bash"]
    assert snapshot["backend_policy"]["preset"] == "benchmark"
    assert snapshot["execution_boundary"]["allows_shell_text"] is True
    assert snapshot["execution_boundary"]["backend"] == "harbor"
    assert snapshot["execution_boundary"]["network"] == "environment_managed"


def test_snapshot_does_not_change_web_settings_fingerprint(tmp_path: Path) -> None:
    config = AppConfig()
    registry = ToolRegistry(tmp_path, PolicyEngine(workspace=tmp_path))
    snapshot = build_capability_snapshot(registry, config, entrypoint="web")
    arguments = {
        "purpose": "agent",
        "continuation": None,
        "approval_ttl": 90.0,
        "metered": True,
    }
    old = run_settings(config, None, **arguments)
    expanded = run_settings(config, None, capability_snapshot=snapshot, **arguments)
    assert expanded == {**old, "capability_snapshot": snapshot}
