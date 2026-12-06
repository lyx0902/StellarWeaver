"""Read-only recovery observations shared by the SQLite and Web journals."""

import hashlib
import os
import re
import stat
from pathlib import Path, PureWindowsPath
from typing import Literal

from stellarweaver.domain import JSONDict, ToolStatus
from stellarweaver.tools.workspace import MAX_EDIT_BYTES, ToolError, Workspace

RecoveryClassification = Literal[
    "not_entered_execution", "matches_precondition", "matches_expected_result", "conflict", "unknown"
]

_SHA256 = re.compile(r"[0-9a-f]{64}")


def recovery_classification(state: str, evidence: JSONDict) -> RecoveryClassification:
    if state in {"planned", "approved"}:
        return "not_entered_execution"
    code = evidence.get("code")
    if code in {"RECOVERED_NOT_EXECUTED", "RECOVERY_NOT_EXECUTED", "UNDO_RECOVERY_NOT_EXECUTED"}:
        return "matches_precondition"
    if code in {"RECOVERED_FROM_STATE", "UNDO_RECOVERED_FROM_STATE"}:
        if evidence.get("ambiguous_hashes") is True:
            return "unknown"
        return "matches_expected_result"
    if evidence.get("actual_state") in {"symlink", "not_file", "permissions_changed"}:
        return "conflict"
    if code in {"RECOVERY_FILE_CONFLICT", "UNDO_RECOVERY_CONFLICT"} and evidence.get("actual_sha256"):
        return "conflict"
    if code in {"RECOVERY_PATCH_MIXED", "UNDO_RECOVERY_CONFLICT"}:
        observed = {item["state"] for item in evidence.get("files_observed", [])}
        if "other" in observed or {"before", "after"} <= observed:
            return "conflict"
    return "unknown"


def inspect_file(
    workspace: Workspace, intent: JSONDict, *, require_mode: bool = False
) -> tuple[ToolStatus, str, JSONDict]:
    """Compare the current file identity and bytes with recorded edit evidence."""
    details: JSONDict = {
        "code": "RECOVERY_FILE_CONFLICT",
        "recovered_from_state": False,
        "executed": None,
    }
    relative = intent.get("path")
    before, after, expected_mode = (
        intent.get("before_sha256"), intent.get("after_sha256"), intent.get("mode")
    )
    if (
        not isinstance(relative, str)
        or "before_sha256" not in intent
        or (before is not None and (not isinstance(before, str) or _SHA256.fullmatch(before) is None))
        or not isinstance(after, str)
        or _SHA256.fullmatch(after) is None
        or (expected_mode is not None and (type(expected_mode) is not int or not 0 <= expected_mode <= 0o7777))
    ):
        return "unknown", "File recovery journal lacks validated path, hash or mode evidence.", details
    details["path"] = relative
    try:
        supplied, windows = Path(relative), PureWindowsPath(relative)
        if not supplied.anchor and not windows.anchor and ".." not in (*supplied.parts, *windows.parts):
            current = workspace.root
            for part in supplied.parts:
                current /= part
                if current.is_symlink() or current.is_junction():
                    return (
                        "unknown",
                        "File type changed to a symlink; preserved without changes.",
                        {**details, "actual_state": "symlink"},
                    )
        path = workspace.resolve(relative, allow_directory=True, must_exist=False)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if before is None:
                return (
                    "blocked",
                    "New file is absent; no completed creation was observed.",
                    {
                        **details,
                        "code": "RECOVERY_NOT_EXECUTED",
                        "actual_state": "missing",
                        "executed": False,
                    },
                )
            return "unknown", "File is missing; preserved workspace without changes.", {
                **details, "actual_state": "missing"
            }
        if stat.S_ISLNK(info.st_mode):
            return "unknown", "File type changed to a symlink; preserved without changes.", {
                **details, "actual_state": "symlink"
            }
        if not stat.S_ISREG(info.st_mode):
            return "unknown", "Expected file has changed type; preserved without changes.", {
                **details, "actual_state": "not_file"
            }
        mode = stat.S_IMODE(info.st_mode)
        if expected_mode is not None and mode != expected_mode:
            return "unknown", "File permissions changed; preserved without changes.", {
                **details, "actual_state": "permissions_changed", "actual_mode": mode
            }
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            observed = stream.read(MAX_EDIT_BYTES + 1)
            closed = os.fstat(stream.fileno())
        current_info = path.lstat()
        if (
            not os.path.samestat(info, opened)
            or not os.path.samestat(info, current_info)
            or workspace.resolve(relative, must_exist=True) != path
            # Windows reports different ctime semantics for path and descriptor stat calls.
            or opened.st_ctime_ns != closed.st_ctime_ns
            or info.st_ctime_ns != current_info.st_ctime_ns
            or any(
                (check.st_mode, check.st_size, check.st_mtime_ns)
                != (info.st_mode, info.st_size, info.st_mtime_ns)
                for check in (opened, closed, current_info)
            )
        ):
            return "unknown", "File changed during recovery inspection; preserved it.", {
                **details, "actual_state": "unavailable"
            }
        if len(observed) > MAX_EDIT_BYTES:
            return "unknown", "File grew beyond the edit limit; preserved without changes.", {
                **details, "actual_state": "too_large"
            }
        actual = hashlib.sha256(observed).hexdigest()
        details["actual_sha256"] = actual
        if actual == after:
            if expected_mode is None and require_mode:
                return "unknown", "Content matches the recorded result but no expected mode was saved.", {
                    **details, "actual_state": "expected_mode_unrecorded", "mode_verified": False,
                    "code": "RECOVERY_MODE_UNAVAILABLE",
                }
            return (
                "ok",
                "Expected file contents are present; recovered from file state without reapplying the edit.",
                {
                    **intent,
                    **details,
                    "code": "RECOVERED_FROM_STATE",
                    "recovered_from_state": True,
                    "mode": mode,
                    "mode_verified": expected_mode is not None,
                    "ambiguous_hashes": before == after,
                    "executed": True,
                },
            )
        if actual == before:
            return (
                "blocked",
                "File still matches its before hash; no completed edit was observed.",
                {**details, "code": "RECOVERY_NOT_EXECUTED", "executed": False},
            )
        return (
            "unknown",
            "File matches neither before nor after hash; preserve it and read again before editing.",
            details,
        )
    except PermissionError:
        return "unknown", "File cannot be read because permissions changed.", {
            **details, "actual_state": "permission_denied"
        }
    except (OSError, ValueError, ToolError) as exc:
        return "unknown", f"File recovery cannot safely inspect the path: {exc}", {
            **details, "actual_state": "unavailable"
        }
