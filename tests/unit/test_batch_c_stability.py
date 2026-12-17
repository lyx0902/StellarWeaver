"""Regression tests for Batch C stability fixes (P1.3, P1.4, P1.5)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from stellarweaver import cli
from stellarweaver.config import AppConfig, HarnessConfig, PolicyConfig
from stellarweaver.domain import ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.service import build_agent
from stellarweaver.session.store import SessionStore
from stellarweaver.web import delivery as web_delivery
from stellarweaver.web.delivery import (
    MAX_LIVE_FILE_BYTES,
    MAX_LIVE_FILES,
    MAX_LIVE_TOTAL_BYTES,
    Delivery,
    clip_utf8_bytes,
)


def _git(repo: Path, *args: str) -> None:
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")


def test_p13_clip_utf8_bytes_strictly_respects_multibyte_chinese_limits() -> None:
    chinese = "中文测试内容一二三四五六七八九十\n" * 4000
    clipped, truncated = clip_utf8_bytes(chinese, MAX_LIVE_FILE_BYTES)
    assert truncated is True
    assert len(clipped.encode("utf-8")) <= MAX_LIVE_FILE_BYTES
    assert clipped.endswith("\n[truncated]")


def test_p13_live_diff_bounds_file_count_git_calls_utf8_bytes_special_paths_and_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    # Create 45 tracked files including Chinese & spaced filenames + binary file.
    for i in range(43):
        (repo / f"file_{i:02d}.py").write_text(f"val = {i}\n", encoding="utf-8", newline="\n")
    (repo / "中文 路径.txt").write_text("原始中文\n", encoding="utf-8", newline="\n")
    (repo / "bin_asset.dat").write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Modify all 45 files, making several contain large Chinese payloads.
    for i in range(43):
        body = f"val = {i + 100}\n" + ("# 中文注释行内容很长用来触发字节截断\n" * (300 if i < 8 else 1))
        (repo / f"file_{i:02d}.py").write_text(body, encoding="utf-8", newline="\n")
    (repo / "中文 路径.txt").write_text("更新后的中文内容\n", encoding="utf-8", newline="\n")
    (repo / "bin_asset.dat").write_bytes(b"\x00\x01\x02\x09\xff")

    git_calls: list[tuple[str, ...]] = []
    real_git_bounded = web_delivery.git_bounded

    def _counting_git(
        root: Path, *args: str, timeout: float = 1.5, max_bytes: int = 512 * 1024
    ) -> tuple[bytes, bool]:
        git_calls.append(tuple(args))
        return real_git_bounded(root, *args, timeout=timeout, max_bytes=max_bytes)

    monkeypatch.setattr(web_delivery, "git_bounded", _counting_git)

    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    delivery.begin()
    snap = delivery.live_diff_if_changed()
    assert snap is not None
    assert snap["total_files"] == 45
    assert len(snap["files"]) == MAX_LIVE_FILES
    assert snap["truncated"] is True
    assert snap["stats_partial"] is True
    # Must use batched git diff (at most ~5 git invocations, never 45).
    assert len(git_calls) <= 6
    total_diff_bytes = sum(len(item["diff"].encode("utf-8")) for item in snap["files"])
    assert total_diff_bytes <= MAX_LIVE_TOTAL_BYTES
    for item in snap["files"]:
        assert len(item["diff"].encode("utf-8")) <= MAX_LIVE_FILE_BYTES

    # Second call with identical workspace & verification state must dedupe (return None).
    assert delivery.live_diff_if_changed() is None

    # Special path (Chinese + spaces) & binary file verified directly in a small repo.
    small = tmp_path / "small"
    _init_repo(small)
    (small / "中文 路径.txt").write_text("旧\n", encoding="utf-8", newline="\n")
    (small / "img.bin").write_bytes(b"\x00\x01\x02")
    _git(small, "add", ".")
    _git(small, "commit", "-m", "init")
    (small / "中文 路径.txt").write_text("新\n", encoding="utf-8", newline="\n")
    (small / "img.bin").write_bytes(b"\x00\x01\x09")
    d_small = Delivery(small, tmp_path / "state2", isolated=True)
    d_small.begin()
    small_snap = d_small.live_diff()
    by_path = {f["path"]: f for f in small_snap["files"]}
    assert "中文 路径.txt" in by_path
    assert "+新" in by_path["中文 路径.txt"]["diff"]
    assert "img.bin" in by_path


def test_p13_live_diff_timeout_returns_partial_without_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    def _always_timeout(
        root: Path, *args: str, timeout: float = 1.5, max_bytes: int = 512 * 1024
    ) -> tuple[bytes, bool]:
        del root, args, timeout, max_bytes
        return b"", True

    monkeypatch.setattr(web_delivery, "git_bounded", _always_timeout)
    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    snap = delivery.live_diff(budget_seconds=0.2)
    assert snap["truncated"] is True
    assert snap["stats_partial"] is True
    assert snap["files"] == []


def test_p14_unified_verification_state_and_follow_up_safety_rules(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Scenario 1: Supplemental run_tests fails -> formal report is 'unconfirmed',
    # BUT verification_summary marks has_unresolved_failure=True, safe_to_continue=False.
    d1 = Delivery(repo, tmp_path / "s1", isolated=True, required_commands=(("pytest",), ("ruff", "check")))
    d1.begin()
    d1.started({"operation_id": "t1", "tool": "run_tests", "argv": ["pytest"]})
    d1.result(
        ToolResult(
            "c1", "t1", "run_tests", "error", "failed",
            {"exit_code": 1, "diagnostic": {"target": "tests"}},
        )
    )
    assert d1.live_diff()["verification_state"] == "failed"
    rep1 = d1.report("run-1", {"run_status": "completed"})
    assert rep1["verification"] == "unconfirmed"
    assert rep1["verification_summary"]["has_unresolved_failure"] is True
    assert rep1["verification_summary"]["safe_to_continue"] is False

    # Scenario 2: Same run_tests command reruns and passes in the same edit generation ->
    # clears the prior failure; live becomes 'partial' and safe_to_continue becomes True.
    d1.started({"operation_id": "t2", "tool": "run_tests", "argv": ["pytest"]})
    d1.result(
        ToolResult(
            "c2", "t2", "run_tests", "ok", "ok",
            {"exit_code": 0, "stderr": "Ran 3 tests in 0.01s\n", "diagnostic": {"target": "tests"}},
        )
    )
    assert d1.live_diff()["verification_state"] == "partial"
    rep2 = d1.report("run-1", {"run_status": "completed"})
    assert rep2["verification_summary"]["has_unresolved_failure"] is False
    assert rep2["verification_summary"]["safe_to_continue"] is True

    # Scenario 3: Supplemental run_tests times out -> safe_to_continue=False, live='timed_out'.
    d2 = Delivery(repo, tmp_path / "s2", isolated=True, required_commands=(("pytest",),))
    d2.begin()
    d2.started({"operation_id": "t3", "tool": "run_tests", "argv": ["pytest"]})
    d2.result(
        ToolResult(
            "c3", "t3", "run_tests", "error", "timeout",
            {"code": "COMMAND_TIMEOUT", "exit_code": None, "diagnostic": {"target": "tests"}},
        )
    )
    assert d2.live_diff()["verification_state"] == "timed_out"
    rep3 = d2.report("run-2", {"run_status": "completed"})
    assert rep3["verification"] == "unconfirmed"
    assert rep3["verification_summary"]["has_unresolved_failure"] is True
    assert rep3["verification_summary"]["safe_to_continue"] is False

    # Scenario 4: Only 1 of 2 required run_command checks passed -> live='partial', formal='unconfirmed';
    # once both pass -> live='passed', formal='passed'.
    d3 = Delivery(repo, tmp_path / "s3", isolated=True, required_commands=(("pytest",), ("ruff", "check")))
    d3.begin()
    d3.started({"operation_id": "r1", "tool": "run_command", "argv": ["pytest"]})
    d3.result(
        ToolResult(
            "c4", "r1", "run_command", "ok", "ok",
            {"argv": ["pytest"], "exit_code": 0, "process_management": {"cleanup_confirmed": True}},
        )
    )
    assert d3.live_diff()["verification_state"] == "partial"
    assert d3.report("run-3", {"run_status": "completed"})["verification"] == "unconfirmed"
    d3.started({"operation_id": "r2", "tool": "run_command", "argv": ["ruff", "check"]})
    d3.result(
        ToolResult(
            "c5", "r2", "run_command", "ok", "ok",
            {"argv": ["ruff", "check"], "exit_code": 0, "process_management": {"cleanup_confirmed": True}},
        )
    )
    assert d3.live_diff()["verification_state"] == "passed"
    rep4 = d3.report("run-3", {"run_status": "completed"})
    assert rep4["verification"] == "passed"
    assert rep4["verification_summary"]["safe_to_continue"] is True


async def test_p15_cli_plan_tool_override_syncs_config_receipt_and_capability_snapshot(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps([{"text": "ok"}]), encoding="utf-8")

    # 1) Default CLI exec enables task_plan_tool and records it in config & capability snapshot.
    data_on = tmp_path / "state_on"
    rc = await cli.execute_task(
        task="check status",
        workspace=repo,
        config_path=None,
        provider="fake",
        script=script_path,
        policy="read-only",
        policy_file=None,
        json_output=True,
        interactive=False,
        data_dir=data_on,
        fail_on_verification_error=False,
        plan_tool=None,
    )
    assert rc == 0
    session_on = next(data_on.rglob("*.sqlite3"))
    snap_on = SessionStore.inspect(session_on, workspace=repo)
    with sqlite3.connect(session_on) as conn_on:
        cfg_on = json.loads(conn_on.execute("SELECT config_json FROM sessions").fetchone()[0])
    assert cfg_on["harness"]["task_plan_tool"] is True
    cap_on = next(e.payload for e in snap_on.events if e.type == "run.capability_snapshot")
    assert "update_plan" in cap_on["model_visible_tools"]

    # 2) Explicit --no-plan-tool records task_plan_tool=False AND cli_overrides provenance.
    data_off = tmp_path / "state_off"
    rc2 = await cli.execute_task(
        task="check status",
        workspace=repo,
        config_path=None,
        provider="fake",
        script=script_path,
        policy="read-only",
        policy_file=None,
        json_output=True,
        interactive=False,
        data_dir=data_off,
        fail_on_verification_error=False,
        plan_tool=False,
    )
    assert rc2 == 0
    session_off = next(data_off.rglob("*.sqlite3"))
    snap_off = SessionStore.inspect(session_off, workspace=repo)
    with sqlite3.connect(session_off) as conn_off:
        cfg_off = json.loads(conn_off.execute("SELECT config_json FROM sessions").fetchone()[0])
    assert cfg_off["harness"]["task_plan_tool"] is False
    cap_off = next(e.payload for e in snap_off.events if e.type == "run.capability_snapshot")
    assert "update_plan" not in cap_off["model_visible_tools"]
    prov_off = next(e.payload for e in snap_off.events if e.type == "session.config_provenance")
    assert "harness.task_plan_tool" in prov_off["cli_overrides"]


def test_p15_benchmark_profiles_isolate_interactive_tools_and_prompts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with SessionStore(repo, data_dir=tmp_path / "state") as store:
        swe_cfg = AppConfig(
            policy=PolicyConfig(preset="benchmark"),
            harness=HarnessConfig(profile="swe-python"),
        )
        swe_agent = build_agent(
            swe_cfg,
            FakeModel(),
            store,
            interactive=False,
        )
        swe_tools = {s["function"]["name"] for s in swe_agent.registry.schemas()}
        assert "update_plan" not in swe_tools
        assert "update_plan" not in swe_agent.system_prompt
        assert swe_agent.harness_config.task_plan_tool is False
        assert swe_agent.harness_config.requirement_completion_gate is False
        assert swe_agent.harness_config.post_edit_lsp_diagnostics is False
        assert swe_agent.steering is None
        assert PolicyEngine("benchmark", workspace=repo).preset == "benchmark"

        tb_cfg = AppConfig(
            policy=PolicyConfig(preset="benchmark"),
            harness=HarnessConfig(profile="terminal-minimal"),
        )
        tb_agent = build_agent(tb_cfg, FakeModel(), store, interactive=False)
        tb_tools = {s["function"]["name"] for s in tb_agent.registry.schemas()}
        assert "update_plan" not in tb_tools
        assert "update_plan" not in tb_agent.system_prompt
        assert tb_agent.harness_config.task_plan_tool is False
        assert tb_agent.harness_config.requirement_completion_gate is False
        assert tb_agent.harness_config.post_edit_lsp_diagnostics is False
        assert tb_agent.steering is None
