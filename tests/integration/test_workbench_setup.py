"""Windows installer regression tests. No daemon, live checkout or provider access."""

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell wizard")


@pytest.fixture
def checkout(tmp_path):
    target = tmp_path / "fresh install"
    (target / "scripts").mkdir(parents=True)
    (target / "deploy").mkdir()
    for name in ["workbench.ps1", "setup.ps1"]:
        shutil.copy(ROOT / "scripts" / name, target / "scripts")
    for source in (ROOT / "deploy").glob("*.example"):
        shutil.copy(source, target / "deploy")
    shutil.copy(ROOT / ".env.example", target)
    # Replace all access to the host engine in this private fixture. Fail on unexpected calls.
    with (target / "scripts/workbench.ps1").open("a", encoding="utf8") as script:
        script.write("""
function Assert-LocalDocker {}
function Assert-NewStack {}
function Assert-FreePort([int]$Port) {}
function docker { throw 'unexpected Docker operation' }
function Get-WorkbenchConfig { [pscustomobject]@{Managed=$true; Name='stellarweaver'} }
function Start-WorkbenchStack {}
function Get-WorkbenchContainers { 'existing' }
""")
    return target


def invoke(root, args, success=True):
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            "& .\\scripts\\setup.ps1 -NoBrowser " + args,
        ],
        cwd=root,
        env={
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(
                ("SW_", "STELLARWEAVER_", "GIT_", "COMPOSE_", "GEMINI_", "TAVILY_", "PSMODULEPATH")
            )
        },
        capture_output=True,
        timeout=40,
    )
    assert (result.returncode == 0) == success, result.stderr.decode(errors="replace")
    return result.stdout + result.stderr


def test_offline_demo_and_idempotence(checkout):
    log = invoke(checkout, "-Mode Offline")
    state = checkout / ".stellarweaver"
    project = state / "examples/hello"
    assert (project / "hello.py").exists()
    subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=project, check=True)
    files = [checkout / ".env", state / "workbench.members.json", state / "workbench.compose.env"]
    saved = [f.read_bytes() for f in files]
    cfg = dict(line.split("=", 1) for line in saved[2].decode().splitlines())
    assert json.loads(saved[1])[0]["id"] == cfg["SW_G5_LOCAL_OWNER_ID"]
    assert cfg["SW_WORKBENCH_PROVIDER"] == "fake"
    assert cfg["SW_WORKBENCH_REPAIR"] == cfg["SW_WORKBENCH_DIRECT_EDIT"] == "0"
    assert "COMPOSE_PROFILES" not in cfg
    assert len(base64.b64decode(cfg["SW_WORKBENCH_SETTINGS_KEY"], validate=True)) == 32
    secrets = {
        cfg[k]
        for k in (
            "SW_PG_ADMIN_PASSWORD",
            "SW_PG_APP_PASSWORD",
            "SW_G5_EXECUTOR_TOKEN",
            "SW_WORKBENCH_SETTINGS_KEY",
        )
    }
    assert len(secrets) == 4 and all(len(s) >= 32 and s.encode() not in log for s in secrets)
    invoke(checkout, "-Mode Enhanced")
    assert saved == [f.read_bytes() for f in files]


@pytest.mark.parametrize(
    "provider,env_name",
    [
        ("deepseek", "STELLARWEAVER_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    ],
)
def test_online_configuration(checkout, provider, env_name):
    project = checkout / "projects/fixture"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "--allow-empty",
            "-qm",
            "init",
        ],
        cwd=project,
        check=True,
    )
    log = invoke(
        checkout,
        f"-Mode Standard -Provider {provider} -ProjectPath '.\\projects\\fixture' "
        "-ApiKey (ConvertTo-SecureString 'fixture-only' -AsPlainText -Force) "
        "-Writeback -DirectEdit",
    )
    assert b"fixture-only" not in log
    assert f"{env_name}=fixture-only" in (checkout / ".env").read_text()
    cfg = (checkout / ".stellarweaver/workbench.compose.env").read_text(encoding="utf8")
    assert f"SW_WORKBENCH_PROVIDER={provider}" in cfg
    assert "COMPOSE_PROFILES=writeback" in cfg
    assert "SW_WORKBENCH_WRITEBACK=1" in cfg and "SW_WORKBENCH_DIRECT_EDIT=1" in cfg


def test_conflicts_leave_existing_files_untouched(checkout):
    invoke(checkout, "-Mode Offline -WebPort 29870 -DbPort 29870", success=False)
    invoke(checkout, "-Mode Offline -DirectEdit", success=False)
    invoke(checkout, "-Mode Custom -Provider fake -DirectEdit", success=False)
    assert not (checkout / ".env").exists()
    key = checkout / ".env"
    key.write_bytes(b"existing=keep")
    invoke(checkout, "-Mode Offline", success=False)
    assert key.read_bytes() == b"existing=keep"
    assert not (checkout / ".stellarweaver/workbench.compose.env").exists()
