"""Owner-only delivery from immutable Web snapshots. No model or checkout mutation in API."""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import tarfile
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.domain import JSONDict
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web import db
from stellarweaver.web import writeback as wb
from stellarweaver.web.delivery import manifest_sha
from stellarweaver.web.direct import checkout
from stellarweaver.web.isolation import _archive_digest, git
from stellarweaver.web.review import _entries
from stellarweaver.web.snapshots import ARCHIVE_LIMIT, MAX_BYTES, MAX_FILES, _safe_path


def contents(path: Path, receipt: JSONDict, names: set[str]) -> dict[str, bytes]:
    if (
        path.resolve() != path
        or not path.is_file()
        or path.stat().st_size > ARCHIVE_LIMIT
        or path.stat().st_size != receipt["archive_bytes"]
    ):
        raise ValueError("Missing snapshot")
    data = {}
    seen: set[str] = set()
    size = 0
    hashes = {}
    with path.open("rb") as stream:
        if _archive_digest(stream) != receipt["archive_sha256"]:
            raise ValueError("Snapshot drift")
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for item in archive:
                key = item.name.casefold()
                size += item.size
                if (
                    not _safe_path(item.name)
                    or key in seen
                    or len(seen) >= MAX_FILES
                    or not item.isfile()
                    or item.sparse
                    or item.size < 0
                    or size > MAX_BYTES
                ):
                    raise ValueError("Invalid archive member")
                seen.add(key)
                member = archive.extractfile(item)
                if member is None:
                    raise ValueError("Missing member")
                body = member.read()
                hashes[item.name] = hashlib.sha256(body).hexdigest()
                if item.name in names:
                    data[item.name] = body
    if manifest_sha(hashes) != receipt["sha256"]:
        raise ValueError("Snapshot mismatch")
    return data


def plan(
    root: Path, archive: Path, source: JSONDict, rows: list[JSONDict], file: str | None = None
) -> JSONDict:
    receipt = source["snapshot"]
    base = checkout(root)
    # Only an explicit and continuous edit chain can authorize a write. A review
    # entry alone may include a user's local seed, so it is download-only.
    changes: dict[str, tuple[str | None, str | None]] = {}
    invalid: set[str] = set()
    for row in rows:
        try:
            edits = wb._edits(
                {
                    **row,
                    "patches": row.get("patches") or [],
                    "changed_paths": row.get("changed_paths") or [],
                }
            )
        except (KeyError, TypeError, ValueError):
            invalid.update(row.get("changed_paths") or [])
            continue
        for name, (before, after) in edits.items():
            if name in changes:
                if changes[name][1] != before:
                    invalid.add(name)
                before = changes[name][0]
            changes[name] = before, after
        if row.get("applied"):
            for name in row["applied"]:
                changes.pop(name, None)
    names = set(changes) | {v["path"] for v in source["review"] or []}
    if len(names) > 512:
        raise ValueError("Too many paths")
    data = contents(archive, receipt, names)
    files = []
    excluded = wb.restricted_paths(root, sorted(names))
    for name in sorted(names - excluded.keys()):
        if file is not None and file != name:
            continue
        try:
            old = wb._read(root, name)
        except (ValueError, OSError, ToolError):
            continue
        new = data.get(name)
        before, after = wb._digest(old), wb._digest(new)
        if before == after:
            continue
        reason = ""
        if not base or base["head"] != receipt["base_commit"]:
            reason = "项目提交已变化"
        elif name in invalid or name not in changes or changes[name][1] != after:
            reason = "缺少连续修改收据"
        elif before != changes[name][0]:
            reason = "原文件已变化或存在同名文件"
        entry: JSONDict = dict(
            path=name,
            before=before,
            after=after,
            reason=reason,
            action="create" if old is None else "delete" if new is None else "modify",
        )
        if file is not None:
            if new is not None:
                entry["content"] = base64.b64encode(new).decode("ascii")
            if max(len(old or b""), len(new or b"")) <= 256 * 1024:
                entry["diff"] = "".join(
                    difflib.unified_diff(
                        (old or b"").decode("utf8", "replace").splitlines(True),
                        (new or b"").decode("utf8", "replace").splitlines(True),
                        "原项目",
                        "历史快照",
                    )
                )[:64000]
        files.append(entry)
    if file is not None:
        if not files:
            raise HTTPException(409, "文件状态已变化，请重新预览。")
        return files[0]
    eligible = [f["path"] for f in files if not f["reason"]]
    if eligible:
        staged = _entries(git(root, "ls-files", "--stage", "-z", "--", *eligible))
        tree = _entries(git(root, "ls-tree", "-r", "-z", "HEAD", "--", *eligible))
        for f in files:
            n = f["path"]
            if f["reason"]:
                continue
            t = tree.get(n)
            if staged.get(n) != ([[t[0][0], t[0][2], b"0"]] if t else None) or (
                t and (f["before"] is None or t[0][0] not in (b"100644", b"100755"))
            ):
                f["reason"] = "暂存区或目标类型冲突"
    result = dict(
        source=source["id"],
        anchor=source["anchor"],
        checkout=base,
        archive=receipt["archive_sha256"],
        files=files,
    )
    result["version"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def preview(
    engine: Engine,
    tenant: str,
    member: str,
    run: str,
    root: Path,
    state: Path,
    file: str | None = None,
) -> JSONDict:
    with db.scoped(engine, tenant) as conn:
        source = (
            conn.execute(
                text("""
            SELECT h.id::text,h.session_id,h.workspace_snapshot AS snapshot,
                   h.report->'review'->'files' AS review,
                   (SELECT id::text FROM sw.runs a WHERE a.session_id=s.id
                      ORDER BY a.created_at DESC,a.id DESC LIMIT 1) AS anchor
            FROM sw.sessions s JOIN sw.runs r ON r.session_id=s.id
            JOIN sw.runs h ON h.session_id=s.id AND (h.created_at,h.id)<=(r.created_at,r.id)
            WHERE r.id=:run AND s.member_id=:member AND h.member_id=:member
              AND s.deleted_at IS NULL AND s.isolated AND NOT s.direct_edit
              AND h.status='completed' AND h.workspace_snapshot IS NOT NULL
              AND h.review IS NULL AND h.undo IS NULL
            ORDER BY h.created_at DESC,h.id DESC LIMIT 1
        """),
                dict(run=run, member=member),
            )
            .mappings()
            .first()
        )
        if not source:
            raise HTTPException(409, "没有可核验的已完成快照，请从修改面板下载 Diff。")
        rows = (
            conn.execute(
                text("""
            SELECT (SELECT jsonb_agg(f.value-'diff' ORDER BY f.ord)
                       FROM jsonb_array_elements(r.report->'patches') WITH ORDINALITY f(value,ord))
                       AS patches,r.report->'changed_paths' AS changed_paths,
                   CASE WHEN r.writeback->>'status'='applied' THEN r.writeback->'paths' END AS applied
            FROM sw.runs r JOIN sw.runs h ON r.session_id=h.session_id
            WHERE h.id=:source AND (r.created_at,r.id)<=(h.created_at,h.id)
              AND (r.report->'changed_paths'<>'[]'::jsonb OR r.writeback->>'status'='applied')
            ORDER BY r.created_at,r.id LIMIT 513
        """),
                dict(source=source["id"]),
            )
            .mappings()
            .all()
        )
    if len(rows) > 512:
        raise HTTPException(409, "历史修改过多，请使用分轮补丁。")
    archive = state.resolve() / str(UUID(tenant)) / str(UUID(source["id"])) / "history.tar"
    try:
        return plan(root, archive, dict(source), [dict(row) for row in rows], file)
    except (OSError, ValueError, KeyError, TypeError, ToolError, tarfile.TarError) as exc:
        raise HTTPException(409, "历史快照、文件或 Git 状态无法核验，请检查原目录。") from exc


def queue(
    engine: Engine, tenant: str, member: str, view: JSONDict, version: str, paths: list[str]
) -> JSONDict:
    selected = [f for f in view["files"] if not f["reason"] and f["path"] in paths]
    if (
        version != view["version"]
        or not 0 < len(paths) <= 128
        or len(selected) != len(paths)
        or len({n.casefold() for n in paths}) != len(paths)
    ):
        raise HTTPException(409, "历史选择或文件状态已变化，请重新预览。")
    job = dict(
        status="queued",
        policy="manual",
        confirmed=True,
        verified=False,
        historical=True,
        source_run=view["source"],
        archive=view["archive"],
        recovery_id=str(uuid4()),
        checkout=view["checkout"],
        paths=paths,
        **{
            key: {f["path"]: f[field] for f in selected}
            for key, field in (("actions", "action"), ("before", "before"), ("after", "after"))
        },
    )
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope), 3)"), dict(scope=tenant))
        params = dict(run=view["anchor"], source=view["source"], member=member)
        locked = (
            conn.execute(
                text("""
            SELECT s.id,r.writeback FROM sw.sessions s JOIN sw.runs r ON s.id=r.session_id
            JOIN sw.runs h ON h.session_id=s.id AND h.id=:source
            WHERE r.id=:run AND s.member_id=:member AND r.member_id=:member
              AND s.deleted_at IS NULL AND s.archived_at IS NULL AND s.isolated AND NOT s.direct_edit
              AND r.review IS NULL AND r.undo IS NULL AND r.status<>'active'
              AND NOT EXISTS (SELECT 1 FROM sw.runs newer WHERE newer.session_id=s.id
                AND (newer.created_at,newer.id)>(r.created_at,r.id))
              AND NOT EXISTS (SELECT 1 FROM sw.sessions t JOIN sw.runs b ON t.id=b.session_id
                WHERE t.workspace_id=s.workspace_id AND t.deleted_at IS NULL
                  AND (b.status='active' OR b.writeback->>'status' IN ('queued','applying')))
            FOR UPDATE OF s,r
        """),
                params,
            )
            .mappings()
            .first()
        )
        if not locked:
            raise HTTPException(409, "项目正在运行、写回或会话已变化，请刷新后重试。")
        previous = locked["writeback"] or {}
        if previous.get("status") in {"interrupted", "rolled_back", "applied"}:
            # Keep recovery references after subset delivery or reconciliation.
            job["prior_receipts"] = [
                *previous.get("prior_receipts", [])[-31:],
                {
                    "status": previous["status"],
                    "recovery_id": previous.get("recovery_id", view["anchor"]),
                    "source_run": previous.get("source_run", view["anchor"]),
                },
            ]
        elif previous.get("prior_receipts"):
            job["prior_receipts"] = previous["prior_receipts"]
        conn.execute(
            text("UPDATE sw.runs SET writeback=CAST(:job AS jsonb) WHERE id=:run"),
            dict(job=json.dumps(job), run=view["anchor"]),
        )
        db.audit(conn, tenant, member, view["anchor"], "history.delivery")
    return {
        "run_id": view["anchor"],
        "writeback": {k: v for k, v in job.items() if k not in {"before", "after"}},
    }
