"""Local-only direct editing. Worker plans on a read-only mount, writer replays file intents."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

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
from stellarweaver.web.isolation import git
from stellarweaver.web.review import _entries
from stellarweaver.web.snapshots import _safe_path

if TYPE_CHECKING:
    from stellarweaver.web.journal import PgJournal

WRITES = {"create_file", "edit_file", "apply_patch"}


def checkout(root: Path) -> JSONDict:
    metadata = root / ".git"
    if (
        not metadata.is_dir()
        or metadata.resolve() != metadata
        or root.resolve() != root
        or any(
            (metadata / p).exists()
            for p in (
                "index.lock",
                "MERGE_HEAD",
                "rebase-apply",
                "rebase-merge",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
            )
        )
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
                            return dict(reply["result"])
                        if reply["status"] != "pending":
                            error = reply["status"]
                            break
                        if time.monotonic() > deadline:
                            error = "DIRECT_WRITER_TIMEOUT"
                            break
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


def validate(root: Path, base: JSONDict, changes: dict[str, tuple[str | None, str | None]]) -> None:
    if not base or checkout(root) != base:
        raise ValueError("Checkout changed")
    workspace = Workspace(root)
    for name, (before, _) in changes.items():
        if not _safe_path(name):
            raise ValueError("Unsafe path")
        parts = Path(name).parts
        if (
            any(
                p.lower()
                in {
                    ".github",
                    ".gitmodules",
                    ".gitattributes",
                    ".gitignore",
                    ".vscode",
                    ".idea",
                    ".gitlab-ci.yml",
                    "agents.md",
                    "stellarweaver.toml",
                }
                for p in parts
            )
            or any((root.joinpath(*parts[:i]) / ".git").exists() for i in range(1, len(parts)))
            or writeback._digest(writeback._read(root, name)) != before
        ):
            raise ValueError("Target changed or unsafe")
    names = list(changes)
    if any(workspace.is_ignored(name) for name in names):
        raise ValueError("Ignored target")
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
            e and (e[0][0] not in (b"100644", b"100755") or before is None)
        ):
            raise ValueError("Staged, deleted or unsupported target")


async def replay(root: Path, backup: Path, intent: JSONDict, request: JSONDict) -> JSONDict:
    """Reconstruct the exact approved write. No command runner, model or extensions."""
    changes = targets(intent)
    validate(root, request["checkout"], changes)
    op = str(UUID(intent["operation_id"]))
    ctx = ToolContext(
        Workspace(root), backup, operation_id=op, post_edit_syntax_hook=request["syntax"]
    )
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
    validate(root, request["checkout"], changes)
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


def process_one(engine: Engine, tenant: str, member: str, projects: Path, recovery: Path) -> bool:
    # Lock against cancellation, worker takeover and preference revocation through commit.
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT o.intent,o.id,o.run_id,o.direct_request,p.relative_path,
              m.web_projects->(s.workspace_id::text)->>'delivery' AS policy,
              (m.role='admin' AND m.web_projects->(s.workspace_id::text)->>'_direct_revision'=r.web_snapshot->>'direct_grant') AS current_grant,
              r.web_snapshot->'checkout' AS checkout,j.attempt
            FROM sw.operations o JOIN sw.runs r ON r.id=o.run_id
            JOIN sw.sessions s ON r.session_id=s.id
            JOIN sw.run_jobs j ON j.run_id=r.id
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
            LIMIT 1 FOR UPDATE OF r,o,m,g,p SKIP LOCKED
        """),
                dict(tenant=tenant, member=member),
            )
            .mappings()
            .first()
        )
        if not row:
            return False
        req = row["direct_request"]
        backup = recovery / "direct" / str(UUID(str(row["run_id"]))) / str(UUID(str(row["id"])))
        reply: JSONDict = {"status": "DIRECT_CONFLICT"}
        try:
            relative = row["relative_path"]
            if (
                not row["current_grant"]
                or row["policy"] != "direct"
                or row["checkout"] != req["checkout"]
                or row["attempt"] != req["attempt"]
                or not 0 <= time.time() - req["requested"] < 25
                or not relative
                or Workspace.is_protected(relative)
                or any(
                    not p or p.startswith(".") or ":" in p or "\\" in p for p in relative.split("/")
                )
            ):
                raise ValueError("Stale authorization")
            result = asyncio.run(replay(projects / relative, backup, row["intent"], req))
            reply = {"status": "done", "result": result}
        except (ValueError, ToolError, OSError, KeyError, TypeError, RuntimeError):
            if backup.exists():
                reply = {"status": "DIRECT_RECHECK_REQUIRED"}
        conn.execute(
            text("""
            UPDATE sw.operations SET direct_request=CAST(:reply AS jsonb) WHERE id=:id AND run_id=:run
        """),
            dict(id=row["id"], run=row["run_id"], reply=json.dumps(reply)),
        )
        return True
