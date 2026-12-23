"""Local owner delivery. Only the independent writer opens the projects mount for writing."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tarfile
import tempfile
import time
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.domain import JSONDict
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web import db
from stellarweaver.web.isolation import git, snapshot_hashes, snapshot_paths
from stellarweaver.web.review import _entries
from stellarweaver.web.snapshots import ARCHIVE_LIMIT, MAX_BYTES, _safe_path


def info(root: Path) -> JSONDict:
    try:
        head = git(root, "rev-parse", "HEAD").decode().strip()
        branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
        return {"head": head, "branch": branch}
    except (ToolError, ValueError):
        return {}


def seed(source: Path, work: Path, untracked: bool) -> None:
    """Overlay a bounded, stable snapshot without copying host Git metadata or the index."""
    head = git(work, "rev-parse", "HEAD")
    if head != git(source, "rev-parse", "HEAD") or git(source, "ls-files", "--unmerged", "-z"):
        raise ValueError("Repository changed or unmerged")

    def collect() -> dict[str, str]:
        names = set(git(source, "ls-files", "--cached", "-z").decode().split("\0"))
        return {
            k: hashlib.sha256(p.read_bytes()).hexdigest()
            for k, p in snapshot_paths(source)
            if untracked or k in names
        }

    files = collect()
    for name, path in snapshot_paths(work):
        if name not in files:
            path.unlink()
    for name, digest in files.items():
        target = work / name
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Source changed")
        if (
            target.exists()
            and target.read_bytes().replace(b"\r\n", b"\n") == data.replace(b"\r\n", b"\n")
            and b"\0" not in data
        ):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    if (
        collect() != files
        or git(source, "rev-parse", "HEAD") != head
        or snapshot_hashes(work) is None
    ):
        raise ValueError("Source changed during initialization")


def request_for(
    policy: str,
    baseline: dict[str, str] | None,
    report: JSONDict | None,
    snapshot: JSONDict | None,
    outcome: JSONDict,
) -> JSONDict | None:
    if policy not in {"manual", "auto"} or not report or outcome["run_status"] != "completed":
        return None
    paths = report.get("changed_paths", [])
    if not paths:
        return {"status": "empty"}
    if (
        not snapshot
        or baseline is None
        or not report.get("baseline_comparable")
        or snapshot["sha256"] != report.get("final_sha256")
        or len(paths) > 128
        or outcome.get("unfinished_tools")
        or outcome.get("error_code")
    ):
        return {"status": "blocked"}
    verified = (
        report["verification"] == "passed"
        and report["verification_summary"].get("safe_to_continue") is True
        and not report["verification_summary"].get("has_unresolved_failure")
        and outcome.get("task_assessment") != "partial"
        and report["proof"]["required_checks"] > 0
        and report["proof"]["covered_checks"] == report["proof"]["required_checks"]
    )
    return {
        "status": "queued" if policy == "auto" and verified else "ready",
        "policy": policy,
        "verified": verified,
        "paths": paths,
        "before": {name: baseline.get(name) for name in paths},
    }


def enqueue(engine: Engine, tenant: str, member: str, run: str) -> JSONDict:
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope), 3)"), {"scope": tenant})
        value = conn.execute(
            text("""
            UPDATE sw.runs SET writeback=jsonb_set(writeback,'{status}','"queued"')
            WHERE id=:run AND member_id=:member AND status='completed'
              AND writeback->>'status' IN ('ready','conflict')
              AND NOT EXISTS (SELECT 1 FROM sw.sessions a JOIN sw.sessions b ON b.workspace_id=a.workspace_id
                JOIN sw.runs busy ON busy.session_id=b.id WHERE a.id=sw.runs.session_id AND b.direct_edit AND busy.status='active')
            RETURNING writeback-'before'
        """),
            dict(run=run, member=member),
        ).scalar()
        if not value:
            raise HTTPException(409, "写回状态已改变，请刷新。")
        return dict(value)


def _digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(root: Path, name: str) -> bytes | None:
    path = root / name
    if (
        not _safe_path(name)
        or Workspace.is_protected(name)
        or path.resolve() != path
        or not path.is_relative_to(root)
        or any(p.endswith((" ", ".")) or ":" in p or "\\" in p for p in Path(name).parts)
    ):
        raise ValueError("Unsafe project file")
    if path.is_symlink() or path.is_junction():
        raise ValueError("Link")
    if not path.exists():
        return None
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > MAX_BYTES:
        raise ValueError("Unsupported file")
    with path.open("rb") as stream:
        if not os.path.samestat(meta, os.fstat(stream.fileno())):
            raise ValueError("File changed")
        return stream.read(MAX_BYTES + 1)


def _replace(root: Path, name: str, old: bytes | None, new: bytes | None, mode: int) -> None:
    path = root / name
    if _read(root, name) != old:
        raise ValueError("Concurrent edit")
    if new is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(new)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode & 0o777)
        if _read(root, name) != old:
            raise ValueError("Concurrent edit")
        if old is None:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def apply(root: Path, archive: Path, receipt: JSONDict, job: JSONDict, backup: Path) -> JSONDict:
    names = job["paths"]
    if (
        not names
        or len(names) > 128
        or len({n.casefold() for n in names}) != len(names)
        or set(names) != set(job["before"])
        or root.resolve() != root
        or not (root / ".git").is_dir()
        or (root / ".git").resolve() != root / ".git"
        or archive.resolve() != archive
        or archive.stat().st_size > ARCHIVE_LIMIT
    ):
        raise ValueError("Invalid delivery")
    after: dict[str, bytes | None] = {k: None for k in names}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != receipt["archive_sha256"]:
            raise ValueError("Archive changed")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as tar:
            for item in tar:
                if item.name in after:
                    if not item.isfile() or item.size > MAX_BYTES:
                        raise ValueError("Non-file")
                    body = tar.extractfile(item)
                    if body is None:
                        raise ValueError("Missing member")
                    after[item.name] = body.read()

    def conflicts() -> list[str]:
        if git(root, "rev-parse", "HEAD").decode().strip() != receipt["base_commit"]:
            return ["HEAD"]
        staged = _entries(git(root, "ls-files", "--stage", "-z", "--", *names))
        base = _entries(git(root, "ls-tree", "-r", "-z", "HEAD", "--", *names))
        ignored = set(
            git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *names)
            .decode()
            .split("\0")
        )
        bad = []
        for n in names:
            entry = base.get(n)
            expected = [[entry[0][0], entry[0][2], b"0"]] if entry else None
            if (
                staged.get(n) != expected
                or n in ignored
                or (entry and entry[0][0] not in (b"100644", b"100755"))
            ):
                bad.append(n)
        return bad

    before = {}
    modes = {}
    blocked = conflicts()
    size = 0
    for name in names:
        old = _read(root, name)
        if old is not None:
            size += len(old)
            if size > MAX_BYTES:
                raise ValueError("Too large")
        if _digest(old) != job["before"][name]:
            if (
                old is None
                or b"\0" in old
                or _digest(old.replace(b"\r\n", b"\n")) != job["before"][name]
            ):
                blocked.append(name)
                continue
            new = after[name]
            if new is not None and b"\0" not in new:
                after[name] = new.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        before[name] = old
        modes[name] = (root / name).stat().st_mode if old is not None else 0o644
    if blocked:
        return {"status": "conflict", "conflicts": sorted(set(blocked))}
    backup.mkdir(parents=True, exist_ok=False, mode=0o700)
    for i, name in enumerate(names):
        data = before[name]
        if data is not None:
            (backup / str(i)).write_bytes(data)
    (backup / "manifest.json").write_text(
        json.dumps(
            {
                "paths": names,
                "modes": modes,
                "before": {n: _digest(v) for n, v in before.items()},
                "after": {n: _digest(v) for n, v in after.items()},
            }
        ),
        encoding="utf8",
    )
    done = []
    try:
        if conflicts():
            raise ValueError("Index changed")
        for name in names:
            _replace(root, name, before[name], after[name], modes[name])
            done.append(name)
        if conflicts() or any(_read(root, n) != after[n] for n in names):
            raise ValueError("Concurrent edit")
    except (OSError, ToolError, ValueError):
        for name in reversed(done):
            _replace(root, name, after[name], before[name], modes[name])
        return {"status": "rolled_back"}
    return {"status": "applied"}


def process_one(
    engine: Engine, tenant: str, member: str, projects: Path, state: Path, recovery: Path
) -> bool:
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT r.id,r.writeback,r.workspace_snapshot,p.relative_path,
              EXISTS(SELECT 1 FROM sw.runs newer WHERE newer.session_id=r.session_id AND newer.created_at>r.created_at) AS superseded
            FROM sw.runs r JOIN sw.sessions s ON r.session_id=s.id AND r.tenant_id=s.tenant_id
            JOIN sw.local_projects p ON p.workspace_id=s.workspace_id AND p.tenant_id=s.tenant_id
            JOIN sw.workspace_grants g ON g.tenant_id=s.tenant_id AND g.member_id=r.member_id AND g.workspace_id=s.workspace_id
            WHERE r.tenant_id=:tenant AND r.member_id=:member AND s.member_id=:member AND s.deleted_at IS NULL
            AND r.status='completed' AND r.writeback->>'status'='queued' AND r.review IS NULL AND r.undo IS NULL
            AND r.mode IN ('repair','auto') AND s.isolated
            ORDER BY r.created_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED
        """),
                dict(tenant=tenant, member=member),
            )
            .mappings()
            .first()
        )
        if not row:
            return False
        rid = str(row["id"])
        conn.execute(
            text(
                """UPDATE sw.runs SET writeback=jsonb_set(writeback,'{status}','"applying"') WHERE id=:id"""
            ),
            dict(id=rid),
        )
    try:
        relative = row["relative_path"]
        if (
            not relative
            or Workspace.is_protected(relative)
            or any(
                p.startswith(".") or not p or ":" in p or chr(92) in p for p in relative.split("/")
            )
        ):
            raise ValueError("Unsupported root")
        result = (
            {"status": "superseded"}
            if row["superseded"]
            else apply(
                projects / relative,
                state / tenant / rid / "history.tar",
                row["workspace_snapshot"],
                row["writeback"],
                recovery / rid,
            )
        )
    except (ValueError, OSError, ToolError, tarfile.TarError, KeyError, TypeError):
        result = {"status": "blocked"}
    with db.scoped(engine, tenant) as conn:
        conn.execute(
            text("""UPDATE sw.runs SET writeback=(writeback-'conflicts') || CAST(:value AS jsonb)
                        WHERE id=:id AND writeback->>'status'='applying'"""),
            dict(id=rid, value=json.dumps(result)),
        )
    return True


def main() -> None:
    from stellarweaver.web.__main__ import configured_dsn
    from stellarweaver.web.app import LOCAL_TENANT
    from stellarweaver.web.settings import WebDeploymentSettings

    dep = WebDeploymentSettings.from_env()
    dsn = configured_dsn(migrate=False)
    if not dep.writeback_enabled or not dep.local_owner_id or not dsn:
        raise SystemExit("Local writeback disabled")
    engine = db.engine_for(dsn)
    tenant = str(LOCAL_TENANT)
    member = str(UUID(dep.local_owner_id))
    with db.scoped(engine, tenant) as conn:
        conn.execute(
            text("""UPDATE sw.runs SET writeback=jsonb_set(writeback,'{status}','"interrupted"')
                    WHERE member_id=:member AND writeback->>'status'='applying'"""),
            dict(member=member),
        )
    from stellarweaver.web import administration, direct
    tick = 0.0
    while True:
        if time.monotonic() >= tick:
            administration.heartbeat(engine,tenant,member,"writer",{"direct":dep.direct_enabled})
            tick=time.monotonic()+10
        if dep.direct_enabled and direct.process_one(engine,tenant,member,Path("/projects"),Path("/recovery")):
            continue
        if not process_one(
            engine, tenant, member, Path("/projects"), Path("/state"), Path("/recovery")
        ):
            time.sleep(0.3 if dep.direct_enabled else 2)


if __name__ == "__main__":
    main()
