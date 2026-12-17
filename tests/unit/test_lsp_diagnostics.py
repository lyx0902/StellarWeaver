"""Unit tests for incremental post-edit LSP semantic diagnostics."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from stellarweaver.config import HarnessConfig
from stellarweaver.domain import ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.tools.lsp_diagnostics import (
    LspDiagnostic,
    LspDiagnosticManager,
    filter_new_diagnostics,
)
from stellarweaver.tools.registry import ToolRegistry

_FAKE_LSP_SCRIPT = r"""
import json, sys

def read_msg():
    content_length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        text = line.decode("ascii", errors="ignore").strip()
        if text.lower().startswith("content-length:"):
            content_length = int(text.split(":", 1)[1].strip())
    if content_length is None:
        return None
    body = sys.stdin.buffer.read(content_length)
    return json.loads(body.decode("utf-8"))

def send_msg(payload):
    body = json.dumps(payload).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    sys.stdout.buffer.flush()

def analyze(text):
    diags = []
    for idx, line in enumerate(text.splitlines()):
        if "PREEXISTING_UNDEFINED" in line:
            diags.append({
                "range": {"start": {"line": idx, "character": 0}, "end": {"line": idx, "character": 5}},
                "severity": 1,
                "code": "reportUndefinedVariable",
                "source": "fake-pyright",
                "message": "PREEXISTING_UNDEFINED is not defined",
            })
        if "NEW_BROKEN_SYMBOL" in line:
            diags.append({
                "range": {"start": {"line": idx, "character": 4}, "end": {"line": idx, "character": 12}},
                "severity": 1,
                "code": "reportUndefinedVariable",
                "source": "fake-pyright",
                "message": "NEW_BROKEN_SYMBOL is not defined",
            })
        if "UNUSED_WARN" in line:
            diags.append({
                "range": {"start": {"line": idx, "character": 0}, "end": {"line": idx, "character": 5}},
                "severity": 2,
                "code": "reportUnusedVariable",
                "source": "fake-pyright",
                "message": "UNUSED_WARN is unused",
            })
    return diags

while True:
    msg = read_msg()
    if msg is None:
        break
    method = msg.get("method")
    if method == "initialize":
        send_msg({"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {}}})
    elif method == "shutdown":
        send_msg({"jsonrpc": "2.0", "id": msg["id"], "result": None})
    elif method == "exit":
        break
    elif method == "textDocument/didOpen":
        doc = msg["params"]["textDocument"]
        send_msg({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": doc["uri"], "version": doc["version"], "diagnostics": analyze(doc["text"])},
        })
    elif method == "textDocument/didChange":
        doc = msg["params"]["textDocument"]
        text = msg["params"]["contentChanges"][0]["text"]
        send_msg({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": doc["uri"], "version": doc["version"], "diagnostics": analyze(text)},
        })
"""


def test_filter_new_diagnostics_drops_preexisting_and_caps_errors_first() -> None:
    before = [
        LspDiagnostic("a.py", "error", "x is not defined", line=1, code="E1"),
    ]
    after = [
        LspDiagnostic("a.py", "error", "x is not defined", line=5, code="E1"),
        LspDiagnostic("a.py", "warning", "unused y", line=2, code="W1"),
        LspDiagnostic("a.py", "error", "z is not defined", line=3, code="E2"),
    ]
    items, filtered, truncated = filter_new_diagnostics(before, after, max_items=1)
    assert filtered == 1
    assert truncated is True
    assert len(items) == 1
    assert items[0].severity == "error"
    assert items[0].code == "E2"


async def test_lsp_post_edit_filters_preexisting_and_reports_newly_introduced(
    tmp_path: Path,
) -> None:
    server = tmp_path / "fake_lsp.py"
    server.write_text(_FAKE_LSP_SCRIPT, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "app.py"
    original = "def existing():\n    return PREEXISTING_UNDEFINED\n\ndef calc():\n    return 1\n"
    target.write_text(original, encoding="utf-8", newline="\n")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(repo, PolicyEngine("auto", workspace=repo), harness=harness)
    registry.lsp_diagnostics = LspDiagnosticManager(
        repo,
        timeout_seconds=5.0,
        max_diagnostics=5,
        server_commands={"python": (sys.executable, str(server))},
    )
    try:
        call = ToolCall(
            "e1",
            "edit_file",
            json.dumps(
                {
                    "path": "app.py",
                    "expected_sha256": before_hash,
                    "old_text": "    return 1",
                    "new_text": "    UNUSED_WARN = 2\n    return NEW_BROKEN_SYMBOL",
                }
            ),
        )
        result = await registry.dispatch(call, operation_id="op-lsp-1")
    finally:
        await registry.aclose()

    assert result.status == "ok"
    diags = result.data.get("lsp_diagnostics")
    assert isinstance(diags, list)
    # PREEXISTING_UNDEFINED must be filtered out; NEW_BROKEN_SYMBOL (error) comes before UNUSED_WARN (warning).
    assert [d["message"] for d in diags] == [
        "NEW_BROKEN_SYMBOL is not defined",
        "UNUSED_WARN is unused",
    ]
    assert result.data["lsp_meta"]["preexisting_filtered"] == 1
    assert result.data["lsp_meta"]["after_sha256"] == result.data["after_sha256"]
    assert "[lsp_diagnostic] error app.py:" in result.content


async def test_lsp_unavailable_or_crashing_server_degrades_gracefully(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "index.ts"
    target.write_text("export const x = 1;\n", encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(repo, PolicyEngine("auto", workspace=repo), harness=harness)
    # Point TypeScript server to a command that exits immediately with non-zero code.
    registry.lsp_diagnostics = LspDiagnosticManager(
        repo,
        timeout_seconds=1.5,
        server_commands={"typescript": (sys.executable, "-c", "import sys; sys.exit(2)")},
    )
    try:
        call = ToolCall(
            "e2",
            "edit_file",
            json.dumps(
                {
                    "path": "index.ts",
                    "expected_sha256": before_hash,
                    "old_text": "export const x = 1;",
                    "new_text": "export const x = 2;",
                }
            ),
        )
        result = await registry.dispatch(call, operation_id="op-lsp-2")
    finally:
        await registry.aclose()

    assert result.status == "ok"
    assert "lsp_diagnostics" not in result.data
    assert "export const x = 2;" in target.read_text(encoding="utf-8")


async def test_lsp_aclose_sends_shutdown_and_exit_and_strips_sensitive_env(
    tmp_path: Path, monkeypatch: Any
) -> None:
    log_file = tmp_path / "lsp_methods.json"
    server = tmp_path / "audit_lsp.py"
    server.write_text(
        f"""
import json, os, sys
methods = []
leaked = [k for k in ("DEEPSEEK_API_KEY", "DATABASE_URL") if k in os.environ]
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
    sys.stdout.buffer.write(f"Content-Length: {{len(b)}}\\r\\n\\r\\n".encode("ascii") + b)
    sys.stdout.buffer.flush()
while True:
    m = read_msg()
    if m is None:
        break
    method = m.get("method")
    methods.append(method)
    if method == "initialize":
        send_msg({{"jsonrpc": "2.0", "id": m["id"], "result": {{"capabilities": {{}}}}}})
    elif method == "textDocument/didOpen":
        doc = m["params"]["textDocument"]
        send_msg({{"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {{"uri": doc["uri"], "version": doc["version"], "diagnostics": []}}}})
    elif method == "shutdown":
        send_msg({{"jsonrpc": "2.0", "id": m["id"], "result": None}})
    elif method == "exit":
        break
with open({str(log_file)!r}, "w", encoding="utf-8") as fh:
    json.dump({{"methods": methods, "leaked": leaked}}, fh)
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-key-should-not-leak")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "m.py"
    target.write_text("x = 1\n", encoding="utf-8", newline="\n")
    mgr = LspDiagnosticManager(
        repo,
        timeout_seconds=3.0,
        server_commands={"python": (sys.executable, str(server))},
    )
    await mgr.diagnose_edit(target, "m.py", before_bytes=None, after_bytes=b"x = 1\n", after_sha256="abc")
    await mgr.aclose()
    recorded = json.loads(log_file.read_text(encoding="utf-8"))
    assert "shutdown" in recorded["methods"]
    assert "exit" in recorded["methods"]
    assert recorded["methods"].index("shutdown") < recorded["methods"].index("exit")
    assert recorded["leaked"] == []


async def test_lsp_baseline_timeout_is_not_misreported_as_new_errors(tmp_path: Path) -> None:
    server = tmp_path / "slow_before_lsp.py"
    server.write_text(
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
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": {"capabilities": {}}})
    elif method == "textDocument/didOpen":
        # Deliberately omit publishDiagnostics so baseline times out.
        pass
    elif method == "textDocument/didChange":
        doc = m["params"]["textDocument"]
        send_msg({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {
                "uri": doc["uri"],
                "version": doc["version"],
                "diagnostics": [{
                    "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
                    "severity": 1,
                    "code": "E999",
                    "message": "preexisting error",
                }],
            },
        })
    elif method == "shutdown":
        send_msg({"jsonrpc": "2.0", "id": m["id"], "result": None})
    elif method == "exit":
        break
""",
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "app.py"
    target.write_text("a = 1\n", encoding="utf-8", newline="\n")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(repo, PolicyEngine("auto", workspace=repo), harness=harness)
    registry.lsp_diagnostics = LspDiagnosticManager(
        repo,
        timeout_seconds=0.8,
        server_commands={"python": (sys.executable, str(server))},
    )
    try:
        res = await registry.dispatch(
            ToolCall(
                "e3",
                "edit_file",
                json.dumps(
                    {
                        "path": "app.py",
                        "expected_sha256": before_hash,
                        "old_text": "a = 1",
                        "new_text": "a = 2",
                    }
                ),
            ),
            operation_id="op-lsp-baseline-timeout",
        )
    finally:
        await registry.aclose()
    assert res.status == "ok"
    assert res.data["lsp_meta"]["baseline_status"] == "timed_out"
    assert res.data["lsp_meta"]["new_count"] is None
    assert "pre-edit baseline timed_out" in res.content


def _init_git_repo_for_lsp(repo: Path) -> None:
    import subprocess

    repo.mkdir()
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.email", "t@e.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run([git_bin, "config", "user.name", "T"], cwd=repo, check=True, capture_output=True)
    (repo / "base.py").write_text("x = 0\n", encoding="utf-8")
    subprocess.run([git_bin, "add", "base.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run([git_bin, "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


async def test_apply_patch_enforces_shared_lsp_file_budget(tmp_path: Path) -> None:
    from stellarweaver.tools.staging import register_apply_patch

    repo = tmp_path / "repo"
    _init_git_repo_for_lsp(repo)

    calls_seen: list[str] = []

    class _CountingLsp:
        timeout_seconds = 4.0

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
            calls_seen.append(relative)
            return {}

        async def aclose(self) -> None:
            return None

    harness = HarnessConfig(post_edit_syntax_hook=True, post_edit_lsp_diagnostics=True)
    registry = ToolRegistry(
        repo, PolicyEngine("auto", workspace=repo), artifacts_dir=tmp_path / "art", harness=harness
    )
    register_apply_patch(registry)
    registry.lsp_diagnostics = _CountingLsp()  # type: ignore[assignment]
    changes = [
        {"path": f"f{i}.py", "expected_sha256": None, "content": f"v = {i}\n"} for i in range(7)
    ]
    res = await registry.dispatch(
        ToolCall("ap-budget", "apply_patch", json.dumps({"changes": changes})),
        operation_id="op-ap-budget",
    )
    assert res.status == "ok"
    assert len(calls_seen) == 5
    assert res.data["lsp_meta"]["status"] == "budget_exhausted"
    assert res.data["lsp_meta"]["skipped_files"] == 2
