"""Group 3 regression tests: P1.1-3 proof consistency, P1.2-1 LSP strict budget/waiters/quota,
P1.2-2 bounded live diff path scan & status, P1.2-3 experiment dashboard missing/zero/partial telemetry."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.tools.lsp_diagnostics import LspDiagnosticManager
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.staging import register_apply_patch
from stellarweaver.web import delivery as web_delivery
from stellarweaver.web.delivery import Delivery, attach_candidate_proof
from stellarweaver.web.review import candidate
from stellarweaver.web.terminal_experiments import _critic_summary_extras


def _git(repo: Path, *args: str) -> None:
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")


def test_p113_attach_candidate_proof_keeps_verification_proof_and_summary_in_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    delivery = Delivery(repo, tmp_path / "state", isolated=True, required_commands=(("pytest",),))
    delivery.begin()
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8", newline="\n")
    delivery.result(ToolResult("e1", "e1", "edit_file", "ok", "edited", {"path": "app.py", "diff": "+x = 2"}))
    delivery.started({"operation_id": "chk1", "tool": "run_command", "argv": ["pytest"]})
    delivery.result(
        ToolResult(
            "c1",
            "chk1",
            "run_command",
            "ok",
            "ok",
            {
                "argv": ["pytest"],
                "exit_code": 0,
                "stdout": "2 passed in 0.01s\n",
                "process_management": {"cleanup_confirmed": True},
            },
        )
    )
    report = delivery.report("r1", {"run_status": "completed"})
    report["review"] = candidate(repo)
    assert report["verification"] == "passed"
    assert report["verification_summary"]["safe_to_continue"] is True

    # 1) Candidate mutates AFTER report() was built, before attach_candidate_proof().
    (repo / "app.py").write_text("x = 999\n", encoding="utf-8", newline="\n")
    attach_candidate_proof(report, delivery)
    assert report["verification"] == "stale"
    assert report["proof"]["state"] == "stale"
    assert report["verification_summary"]["state"] == "stale"
    assert report["verification_summary"]["safe_to_continue"] is False

    # 2) Snapshot becomes unconfirmable (None) during attach_candidate_proof().
    report2 = delivery.report("r2", {"run_status": "completed"})
    report2["review"] = candidate(repo)
    monkeypatch.setattr(delivery, "snapshot", lambda: None)
    attach_candidate_proof(report2, delivery)
    assert report2["verification"] == "unconfirmed"
    assert report2["proof"]["state"] == "unconfirmed"
    assert report2["verification_summary"]["state"] == "unconfirmed"
    assert report2["verification_summary"]["safe_to_continue"] is False


async def test_p121_lsp_pull_waiters_do_not_leak_and_strict_budget_cancels_slow_server(
    tmp_path: Path,
) -> None:
    pull_server = tmp_path / "pull_lsp.py"
    pull_server.write_text(
        """
import json, sys
def read_msg():
    cl = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\\r\\n", b"\\n"):
            break
        t = line.decode("ascii", errors="ignore").strip()
        if t.lower().startswith("content-length:"):
            cl = int(t.split(":", 1)[1].strip())
    if cl is None:
        return None
    return json.loads(sys.stdin.buffer.read(cl).decode("utf-8"))
def send_msg(p):
    b = json.dumps(p).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(b)}\\r\\n\\r\\n".encode("ascii") + b)
    sys.stdout.buffer.flush()
while True:
    m = read_msg()
    if m is None:
        break
    method = m.get("method")
    if method == "initialize":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": {"capabilities": {"diagnosticProvider": {"interFileDependencies": False}}}})
    elif method == "textDocument/diagnostic":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": {"kind": "full", "items": []}})
    elif method == "shutdown":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": None})
    elif method == "exit":
        break
""",
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    py = repo / "app.py"
    py.write_text("x = 1\n", encoding="utf-8", newline="\n")
    mgr = LspDiagnosticManager(
        repo,
        timeout_seconds=3.0,
        server_commands={"python": (sys.executable, str(pull_server))},
    )
    try:
        for i in range(40):
            await mgr.diagnose_edit(
                py, "app.py", before_bytes=None, after_bytes=f"x = {i}\n".encode(), after_sha256=f"h{i}"
            )
        session = mgr._sessions["python"]
        assert sum(len(v) for v in session._publish_waiters.values()) == 0
        assert len(session._publish_waiters) == 0
    finally:
        await mgr.aclose()

    # Slow server taking 0.65s must time out near the 0.25s budget (NOT inflate by +2.0s).
    slow_server = tmp_path / "slow_diag_lsp.py"
    slow_server.write_text(
        """
import json, sys, time
def read_msg():
    cl = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\\r\\n", b"\\n"):
            break
        t = line.decode("ascii", errors="ignore").strip()
        if t.lower().startswith("content-length:"):
            cl = int(t.split(":", 1)[1].strip())
    if cl is None:
        return None
    return json.loads(sys.stdin.buffer.read(cl).decode("utf-8"))
def send_msg(p):
    b = json.dumps(p).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(b)}\\r\\n\\r\\n".encode("ascii") + b)
    sys.stdout.buffer.flush()
while True:
    m = read_msg()
    if m is None:
        break
    method = m.get("method")
    if method == "initialize":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": {"capabilities": {"diagnosticProvider": {}}}})
    elif method == "textDocument/diagnostic":
        time.sleep(0.65)
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": {"kind": "full", "items": []}})
    elif method == "shutdown":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": None})
    elif method == "exit":
        break
""",
        encoding="utf-8",
    )
    mgr_slow = LspDiagnosticManager(
        repo,
        timeout_seconds=3.0,
        server_commands={"python": (sys.executable, str(slow_server))},
    )
    try:
        # Warm up session startup first so initialize cost doesn't mask diagnostic timeout.
        await mgr_slow.diagnose_edit(
            py, "app.py", before_bytes=None, after_bytes=b"x = 1\n", after_sha256="warm", budget_seconds=2.0
        )
        t0 = time.monotonic()
        res = await mgr_slow.diagnose_edit(
            py, "app.py", before_bytes=None, after_bytes=b"x = 2\n", after_sha256="slow", budget_seconds=0.25
        )
        diag_elapsed = time.monotonic() - t0
        assert res["lsp_meta"]["status"] == "timed_out"
        assert res["lsp_meta"]["diagnostic_ms"] < 550
        assert diag_elapsed < 3.0  # includes bounded cleanup grace
    finally:
        await mgr_slow.aclose()


async def test_p121_apply_patch_unsupported_files_do_not_consume_lsp_quota(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    seen: list[str] = []

    class _MockLsp:
        timeout_seconds = 4.0

        def supports_path(self, path: Path) -> bool:
            return path.suffix == ".py"

        async def diagnose_edit(
            self,
            path: Path,
            relative: str,
            *,
            before_bytes: bytes | None,
            after_bytes: bytes,
            after_sha256: str | None = None,
            budget_seconds: float | None = None,
            max_items: int | None = None,
        ) -> dict[str, Any]:
            del path, before_bytes, after_bytes, after_sha256, budget_seconds, max_items
            seen.append(relative)
            return {
                "lsp_diagnostics": [
                    {"path": relative, "severity": "error", "message": "err", "line": 1}
                ],
                "lsp_meta": {"status": "completed", "baseline_status": "available", "reported_count": 1},
            }

        async def aclose(self) -> None:
            return None

    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(
        repo, PolicyEngine("auto", workspace=repo), artifacts_dir=tmp_path / "art", harness=harness
    )
    register_apply_patch(registry)
    registry.lsp_diagnostics = _MockLsp()  # type: ignore[assignment]
    changes = [
        {"path": "README.md", "expected_sha256": None, "content": "# hi\n"},
        {"path": "CHANGELOG.md", "expected_sha256": None, "content": "v1\n"},
        {"path": "config.json", "expected_sha256": None, "content": "{}\n"},
        {"path": "example.yaml", "expected_sha256": None, "content": "a: 1\n"},
        {"path": "notes.txt", "expected_sha256": None, "content": "note\n"},
        {"path": "main.py", "expected_sha256": None, "content": "z = 1\n"},
    ]
    res = await registry.dispatch(
        ToolCall("ap-nonpy", "apply_patch", json.dumps({"changes": changes})),
        operation_id="op-ap-nonpy",
    )
    assert res.status == "ok"
    assert seen == ["main.py"]
    assert res.data["lsp_meta"]["diagnosed_files"] == 1
    assert res.data["lsp_meta"]["skipped_files"] == 0
    assert res.data["lsp_meta"]["reported_count"] == 1


def test_p122_live_diff_aborts_path_resolve_loop_at_deadline_and_distinguishes_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    # 1) Clean repo -> diff_status == 'complete', total_files == 0.
    d_clean = Delivery(repo, tmp_path / "s0", isolated=True)
    clean_snap = d_clean.live_diff()
    assert clean_snap["diff_status"] == "complete"
    assert clean_snap["total_files"] == 0

    # 2) 200 paths with 1ms resolve delay under 100ms budget MUST abort well before 200 calls.
    fake_status = b"".join(f"M\0f{i:03d}.py\0".encode() for i in range(200))
    resolve_calls = 0

    def _fake_git(
        root: Path, *args: str, timeout: float = 1.5, max_bytes: int = 512 * 1024
    ) -> tuple[bytes, bool]:
        del root, timeout, max_bytes
        if "rev-parse" in args:
            return b"abc123\n", False
        if "--name-status" in args:
            return fake_status, False
        return b"", False

    real_resolve = web_delivery.Workspace.resolve

    def _slow_resolve(self: Any, rel: str, **kwargs: Any) -> Path:
        nonlocal resolve_calls
        resolve_calls += 1
        time.sleep(0.002)
        return real_resolve(self, rel, **kwargs)

    monkeypatch.setattr(web_delivery, "git_bounded", _fake_git)
    monkeypatch.setattr(web_delivery.Workspace, "resolve", _slow_resolve)
    d_slow = Delivery(repo, tmp_path / "s1", isolated=True)
    snap = d_slow.live_diff(budget_seconds=0.08)
    assert resolve_calls < 100
    assert snap["diff_status"] in {"partial", "unavailable"}
    assert snap["diff_reason"] == "time_budget_exceeded"
    assert snap["truncated"] is True

    # 3) Git failure -> diff_status == 'unavailable' (distinct from 'complete' zero diff).
    def _fail_git(*args: Any, **kwargs: Any) -> tuple[bytes, bool]:
        raise web_delivery.ToolError("ISOLATION_GIT_FAILED", "git failed")

    monkeypatch.setattr(web_delivery, "git_bounded", _fail_git)
    snap_fail = Delivery(repo, tmp_path / "s2", isolated=True).live_diff()
    assert snap_fail["diff_status"] == "unavailable"
    assert snap_fail["diff_reason"] == "git_failed"


def test_p123_critic_summary_distinguishes_missing_true_zero_and_partial_coverage() -> None:
    # 1) All missing counts -> None (NOT 0), coverage 0/2.
    rows_missing = [
        {"task_name": "a", "planned": True, "critic_mode": "active"},
        {"task_name": "b", "planned": True, "critic_mode": "active"},
    ]
    ex_missing = _critic_summary_extras({}, rows_missing)
    assert ex_missing["critic_blocking_findings"] is None
    assert ex_missing["critic_warning_findings"] is None
    assert ex_missing["critic_verified_warning_findings"] is None
    assert ex_missing["critic_handoff_trials"] is None
    assert ex_missing["critic_telemetry_coverage"]["blocking_findings"] == {"observed": 0, "total": 2}

    # 2) All true zero -> 0, coverage 2/2.
    rows_zero = [
        {
            "task_name": "a",
            "planned": True,
            "critic_mode": "active",
            "critic_handoff_triggered": False,
            "critic_blocking_findings": 0,
            "critic_warning_findings": 0,
            "critic_verified_warning_findings": 0,
            "critic_estimated_cost_usd": 0.0,
        },
        {
            "task_name": "b",
            "planned": True,
            "critic_mode": "active",
            "critic_handoff_triggered": False,
            "critic_blocking_findings": 0,
            "critic_warning_findings": 0,
            "critic_verified_warning_findings": 0,
            "critic_estimated_cost_usd": 0.0,
        },
    ]
    ex_zero = _critic_summary_extras({"critic_audited_trials": 2}, rows_zero)
    assert ex_zero["critic_blocking_findings"] == 0
    assert ex_zero["critic_warning_findings"] == 0
    assert ex_zero["critic_handoff_trials"] == 0
    assert ex_zero["critic_total_estimated_cost_usd"] == 0.0
    assert ex_zero["critic_telemetry_coverage"]["warning_findings"] == {"observed": 2, "total": 2}

    # 3) Mixed (0, missing, 2) -> subtotal 2 with coverage 2/3.
    rows_mixed = [
        {"task_name": "a", "planned": True, "critic_mode": "active", "critic_warning_findings": 0, "critic_estimated_cost_usd": 0.05},
        {"task_name": "b", "planned": True, "critic_mode": "active"},
        {"task_name": "c", "planned": True, "critic_mode": "active", "critic_warning_findings": 2, "critic_estimated_cost_usd": 0.10},
    ]
    ex_mixed = _critic_summary_extras({}, rows_mixed)
    assert ex_mixed["critic_warning_findings"] == 2
    assert ex_mixed["critic_telemetry_coverage"]["warning_findings"] == {"observed": 2, "total": 3}
    assert ex_mixed["critic_total_estimated_cost_usd"] == 0.15
    assert ex_mixed["critic_telemetry_coverage"]["estimated_cost_usd"] == {"observed": 2, "total": 3}


def test_p122_untracked_large_file_is_bounded_and_dedup_only_commits_after_publish(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "big.txt").write_bytes(b"a" * (300 * 1024))
    delivery = Delivery(repo, tmp_path / "state", isolated=True)
    prepared = delivery.prepare_live_diff_if_changed()
    assert prepared is not None
    snap, fp = prepared
    assert snap["diff_status"] == "complete"
    assert "[file too large or non-regular]" in snap["files"][0]["diff"]
    # Before commit_live_diff_fingerprint, preparing again still returns the payload (retry-safe).
    assert delivery.prepare_live_diff_if_changed() is not None
    delivery.commit_live_diff_fingerprint(fp)
    assert delivery.prepare_live_diff_if_changed() is None

