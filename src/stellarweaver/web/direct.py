"""Local-only direct editing. Worker plans on a read-only mount, writer replays file intents."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from stellarweaver.domain import JSONDict
from stellarweaver.tools.files import (
    CreateFileArgs,
    MultiEditFileArgs,
    prepare_create_file,
    prepare_edit_file,
    write_durable,
)
from stellarweaver.tools.registry import PreparedTool, RegisteredTool, ToolContext, ToolRegistry
from stellarweaver.tools.staging import StagePatchArgs, prepare_apply_patch
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web import db, writeback
from stellarweaver.web import write_conflicts as wc
from stellarweaver.web.isolation import git
from stellarweaver.web.review import _entries

if TYPE_CHECKING:
    from stellarweaver.web.journal import PgJournal

WRITES = {"create_file", "edit_file", "apply_patch"}


_BUSY = (
    "index.lock",
    "HEAD.lock",
    "MERGE_HEAD",
    "rebase-apply",
    "rebase-merge",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
)


def _guard(root: Path, names: list[str]) -> dict[Path, tuple[int, ...] | None]:
    """Fence Git and ignore changes during publish without running Git under database locks."""
    meta = root / ".git"
    if root.resolve() != root or meta.resolve() != meta or any((meta / n).exists() for n in _BUSY):
        raise ValueError("Checkout changed")
    paths = {
        meta / "index",
        meta / "HEAD",
        meta / "packed-refs",
        meta / "info" / "exclude",
        meta / "config",
        root / ".stellarweaverignore",
    }
    ref = (meta / "HEAD").read_text(encoding="utf8").strip()
    if not ref.startswith("ref: refs/heads/"):
        raise ValueError("Checkout changed")
    branch = meta / ref.removeprefix("ref: ")
    if not branch.is_relative_to(meta) or ".." in branch.parts or branch.resolve() != branch:
        raise ValueError("Checkout changed")
    paths.add(branch)
    for name in names:
        for directory in Path(name).parents:
            parent = root / directory
            if parent != root and ((parent / ".git").exists() or parent.resolve() != parent):
                raise ValueError("Checkout changed")
            paths.add(parent / ".gitignore")
    return {path: writeback.identity(path) if path.exists() else None for path in paths}


def checkout(root: Path) -> JSONDict:
    metadata = root / ".git"
    if (
        not metadata.is_dir()
        or metadata.resolve() != metadata
        or root.resolve() != root
        or any((metadata / p).exists() for p in _BUSY)
    ):
        return {}
    info = writeback.info(root)
    return info if info and info["branch"] != "HEAD" else {}


def authorized(engine: Engine, tenant: str, member: str, workspace: str, grant: int | None) -> bool:
    with db.scoped(engine, tenant) as conn:
        return bool(
            conn.execute(
                text("""
            SELECT 1 FROM sw.memberships m JOIN sw.workspace_grants g
              ON m.id=g.member_id AND m.tenant_id=g.tenant_id
            WHERE m.id=:member AND g.workspace_id=:workspace AND m.role='admin'
              AND m.web_projects->(g.workspace_id::text)->>'_direct_revision'=:grant
              AND m.web_projects->(g.workspace_id::text)->>'delivery'='direct'
        """),
                dict(member=member, workspace=workspace, grant=str(grant)),
            ).scalar()
        )


def targets(intent: JSONDict) -> dict[str, tuple[str | None, str | None]]:
    items = intent.get("files") or [intent]
    result = {entry["path"]: (entry["before_sha256"], entry["after_sha256"]) for entry in items}
    if len({n.casefold() for n in result}) != len(items):
        raise ValueError("Ambiguous paths")
    return result


def install(registry: ToolRegistry, journal: PgJournal, base: JSONDict) -> None:
    """Replace only execution; retain native preview, approval, hooks and rechecks."""
    baseline = journal.delivery.baseline if journal.delivery else None
    expected = dict(baseline or {})

    def wrap(tool: RegisteredTool) -> RegisteredTool:
        async def prepare(args: Any, ctx: ToolContext) -> PreparedTool:
            prepared = await tool.prepare(args, ctx)

            async def execute() -> JSONDict:
                changes = targets(prepared.invocation)
                error = "DIRECT_CONFLICT"
                if (
                    not journal.direct_conflict
                    and baseline is not None
                    and journal.claim
                    and all(expected.get(n) == before for n, (before, _) in changes.items())
                ):
                    from stellarweaver.web import direct_diagnostics

                    originals = await asyncio.to_thread(direct_diagnostics.capture, ctx, changes)
                    params = dict(run=journal.run_id, op=ctx.operation_id)
                    with journal.execution_scope() as conn:
                        conn.execute(
                            text("""
                            UPDATE sw.operations SET direct_request=CAST(:payload AS jsonb)
                            WHERE run_id=:run AND id=:op AND state='started' AND direct_request IS NULL
                            RETURNING id
                        """),
                            {
                                **params,
                                "payload": json.dumps(
                                    dict(
                                        status="pending",
                                        requested=time.time(),
                                        checkout=base,
                                        attempt=journal.claim[1],
                                        syntax=ctx.post_edit_syntax_hook,
                                    )
                                ),
                            },
                        ).scalar_one()
                    deadline = time.monotonic() + 30
                    final_deadline = deadline + 90
                    while True:
                        await asyncio.sleep(0.12)
                        with db.scoped(journal.engine, journal.tenant) as conn:
                            reply = conn.execute(
                                text(
                                    "SELECT direct_request FROM sw.operations WHERE run_id=:run AND id=:op"
                                ),
                                params,
                            ).scalar_one()
                        if reply["status"] == "done":
                            expected.update(
                                {n: after for n, (_, after) in changes.items() if after is not None}
                            )
                            for n, (_, after) in changes.items():
                                if after is None:
                                    expected.pop(n, None)
                            result = dict(reply["result"])
                            return await direct_diagnostics.report(ctx, changes, originals, result)
                        if reply["status"] not in {"pending", "claimed", "applying"}:
                            error = reply["status"]
                            break
                        if time.monotonic() > deadline:
                            # Cancel only before the commit fence. An applying writer may already
                            # have changed files and must be reconciled, never retried blindly.
                            if reply["status"] != "applying" and expire(
                                journal.engine, journal.tenant, params
                            ):
                                error = "DIRECT_WRITER_TIMEOUT"
                                break
                            if time.monotonic() > final_deadline:
                                error = "DIRECT_RECHECK_REQUIRED"
                                break
                if not journal.direct_conflict and baseline is not None and journal.claim:
                    mismatch = next(
                        (n for n, (old, _) in changes.items() if expected.get(n) != old), None
                    )
                    if mismatch:
                        files = [
                            dict(
                                path=n,
                                state="not_written",
                                expected=expected.get(n),
                                actual=old,
                                after=new,
                            )
                            for n, (old, new) in changes.items()
                        ]
                        detail = dict(
                            write_state="not_written",
                            phase="preflight",
                            path=mismatch,
                            reason=wc.changed(expected.get(mismatch), changes[mismatch][0]),
                            files=files,
                        )
                        with journal.execution_scope() as conn:
                            conn.execute(
                                text("""
                               UPDATE sw.operations SET direct_request=CAST(:payload AS jsonb)
                               WHERE run_id=:run AND id=:op AND state='started' AND direct_request IS NULL
                            """),
                                dict(
                                    run=journal.run_id,
                                    op=ctx.operation_id,
                                    payload=json.dumps(
                                        dict(status="DIRECT_CONFLICT", diagnostic=detail)
                                    ),
                                ),
                            )
                journal.direct_conflict = journal.direct_conflict or error
                raise ToolError(
                    journal.direct_conflict,
                    "Direct writes stopped. Check local files, Git state, permissions and recovery copies before a new run.",
                    {"paths": list(changes)},
                )

            return replace(prepared, execute=execute)

        return replace(tool, prepare=prepare)

    for name in WRITES.intersection(registry._tools):
        registry._tools[name] = wrap(registry._tools[name])


def validate(
    root: Path,
    base: JSONDict,
    changes: dict[str, tuple[str | None, str | None]],
    *,
    post: bool = False,
) -> None:
    current = checkout(root)
    if not base or current != base:
        raise wc.Conflict(wc.git_reason(base, current))
    names = list(changes)
    writeback.validate_paths(root, names)
    for name, (before, _) in changes.items():
        actual = writeback._digest(writeback._read(root, name))
        if actual != before:
            raise wc.Conflict("POST_WRITE_CONFLICT" if post else wc.changed(before, actual), name)
    staged = _entries(git(root, "ls-files", "--stage", "-z", "--", *names))
    tree = _entries(git(root, "ls-tree", "-r", "-z", "HEAD", "--", *names))
    ignored = git(
        root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *names
    )
    if ignored or set(staged) - set(names) or set(tree) - set(names):
        raise ValueError("Ignored or ambiguous target")
    for n, (before, _) in changes.items():
        e = tree.get(n)
        if staged.get(n) != ([[e[0][0], e[0][2], b"0"]] if e else None) or (
            e and (e[0][0] not in (b"100644", b"100755") or (not post and before is None))
        ):
            raise wc.Conflict("GIT_TARGET_STAGED", n)


def expire(engine: Engine, tenant: str, params: JSONDict) -> bool:
    with db.scoped(engine, tenant) as conn:
        return bool(
            conn.execute(
                text("""
            UPDATE sw.operations SET direct_request=jsonb_build_object('status','DIRECT_WRITER_TIMEOUT')
            WHERE (run_id,id) IN (SELECT run_id,id FROM sw.operations WHERE run_id=:run AND id=:op
              AND direct_request->>'status' IN ('pending','claimed') FOR UPDATE SKIP LOCKED)
            RETURNING id
        """),
                params,
            ).scalar()
        )


def _stage(
    root: Path,
    scratch: Path,
    changes: dict[str, tuple[str | None, str | None]],
    patch: bool,
    base: JSONDict,
) -> tuple[JSONDict, JSONDict]:
    originals: JSONDict = {}
    identities: JSONDict = {}
    if patch:
        git(scratch, "init", "--quiet", "--template=")
        # Patch preparation reads the HEAD identifier only. No project Git config or objects.
        (scratch / ".git" / "HEAD").write_text(base["head"] + "\n", encoding="ascii")
    for name, (before, _) in changes.items():
        identities[name] = writeback.identity(root / name) if before is not None else None
        old = writeback._read(root, name)
        if writeback._digest(old) != before:
            raise ValueError("Changed during staging")
        originals[name] = old
        if old is not None:
            target = scratch / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(old)
            target.chmod(identities[name][3] & 0o777)
    return originals, identities


async def replay(
    root: Path,
    backup: Path,
    intent: JSONDict,
    request: JSONDict,
    fence: Callable[[], AbstractContextManager[None]] = nullcontext,
    states: dict[str, str] | None = None,
) -> JSONDict:
    """Only publish bytes produced by the approved tool in a disposable staging directory."""
    changes = targets(intent)
    validate(root, request["checkout"], changes)
    with TemporaryDirectory(prefix="sw-direct-") as directory:
        scratch = await asyncio.to_thread(Path(directory).resolve)
        originals, identities = await asyncio.to_thread(
            _stage, root, scratch, changes, intent["tool"] == "apply_patch", request["checkout"]
        )
        ctx = ToolContext(
            Workspace(scratch),
            backup,
            operation_id=str(UUID(intent["operation_id"])),
            post_edit_syntax_hook=request["syntax"],
        )
        result = await _prepare(ctx, backup, intent, request, changes)
        after = {name: writeback._read(scratch, name) for name in changes}
        if any(writeback._digest(after[n]) != changes[n][1] for n in changes):
            raise ValueError("Unexpected staged result")
        guard = _guard(root, list(changes))
        validate(root, request["checkout"], changes)
        done: dict[str, tuple[int, ...] | None] = {}
        if states is None:
            states = {}
        states.update(dict.fromkeys(changes, "not_written"))
        from stellarweaver.web.administration import progress

        progress("direct", 0, len(changes))
        with fence():
            try:
                for name in changes:
                    if _guard(root, list(changes)) != guard:
                        raise ValueError("Checkout changed while waiting to publish")
                    mode = identities[name][3] if identities[name] else 0o644
                    states[name] = "unknown"
                    publication = writeback.Publication(guard, list(changes))
                    writeback._replace(
                        root, name, originals[name], after[name], mode, identities[name], publication
                    )
                    states[name] = "written_unconfirmed"
                    progress("direct", len(done) + 1, len(changes))
                    done[name] = publication.published
                write_durable(backup / "published.json", json.dumps(list(done)).encode())
            except (OSError, ValueError):
                for name in reversed(done):
                    try:
                        if _guard(root, list(changes)) != guard:
                            break
                        writeback._replace(
                            root,
                            name,
                            after[name],
                            originals[name],
                            identities[name][3] if identities[name] else 0o644,
                            done[name],
                            writeback.Publication(guard, list(changes)),
                        )
                        states[name] = "rolled_back"
                    except (ValueError, OSError):
                        # Preserve concurrent edits and the recovery copy for manual reconciliation.
                        continue
                raise
        validate(
            root,
            request["checkout"],
            {n: (pair[1], pair[1]) for n, pair in changes.items()},
            post=True,
        )
        if any(meta and writeback.identity(root / name) != meta for name, meta in done.items()):
            raise ValueError("Published file replaced")
        write_durable(backup / "verified.json", json.dumps(list(done)).encode())
        return result


async def _prepare(
    ctx: ToolContext,
    backup: Path,
    intent: JSONDict,
    request: JSONDict,
    changes: dict[str, tuple[str | None, str | None]],
) -> JSONDict:
    root = ctx.workspace.root
    raw = intent["arguments_json"]
    match intent["tool"]:
        case "create_file":
            prepared = await prepare_create_file(CreateFileArgs.model_validate_json(raw), ctx)
        case "edit_file":
            prepared = await prepare_edit_file(MultiEditFileArgs.model_validate_json(raw), ctx)
        case "apply_patch":
            prepared = await prepare_apply_patch(StagePatchArgs.model_validate_json(raw), ctx)
        case _:
            raise ValueError("Not an approved file operation")
    if targets(prepared.invocation) != changes:
        raise ValueError("Intent mismatch")
    # Exclusive directory acts as a crash fence. Native tools durably back up all originals.
    await asyncio.to_thread(backup.mkdir, parents=True, exist_ok=False)
    manifest = {
        "checkout": request["checkout"],
        "tool": intent["tool"],
        "paths": changes,
        "time": time.time(),
        "modes": {
            name: (root / name).stat().st_mode & 0o777
            for name, (before, _) in changes.items()
            if before is not None
        },
    }
    write_durable(backup / "manifest.json", json.dumps(manifest).encode())
    result = await prepared.execute()
    if any(
        writeback._digest(writeback._read(root, n)) != after for n, (_, after) in changes.items()
    ):
        raise ValueError("Changed after write")
    data = result["data"]
    for item in [data, *data.get("files", [])]:
        item.pop("before_artifact_id", None)
        item.pop("diff_artifact_id", None)
    return {"content": result["content"], "data": {**data, "direct_edit": True}, "artifact_ids": []}


def _save(conn: Connection, params: JSONDict, state: str, next_state: str, **values: Any) -> bool:
    return bool(
        conn.execute(
            text("""
        UPDATE sw.operations SET direct_request=direct_request || CAST(:reply AS jsonb)
        WHERE run_id=:run AND id=:op AND direct_request->>'status'=:state RETURNING id
    """),
            {**params, "state": state, "reply": json.dumps(dict(status=next_state, **values))},
        ).scalar()
    )


@contextmanager
def _publish(
    engine: Engine, tenant: str, member: str, params: JSONDict, relative: str
) -> Iterator[None]:
    # Commit the fence before the first filesystem mutation. Worker timeouts can no
    # longer turn this operation into "not executed", even if the writer crashes.
    with db.scoped(engine, tenant) as conn:
        if not _save(conn, params, "claimed", "applying"):
            raise ValueError("Claim withdrawn")
    with db.scoped(engine, tenant) as conn:
        active = conn.execute(
            text("""
            SELECT o.id FROM sw.operations o JOIN sw.runs r ON r.id=o.run_id
            JOIN sw.sessions s ON r.session_id=s.id JOIN sw.run_jobs j ON j.run_id=r.id
            JOIN sw.local_projects p ON p.workspace_id=s.workspace_id
            JOIN sw.workspace_grants g ON g.workspace_id=s.workspace_id AND g.member_id=r.member_id
            JOIN sw.memberships m ON m.id=r.member_id AND m.tenant_id=r.tenant_id
            WHERE r.tenant_id=:tenant AND r.member_id=:member AND s.member_id=:member
              AND o.run_id=:run AND o.id=:op AND o.state='started'
              AND o.direct_request->>'status'='applying' AND o.decision->>'decision'='allow'
              AND j.attempt::text=o.direct_request->>'attempt' AND j.state='running'
              AND r.status='active' AND NOT r.cancel_requested AND s.direct_edit
              AND s.deleted_at IS NULL AND s.archived_at IS NULL AND p.relative_path=:relative
              AND m.role='admin' AND m.web_projects->(s.workspace_id::text)->>'delivery'='direct'
              AND m.web_projects->(s.workspace_id::text)->>'_direct_revision'=r.web_snapshot->>'direct_grant'
            FOR UPDATE OF r,o,m,g,p
        """),
            {**params, "tenant": tenant, "member": member, "relative": relative},
        ).scalar()
        if not active:
            raise ValueError("Authorization withdrawn")
        yield


def process_one(engine: Engine, tenant: str, member: str, projects: Path, recovery: Path) -> bool:
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT o.intent,o.id,o.run_id,o.direct_request,p.relative_path,
              m.web_projects->(s.workspace_id::text)->>'delivery' AS policy,
              (m.role='admin' AND m.web_projects->(s.workspace_id::text)->>'_direct_revision'=r.web_snapshot->>'direct_grant') AS current_grant,
              r.web_snapshot->'checkout' AS checkout,j.attempt
            FROM sw.operations o JOIN sw.runs r ON r.id=o.run_id
            JOIN sw.sessions s ON r.session_id=s.id JOIN sw.run_jobs j ON j.run_id=r.id
            JOIN sw.local_projects p ON p.workspace_id=s.workspace_id
            JOIN sw.workspace_grants g ON g.workspace_id=s.workspace_id AND g.member_id=r.member_id
            JOIN sw.memberships m ON m.id=r.member_id AND m.tenant_id=r.tenant_id
            WHERE r.tenant_id=:tenant AND r.member_id=:member AND s.member_id=:member
              AND s.direct_edit AND s.isolated AND s.deleted_at IS NULL AND s.archived_at IS NULL
              AND r.status='active' AND NOT r.cancel_requested AND j.state='running'
              AND r.mode IN ('repair','auto') AND r.review IS NULL AND r.undo IS NULL AND r.fork IS NULL
              AND r.web_snapshot->>'delivery'='direct' AND o.state='started'
              AND o.direct_request->>'status'='pending' AND o.decision->>'decision'='allow'
              AND o.intent->>'tool'=o.tool_name AND o.intent->>'operation_id'=o.id::text
              AND o.tool_name IN ('edit_file','create_file','apply_patch')
            LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """),
                dict(tenant=tenant, member=member),
            )
            .mappings()
            .first()
        )
        if not row:
            return False
        params = dict(run=row["run_id"], op=row["id"])
        if not _save(conn, params, "pending", "claimed"):
            return False
    req = row["direct_request"]
    backup = recovery / "direct" / str(UUID(str(row["run_id"]))) / str(UUID(str(row["id"])))
    states: dict[str, str] = {}
    root = None
    changes: dict[str, tuple[str | None, str | None]] = {}
    try:
        from stellarweaver.web.administration import progress

        changes = targets(row["intent"])
        progress("preparing", 0, len(changes))
        relative = row["relative_path"]
        if row["policy"] != "direct":
            raise wc.Conflict("DIRECT_REVOKED")
        if (
            not row["current_grant"]
            or row["checkout"] != req["checkout"]
            or row["attempt"] != req["attempt"]
            or not 0 <= time.time() - req["requested"] < 25
            or not relative
            or Workspace.is_protected(relative)
            or any(
                not p or p.startswith(".") or ":" in p or chr(92) in p for p in relative.split("/")
            )
        ):
            raise ValueError("Stale authorization")
        root = projects / relative
        result = asyncio.run(
            replay(
                projects / relative,
                backup,
                row["intent"],
                req,
                lambda: _publish(engine, tenant, member, params, relative),
                states,
            )
        )
    except (ValueError, ToolError, OSError, KeyError, TypeError, RuntimeError) as exc:
        reason = wc.reason_for(exc)
        detail = wc.evidence(
            "applying" if states else "claimed",
            reason,
            changes,
            backup,
            root,
            getattr(exc, "path", None),
            states,
        )
        with db.scoped(engine, tenant) as conn:
            if not _save(conn, params, "claimed", "DIRECT_CONFLICT", diagnostic=detail):
                _save(conn, params, "applying", "DIRECT_RECHECK_REQUIRED", diagnostic=detail)
    else:
        with db.scoped(engine, tenant) as conn:
            _save(conn, params, "applying", "done", result=result)
    return True


def recovery_root(conn: Connection, run: str) -> Path | None:
    """Resolve the local owner project under the current read-only deployment mount."""
    from stellarweaver.web.settings import WebDeploymentSettings

    dep = WebDeploymentSettings.from_env()
    if not dep.projects_root or not dep.local_owner_id:
        return None
    relative = conn.execute(
        text("""
        SELECT p.relative_path FROM sw.runs r JOIN sw.sessions s ON s.id=r.session_id
        JOIN sw.local_projects p ON p.workspace_id=s.workspace_id AND p.tenant_id=s.tenant_id
        JOIN sw.workspace_grants g ON g.member_id=r.member_id AND g.workspace_id=s.workspace_id
        WHERE r.id=:run AND s.direct_edit AND r.member_id=:owner AND s.member_id=:owner
    """),
        dict(run=run, owner=dep.local_owner_id),
    ).scalar()
    if (
        not relative
        or Workspace.is_protected(relative)
        or any(not p or p.startswith(".") or ":" in p or chr(92) in p for p in relative.split("/"))
    ):
        return None
    root = Path(dep.projects_root) / relative
    try:
        return root if root.is_dir() and root.resolve() == root else None
    except (OSError, RuntimeError):
        return None


def observe(root: Path | None, intent: JSONDict, request: JSONDict | None) -> JSONDict:
    """Read evidence only. A matching file alone cannot confirm an interrupted publication."""
    req = request or {}
    phase = req.get("status", "not_requested")
    result: JSONDict = {
        "writer_state": phase,
        "recovery_classification": "unknown",
        "requires_attention": True,
    }
    if phase in {"pending", "claimed", "not_requested", "DIRECT_WRITER_TIMEOUT", "DIRECT_CONFLICT"}:
        return {
            **result,
            "recovery_classification": "not_entered_execution",
            "requires_attention": False,
        }
    if not root:
        return result
    try:
        changes = targets(intent)
        actual = {n: writeback._digest(writeback._read(root, n)) for n in changes}
        result["files_observed"] = [
            {
                "path": n,
                "actual_sha256": actual[n],
                "state": "after" if actual[n] == new else "before" if actual[n] == old else "other",
            }
            for n, (old, new) in changes.items()
        ]
        if checkout(root) != req.get("checkout"):
            result["recovery_classification"] = "conflict"
        elif all(actual[n] == new for n, (_, new) in changes.items()):
            if phase == "done" or req.get("recovery_marker") == "verified":
                result.update(
                    recovery_classification="matches_expected_result", requires_attention=False
                )
        elif phase == "done" or not all(actual[n] == old for n, (old, _) in changes.items()):
            result["recovery_classification"] = "conflict"
    except (ValueError, OSError, ToolError, KeyError, TypeError, RuntimeError):
        pass
    return result


def recover_writer(conn: Connection, member: str, recovery: Path) -> None:
    rows = (
        conn.execute(
            text("""
        SELECT run_id,id,direct_request->>'status' AS phase FROM sw.operations
        WHERE direct_request->>'status' IN ('claimed','applying')
          AND run_id IN (SELECT id FROM sw.runs WHERE member_id=:member) FOR UPDATE
    """),
            dict(member=member),
        )
        .mappings()
        .all()
    )
    for row in rows:
        backup = recovery / "direct" / str(UUID(str(row["run_id"]))) / str(UUID(str(row["id"])))
        marker = next(
            (
                k
                for k in ("verified", "published", "manifest")
                if (backup / (k + ".json")).is_file()
            ),
            "none",
        )
        _save(
            conn,
            dict(run=row["run_id"], op=row["id"]),
            row["phase"],
            "DIRECT_CONFLICT" if row["phase"] == "claimed" else "DIRECT_RECHECK_REQUIRED",
            recovery_marker=marker,
        )
