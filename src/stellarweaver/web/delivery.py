"""Bounded evidence for local repair runs. No shell or network calls."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from stellarweaver.domain import JSONDict, ToolResult
from stellarweaver.tools.workspace import Workspace
from stellarweaver.web.isolation import snapshot_hashes

MAX_ENTRIES = 6000
MAX_BYTES = 32 * 1024 * 1024
MAX_PATCH = 24000
MAX_OUTPUT = 6000
_CHECK_TOOLS = {"run_command", "run_tests", "check_syntax", "run_linter"}
_FILE_FIELDS = ("path", "action", "before_sha256", "after_sha256")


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
    isolated: bool = False
    required_commands: tuple[tuple[str, ...], ...] = ()

    def snapshot(self) -> dict[str, str] | None:
        if self.isolated:
            return snapshot_hashes(self.workspace)
        return content_snapshot(self.workspace, self.state_dir)

    def begin(self) -> None:
        self.baseline = self.snapshot()

    def started(self, payload: JSONDict) -> None:
        if payload.get("tool") in _CHECK_TOOLS:
            self.test_inputs[payload["operation_id"]] = {
                "tool": payload["tool"],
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
            attempt = self.test_inputs.pop(result.operation_id, {})
            verified = attempt.get("input_sha256")
            after = manifest_sha(self.snapshot())
            summary = re.findall(r"^Ran (\d+) tests? in ", data.get("stderr", ""), re.MULTILINE)
            self.checks.append(
                {
                    "operation_id": result.operation_id,
                    "tool": result.tool_name,
                    "supplemental": result.tool_name != "run_command",
                    "diagnostic": data.get("diagnostic"),
                    "edit_generation": self.edits,
                    "exit_code": data.get("exit_code"),
                    "status": result.status,
                    "code": data.get("code"),
                    "test_count": int(summary[-1]) if summary else None,
                    "cleanup_confirmed": data.get("process_management", {}).get(
                        "cleanup_confirmed"
                    ),
                    "argv": data.get("argv") or attempt.get("argv"),
                    "cwd": ".",
                    "stdout": clip(data.get("stdout", ""), MAX_OUTPUT),
                    "stderr": clip(data.get("stderr", ""), MAX_OUTPUT),
                    "input_sha256": verified,
                    "output_sha256": after,
                    "unchanged_during_check": verified is not None and verified == after,
                }
            )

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
        checks: list[JSONDict] = []
        for check in self.checks:
            if check["status"] == "cancelled":
                state = "cancelled"
            elif check["code"] == "COMMAND_TIMEOUT":
                state = "timed_out"
            elif check["status"] == "unknown" or check["exit_code"] is None:
                state = "unconfirmed"
            elif check["test_count"] == 0:
                state = "unconfirmed"
            elif check["exit_code"] != 0 or check["status"] != "ok":
                state = "failed"
            elif not check["test_count"] and not (
                self.isolated and check["cleanup_confirmed"] and check["input_sha256"]
            ):
                state = "unconfirmed"
            else:
                state = "passed"
            effective = state
            if state in {"passed", "failed"}:
                if None in (final_sha, check["input_sha256"], check["output_sha256"]):
                    effective = "unconfirmed"
                elif (
                    check["input_sha256"] != final_sha
                    or not check["unchanged_during_check"]
                    or check["edit_generation"] != self.edits
                ):
                    effective = "stale"
            checks.append({**check, "state": effective, "observed": state})
        for operation_id, attempt in self.test_inputs.items():
            checks.append(
                {
                    **attempt,
                    "operation_id": operation_id,
                    "supplemental": attempt["tool"] != "run_command",
                    "state": "unconfirmed",
                    "observed": "unconfirmed",
                    "exit_code": None,
                    "cwd": ".",
                    "stdout": "",
                    "stderr": "",
                }
            )
        required_count = len(self.required_commands)
        covered_count = 0
        reason = ""
        if self.isolated:
            latest = {
                tuple(check["argv"] or ()): check["state"]
                for check in checks
                if not check["supplemental"]
            }
            covered_count = sum(latest.get(argv) == "passed" for argv in self.required_commands)
            verification = next(
                (
                    state
                    for state in ("failed", "timed_out", "cancelled", "unconfirmed", "stale")
                    if state in latest.values()
                ),
                "passed" if latest else "unconfirmed" if checks else "not_run",
            )
            if not latest and checks:
                reason = "supplemental_only"
            if verification == "passed" and not latest.keys() >= set(self.required_commands):
                verification = "unconfirmed"
                reason = "required_checks_missing"
        else:
            verification = checks[-1]["state"] if checks else "not_run"
        if outcome["run_status"] != "completed" and verification == "passed":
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
        return {
            "schema_version": 1,
            "run_id": run_id,
            "run_status": outcome["run_status"],
            "task_assessment": "unknown",
            "verification": verification,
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
            proof["snapshot_sha256"] = None
            proof["covered_checks"] = 0
            if report["verification"] in {"passed", "failed"}:
                report["verification"] = "unconfirmed" if observed is None else "stale"
                proof.update(
                    state=report["verification"],
                    reason="check_evidence_incomplete"
                    if observed is None
                    else "candidate_snapshot_changed",
                )
        diff = "".join(
            file["header"] + "".join(hunk["diff"] for hunk in file["hunks"]) for file in files
        )
        proof["patch_sha256"] = hashlib.sha256(diff.encode()).hexdigest()
        proof["patch_base"] = review["base"]
