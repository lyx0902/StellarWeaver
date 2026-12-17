"""Incremental post-edit LSP semantic diagnostics for Python and TypeScript.

Speaks standard LSP JSON-RPC over stdio, filters out pre-existing diagnostics
when editing an existing file, enforces strict timeout/output bounds, and
degrades gracefully when no language server is installed or responsive.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from stellarweaver.domain import JSONDict

LanguageId = Literal["python", "typescript", "typescriptreact", "javascript", "javascriptreact"]
ServerFamily = Literal["python", "typescript"]
BaselineStatus = Literal["available", "unavailable", "timed_out"]
LspStatus = Literal["completed", "cancelled", "timed_out", "server_error", "budget_exhausted"]

PATCH_LSP_MAX_FILES = 5
PATCH_LSP_TOTAL_BUDGET_SECONDS = 6.0
PATCH_LSP_MAX_TOTAL_DIAGNOSTICS = 15

_LSP_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "TMP",
        "TEMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "NODE_PATH",
        "NODE_OPTIONS",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "APPDATA",
        "LOCALAPPDATA",
        "HOMEDRIVE",
        "HOMEPATH",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
    }
)


def _lsp_subprocess_env() -> dict[str, str]:
    """Build a minimal allowlisted environment for LSP child processes."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in _LSP_ENV_ALLOWLIST
    }
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


@dataclass(frozen=True)
class LspDiagnoseOutcome:
    items: list[LspDiagnostic]
    preexisting_filtered: int
    truncated: bool
    baseline_status: BaselineStatus
    after_timed_out: bool = False

_EXT_TO_LANGUAGE: dict[str, tuple[ServerFamily, LanguageId]] = {
    ".py": ("python", "python"),
    ".pyi": ("python", "python"),
    ".ts": ("typescript", "typescript"),
    ".mts": ("typescript", "typescript"),
    ".cts": ("typescript", "typescript"),
    ".tsx": ("typescript", "typescriptreact"),
    ".js": ("typescript", "javascript"),
    ".mjs": ("typescript", "javascript"),
    ".cjs": ("typescript", "javascript"),
    ".jsx": ("typescript", "javascriptreact"),
}

_DEFAULT_SERVER_CANDIDATES: dict[ServerFamily, tuple[tuple[str, ...], ...]] = {
    "python": (
        ("basedpyright-langserver", "--stdio"),
        ("pyright-langserver", "--stdio"),
        ("pylsp",),
    ),
    "typescript": (
        ("typescript-language-server", "--stdio"),
    ),
}

_SEVERITY_LABEL = {1: "error", 2: "warning", 3: "info", 4: "hint"}
_MAX_MESSAGE_CHARS = 240
_MAX_LSP_BODY_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class LspDiagnostic:
    path: str
    severity: Literal["error", "warning"]
    message: str
    line: int | None = None
    column: int | None = None
    code: str | None = None
    source: str | None = None
    after_sha256: str | None = None

    def as_dict(self) -> JSONDict:
        data: JSONDict = {
            "path": self.path,
            "severity": self.severity,
            "message": self.message,
        }
        if self.line is not None:
            data["line"] = self.line
        if self.column is not None:
            data["column"] = self.column
        if self.code is not None:
            data["code"] = self.code
        if self.source is not None:
            data["source"] = self.source
        if self.after_sha256 is not None:
            data["after_sha256"] = self.after_sha256
        return data

    def fingerprint_key(self) -> tuple[str, str | None, str]:
        # Omit line number so line shifts above a pre-existing error do not look like new errors.
        return (self.severity, self.code, self.message)


def lsp_hint(diagnostic: JSONDict, *, baseline_status: str = "available") -> str:
    path = diagnostic.get("path", "")
    line = diagnostic.get("line")
    sev = diagnostic.get("severity", "error")
    code = diagnostic.get("code")
    loc = f"{path}:{line}" if line is not None else str(path)
    code_tag = f" ({code})" if code else ""
    caveat = (
        f" [pre-edit baseline {baseline_status}; may include preexisting issues]"
        if baseline_status != "available"
        else ""
    )
    return f"\n[lsp_diagnostic] {sev} {loc}{code_tag}: {diagnostic['message']}{caveat}"


def language_for_path(path: Path) -> tuple[ServerFamily, LanguageId] | None:
    return _EXT_TO_LANGUAGE.get(path.suffix.lower())


def resolve_server_command(
    family: ServerFamily,
    overrides: Mapping[str, Sequence[str]] | None = None,
) -> tuple[str, ...] | None:
    if overrides and family in overrides:
        cmd = tuple(str(part) for part in overrides[family])
        return cmd if cmd else None
    for candidate in _DEFAULT_SERVER_CANDIDATES[family]:
        binary = shutil.which(candidate[0])
        if binary:
            return (binary, *candidate[1:])
    return None


def _initialization_options(family: ServerFamily, command: tuple[str, ...]) -> JSONDict | None:
    if family != "typescript" or not command:
        return None
    tsserver = _find_bundled_tsserver(Path(command[0]))
    if tsserver is None:
        return None
    return {"tsserver": {"path": str(tsserver)}}


def _find_bundled_tsserver(binary: Path) -> Path | None:
    candidates = [
        binary.parent.parent / "typescript" / "lib" / "tsserver.js",
        binary.resolve().parent.parent.parent / "typescript" / "lib" / "tsserver.js",
    ]
    node_path = os.environ.get("NODE_PATH")
    if node_path:
        for entry in node_path.split(os.pathsep):
            if entry:
                candidates.append(Path(entry) / "typescript" / "lib" / "tsserver.js")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _encode_lsp_message(payload: JSONDict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _parse_lsp_diagnostics(
    raw_items: Any,
    *,
    relative: str,
    after_sha256: str | None,
) -> list[LspDiagnostic]:
    if not isinstance(raw_items, list):
        return []
    parsed: list[LspDiagnostic] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        severity_num = item.get("severity", 1)
        severity = _SEVERITY_LABEL.get(severity_num, "error")
        if severity not in {"error", "warning"}:
            continue
        msg = " ".join(str(item.get("message", "")).split())[:_MAX_MESSAGE_CHARS]
        if not msg:
            continue
        rng = item.get("range")
        line: int | None = None
        column: int | None = None
        if isinstance(rng, dict) and isinstance(rng.get("start"), dict):
            start = rng["start"]
            if type(start.get("line")) is int:
                line = int(start["line"]) + 1
            if type(start.get("character")) is int:
                column = int(start["character"]) + 1
        code_val = item.get("code")
        code = str(code_val)[:64] if code_val not in {None, ""} else None
        source_val = item.get("source")
        source = str(source_val)[:64] if source_val not in {None, ""} else None
        parsed.append(
            LspDiagnostic(
                path=relative,
                severity="error" if severity == "error" else "warning",
                message=msg,
                line=line,
                column=column,
                code=code,
                source=source,
                after_sha256=after_sha256,
            )
        )
    return parsed


def filter_new_diagnostics(
    before: Sequence[LspDiagnostic],
    after: Sequence[LspDiagnostic],
    *,
    max_items: int,
) -> tuple[list[LspDiagnostic], int, bool]:
    """Return newly introduced diagnostics (errors first), filtered preexisting count, and truncated flag."""
    baseline = Counter(item.fingerprint_key() for item in before)
    newly_introduced: list[LspDiagnostic] = []
    filtered = 0
    for item in after:
        key = item.fingerprint_key()
        if baseline[key] > 0:
            baseline[key] -= 1
            filtered += 1
        else:
            newly_introduced.append(item)
    newly_introduced.sort(
        key=lambda d: (0 if d.severity == "error" else 1, d.line or 0, d.column or 0, d.message)
    )
    truncated = len(newly_introduced) > max_items
    return newly_introduced[:max_items], filtered, truncated


class _StdioLspSession:
    """Minimal async LSP JSON-RPC client over stdio for one workspace + server family."""

    def __init__(
        self,
        workspace_root: Path,
        command: tuple[str, ...],
        *,
        init_options: JSONDict | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.command = command
        self.init_options = init_options
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[JSONDict]] = {}
        self._published: dict[str, tuple[int | None, list[Any]]] = {}
        self._publish_waiters: dict[str, list[asyncio.Future[tuple[int | None, list[Any]]]]] = {}
        self._doc_versions: dict[str, int] = {}
        self._supports_pull = False
        self._lock = asyncio.Lock()

    async def start(self, budget_seconds: float) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(self.workspace_root),
            env=_lsp_subprocess_env(),
            start_new_session=(os.name != "nt"),
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        root_uri = self.workspace_root.as_uri()
        init_params: JSONDict = {
            "processId": None,
            "rootUri": root_uri,
            "workspaceFolders": [{"uri": root_uri, "name": self.workspace_root.name}],
            "capabilities": {
                "textDocument": {
                    "publishDiagnostics": {"versionSupport": True},
                    "diagnostic": {},
                }
            },
        }
        if self.init_options:
            init_params["initializationOptions"] = self.init_options
        init_res = await self._request("initialize", init_params, budget_seconds=budget_seconds)
        caps = init_res.get("capabilities") if isinstance(init_res, dict) else None
        if isinstance(caps, dict) and caps.get("diagnosticProvider"):
            self._supports_pull = True
        await self._notify("initialized", {})

    async def _send(self, payload: JSONDict) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise RuntimeError("LSP server is not running")
        self._proc.stdin.write(_encode_lsp_message(payload))
        await self._proc.stdin.drain()

    async def _notify(self, method: str, params: JSONDict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _request(self, method: str, params: JSONDict, *, budget_seconds: float) -> JSONDict:
        req_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[JSONDict] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout=budget_seconds)
        finally:
            self._pending.pop(req_id, None)

    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                content_length: int | None = None
                while True:
                    line = await stdout.readline()
                    if not line:
                        return
                    if line in {b"\r\n", b"\n"}:
                        break
                    decoded = line.decode("ascii", errors="ignore").strip()
                    if decoded.lower().startswith("content-length:"):
                        try:
                            content_length = int(decoded.split(":", 1)[1].strip())
                        except ValueError:
                            content_length = None
                if content_length is None or content_length < 0 or content_length > _MAX_LSP_BODY_BYTES:
                    return
                raw = await stdout.readexactly(content_length)
                message = json.loads(raw.decode("utf-8"))
                if not isinstance(message, dict):
                    continue
                if "id" in message and ("result" in message or "error" in message):
                    fut = self._pending.get(message["id"])
                    if fut is not None and not fut.done():
                        if "error" in message:
                            fut.set_exception(RuntimeError(str(message["error"])))
                        else:
                            result = message.get("result")
                            fut.set_result(result if isinstance(result, dict) else {})
                elif message.get("method") == "textDocument/publishDiagnostics":
                    params = message.get("params")
                    if isinstance(params, dict) and isinstance(params.get("uri"), str):
                        uri = params["uri"]
                        raw_ver = params.get("version")
                        ver: int | None = raw_ver if type(raw_ver) is int else None
                        raw_diags = params.get("diagnostics")
                        diags: list[Any] = raw_diags if isinstance(raw_diags, list) else []
                        self._published[uri] = (ver, diags)
                        waiters = self._publish_waiters.pop(uri, [])
                        for waiter in waiters:
                            if not waiter.done():
                                waiter.set_result((ver, diags))
                elif "id" in message and "method" in message:
                    # Reply cleanly to server-initiated requests (e.g. client/registerCapability).
                    await self._send({"jsonrpc": "2.0", "id": message["id"], "result": None})
        except (asyncio.CancelledError, asyncio.IncompleteReadError, OSError, json.JSONDecodeError):
            return
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("LSP server exited"))
            self._pending.clear()
            for waiters in self._publish_waiters.values():
                for waiter in waiters:
                    if not waiter.done():
                        waiter.set_exception(RuntimeError("LSP server exited"))
            self._publish_waiters.clear()

    async def _sync_and_collect(
        self,
        uri: str,
        language_id: LanguageId,
        text: str,
        *,
        deadline: float,
    ) -> tuple[list[Any], bool]:
        loop = asyncio.get_running_loop()
        remaining = deadline - loop.time()
        if remaining <= 0:
            return [], True
        version = self._doc_versions.get(uri, 0) + 1
        self._doc_versions[uri] = version
        created_waiters: list[asyncio.Future[tuple[int | None, list[Any]]]] = []

        def _new_waiter() -> asyncio.Future[tuple[int | None, list[Any]]]:
            fut: asyncio.Future[tuple[int | None, list[Any]]] = loop.create_future()
            created_waiters.append(fut)
            self._publish_waiters.setdefault(uri, []).append(fut)
            return fut

        try:
            waiter = _new_waiter()
            if version == 1:
                await self._notify(
                    "textDocument/didOpen",
                    {
                        "textDocument": {
                            "uri": uri,
                            "languageId": language_id,
                            "version": version,
                            "text": text,
                        }
                    },
                )
            else:
                await self._notify(
                    "textDocument/didChange",
                    {
                        "textDocument": {"uri": uri, "version": version},
                        "contentChanges": [{"text": text}],
                    },
                )
            if self._supports_pull:
                pull_rem = deadline - loop.time()
                if pull_rem <= 0:
                    return [], True
                try:
                    pulled = await self._request(
                        "textDocument/diagnostic",
                        {"textDocument": {"uri": uri}},
                        budget_seconds=pull_rem,
                    )
                    items = pulled.get("items")
                    if isinstance(items, list):
                        return items, False
                except TimeoutError:
                    return [], True
                except Exception:
                    pass
            try:
                while True:
                    push_rem = deadline - loop.time()
                    if push_rem <= 0:
                        return [], True
                    pub_ver, diags = await asyncio.wait_for(waiter, timeout=push_rem)
                    if pub_ver is None or pub_ver >= version:
                        return diags, False
                    waiter = _new_waiter()
            except TimeoutError:
                return [], True
        finally:
            waiters = self._publish_waiters.get(uri)
            if waiters:
                for fut in created_waiters:
                    if fut in waiters:
                        waiters.remove(fut)
                if not waiters:
                    self._publish_waiters.pop(uri, None)

    async def diagnose(
        self,
        uri: str,
        relative: str,
        language_id: LanguageId,
        *,
        before_text: str | None,
        after_text: str,
        after_sha256: str | None,
        budget_seconds: float,
        max_items: int,
    ) -> LspDiagnoseOutcome:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.01, float(budget_seconds))
        async with self._lock:
            start_rem = deadline - loop.time()
            if start_rem <= 0:
                return LspDiagnoseOutcome([], 0, False, "timed_out", after_timed_out=True)
            await self.start(start_rem)
            before_diags: list[LspDiagnostic] = []
            baseline_status: BaselineStatus = "available"
            if before_text is not None:
                rem = deadline - loop.time()
                if rem <= 0:
                    return LspDiagnoseOutcome([], 0, False, "timed_out", after_timed_out=True)
                before_deadline = loop.time() + (rem / 2.0)
                raw_before, before_timed_out = await self._sync_and_collect(
                    uri, language_id, before_text, deadline=before_deadline
                )
                if before_timed_out:
                    baseline_status = "timed_out"
                else:
                    before_diags = _parse_lsp_diagnostics(
                        raw_before, relative=relative, after_sha256=None
                    )
            if deadline - loop.time() <= 0:
                return LspDiagnoseOutcome([], 0, False, baseline_status, after_timed_out=True)
            raw_after, after_timed_out = await self._sync_and_collect(
                uri, language_id, after_text, deadline=deadline
            )
            after_diags = _parse_lsp_diagnostics(
                raw_after, relative=relative, after_sha256=after_sha256
            )
            if baseline_status != "available":
                items, _, truncated = filter_new_diagnostics([], after_diags, max_items=max_items)
                return LspDiagnoseOutcome(
                    items=items,
                    preexisting_filtered=0,
                    truncated=truncated,
                    baseline_status=baseline_status,
                    after_timed_out=after_timed_out,
                )
            items, filtered, truncated = filter_new_diagnostics(
                before_diags, after_diags, max_items=max_items
            )
            return LspDiagnoseOutcome(
                items=items,
                preexisting_filtered=filtered,
                truncated=truncated,
                baseline_status="available",
                after_timed_out=after_timed_out,
            )

    async def aclose(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            try:
                await self._request("shutdown", {}, budget_seconds=1.0)
                await self._notify("exit", {})
            except Exception:
                pass
            finally:
                self._proc = None
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                killpg = getattr(os, "killpg", None)
                sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
                if os.name != "nt" and callable(killpg):
                    try:
                        killpg(proc.pid, sigkill)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except Exception:
                    pass
        else:
            self._proc = None
        if self._reader_task is not None:
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
            self._reader_task = None


class LspDiagnosticManager:
    """Workspace-scoped manager for incremental post-edit LSP diagnostics with graceful fallback."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        timeout_seconds: float = 4.0,
        max_diagnostics: int = 10,
        server_commands: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self.max_diagnostics = max(1, int(max_diagnostics))
        self.server_commands = dict(server_commands) if server_commands is not None else None
        self._sessions: dict[ServerFamily, _StdioLspSession] = {}

    def supports_path(self, path: Path) -> bool:
        """Return True iff the file's language is supported AND a server binary is available."""
        lang = language_for_path(path)
        if lang is None:
            return False
        family, _ = lang
        return resolve_server_command(family, self.server_commands) is not None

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
    ) -> JSONDict:
        lang = language_for_path(path)
        if lang is None:
            return {}
        family, language_id = lang
        command = resolve_server_command(family, self.server_commands)
        if command is None:
            return {}
        try:
            after_text = after_bytes.decode("utf-8")
            before_text = before_bytes.decode("utf-8") if before_bytes is not None else None
        except UnicodeDecodeError:
            return {}

        effective_budget = (
            min(self.timeout_seconds, float(budget_seconds))
            if budget_seconds is not None
            else self.timeout_seconds
        )
        server_name = Path(command[0]).name if command[0] != sys.executable else "python-lsp"
        if effective_budget <= 0.01:
            return {
                "lsp_meta": {
                    "language": language_id,
                    "server": server_name,
                    "after_sha256": after_sha256,
                    "status": "budget_exhausted",
                    "baseline_status": "unavailable",
                    "new_count": 0,
                    "reported_count": 0,
                    "preexisting_filtered": 0,
                    "truncated": False,
                    "diagnostic_ms": 0,
                    "cleanup_ms": 0,
                }
            }
        effective_max_items = (
            max(1, int(max_items)) if max_items is not None else self.max_diagnostics
        )
        session = self._sessions.get(family)
        if session is None:
            session = _StdioLspSession(
                self.workspace_root,
                command,
                init_options=_initialization_options(family, command),
            )
            self._sessions[family] = session
        diag_task: asyncio.Task[LspDiagnoseOutcome] | None = None
        loop = asyncio.get_running_loop()
        diag_start = loop.time()
        try:
            uri = (await asyncio.to_thread(path.resolve)).as_uri()
            rem_after_resolve = effective_budget - (loop.time() - diag_start)
            if rem_after_resolve <= 0:
                raise TimeoutError()
            diag_task = asyncio.create_task(
                session.diagnose(
                    uri,
                    relative,
                    language_id,
                    before_text=before_text,
                    after_text=after_text,
                    after_sha256=after_sha256,
                    budget_seconds=rem_after_resolve,
                    max_items=effective_max_items,
                )
            )
            outcome = await asyncio.wait_for(
                asyncio.shield(diag_task),
                timeout=max(0.01, effective_budget - (loop.time() - diag_start)),
            )
            diag_ms = int((loop.time() - diag_start) * 1000)
        except asyncio.CancelledError:
            diag_ms = int((loop.time() - diag_start) * 1000)
            cleanup_start = loop.time()
            if diag_task is not None and not diag_task.done():
                diag_task.cancel()
                await asyncio.gather(diag_task, return_exceptions=True)
            self._sessions.pop(family, None)
            try:
                await asyncio.wait_for(asyncio.shield(session.aclose()), timeout=2.0)
            except BaseException:
                pass
            cleanup_ms = int((loop.time() - cleanup_start) * 1000)
            return {
                "lsp_meta": {
                    "language": language_id,
                    "server": server_name,
                    "after_sha256": after_sha256,
                    "status": "cancelled",
                    "baseline_status": "unavailable",
                    "new_count": 0,
                    "reported_count": 0,
                    "preexisting_filtered": 0,
                    "truncated": False,
                    "diagnostic_ms": diag_ms,
                    "cleanup_ms": cleanup_ms,
                }
            }
        except TimeoutError:
            diag_ms = int((loop.time() - diag_start) * 1000)
            cleanup_start = loop.time()
            if diag_task is not None and not diag_task.done():
                diag_task.cancel()
                await asyncio.gather(diag_task, return_exceptions=True)
            self._sessions.pop(family, None)
            try:
                await asyncio.wait_for(session.aclose(), timeout=2.0)
            except BaseException:
                pass
            cleanup_ms = int((loop.time() - cleanup_start) * 1000)
            return {
                "lsp_meta": {
                    "language": language_id,
                    "server": server_name,
                    "after_sha256": after_sha256,
                    "status": "timed_out",
                    "baseline_status": "timed_out",
                    "new_count": 0,
                    "reported_count": 0,
                    "preexisting_filtered": 0,
                    "truncated": False,
                    "diagnostic_ms": diag_ms,
                    "cleanup_ms": cleanup_ms,
                }
            }
        except Exception as exc:
            # Language server failure must never block or fail normal file edits.
            diag_ms = int((loop.time() - diag_start) * 1000)
            cleanup_start = loop.time()
            if diag_task is not None and not diag_task.done():
                diag_task.cancel()
                await asyncio.gather(diag_task, return_exceptions=True)
            self._sessions.pop(family, None)
            try:
                await asyncio.wait_for(session.aclose(), timeout=2.0)
            except BaseException:
                pass
            cleanup_ms = int((loop.time() - cleanup_start) * 1000)
            return {
                "lsp_meta": {
                    "language": language_id,
                    "server": server_name,
                    "after_sha256": after_sha256,
                    "status": "server_error",
                    "baseline_status": "unavailable",
                    "error": type(exc).__name__,
                    "new_count": 0,
                    "reported_count": 0,
                    "preexisting_filtered": 0,
                    "truncated": False,
                    "diagnostic_ms": diag_ms,
                    "cleanup_ms": cleanup_ms,
                }
            }
        if outcome.after_timed_out and not outcome.items:
            cleanup_start = loop.time()
            self._sessions.pop(family, None)
            try:
                await asyncio.wait_for(session.aclose(), timeout=2.0)
            except BaseException:
                pass
            cleanup_ms = int((loop.time() - cleanup_start) * 1000)
            return {
                "lsp_meta": {
                    "language": language_id,
                    "server": server_name,
                    "after_sha256": after_sha256,
                    "status": "timed_out",
                    "baseline_status": outcome.baseline_status,
                    "new_count": 0,
                    "reported_count": 0,
                    "preexisting_filtered": 0,
                    "truncated": False,
                    "diagnostic_ms": diag_ms,
                    "cleanup_ms": cleanup_ms,
                }
            }
        if not outcome.items:
            return {}
        return {
            "lsp_diagnostics": [item.as_dict() for item in outcome.items],
            "lsp_meta": {
                "language": language_id,
                "server": server_name,
                "after_sha256": after_sha256,
                "status": "completed",
                "baseline_status": outcome.baseline_status,
                "new_count": len(outcome.items) if outcome.baseline_status == "available" else None,
                "reported_count": len(outcome.items),
                "preexisting_filtered": outcome.preexisting_filtered,
                "truncated": outcome.truncated,
                "diagnostic_ms": diag_ms,
                "cleanup_ms": 0,
            },
        }

    async def aclose(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await session.aclose()
