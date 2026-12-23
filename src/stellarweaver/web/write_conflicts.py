"""Owner-only evidence for Web project writes. Never serialize exceptions or file contents."""

from __future__ import annotations

import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.domain import JSONDict
from stellarweaver.web import db


class Conflict(ValueError):
    def __init__(self, reason: str, path: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.path = path


def changed(before: str | None, actual: str | None) -> str:
    if before is None:
        return "FILE_ALREADY_EXISTS"
    if actual is None:
        return "FILE_MISSING"
    return "FILE_CONTENT_CHANGED"


def git_reason(base: JSONDict, current: JSONDict) -> str:
    if not current:
        return "GIT_UNAVAILABLE"
    if base.get("branch") != current.get("branch"):
        return "GIT_BRANCH_CHANGED"
    return "GIT_HEAD_CHANGED"


def reason_for(exc: Exception) -> str:
    if isinstance(exc, Conflict):
        return exc.reason
    if isinstance(exc, FileExistsError):
        return "FILE_ALREADY_EXISTS"
    if isinstance(exc, FileNotFoundError):
        return "FILE_MISSING"
    if isinstance(exc, PermissionError):
        return "ACCESS_DENIED"
    return {
        "Protected project path": "PROTECTED_PATH",
        "Ignored project path": "IGNORED_PATH",
        "Unsupported file": "UNSUPPORTED_FILE_TYPE",
        "Unsafe project file": "UNSAFE_LINK",
        "Link": "UNSAFE_LINK",
        "Authorization withdrawn": "AUTHORIZATION_CHANGED",
        "Stale authorization": "GRANT_CHANGED",
        "Staged, deleted or unsupported target": "GIT_TARGET_STAGED",
        "Checkout changed while waiting to publish": "GIT_STATE_CHANGED",
        "Published file replaced": "POST_WRITE_CONFLICT",
        "Changed during staging": "FILE_CONTENT_CHANGED",
    }.get(str(exc), "WRITE_UNCONFIRMED")


def evidence(
    phase: str,
    reason: str,
    changes: dict[str, tuple[str | None, str | None]],
    backup: Path,
    root: Path | None = None,
    path: str | None = None,
    states: dict[str, str] | None = None,
) -> JSONDict:
    from stellarweaver.web import writeback

    states = states or {}
    files = []
    for name, (old, new) in changes.items():
        item: JSONDict = dict(
            path=name,
            action="create" if old is None else "delete" if new is None else "modify",
            expected=old,
            after=new,
            state=states.get(name, "not_written" if phase != "applying" else "unknown"),
        )
        if root is not None and reason not in {
            "PROTECTED_PATH",
            "IGNORED_PATH",
            "UNSAFE_LINK",
            "AUTHORIZATION_CHANGED",
            "DIRECT_REVOKED",
            "GRANT_CHANGED",
        }:
            try:
                item["actual"] = writeback._digest(writeback._read(root, name))
            except (OSError, ValueError, RuntimeError):
                pass
        files.append(item)
    try:
        manifest = (backup / "manifest.json").is_file()
    except OSError:
        manifest = False
    statuses = {f["state"] for f in files}
    state = "unknown" if phase == "applying" else "not_written"
    if "written_unconfirmed" in statuses:
        state = "partially_written" if len(statuses) > 1 else "written_unconfirmed"
    elif statuses == {"not_written"}:
        state = "not_written"
    elif "unknown" not in statuses and "rolled_back" in statuses:
        state = "rolled_back"
    return dict(
        phase=phase,
        reason=reason,
        path=path,
        write_state=state,
        files=files,
        manifest=manifest,
        at=int(time.time()),
    )


def receipts(engine: Engine, tenant: str, member: str, run: str) -> list[JSONDict]:
    with db.scoped(engine, tenant) as conn:
        rows = (
            conn.execute(
                text("""
            SELECT o.id::text AS operation_id,o.direct_request->>'status' AS status,
                o.direct_request->'diagnostic' AS detail,o.direct_request->>'recovery_marker' AS marker,
                CASE WHEN o.direct_request->'diagnostic' IS NULL THEN
                  (SELECT jsonb_agg(jsonb_build_object('path',f->>'path','expected',f->'before_sha256',
                     'after',f->'after_sha256')) FROM jsonb_array_elements(
                     CASE WHEN jsonb_typeof(o.intent->'files')='array' THEN o.intent->'files'
                       ELSE jsonb_build_array(o.intent) END) f WHERE f->>'path' IS NOT NULL)
                END AS files
            FROM sw.operations o JOIN sw.runs r ON r.id=o.run_id
            JOIN sw.sessions s ON s.id=r.session_id
            WHERE r.id=:run AND r.member_id=:member AND s.member_id=:member AND s.direct_edit
              AND s.deleted_at IS NULL AND o.direct_request IS NOT NULL
              AND (o.direct_request->>'status'<>'done' OR o.state='unknown'
                  OR o.result->'data'->>'code'='DIRECT_RECHECK_REQUIRED')
            ORDER BY o.direct_request->>'requested' DESC LIMIT 20
        """),
                dict(run=run, member=member),
            )
            .mappings()
            .all()
        )
    result = []
    for row in rows:
        phase = row["status"]
        early = phase in {"DIRECT_WRITER_TIMEOUT", "DIRECT_CONFLICT", "pending", "claimed"}
        late = phase == "done"
        state = "written_verified" if late else "not_written" if early else "unknown"
        result.append(
            dict(
                row["detail"]
                or dict(
                    phase=phase,
                    files=[{**f, "state": state} for f in row["files"] or []],
                    reason="WRITER_LATE"
                    if late
                    else "WRITER_TIMEOUT"
                    if phase == "DIRECT_WRITER_TIMEOUT"
                    else "WRITE_UNCONFIRMED",
                    write_state=state,
                    manifest=late or row["marker"] in {"manifest", "published", "verified"},
                ),
                operation_id=row["operation_id"],
            )
        )
    return result
