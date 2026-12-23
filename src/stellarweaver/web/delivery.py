"""Bounded evidence for local repair runs. No shell or network calls."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.runtime.verification_receipts import (
    CheckIdentity,
    check_identity_from_record,
    classify_delivery_check,
    extract_python_snippet_code,
    parse_test_counts,
    snippet_has_substantive_assertion,
)
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web.isolation import git_bounded, snapshot_hashes

MAX_ENTRIES = 6000
MAX_BYTES = 32 * 1024 * 1024
MAX_PATCH = 24000
MAX_OUTPUT = 6000
MAX_LIVE_FILES = 40
MAX_LIVE_TOTAL_BYTES = 128 * 1024
MAX_LIVE_FILE_BYTES = 24 * 1024
MAX_LIVE_GIT_BYTES = 512 * 1024
MAX_LIVE_BUDGET_SECONDS = 1.5
_DIFF_OPTIONS = ("--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")
_CHECK_TOOLS = {"run_command", "run_tests", "check_syntax", "run_linter", "run_python_snippet"}
_FILE_FIELDS = ("path", "action", "before_sha256", "after_sha256")


def clip_utf8_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    """Truncate text so its UTF-8 encoding strictly fits within max_bytes without splitting codepoints."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    suffix = b"\n[truncated]"
    if max_bytes <= len(suffix):
        head = encoded[: max(0, max_bytes)]
        return head.decode("utf-8", errors="ignore"), True
    head = encoded[: max_bytes - len(suffix)]
    return head.decode("utf-8", errors="ignore") + "\n[truncated]", True


def _c_quote_git_path(prefix: str, rel: str) -> str:
    escaped = (
        f"{prefix}{rel}"
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _split_batch_diff(patch_text: str, paths: list[str]) -> dict[str, str]:
    """Split a batched `git diff` output by matching exact `diff --git` headers for known paths."""
    if not patch_text or not paths:
        return {}
    header_map: dict[str, str] = {}
    for rel in paths:
        header_map[f"diff --git a/{rel} b/{rel}"] = rel
        header_map[f"diff --git {_c_quote_git_path('a/', rel)} {_c_quote_git_path('b/', rel)}"] = rel
    sections: dict[str, list[str]] = {}
    current_rel: str | None = None
    for line in patch_text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        matched = header_map.get(stripped)
        if matched is not None:
            current_rel = matched
            sections[current_rel] = [line]
        elif current_rel is not None:
            sections[current_rel].append(line)
    return {rel: "".join(lines) for rel, lines in sections.items()}


def _count_diff_lines(patch: str) -> tuple[int, int]:
    added = removed = 0
    in_hunk = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        if line.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


@dataclass(frozen=True)
class _LiveFile:
    path: str
    status: str
    read_status: Literal[
        "ok", "empty", "binary", "too_large", "non_regular", "unreadable", "missing", "incomplete"
    ]
    diff: str = ""
    additions: int | None = None
    deletions: int | None = None


def _untracked_diff(root: Path, relative: str, *, max_bytes: int = 256 * 1024) -> _LiveFile:
    path = root / relative
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return _LiveFile(relative, "added", "non_regular")
        if info.st_size > max_bytes:
            return _LiveFile(relative, "added", "too_large")
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
    except FileNotFoundError:
        return _LiveFile(relative, "added", "missing")
    except OSError:
        return _LiveFile(relative, "added", "unreadable")
    if len(raw) > max_bytes:
        return _LiveFile(relative, "added", "too_large")
    if not raw:
        return _LiveFile(relative, "added", "empty", "", 0, 0)
    if b"\x00" in raw:
        return _LiveFile(relative, "added", "binary")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _LiveFile(relative, "added", "binary")
    lines = text.splitlines(keepends=True)
    diff = "".join(difflib.unified_diff([], lines, fromfile="/dev/null", tofile=f"b/{relative}"))
    return _LiveFile(relative, "added", "ok", diff, len(lines), 0)


def content_snapshot(root: Path, state_dir: Path) -> dict[str, str] | None:
    """Hash regular, non-ignored worktree bytes; refuse incomplete observations."""
    found: dict[str, str] = {}
    total = visited = 0

    def walk_error(error: OSError) -> None:
        raise error

    try:
        workspace = Workspace(root)
        workspace.protect(state_dir)
        for parent, dirs, files in os.walk(root, onerror=walk_error):
            dirs.sort()
            files.sort()
            for name in [*dirs, *files]:
                visited += 1
                if visited > MAX_ENTRIES:
                    return None
                candidate = Path(parent) / name
                relative = candidate.relative_to(root).as_posix()
                if workspace.is_ignored(relative, is_dir=name in dirs):
                    if name in dirs:
                        dirs.remove(name)
                    continue
                info = candidate.lstat()
                if candidate.is_symlink() or (
                    hasattr(candidate, "is_junction") and candidate.is_junction()
                ):
                    return None
                if name in dirs:
                    continue
                if not stat.S_ISREG(info.st_mode) or total + info.st_size > MAX_BYTES:
                    return None
                with candidate.open("rb") as stream:
                    data = stream.read(info.st_size + 1)
                    observed = os.fstat(stream.fileno())
                if (observed.st_size, observed.st_mtime_ns) != (
                    info.st_size,
                    info.st_mtime_ns,
                ) or len(data) != info.st_size:
                    return None
                total += len(data)
                found[relative] = hashlib.sha256(data).hexdigest()
        return found
    except (OSError, ValueError, RuntimeError):
        return None


def manifest_sha(files: dict[str, str] | None) -> str | None:
    if files is None:
        return None
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def clip(text: object, n: int) -> str:
    value = str(text)
    return value[:n] + ("\n[truncated]" if len(value) > n else "")


@dataclass
class Delivery:
    workspace: Path
    state_dir: Path
    baseline: dict[str, str] | None = None
    test_inputs: dict[str, JSONDict] = field(default_factory=dict)
    patches: list[JSONDict] = field(default_factory=list)
    checks: list[JSONDict] = field(default_factory=list)
    edits: int = 0
    live_revision: int = 0
    _last_live_fingerprint: str | None = field(default=None, repr=False)
    isolated: bool = False
    required_commands: tuple[tuple[str, ...], ...] = ()

    def snapshot(self) -> dict[str, str] | None:
        if self.isolated:
            return snapshot_hashes(self.workspace)
        return content_snapshot(self.workspace, self.state_dir)

    def begin(self) -> None:
        self.baseline = self.snapshot()

    def started(self, payload: JSONDict) -> None:
        tool = payload.get("tool")
        if tool in _CHECK_TOOLS and not payload.get("web_git_query"):
            if tool == "run_python_snippet" and not snippet_has_substantive_assertion(
                extract_python_snippet_code(payload)
            ):
                return
            self.test_inputs[payload["operation_id"]] = {
                "tool": tool,
                "argv": payload.get("argv"),
                "input_sha256": manifest_sha(self.snapshot()),
            }

    def result(self, result: ToolResult) -> None:
        data = result.data
        if (
            result.tool_name in {"edit_file", "create_file", "apply_patch"}
            and result.status == "ok"
        ):
            self.edits += 1
            self.patches.append(
                {
                    **{k: data[k] for k in (*_FILE_FIELDS, "paths", "patch_sha256") if k in data},
                    **(
                        {
                            "path": ", ".join(data.get("paths", [])),
                            "files": [
                                {k: item[k] for k in _FILE_FIELDS if k in item}
                                for item in data.get("files", [])
                            ],
                        }
                        if result.tool_name == "apply_patch"
                        else {}
                    ),
                    "operation_id": result.operation_id,
                    "diff": clip(data.get("diff", ""), MAX_PATCH),
                }
            )
        if result.tool_name in _CHECK_TOOLS and (
            "exit_code" in data or result.operation_id in self.test_inputs
        ):
            if result.tool_name == "run_python_snippet" and not (
                result.operation_id in self.test_inputs
                or snippet_has_substantive_assertion(extract_python_snippet_code(data))
            ):
                return
            attempt = self.test_inputs.pop(result.operation_id, {})
            verified = attempt.get("input_sha256")
            after = manifest_sha(self.snapshot())
            stdout_raw = str(data.get("stdout", ""))
            stderr_raw = str(data.get("stderr", ""))
            counts = parse_test_counts(stdout_raw, stderr_raw)
            self.checks.append(
                {
                    "operation_id": result.operation_id,
                    "seq_index": len(self.checks),
                    "tool": result.tool_name,
                    "supplemental": result.tool_name != "run_command",
                    "diagnostic": data.get("diagnostic"),
                    "edit_generation": self.edits,
                    "exit_code": data.get("exit_code"),
                    "status": result.status,
                    "code": data.get("code"),
                    "test_count": counts.count,
                    "skipped_count": counts.skipped,
                    "xfailed_count": counts.xfailed,
                    "all_tests_excluded": counts.all_excluded,
                    "cleanup_confirmed": data.get("process_management", {}).get(
                        "cleanup_confirmed"
                    ),
                    "argv": data.get("argv") or attempt.get("argv"),
                    "cwd": str(data.get("cwd") or attempt.get("cwd") or "."),
                    "stdout": clip(stdout_raw, MAX_OUTPUT),
                    "stderr": clip(stderr_raw, MAX_OUTPUT),
                    "input_sha256": verified,
                    "output_sha256": after,
                    "unchanged_during_check": verified is not None and verified == after,
                }
            )

    @staticmethod
    def _check_identity(check: JSONDict) -> CheckIdentity:
        return check_identity_from_record(
            str(check.get("tool") or ""),
            check,
            fallback_argv=check.get("argv") if isinstance(check.get("argv"), list) else None,
            fallback_cwd=str(check.get("cwd") or "."),
        )

    def _classify_checks(
        self, final_sha: str | None, *, require_final_sha: bool
    ) -> list[JSONDict]:
        checks: list[JSONDict] = []
        for check in self.checks:
            observed_raw, skipped, zero_tests = classify_delivery_check(
                check, isolated=self.isolated
            )
            observed: str = (
                "unconfirmed" if observed_raw in {"skipped", "not_executed"} else observed_raw
            )
            effective: str = observed
            if observed in {"passed", "failed"}:
                if require_final_sha and None in (
                    final_sha,
                    check["input_sha256"],
                    check["output_sha256"],
                ):
                    effective = "unconfirmed"
                elif (
                    check["edit_generation"] != self.edits
                    or (require_final_sha and check["input_sha256"] != final_sha)
                    or not check["unchanged_during_check"]
                ):
                    effective = "stale"
            checks.append(
                {
                    **check,
                    "state": effective,
                    "observed": observed,
                    "skipped": skipped,
                    "zero_tests": zero_tests,
                }
            )
        for operation_id, attempt in self.test_inputs.items():
            checks.append(
                {
                    **attempt,
                    "operation_id": operation_id,
                    "supplemental": attempt["tool"] != "run_command",
                    "state": "unconfirmed",
                    "observed": "unconfirmed",
                    "skipped": False,
                    "zero_tests": False,
                    "exit_code": None,
                    "cwd": str(attempt.get("cwd") or "."),
                    "stdout": "",
                    "stderr": "",
                }
            )
        return checks

    def _summarize_verification(
        self,
        checks: list[JSONDict],
        *,
        run_status: str | None = None,
        final_sha: str | None = None,
        require_final_sha: bool = False,
    ) -> tuple[str, str, int, int, JSONDict]:
        """Compute formal verification state, live state, coverage counts, and continuation safety."""
        required_count = len(self.required_commands)
        covered_count = 0
        reason = ""
        if self.isolated:
            latest_formal = {
                tuple(check["argv"] or ()): check["state"]
                for check in checks
                if not check["supplemental"]
            }
            covered_count = sum(
                latest_formal.get(argv) == "passed" for argv in self.required_commands
            )
            verification = next(
                (
                    state
                    for state in ("failed", "timed_out", "cancelled", "unconfirmed", "stale")
                    if state in latest_formal.values()
                ),
                "passed" if latest_formal else "unconfirmed" if checks else "not_run",
            )
            if not latest_formal and checks:
                reason = "supplemental_only"
            if verification == "passed" and not latest_formal.keys() >= set(self.required_commands):
                verification = "unconfirmed"
                reason = "required_checks_missing"
        else:
            latest_all_by_id = {self._check_identity(check): check["state"] for check in checks}
            verification = next(
                (
                    state
                    for state in ("failed", "timed_out", "cancelled", "unconfirmed", "stale")
                    if state in latest_all_by_id.values()
                ),
                "passed" if latest_all_by_id else "not_run",
            )
        if run_status is not None and run_status != "completed" and verification == "passed":
            verification = "stale"
            reason = "run_not_completed"
        if not reason:
            reason = {
                "passed": "candidate_verified",
                "failed": "candidate_failed_check",
                "not_run": "no_check_run",
                "stale": "candidate_snapshot_changed",
                "unconfirmed": "check_evidence_incomplete",
                "cancelled": "check_cancelled",
                "timed_out": "check_timed_out",
            }.get(verification, "check_evidence_incomplete")

        # Track unresolved failures in true execution order independently from candidate freshness:
        # editing a file turns a check stale but NEVER resolves an observed failure; only a later
        # valid, executed, passing rerun with matching identity (including framework/selector/keyword)
        # on a stable snapshot resolves it.
        unresolved_failures: dict[CheckIdentity, JSONDict] = {}
        for check in checks:
            if check.get("operation_id") in self.test_inputs:
                continue
            ident = self._check_identity(check)
            obs = str(check.get("observed") or "")
            if obs in {"failed", "timed_out", "cancelled"}:
                unresolved_failures[ident] = check
            elif (
                obs == "passed"
                and not check.get("skipped")
                and not check.get("zero_tests")
                and check.get("status") == "ok"
                and check.get("exit_code") == 0
                and (check.get("unchanged_during_check") or check.get("input_sha256") is None)
            ):
                resolved_keys = [
                    prior_id for prior_id in unresolved_failures if ident.can_resolve(prior_id)
                ]
                for key in resolved_keys:
                    unresolved_failures.pop(key, None)

        current_checks = [check for check in checks if check.get("edit_generation") == self.edits]
        latest_current: dict[CheckIdentity, str] = {}
        for check in current_checks:
            latest_current[self._check_identity(check)] = str(check["state"])

        if not checks:
            live_state = "not_run"
        elif not current_checks:
            live_state = "stale"
        else:
            vals = set(latest_current.values())
            if "failed" in vals or any(
                str(c.get("observed")) == "failed" for c in unresolved_failures.values()
                if c.get("edit_generation") == self.edits
            ):
                live_state = "failed"
            elif "timed_out" in vals or any(
                str(c.get("observed")) == "timed_out" for c in unresolved_failures.values()
                if c.get("edit_generation") == self.edits
            ):
                live_state = "timed_out"
            elif "cancelled" in vals or any(
                str(c.get("observed")) == "cancelled" for c in unresolved_failures.values()
                if c.get("edit_generation") == self.edits
            ):
                live_state = "cancelled"
            elif self.isolated:
                latest_formal_curr = {
                    tuple(check["argv"] or ()): str(check["state"])
                    for check in current_checks
                    if not check["supplemental"]
                }
                if (
                    self.required_commands
                    and all(
                        latest_formal_curr.get(argv) == "passed" for argv in self.required_commands
                    )
                    and not unresolved_failures
                ):
                    live_state = "passed"
                elif any(state == "passed" for state in vals):
                    live_state = "partial"
                else:
                    live_state = "unconfirmed"
            elif "passed" in vals and not unresolved_failures:
                live_state = "passed"
            elif any(state == "passed" for state in vals):
                live_state = "partial"
            else:
                live_state = "unconfirmed"

        has_unresolved_failure = bool(unresolved_failures)
        has_unconfirmed_operation = bool(self.test_inputs) or any(
            check.get("status") == "unknown" for check in checks
        )
        required_stale = bool(
            self.required_commands and self.edits > 0 and verification == "stale"
        )
        final_candidate_unconfirmable = bool(
            require_final_sha and final_sha is None and (self.edits > 0 or bool(self.patches))
        )
        safe_to_continue = (
            not has_unresolved_failure
            and not has_unconfirmed_operation
            and not required_stale
            and not final_candidate_unconfirmable
        )
        summary: JSONDict = {
            "state": verification,
            "live_state": live_state,
            "has_unresolved_failure": has_unresolved_failure,
            "unresolved_failure_count": len(unresolved_failures),
            "has_unconfirmed_operation": has_unconfirmed_operation,
            "safe_to_continue": safe_to_continue,
        }
        return verification, reason, required_count, covered_count, summary

    def _live_verification_state(self) -> str:
        checks = self._classify_checks(None, require_final_sha=False)
        _, _, _, _, summary = self._summarize_verification(checks)
        return str(summary["live_state"])

    def live_diff(self, *, budget_seconds: float = MAX_LIVE_BUDGET_SECONDS) -> JSONDict:
        """Build a bounded, strictly read-only live diff snapshot without mutating Git index."""
        payload = self._build_live_diff_payload(budget_seconds=budget_seconds)
        self.live_revision += 1
        return {"revision": self.live_revision, **payload}

    def prepare_live_diff_if_changed(
        self, *, budget_seconds: float = MAX_LIVE_BUDGET_SECONDS
    ) -> tuple[JSONDict, str] | None:
        """Prepare a live diff payload + content fingerprint without mutating dedup state yet."""
        payload = self._build_live_diff_payload(budget_seconds=budget_seconds)
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        if digest == self._last_live_fingerprint:
            return None
        return {"revision": self.live_revision + 1, **payload}, digest

    def commit_live_diff_fingerprint(self, digest: str) -> None:
        """Record fingerprint and advance revision only after the event is durably published."""
        self._last_live_fingerprint = digest
        self.live_revision += 1

    def live_diff_if_changed(
        self, *, budget_seconds: float = MAX_LIVE_BUDGET_SECONDS
    ) -> JSONDict | None:
        """Return a new live diff snapshot only if its content or verification state changed."""
        prepared = self.prepare_live_diff_if_changed(budget_seconds=budget_seconds)
        if prepared is None:
            return None
        snapshot, digest = prepared
        self.commit_live_diff_fingerprint(digest)
        return snapshot

    def _build_live_diff_payload(self, *, budget_seconds: float) -> JSONDict:
        deadline = time.monotonic() + max(0.05, float(budget_seconds))
        base: str | None = None
        raw_entries: list[_LiveFile] = []
        truncated = False
        stats_partial = False
        timed_out = False
        git_failed = False
        diff_reason: str | None = None
        total_files = 0

        if self.isolated:
            try:
                workspace = Workspace(self.workspace)
                rem = deadline - time.monotonic()
                if rem > 0.02:
                    base_raw, base_trunc = git_bounded(
                        self.workspace, "rev-parse", "HEAD", timeout=rem, max_bytes=4096
                    )
                    if not base_trunc:
                        base = base_raw.decode("utf-8", errors="replace").strip() or None
                else:
                    timed_out = True
                rem = deadline - time.monotonic()
                tracked_candidates: list[tuple[str, str]] = []
                if rem > 0.02 and not timed_out:
                    status_raw, status_trunc = git_bounded(
                        self.workspace,
                        "diff",
                        *_DIFF_OPTIONS,
                        "--name-status",
                        "-z",
                        "HEAD",
                        "--",
                        timeout=rem,
                        max_bytes=MAX_LIVE_GIT_BYTES,
                    )
                    if status_trunc:
                        truncated = True
                        stats_partial = True
                        if time.monotonic() >= deadline:
                            timed_out = True
                    tokens = [
                        tok.decode("utf-8", errors="replace")
                        for tok in status_raw.split(b"\0")[:-1]
                    ]
                    idx = 0
                    while idx + 1 < len(tokens):
                        if time.monotonic() >= deadline:
                            timed_out = True
                            truncated = True
                            stats_partial = True
                            break
                        code = tokens[idx]
                        rel = tokens[idx + 1]
                        idx += 2
                        kind = (
                            "deleted"
                            if code.startswith("D")
                            else "added"
                            if code.startswith("A")
                            else "modified"
                        )
                        try:
                            workspace.resolve(rel, must_exist=False)
                        except ToolError:
                            continue
                        tracked_candidates.append((rel, kind))
                else:
                    timed_out = True
                    truncated = True
                    stats_partial = True

                rem = deadline - time.monotonic()
                untracked_candidates: list[str] = []
                if rem > 0.02 and not timed_out:
                    untracked_raw, untracked_trunc = git_bounded(
                        self.workspace,
                        "ls-files",
                        "--others",
                        "--exclude-standard",
                        "-z",
                        timeout=rem,
                        max_bytes=MAX_LIVE_GIT_BYTES,
                    )
                    if untracked_trunc:
                        truncated = True
                        stats_partial = True
                        if time.monotonic() >= deadline:
                            timed_out = True
                    for raw_path in untracked_raw.split(b"\0")[:-1]:
                        if time.monotonic() >= deadline:
                            timed_out = True
                            truncated = True
                            stats_partial = True
                            break
                        rel = raw_path.decode("utf-8", errors="replace")
                        try:
                            # A file can disappear after ls-files. Keep path protection and
                            # classify missing/non-regular files without opening them.
                            workspace.resolve(rel, must_exist=False, allow_directory=True)
                        except ToolError:
                            continue
                        untracked_candidates.append(rel)
                elif not timed_out:
                    timed_out = True
                    truncated = True
                    stats_partial = True

                total_files = len(tracked_candidates) + len(untracked_candidates)
                if total_files > MAX_LIVE_FILES:
                    truncated = True
                    stats_partial = True
                    diff_reason = diff_reason or "file_limit"

                selected_tracked = tracked_candidates[:MAX_LIVE_FILES]
                remaining_slots = max(0, MAX_LIVE_FILES - len(selected_tracked))
                selected_untracked = untracked_candidates[:remaining_slots]

                if selected_tracked:
                    rem = deadline - time.monotonic()
                    if rem > 0.02 and not timed_out:
                        tracked_paths = [rel for rel, _ in selected_tracked]
                        diff_args = ("-c", "core.quotepath=false", "diff", *_DIFF_OPTIONS, "HEAD", "--")
                        try:
                            batch_raw, batch_trunc = git_bounded(
                                self.workspace, *diff_args, *tracked_paths,
                                timeout=rem, max_bytes=MAX_LIVE_GIT_BYTES,
                            )
                        except (ToolError, OSError):
                            # One unreadable tracked file can abort Git's entire batch.
                            # Retry the selected paths individually within the same deadline.
                            batch_raw, batch_trunc = b"", False
                        if batch_trunc:
                            truncated = True
                            stats_partial = True
                            if time.monotonic() >= deadline:
                                timed_out = True
                        split_map = _split_batch_diff(
                            batch_raw.decode("utf-8", errors="replace"), tracked_paths
                        )
                        # Only the last section of a capped batch may end mid-hunk.
                        last_section = next(reversed(split_map), None)
                        for rel, kind in selected_tracked:
                            if time.monotonic() >= deadline:
                                timed_out = True
                                truncated = True
                                stats_partial = True
                                break
                            patch_text = split_map.get(rel)
                            incomplete = batch_trunc and (patch_text is None or rel == last_section)
                            if patch_text is None and not batch_trunc:
                                rem_single = deadline - time.monotonic()
                                if rem_single > 0.02:
                                    try:
                                        single_raw, single_trunc = git_bounded(
                                            self.workspace, *diff_args, rel,
                                            timeout=rem_single, max_bytes=MAX_LIVE_FILE_BYTES + 4096,
                                        )
                                    except (ToolError, OSError):
                                        raw_entries.append(_LiveFile(rel, kind, "unreadable"))
                                        continue
                                    if single_trunc:
                                        incomplete = True
                                        truncated = True
                                        stats_partial = True
                                    patch_text = single_raw.decode("utf-8", errors="replace")
                                else:
                                    timed_out = True
                                    truncated = True
                                    stats_partial = True
                                    incomplete = True
                            if incomplete:
                                raw_entries.append(_LiveFile(rel, kind, "incomplete", patch_text or ""))
                            elif not patch_text:
                                # A concurrent revert can invalidate the original name-status entry.
                                raw_entries.append(_LiveFile(rel, kind, "unreadable"))
                            elif "\nBinary files " in patch_text:
                                raw_entries.append(_LiveFile(rel, kind, "binary"))
                            else:
                                added, removed = _count_diff_lines(patch_text)
                                raw_entries.append(_LiveFile(rel, kind, "ok", patch_text, added, removed))
                    else:
                        timed_out = True
                        truncated = True
                        stats_partial = True

                for rel in selected_untracked:
                    if time.monotonic() >= deadline:
                        timed_out = True
                        truncated = True
                        stats_partial = True
                        break
                    raw_entries.append(_untracked_diff(self.workspace, rel))
            except (ToolError, OSError):
                raw_entries = []
                total_files = 0
                truncated = True
                stats_partial = True
                git_failed = True
        else:
            by_path: dict[str, _LiveFile] = {}
            for entry in self.patches:
                rel = str(entry.get("path") or "")
                if not rel:
                    continue
                patch_text = str(entry.get("diff") or "")
                kind = "added" if entry.get("before_sha256") is None else "modified"
                if len(patch_text) > MAX_PATCH and patch_text.endswith("\n[truncated]"):
                    by_path[rel] = _LiveFile(rel, kind, "incomplete", patch_text)
                else:
                    by_path[rel] = _LiveFile(rel, kind, "ok", patch_text, *_count_diff_lines(patch_text))
            total_files = len(by_path)
            if total_files > MAX_LIVE_FILES:
                truncated = True
                stats_partial = True
                diff_reason = "file_limit"
            raw_entries.extend(list(by_path.values())[:MAX_LIVE_FILES])

        # Preview clipping happens after counting. Unknown counts are never displayed as zero.
        total_additions = sum(item.additions for item in raw_entries if item.additions is not None)
        total_deletions = sum(item.deletions for item in raw_entries if item.deletions is not None)
        files_out: list[JSONDict] = []
        used_bytes = 0
        for item in raw_entries[:MAX_LIVE_FILES]:
            if item.read_status == "incomplete":
                truncated = True
                diff_reason = diff_reason or "size_limit"
            if item.additions is None:
                stats_partial = True
                diff_reason = diff_reason or "file_unavailable"
            clipped, file_truncated = clip_utf8_bytes(item.diff, MAX_LIVE_FILE_BYTES)
            if file_truncated:
                truncated = True
                diff_reason = diff_reason or "size_limit"
            encoded_len = len(clipped.encode("utf-8"))
            if used_bytes + encoded_len > MAX_LIVE_TOTAL_BYTES:
                remaining = max(0, MAX_LIVE_TOTAL_BYTES - used_bytes)
                if remaining > 256:
                    clipped, _ = clip_utf8_bytes(clipped, remaining)
                else:
                    omitted = "[diff omitted due to size limit]"
                    clipped, _ = (
                        (omitted, True)
                        if len(omitted.encode("utf-8")) <= remaining
                        else ("", True)
                    )
                file_truncated = True
                truncated = True
                diff_reason = diff_reason or "size_limit"
            used_bytes += len(clipped.encode("utf-8"))
            files_out.append(
                {
                    "path": item.path,
                    "status": item.status,
                    "read_status": item.read_status,
                    "additions": item.additions,
                    "deletions": item.deletions,
                    "diff": clipped,
                    "truncated": file_truncated or item.read_status == "incomplete",
                }
            )

        if git_failed:
            diff_status = "unavailable"
            diff_reason = "git_failed"
        elif timed_out and not files_out:
            diff_status = "unavailable"
            diff_reason = "time_budget_exceeded"
        elif timed_out:
            diff_status = "partial"
            diff_reason = "time_budget_exceeded"
        elif truncated or stats_partial:
            diff_status = "partial"
            diff_reason = diff_reason or "size_limit"
        else:
            diff_status = "complete"
            diff_reason = None

        return {
            "base": base,
            "edits": self.edits,
            "verification_state": self._live_verification_state(),
            "diff_status": diff_status,
            "diff_reason": diff_reason,
            "total_files": total_files,
            "total_additions": total_additions,
            "total_deletions": total_deletions,
            "truncated": truncated,
            "stats_partial": stats_partial,
            "files": files_out,
        }

    def report(self, run_id: str, outcome: JSONDict) -> JSONDict:
        current = self.snapshot()
        comparable = current is not None and self.baseline is not None
        paths = (
            sorted(
                path
                for path in self.baseline.keys() | current.keys()
                if self.baseline.get(path) != current.get(path)
            )
            if self.baseline is not None and current is not None
            else []
        )
        final_sha = manifest_sha(current)
        checks = self._classify_checks(final_sha, require_final_sha=True)
        verification, reason, required_count, covered_count, verification_summary = (
            self._summarize_verification(
                checks,
                run_status=str(outcome["run_status"]),
                final_sha=final_sha,
                require_final_sha=True,
            )
        )
        return {
            "schema_version": 1,
            "run_id": run_id,
            "run_status": outcome["run_status"],
            "task_assessment": "unknown",
            "verification": verification,
            "verification_summary": verification_summary,
            "scope": (
                "tracked and non-ignored untracked Git worktree files; excludes Git metadata and protected paths"
                if self.isolated
                else "bounded regular non-ignored worktree files; excludes Git metadata and protected paths"
            ),
            "baseline_comparable": comparable,
            "final_sha256": final_sha,
            "proof": {
                "state": verification,
                "reason": reason,
                "snapshot_sha256": final_sha,
                "required_checks": required_count,
                "covered_checks": covered_count,
            },
            "changed_paths": paths,
            "patches": self.patches,
            "checks": checks,
        }


def reconcile_final_verification(
    report: JSONDict,
    outcome: JSONDict | None = None,
    *,
    verification: str | None = None,
    reason: str | None = None,
    clear_snapshot_binding: bool = False,
    force_unsafe: bool = False,
) -> None:
    """Single source of truth for calibrating final report/proof/summary/outcome verification state."""
    if verification is not None:
        report["verification"] = verification
    state = str(report.get("verification") or "unconfirmed")

    proof = report.get("proof")
    if isinstance(proof, dict):
        proof["state"] = state
        if reason is not None:
            proof["reason"] = reason
        if clear_snapshot_binding:
            proof["snapshot_sha256"] = None
            proof["covered_checks"] = 0

    summary = report.get("verification_summary")
    if isinstance(summary, dict):
        summary["state"] = state
        if state in {"stale", "unconfirmed", "cancelled"} and summary.get("live_state") == "passed":
            summary["live_state"] = state
        if force_unsafe or state in {"failed", "timed_out", "cancelled"}:
            summary["safe_to_continue"] = False

    if outcome is not None:
        outcome["verification_status"] = state


def attach_candidate_proof(report: JSONDict, delivery: Delivery) -> None:
    """Bind recorded verification to the exact candidate diff offered for handoff."""
    proof = report.get("proof")
    review = report.get("review")
    if not isinstance(proof, dict) or not isinstance(review, dict):
        return
    files = review["files"]
    if files:
        observed = manifest_sha(delivery.snapshot())
        if observed is None or observed != proof["snapshot_sha256"]:
            new_state = (
                ("unconfirmed" if observed is None else "stale")
                if report.get("verification") in {"passed", "failed"}
                else ("unconfirmed" if observed is None else str(report.get("verification")))
            )
            new_reason = (
                "check_evidence_incomplete"
                if observed is None
                else "candidate_snapshot_changed"
            )
            reconcile_final_verification(
                report,
                verification=new_state,
                reason=new_reason,
                clear_snapshot_binding=True,
                force_unsafe=True,
            )
        diff = "".join(
            file["header"] + "".join(hunk["diff"] for hunk in file["hunks"]) for file in files
        )
        proof["patch_sha256"] = hashlib.sha256(diff.encode()).hexdigest()
        proof["patch_base"] = review["base"]
