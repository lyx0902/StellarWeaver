"""Local owner delivery. Only the independent writer opens the projects mount for writing."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.domain import JSONDict
from stellarweaver.tools.files import write_durable
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web import db
from stellarweaver.web import write_conflicts as wc
from stellarweaver.web.delivery import manifest_sha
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


PROTECTED = {
    ".github",
    ".gitmodules",
    ".gitattributes",
    ".gitignore",
    ".stellarweaverignore",
    ".vscode",
    ".idea",
    ".gitlab-ci.yml",
    "agents.md",
    "stellarweaver.toml",
}


def restricted_paths(root: Path, names: list[str]) -> dict[str, str]:
    """One Git lookup for a whole preview or batch, including tracked and new files."""
    workspace = Workspace(root)
    restricted = {}
    candidates = []
    for name in names:
        parts = Path(name).parts
        if (
            not _safe_path(name)
            or any(p.lower() in PROTECTED or p.endswith((" ", ".")) for p in parts)
            or any((root.joinpath(*parts[:i]) / ".git").exists() for i in range(1, len(parts)))
        ):
            restricted[name] = "PROTECTED_PATH"
        elif workspace.is_ignored(name):
            restricted[name] = "IGNORED_PATH"
        else:
            candidates.append(name)
    if candidates:
        ignored = git(
            root,
            "check-ignore",
            "--no-index",
            "-z",
            "--stdin",
            patch=b"".join(n.encode() + b"\0" for n in candidates),
        )
        for raw in ignored.split(b"\0"):
            if raw:
                restricted[raw.decode()] = "IGNORED_PATH"
    return restricted


def validate_paths(root: Path, names: list[str]) -> None:
    for name, reason in restricted_paths(root, names).items():
        raise wc.Conflict(reason, name)


def outstanding(engine: Engine, tenant: str, session: str, run: str) -> list[JSONDict]:
    """Only completed file operations since the last successful delivery can be carried forward."""
    with db.scoped(engine, tenant) as conn:
        rows = conn.execute(
            text("""
            SELECT report->'patches' AS patches, report->'changed_paths' AS paths,
                   writeback->>'status' AS delivery, status, mode, undo IS NOT NULL AS undo,
                writeback->>'historical' AS historical,writeback->>'checkpoint' AS checkpoint
            FROM sw.runs r WHERE session_id=:session AND id<>:run AND (
                writeback->>'status'='applied' OR undo IS NOT NULL
                OR (mode IN ('repair','auto') AND (
                    report->'changed_paths'<>'[]'::jsonb OR
                    EXISTS (SELECT 1 FROM sw.operations o WHERE o.run_id=r.id
                        AND o.tool_name IN ('create_file','edit_file','apply_patch')
                        AND o.state IN ('started','ok','unknown'))
                )))
            ORDER BY created_at DESC,id DESC LIMIT 65
        """),
            dict(session=session, run=run),
        ).mappings()
        previous: list[JSONDict] = []
        for row in rows:
            if row["delivery"] == "applied":
                if row["historical"] and row["checkpoint"] != "true":
                    raise ValueError("Partial historical delivery")
                break
            if (
                len(previous) >= 64
                or row["undo"]
                or (
                    row["mode"] in db.REPAIR_MODES
                    and (row["status"] != "completed" or row["patches"] is None)
                )
            ):
                raise ValueError("Incomplete earlier round")
            previous.append({"patches": row["patches"] or [], "changed_paths": row["paths"] or []})
        return previous[::-1]


def _edits(report: JSONDict) -> dict[str, tuple[str | None, str | None]]:
    edits: dict[str, tuple[str | None, str | None]] = {}
    for patch in report.get("patches", []):
        for file in patch.get("files") or [patch]:
            name = file["path"]
            old, new = file["before_sha256"], file["after_sha256"]
            if new is None and file.get("action") != "delete":
                raise ValueError("No explicit deletion")
            if name in edits:
                if edits[name][1] != old:
                    raise ValueError("Non-contiguous changes")
                old = edits[name][0]
            edits[name] = (old, new)
    net = {n: v for n, v in edits.items() if v[0] != v[1]}
    if set(net) != set(report["changed_paths"]):
        raise ValueError("Unattributed or excluded change")
    return net


def request_for(
    policy: str,
    baseline: dict[str, str] | None,
    report: JSONDict | None,
    snapshot: JSONDict | None,
    outcome: JSONDict,
    *,
    workspace: Path,
    previous: list[JSONDict] | None = None,
    checkout: JSONDict | None = None,
) -> JSONDict | None:
    if policy not in {"manual", "auto"} or not report or outcome["run_status"] != "completed":
        return None
    paths = report.get("changed_paths", [])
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
    try:
        if previous is None or not checkout:
            raise ValueError("Unknown delivery baseline")
        current = snapshot_hashes(workspace)
        if current is None or manifest_sha(current) != snapshot["sha256"]:
            raise ValueError("Changed during handoff")
        origin = dict(baseline)
        for earlier in reversed(previous):
            for name, (old, new) in _edits(earlier).items():
                if origin.get(name) != new:
                    raise ValueError("Earlier change unavailable")
                if old is None:
                    origin.pop(name, None)
                else:
                    origin[name] = old
        changes = _edits(report)
        for name, (old, new) in changes.items():
            if baseline.get(name) != old or current.get(name) != new:
                raise ValueError("Mismatched operation")
        paths = sorted(n for n in origin.keys() | current.keys() if origin.get(n) != current.get(n))
        if not paths:
            return {"status": "empty"}
        if len(paths) > 128 or len({n.casefold() for n in paths}) != len(paths):
            raise ValueError("Unsupported batch")
        validate_paths(workspace, paths)
        for name in paths:
            if _digest(_read(workspace, name)) != current.get(name):
                raise ValueError("Excluded file is still present")
    except wc.Conflict as exc:
        return {
            "status": "blocked",
            "reason": exc.reason,
            "conflicts": [exc.path] if exc.path else [],
        }
    except (ToolError, OSError, ValueError, KeyError, TypeError):
        return {"status": "blocked", "reason": "unproven_changes"}
    cumulative = origin != baseline
    verified = (
        report["verification"] == "passed"
        and report["verification_summary"].get("safe_to_continue") is True
        and not report["verification_summary"].get("has_unresolved_failure")
        and outcome.get("task_assessment") != "partial"
        and report["proof"]["required_checks"] > 0
        and report["proof"]["covered_checks"] == report["proof"]["required_checks"]
    )
    return {
        "status": "queued" if policy == "auto" and verified and not cumulative else "ready",
        "cumulative": cumulative,
        "source_rounds": sum(bool(item["changed_paths"]) for item in previous)
        + int(bool(report["changed_paths"])),
        "checkout": checkout,
        "base_sha256": manifest_sha(origin),
        "actions": {
            n: "delete" if n not in current else "create" if n not in origin else "modify"
            for n in paths
        },
        "after": {n: current.get(n) for n in paths},
        "policy": policy,
        "verified": verified,
        "paths": paths,
        "before": {name: origin.get(name) for name in paths},
    }


def enqueue(engine: Engine, tenant: str, member: str, run: str) -> JSONDict:
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope), 3)"), {"scope": tenant})
        eligible = conn.execute(
            text("""
            SELECT s.id FROM sw.sessions s JOIN sw.runs r ON s.id=r.session_id
            WHERE r.id=:run AND s.member_id=:member AND s.deleted_at IS NULL AND NOT s.direct_edit
              AND r.writeback ? 'actions' AND NOT (r.writeback ? 'historical') AND NOT EXISTS (
                SELECT 1 FROM sw.runs newer WHERE newer.session_id=s.id AND newer.created_at>r.created_at)
            FOR UPDATE OF s
        """),
            dict(run=run, member=member),
        ).scalar()
        if not eligible:
            raise HTTPException(409, "会话已删除、已存在新轮次或缺少安全写回清单。")
        value = conn.execute(
            text("""
            UPDATE sw.runs SET writeback=jsonb_set(writeback-'detail'-'conflicts'-'reason','{status}','"queued"') || jsonb_build_object('confirmed',true)
            WHERE id=:run AND member_id=:member AND status='completed'
              AND writeback->>'status' IN ('ready','conflict')
              AND NOT EXISTS (SELECT 1 FROM sw.sessions a JOIN sw.sessions b ON b.workspace_id=a.workspace_id
                JOIN sw.runs busy ON busy.session_id=b.id WHERE a.id=sw.runs.session_id AND b.direct_edit AND busy.status='active')
            RETURNING writeback-'before'-'after'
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


def identity(path: Path) -> tuple[int, ...]:
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise ValueError("Not a regular unlinked file")
    return (
        meta.st_dev,
        meta.st_ino,
        meta.st_size,
        meta.st_mode,
        meta.st_mtime_ns,
        meta.st_ctime_ns,
    )


@dataclass
class Publication:
    guard: dict[Path, tuple[int, ...] | None]
    names: list[str]
    changed: bool = False
    published: tuple[int, ...] | None = None

    def check(self, root: Path) -> None:
        from stellarweaver.web.direct import _guard

        if _guard(root, self.names) != self.guard:
            raise wc.Conflict("GIT_STATE_CHANGED")


def _replace(
    root: Path,
    name: str,
    old: bytes | None,
    new: bytes | None,
    mode: int,
    expected: tuple[int, ...] | None = None,
    publication: Publication | None = None,
) -> None:
    path = root / name
    if old is not None and expected is None:
        expected = identity(path)

    def check() -> None:
        if publication:
            publication.check(root)
        actual = _read(root, name)
        if actual != old:
            raise wc.Conflict(wc.changed(_digest(old), _digest(actual)), name)
        if expected is not None:
            current = identity(path)
            if current != expected:
                raise wc.Conflict(
                    "FILE_MODE_CHANGED" if current[3] != expected[3] else "FILE_IDENTITY_CHANGED",
                    name,
                )

    check()
    if new is None:
        path.unlink()
        if publication:
            publication.changed = True
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(new)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode & 0o777)
        staged = identity(Path(tmp))
        check()
        if old is None:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
        if publication:
            publication.changed = True
    finally:
        Path(tmp).unlink(missing_ok=True)
    if publication:
        published = identity(path)
        # link/rename may change ctime. Never adopt the identity of an IDE replacement.
        if published[:5] != staged[:5]:
            raise wc.Conflict("FILE_IDENTITY_CHANGED", name)
        publication.published = published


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
    validate_paths(root, names)
    actions = job["actions"]
    if set(actions) != set(names) or set(job["after"]) != set(names):
        raise ValueError("Incomplete plan")
    automatic = job["policy"] == "auto" and not job.get("confirmed")
    if automatic and (not job["verified"] or job["cumulative"]):
        raise ValueError("Missing explicit review")
    executables = set()
    after: dict[str, bytes | None] = {}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != receipt["archive_sha256"]:
            raise ValueError("Archive changed")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as tar:
            for item in tar:
                if item.mode & stat.S_IXUSR:
                    executables.add(item.name)
                if item.name in actions:
                    if not item.isfile() or item.size > MAX_BYTES:
                        raise ValueError("Non-file")
                    body = tar.extractfile(item)
                    if body is None:
                        raise ValueError("Missing member")
                    if item.name in after:
                        raise ValueError("Duplicate archive path")
                    after[item.name] = body.read()
    for n in names:
        if actions[n] == "delete" and n not in after and job["before"][n] is not None:
            after[n] = None
        elif actions[n] != ("create" if job["before"][n] is None else "modify") or n not in after:
            raise ValueError("Unconfirmed archive deletion")
        if _digest(after[n]) != job["after"][n]:
            raise ValueError("Archive and operations disagree")

    plan = {n: (job["before"][n], job["after"][n]) for n in names}
    causes: dict[str, str] = {}

    def conflicts() -> list[str]:
        validate_paths(root, names)
        from stellarweaver.web.direct import checkout as project_state

        current = project_state(root)
        if not job.get("checkout") or current != job["checkout"]:
            causes["HEAD"] = wc.git_reason(job.get("checkout") or {}, current)
            return ["HEAD"]
        if git(root, "rev-parse", "HEAD").decode().strip() != receipt["base_commit"]:
            causes["HEAD"] = "GIT_HEAD_CHANGED"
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
                causes[n] = "IGNORED_PATH" if n in ignored else "GIT_TARGET_STAGED"
                bad.append(n)
        return bad

    before = {}
    modes = {}
    identities = {}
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
                causes.setdefault(name, wc.changed(job["before"][name], _digest(old)))
                blocked.append(name)
                continue
            new = after[name]
            if new is not None and b"\0" not in new:
                after[name] = new.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        before[name] = old
        identities[name] = identity(root / name) if old is not None else None
        modes[name] = (root / name).stat().st_mode if old is not None else 0o644
    if blocked:
        return {
            "status": "conflict",
            "conflicts": sorted(set(blocked)),
            "detail": wc.evidence("preflight", causes[blocked[0]], plan, backup, root, blocked[0]),
        }

    def modes_match() -> bool:
        try:
            actual = {n for n, path in snapshot_paths(root) if path.stat().st_mode & stat.S_IXUSR}
            return actual - {n for n in names if actions[n] == "delete"} == executables
        except (OSError, ValueError, ToolError):
            return False

    if automatic and (
        manifest_sha(snapshot_hashes(root)) != job["base_sha256"] or not modes_match()
    ):
        return {"status": "ready", "reason": "different_baseline", "verified": False}
    from stellarweaver.web.administration import progress

    progress("writeback", 0, len(names))
    backup.mkdir(parents=True, exist_ok=False, mode=0o700)
    for i, name in enumerate(names):
        data = before[name]
        if data is not None:
            write_durable(backup / str(i), data)
    write_durable(
        backup / "manifest.json",
        json.dumps(
            {
                "paths": names,
                "modes": modes,
                "before": {n: _digest(v) for n, v in before.items()},
                "after": {n: _digest(v) for n, v in after.items()},
            }
        ).encode(),
    )
    done: dict[str, tuple[int, ...] | None] = {}
    from stellarweaver.web.direct import _guard

    guard = _guard(root, names)
    uncertain: str | None = None
    publication = Publication(guard, names)
    try:
        if conflicts() or (
            automatic
            and (manifest_sha(snapshot_hashes(root)) != job["base_sha256"] or not modes_match())
        ):
            raise wc.Conflict(causes.get("HEAD", "GIT_STATE_CHANGED"))
        for name in names:
            publication = Publication(guard, names)
            uncertain = name
            _replace(
                root, name, before[name], after[name], modes[name], identities[name], publication
            )
            done[name] = publication.published
            uncertain = None
            progress("writeback", len(done), len(names))
        if (
            conflicts()
            or any(
                _read(root, n) != after[n] or (done[n] and identity(root / n) != done[n])
                for n in names
            )
            or (
                automatic
                and (manifest_sha(snapshot_hashes(root)) != receipt["sha256"] or not modes_match())
            )
        ):
            raise wc.Conflict(causes.get("HEAD", "POST_WRITE_CONFLICT"))
        publication.check(root)
    except (OSError, ToolError, ValueError, RuntimeError) as exc:
        # Never use the identity of a newer editor save as authorization to undo it.
        unresolved = [uncertain] if uncertain is not None and publication.changed else []
        for name in reversed(done):
            try:
                _replace(
                    root,
                    name,
                    after[name],
                    before[name],
                    modes[name],
                    done[name],
                    Publication(guard, names),
                )
            except (ValueError, OSError, ToolError, RuntimeError):
                unresolved.append(name)
        states = {
            n: "unknown" if n in unresolved else "rolled_back" if n in done else "not_written"
            for n in names
        }
        detail = wc.evidence(
            "applying", wc.reason_for(exc), plan, backup, root, getattr(exc, "path", None), states
        )
        if unresolved:
            return {"status": "interrupted", "conflicts": unresolved, "detail": detail}
        return {"status": "rolled_back", "detail": detail}
    if job.get("historical"):
        return {
            "status": "applied",
            "checkpoint": manifest_sha(snapshot_hashes(root)) == receipt["sha256"],
        }
    return {"status": "applied"}


def process_one(
    engine: Engine, tenant: str, member: str, projects: Path, state: Path, recovery: Path
) -> bool:
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT r.id,r.writeback,h.workspace_snapshot,p.relative_path
            FROM sw.runs r JOIN sw.sessions s ON r.session_id=s.id AND r.tenant_id=s.tenant_id
            JOIN sw.runs h ON h.session_id=s.id AND h.tenant_id=s.tenant_id
              AND h.id=COALESCE((r.writeback->>'source_run')::uuid,r.id)
            JOIN sw.local_projects p ON p.workspace_id=s.workspace_id AND p.tenant_id=s.tenant_id
            JOIN sw.workspace_grants g ON g.tenant_id=s.tenant_id AND g.member_id=r.member_id AND g.workspace_id=s.workspace_id
            WHERE r.tenant_id=:tenant AND r.member_id=:member AND s.member_id=:member AND s.deleted_at IS NULL
            AND r.writeback->>'status'='queued' AND r.review IS NULL AND r.undo IS NULL
            AND s.isolated AND NOT s.direct_edit AND r.status<>'active'
            AND ((r.status='completed' AND r.mode IN ('repair','auto'))
                OR (r.writeback->>'historical'='true' AND h.status='completed'
                    AND h.member_id=r.member_id AND h.workspace_snapshot IS NOT NULL))
            ORDER BY r.created_at LIMIT 1 FOR UPDATE OF s,r SKIP LOCKED
        """),
                dict(tenant=tenant, member=member),
            )
            .mappings()
            .first()
        )
        if not row:
            return False
        rid = str(row["id"])
        # Recheck after obtaining the session lock against a concurrent continuation.
        superseded = conn.execute(
            text("""SELECT EXISTS(SELECT 1 FROM sw.runs a JOIN sw.runs b ON a.session_id=b.session_id
             WHERE a.id=:rid AND (b.created_at,b.id)>(a.created_at,a.id))"""),
            dict(rid=rid),
        ).scalar()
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
        job = row["writeback"]
        source = str(UUID(job.get("source_run", rid)))
        recovery_id = str(UUID(job.get("recovery_id", rid)))
        if job.get("historical") and (
            not job.get("confirmed")
            or job.get("archive") != row["workspace_snapshot"]["archive_sha256"]
        ):
            raise ValueError("Historical source changed")
        result = (
            {"status": "superseded"}
            if superseded
            else apply(
                projects / relative,
                state / tenant / source / "history.tar",
                row["workspace_snapshot"],
                row["writeback"],
                recovery / recovery_id,
            )
        )
    except (
        ValueError,
        OSError,
        ToolError,
        tarfile.TarError,
        KeyError,
        TypeError,
        RuntimeError,
    ) as exc:
        result = {"status": "blocked", "reason": wc.reason_for(exc)}
    with db.scoped(engine, tenant) as conn:
        conn.execute(
            text("""UPDATE sw.runs SET writeback=(writeback-'conflicts'-'detail'-'reason') || CAST(:value AS jsonb)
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

        direct.recover_writer(conn, member, Path("/recovery"))
    administration.start_writer_health(
        engine, tenant, member, dep.direct_enabled, Path("/recovery")
    )
    while True:
        administration.progress("idle")
        if dep.direct_enabled and direct.process_one(
            engine, tenant, member, Path("/projects"), Path("/recovery")
        ):
            continue
        if not process_one(
            engine, tenant, member, Path("/projects"), Path("/state"), Path("/recovery")
        ):
            time.sleep(0.3 if dep.direct_enabled else 2)


if __name__ == "__main__":
    main()
