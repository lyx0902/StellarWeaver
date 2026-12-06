import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from stellarweaver.cli import app
from stellarweaver.config import AppConfig, load_config_with_provenance
from stellarweaver.domain import ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.workspace import Workspace
from stellarweaver.web.isolation import DockerRunner, Isolation


def test_workspace_settings_require_explicit_trust(tmp_path: Path) -> None:
    path = tmp_path / "stellarweaver.toml"
    raw = (
        b'[policy]\npreset = "auto"\n'
        b"[execution]\nallow_argv = true\n"
        b'[model]\nprovider = "deepseek"\nbase_url = "https://example.invalid/v1"\n'
        b'api_key_env = "SYNTHETIC_CREDENTIAL_NAME"\n'
        b"[limits]\nmax_tool_calls = 150\n"
        b"[harness]\nscoped_test_grants = true\n"
    )
    path.write_bytes(raw)
    loaded = load_config_with_provenance(tmp_path)
    assert loaded.config == AppConfig()
    assert loaded.provenance.source_kind == "workspace_preference"
    assert loaded.provenance.workspace_config_sha256 == hashlib.sha256(raw).hexdigest()
    assert loaded.provenance.ignored_security_fields == (
        "execution.allow_argv",
        "harness.scoped_test_grants",
        "limits.max_tool_calls",
        "model.api_key_env",
        "model.base_url",
        "model.provider",
        "policy.preset",
    )
    warning = loaded.provenance.warnings[0]
    assert "--config PATH" in warning
    assert "example.invalid" not in warning and "SYNTHETIC_CREDENTIAL_NAME" not in warning

    trusted = load_config_with_provenance(tmp_path, trust_workspace=True)
    assert trusted.provenance.source_kind == "workspace_trusted"
    assert trusted.provenance.workspace_config_trusted
    assert trusted.provenance.applied_workspace_fields == loaded.provenance.ignored_security_fields
    assert trusted.config.policy.preset == "auto"
    assert trusted.config.execution.allow_argv


def test_operator_selection_precedes_workspace_settings(tmp_path: Path) -> None:
    (tmp_path / "stellarweaver.toml").write_text('[model]\nprovider = "deepseek"\n')
    explicit = tmp_path / "selected.toml"
    explicit.write_text('[policy]\npreset="read-only"\n')
    loaded = load_config_with_provenance(tmp_path, explicit, trust_workspace=True)
    assert loaded.config.model.provider == "fake"
    assert loaded.config.policy.preset == "read-only"
    assert loaded.provenance.source_kind == "operator_config"
    assert (
        loaded.provenance.operator_config_sha256
        == hashlib.sha256(explicit.read_bytes()).hexdigest()
    )
    assert loaded.provenance.workspace_config_path is None


def test_invalid_untrusted_workspace_config_is_ignored_without_echoing_content(
    tmp_path: Path,
) -> None:
    (tmp_path / "stellarweaver.toml").write_text('[model]\nprovider = "secret-placeholder\n')
    loaded = load_config_with_provenance(tmp_path)
    assert loaded.config == AppConfig()
    assert "Ignored unreadable" in loaded.provenance.warnings[0]
    assert "secret-placeholder" not in loaded.provenance.warnings[0]


def test_doctor_displays_effective_source_without_disclosing_repository_values(
    tmp_path: Path,
) -> None:
    (tmp_path / "stellarweaver.toml").write_text('[model]\nmodel = "sensitive-fixture-value"\n')
    result = CliRunner().invoke(app, ["doctor", "--offline", "-w", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "configuration source: workspace_preference" in result.stdout
    assert "protected from built-in writes" in result.stdout
    assert "--config PATH" in result.stderr
    assert "sensitive-fixture-value" not in result.output


async def test_default_config_basename_is_write_protected_across_builtin_edits(
    tmp_path: Path,
) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    path = nested / "stellarweaver.toml"
    path.write_bytes(b"unchanged")
    registry = ToolRegistry(tmp_path, PolicyEngine("workspace-edit", workspace=tmp_path))
    result = await registry.dispatch(
        ToolCall(
            "edit",
            "edit_file",
            json.dumps(
                {
                    "path": "nested/stellarweaver.toml",
                    "expected_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "old_text": "unchanged",
                    "new_text": "modified",
                }
            ),
        )
    )
    assert result.data["code"] == "PROTECTED_PATH"
    assert path.read_bytes() == b"unchanged"
    readable = await registry.dispatch(
        ToolCall("read", "read_file", '{"path":"nested/stellarweaver.toml"}')
    )
    assert readable.status == "ok"


def test_cli_does_not_expose_active_controls_as_tools_or_change_evidence(tmp_path: Path) -> None:
    controls = {
        "operator.toml": '[policy]\npreset="workspace-edit"\n',
        "grants.json": json.dumps({"workspace": str(tmp_path), "grants": []}),
        "local-values.txt": "SYNTHETIC_SETTING=fixture-control-value\n",
        "extensions.json": '{"servers": []}',
    }
    for name, content in controls.items():
        (tmp_path / name).write_text(content)
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, capture_output=True)
    path = tmp_path / "fixture.json"
    path.write_text(
        json.dumps(
            [
                {
                    "tool_calls": [
                        {
                            "call_id": "read",
                            "name": "read_file",
                            "arguments_json": '{"path":"local-values.txt"}',
                        }
                    ],
                    "stop_reason": "tool_calls",
                },
                {"text": "Fixture finished"},
            ]
        )
    )
    result = CliRunner().invoke(
        app,
        [
            "exec",
            "Read a fixture",
            "-w",
            str(tmp_path),
            "--config",
            str(tmp_path / "operator.toml"),
            "--policy-file",
            str(tmp_path / "grants.json"),
            "--env-file",
            str(tmp_path / "local-values.txt"),
            "--extensions",
            str(tmp_path / "extensions.json"),
            "--script",
            str(path),
            "--data-dir",
            str(tmp_path / "state"),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    snapshot = SessionStore.inspect(
        json.loads(result.stdout.splitlines()[-1])["payload"]["state_path"]
    )
    assert snapshot.results[0].data["code"] == "PROTECTED_PATH"
    assert "fixture-control-value" not in json.dumps(snapshot.as_dict())
    capabilities = [
        event.payload for event in snapshot.events if event.type == "run.capability_snapshot"
    ]
    assert capabilities[-1]["phase"] == "ready"
    assert capabilities[-1]["entrypoint"] == "cli"
    assert "read_file" in capabilities[-1]["model_visible_tools"]


@pytest.mark.parametrize("incremental", [False, True])
def test_cli_docker_snapshot_omits_active_control_file(tmp_path: Path, incremental: bool) -> None:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, capture_output=True)
    active = tmp_path / "local-values.txt"
    active.write_text("SYNTHETIC_SETTING=fixture-control-value\n")
    (tmp_path / "source.py").write_text("value = 1\n")
    workspace = Workspace(tmp_path)
    workspace.protect(active)
    runner = DockerRunner(
        workspace.root,
        Isolation("sha256:" + "a" * 64, (), "cli-fixture"),
        incremental_snapshots=incremental,
        workspace=workspace,
    )
    with io.BytesIO() as archive:
        runner._pack(archive)
        with tarfile.open(fileobj=archive) as packed:
            assert packed.getnames() == ["source.py"]
