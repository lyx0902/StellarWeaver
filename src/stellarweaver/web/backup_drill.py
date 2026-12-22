"""Exercise Web recovery against a disposable PostgreSQL container and synthetic state."""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from stellarweaver.config import AppConfig, HarnessConfig
from stellarweaver.domain import AssistantReply, JSONDict, Message, ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.service import build_agent
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web import db, inputs
from stellarweaver.web.history import restore_workspace
from stellarweaver.web.identity import Member
from stellarweaver.web.isolation import git, saved_worktree, task_worktree
from stellarweaver.web.journal import PgJournal
from stellarweaver.web.output_archive import operation_output, store_executor_output
from stellarweaver.web.worker import recover_interrupted

_IMAGE = "postgres:17"
_DB_NAME = re.compile(r"sw_drill_(src|dst|mismatch)_[a-f0-9]{12}")
_STATE_LIMIT = 128 * 1024 * 1024
_MAX_FILES = 4096
_VERSION = "g18_project_settings"
_RLS_TABLES = (
    "approvals", "audit", "browser_sessions", "checkpoints", "events", "local_projects", "memberships",
    "messages", "model_usage", "operations", "run_inputs", "run_jobs", "runs", "sessions", "tenants",
    "workspace_grants", "workspaces",
)


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json(path: Path, data: JSONDict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def _docker(*args: str, content: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    try:
        return subprocess.run(
            ["docker", *args], input=content, env=env or os.environ,
            capture_output=True, timeout=120, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        # Errors from underlying commands can include connection and environment details.
        raise RuntimeError(f"Docker drill command failed: {args[0]}") from None


@dataclass(frozen=True)
class _Cluster:
    container: str
    port: int
    admin_password: str
    app_password: str

    def sql(self, statement: str) -> bytes:
        return _docker(
            "exec", "-i", self.container, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1",
            "-U", "postgres", "-d", "postgres", content=statement.encode(),
        )

    def create(self, name: str) -> None:
        if not _DB_NAME.fullmatch(name):
            raise ValueError("Only generated drill database names are accepted")
        self.sql(f"CREATE DATABASE {name};")

    def dsn(self, name: str, *, admin: bool = False) -> str:
        if not _DB_NAME.fullmatch(name):
            raise ValueError("Only generated drill database names are accepted")
        user = "postgres" if admin else "stellarweaver_app"
        password = self.admin_password if admin else self.app_password
        return f"postgresql+psycopg://{user}:{password}@127.0.0.1:{self.port}/{name}"

    def dump(self, name: str, target: Path) -> None:
        if not _DB_NAME.fullmatch(name):
            raise ValueError("Only generated drill database names are accepted")
        with target.open("xb") as stream:
            stream.write(_docker("exec", self.container, "pg_dump", "-Fc", "-U", "postgres", "-d", name))

    def restore(self, name: str, source: Path) -> None:
        self.create(name)
        _docker(
            "exec", "-i", self.container, "pg_restore", "--exit-on-error", "--single-transaction",
            "-U", "postgres", "-d", name, content=source.read_bytes(),
        )


@contextmanager
def _fresh_postgres() -> Iterator[_Cluster]:
    _docker("image", "inspect", _IMAGE, "--format", "{{.Id}}")
    name = f"stellarweaver-drill-{uuid4().hex}"
    admin_password, app_password = secrets.token_hex(24), secrets.token_hex(24)
    container = _docker(
        "run", "--rm", "--detach", "--pull", "never", "--name", name,
        "--publish", "127.0.0.1::5432", "--env", "POSTGRES_PASSWORD",
        "--label", "stellarweaver.backup-drill=true", _IMAGE,
        env={**os.environ, "POSTGRES_PASSWORD": admin_password},
    ).decode().strip()
    if not re.fullmatch(r"[a-f0-9]{64}", container):
        raise RuntimeError("Docker did not return the disposable container ID")
    try:
        endpoint = _docker("port", container, "5432/tcp").decode().strip()
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", endpoint)
        if not match or int(match[1]) in {5432, 55432, 55434}:
            raise RuntimeError("Drill requires a dedicated dynamic loopback port")
        cluster = _Cluster(container, int(match[1]), admin_password, app_password)
        deadline = time.monotonic() + 45
        while True:
            try:
                _docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Disposable PostgreSQL did not become ready") from None
                time.sleep(0.3)
        cluster.sql(
            "CREATE ROLE stellarweaver_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            f"NOBYPASSRLS PASSWORD '{app_password}';"
        )
        yield cluster
    finally:
        _docker("rm", "-f", "-v", container)


def _pack_state(root: Path, archive: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    size = 0
    with tarfile.open(archive, "x:gz") as output:
        for index, path in enumerate(sorted(root.rglob("*"))):
            if index >= _MAX_FILES:
                raise ValueError("Synthetic state exceeds drill limits")
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Drill state contains a linked entry")
            name = path.relative_to(root).as_posix()
            if path.is_dir():
                output.add(path, arcname=name, recursive=False)
                continue
            if not path.is_file():
                raise ValueError("Drill state contains a non-regular file")
            size += path.stat().st_size
            if size > _STATE_LIMIT:
                raise ValueError("Synthetic state exceeds drill limits")
            files[name] = _sha(path)
            output.add(path, arcname=name, recursive=False)
    return files


def _restore_state(archive: Path, target: Path, files: dict[str, str]) -> None:
    target.mkdir(exist_ok=False)
    seen: set[str] = set()
    copied: set[str] = set()
    size = 0
    with tarfile.open(archive, "r:gz") as packed:
        for item in packed:
            name = PurePosixPath(item.name)
            path = target.joinpath(*name.parts)
            size += item.size
            if (
                name.is_absolute() or name.as_posix() != item.name or ".." in name.parts
                or "\\" in item.name or ":" in item.name or not (item.isfile() or item.isdir()) or item.sparse
                or item.name in seen or not path.resolve().is_relative_to(target)
                or size > _STATE_LIMIT or len(seen) >= _MAX_FILES
            ):
                raise ValueError("Invalid state archive entry")
            seen.add(item.name)
            if item.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            if item.name not in files:
                raise ValueError("State archive file is absent from the manifest")
            source = packed.extractfile(item)
            if source is None:
                raise ValueError("State archive has no entry bytes")
            path.parent.mkdir(parents=True, exist_ok=True)
            with source, path.open("xb") as destination:
                shutil.copyfileobj(source, destination)
            if _sha(path) != files[item.name]:
                raise ValueError("State file checksum mismatch")
            path.chmod(item.mode & 0o777)
            copied.add(item.name)
    if copied != files.keys():
        raise ValueError("State archive files do not match the manifest")


def _revision(engine: Engine) -> str:
    with engine.connect() as conn:
        return str(conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one())


def _member(engine: Engine) -> tuple[str, str, str]:
    tenant, member, workspace = uuid4(), uuid4(), str(uuid4())
    db.register(engine, str(tenant), {workspace: "Recovery fixture"})
    db.register_member(engine, Member(id=member, tenant=tenant, name="Fixture", role="member",
                                      workspace_indexes=(0,)), [workspace])
    return str(tenant), str(member), workspace


@dataclass(frozen=True)
class _Fixture:
    tenant: str
    other_tenant: str
    source: JSONDict
    child: JSONDict
    interrupted: JSONDict
    queued: JSONDict
    output_id: str
    output_file: str
    approval_id: str


async def _finish_fixture_branch(work: Path, journal: PgJournal) -> None:
    calls: list[Path] = []

    async def runner(argv: list[str], cwd: Path, **options: object) -> JSONDict:
        calls.append(cwd)
        return {"status": "ok", "data": {"exit_code": 0}}

    async def approve(_: JSONDict) -> str:
        return "session"

    request = ToolCall("check", "run_tests", '{"target":".","framework":"pytest"}')
    model = FakeModel([AssistantReply(tool_calls=(request,), stop_reason="tool_calls"), AssistantReply("Done")])
    agent = build_agent(AppConfig(harness=HarnessConfig(development_tools=True, scoped_test_grants=True)),
                        model, journal, interactive=True, approval=approve, command_runner=runner,
                        command_boundary="disposable-fixture")
    outcome = await agent.run("Verify the synthetic branch")
    if outcome.run_status != "completed" or calls != [work]:
        raise RuntimeError("Synthetic branch could not persist its test grant")


def _seed(engine: Engine, root: Path, state: Path, batch: str) -> _Fixture:
    tenant, owner, workspace = _member(engine)
    other_tenant, _, _ = _member(engine)
    root.mkdir()
    git(root, "init", "--template=")
    (root / "note.txt").write_bytes(b"base\n")
    git(root, "add", "note.txt")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "base")

    def submit(prompt: str, *, mode: str = "read-only", fork_from_run_id: str | None = None) -> JSONDict:
        ids, _ = db.submit(engine, tenant, workspace, str(uuid4()), prompt, "fake", mode, member=owner,
                           enqueue=True, isolated=True, fork_from_run_id=fork_from_run_id)
        return ids

    source = submit("completed candidate")
    work = task_worktree(state, tenant, source["session_id"], root)
    (work / "note.txt").write_bytes(b"archived candidate\n")
    journal = PgJournal(engine, tenant, source["session_id"], source["run_id"], work, state,
                        isolated=True, snapshot_enabled=True)
    output_id, output_name = str(uuid4()), f"{uuid4().hex}.stdout.txt"
    stdout = b"fixture output across pages\n"
    data: JSONDict = {
        "data": {"stdout": "fixture", "stdout_truncated": True, "stdout_total_bytes": len(stdout)},
        "workbench_output_archive": {output_name: {
            "content": base64.b64encode(stdout).decode(), "total_bytes": len(stdout),
            "sha256": hashlib.sha256(stdout).hexdigest(),
        }},
    }
    store_executor_output(data, journal.artifacts_dir)
    journal.append_event("verification.completed", {"operation_id": output_id, "output_archive": data["data"]})
    journal.append_event("drill.checkpoint", {"batch_id": batch})
    journal.finish_run({"run_status": "completed"}, "run.completed")

    child = submit("completed branch", fork_from_run_id=source["run_id"])
    snapshot = _snapshots(engine, tenant)[source["run_id"]]
    child_work = restore_workspace(state, tenant, child["session_id"], source["session_id"], source["run_id"], snapshot)
    child_journal = PgJournal(engine, tenant, child["session_id"], child["run_id"], child_work, state,
                              isolated=True, snapshot_enabled=True)
    asyncio.run(_finish_fixture_branch(child_work, child_journal))

    interrupted = submit("interrupted edit", mode="repair")
    claimed = db.claim(engine, tenant, str(uuid4()))
    if claimed is None or claimed["run_id"] != interrupted["run_id"]:
        raise RuntimeError("Synthetic run was not claimed")
    work = task_worktree(state, tenant, interrupted["session_id"], root)
    journal = PgJournal(engine, tenant, interrupted["session_id"], interrupted["run_id"], work, state, isolated=True)
    before = _sha(work / "note.txt")
    assistant = journal.record_assistant(Message("assistant", "", (ToolCall("edit", "edit_file", "{}"),)))
    operation = journal.operation_id_for(assistant, "edit")
    intent = {"operation_id": operation, "call_id": "edit", "decision": "allow",
        "path": "note.txt", "before_sha256": before, "after_sha256": hashlib.sha256(b"candidate\n").hexdigest(),
        "mode": (work / "note.txt").stat().st_mode & 0o777,
    }
    journal.record_approved(assistant, intent)
    journal.record_intent(assistant, intent)
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("""
            INSERT INTO sw.approvals(tenant_id,run_id,id,state,expires_at,preview,fingerprint)
            VALUES(:tenant,:run,:id,'approved',clock_timestamp()+interval '1 hour','{}',:fingerprint)
        """), {"tenant": tenant, "run": interrupted["run_id"], "id": operation, "fingerprint": "a" * 64})
    queued = submit("queued work")
    waiting = PgJournal(engine, tenant, queued["session_id"], queued["run_id"], root, state, member_id=owner)
    inputs.submit(waiting, str(uuid4()), "steer", "preserve constraints")
    inputs.submit(waiting, str(uuid4()), "follow_up", "later task")
    return _Fixture(tenant, other_tenant, source, child, interrupted, queued, output_id, output_name, operation)


def _snapshots(engine: Engine, tenant: str) -> dict[str, JSONDict]:
    with db.scoped(engine, tenant) as conn:
        return {str(run): metadata for run, metadata in conn.execute(text(
            "SELECT id, workspace_snapshot FROM sw.runs WHERE workspace_snapshot IS NOT NULL"
        ))}


def _snapshot_issues(engine: Engine, state: Path, tenant: str) -> list[JSONDict]:
    issues = []
    for run, metadata in _snapshots(engine, tenant).items():
        relative = Path(tenant) / run / "history.tar"
        target = state / relative
        if not target.is_file() or target.stat().st_size != metadata["archive_bytes"] or _sha(target) != metadata["archive_sha256"]:
            issues.append({"run_id": run, "artifact": relative.as_posix(), "code": "snapshot_missing_or_hash_mismatch"})
    return issues


def _table_counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {name: conn.execute(text(f"SELECT count(*) FROM sw.{name}")).scalar_one()
                for name in (*_RLS_TABLES, "local_accounts")}


def _rls(engine: Engine, fixture: _Fixture) -> JSONDict:
    with db.scoped(engine, fixture.other_tenant) as conn:
        tables = conn.execute(text("""
            SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_policy p ON p.polrelid=c.oid AND p.polname='tenant_scope'
            WHERE n.nspname='sw' AND c.relrowsecurity AND c.relforcerowsecurity
        """)).scalars().all()
        leaked = sum(conn.execute(text(f"SELECT count(*) FROM sw.{name} WHERE tenant_id=:tenant"),
                                  {"tenant": fixture.tenant}).scalar_one() for name in _RLS_TABLES)
        role_enforced = conn.execute(text("""
            SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=current_user
        """)).scalar_one()
    return {"tables": len(tables), "cross_tenant_rows": leaked,
            "passed": set(tables) == set(_RLS_TABLES) and leaked == 0 and role_enforced}


def _worktree(state: Path, tenant: str, session: str) -> Path:
    work = saved_worktree(state, tenant, session)
    # Git worktree metadata records both absolute paths when created. Rebind the
    # copied fixture to the relocated state before any Git operations use it.
    pointer = work / ".git"
    admin = work.parent / "base.git" / "worktrees" / work.name
    backlink = admin / "gitdir"
    original = pointer.read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
    if (not Path(original).as_posix().endswith(f"/base.git/worktrees/{work.name}")
            or not Path(backlink.read_text(encoding="utf-8").strip()).as_posix().endswith(f"/{work.name}/.git")):
        raise ValueError("Unexpected synthetic worktree metadata")
    pointer.write_text(f"gitdir: {admin.as_posix()}\n", encoding="utf-8")
    backlink.write_text(f"{pointer.as_posix()}\n", encoding="utf-8")
    return work


def _loaded_run(engine: Engine, tenant: str, run: str) -> JSONDict:
    result = db.snapshot(engine, tenant, run)
    if result is None:
        raise RuntimeError("Restored synthetic run is missing")
    return result


def _batch_ids(engine: Engine, tenant: str) -> set[str]:
    with db.scoped(engine, tenant) as conn:
        return set(conn.execute(text("""
            SELECT event->'payload'->>'batch_id' FROM sw.events WHERE event->>'type'='drill.checkpoint'
        """)).scalars())


def _check_batch(engine: Engine, state: Path, tenant: str, batch: str) -> JSONDict:
    mismatch = _batch_ids(engine, tenant) != {batch}
    issues = _snapshot_issues(engine, state, tenant)
    return {"batch_mismatch": mismatch, "restore_accepted": not mismatch and not issues, "issues": issues}


def _normal(engine: Engine, state: Path, fixture: _Fixture, batch: str) -> JSONDict:
    tenant = fixture.tenant
    consistency = _check_batch(engine, state, tenant, batch)
    if not consistency["restore_accepted"]:
        return {"passed": False, "checks": {"database_checkpoint": False}, **consistency}
    source, child, interrupted, queued = (entry["run_id"] for entry in (
        fixture.source, fixture.child, fixture.interrupted, fixture.queued,
    ))
    rls = _rls(engine, fixture)
    source_row = _loaded_run(engine, tenant, source)
    child_row = _loaded_run(engine, tenant, child)
    old_row = _loaded_run(engine, tenant, interrupted)
    queue_row = _loaded_run(engine, tenant, queued)
    output = operation_output(engine, state, tenant, source, fixture.output_id, "stdout", 8, 6)
    source_work = _worktree(state, tenant, fixture.source["session_id"])
    child_work = _worktree(state, tenant, fixture.child["session_id"])
    next_turn = PgJournal(engine, tenant, fixture.child["session_id"], str(uuid4()), child_work, state)
    historical_grants = next_turn.prior_test_grants()
    restricted = PolicyEngine("read-only", workspace=child_work, scoped_test_grants=True)
    dropped = restricted.restore_test_grants(historical_grants, command_boundary="disposable-fixture")
    snapshots = _snapshots(engine, tenant)
    worktree = _worktree(state, tenant, fixture.interrupted["session_id"])
    recover_interrupted(engine, tenant, include_claimed=True, state_dir=state)
    recovered = _loaded_run(engine, tenant, interrupted)
    recovery = recovered["outcome"].get("recovery", {})
    operations = recovery.get("operations", [])
    with db.scoped(engine, tenant) as conn:
        restored_inputs = inputs.listing(conn, queued, owner=True)
        approval_state = conn.execute(text("SELECT state FROM sw.approvals WHERE id=:id"),
                                      {"id": fixture.approval_id}).scalar_one()
    checks = {
        "database_checkpoint": consistency["restore_accepted"],
        "tenant_scope": rls["passed"],
        "four_run_states": source_row["status"] == child_row["status"] == "completed"
        and old_row["job_state"] == "running" and queue_row["job_state"] == "queued",
        "archive_page": output is not None and output["source"] == "retained"
        and output["text"] == "output" and output["next_offset"] == 14,
        "fork": child_row["fork_from_run_id"] == source and child_work != source_work
        and (child_work / "note.txt").read_bytes() == b"archived candidate\n"
        and git(child_work, "rev-parse", "HEAD").decode().strip() == snapshots[source]["base_commit"],
        "snapshots": set(snapshots) == {source, child} and not _snapshot_issues(engine, state, tenant),
        "interruption": recovered["status"] == "interrupted" and len(operations) == 1
        and operations[0]["recovery_classification"] == "matches_precondition"
        and (worktree / "note.txt").read_bytes() == b"base\n",
        "approval_cancelled": approval_state == "cancelled",
        "historical_grant_dropped": len(historical_grants) == dropped == 1,
        "inputs_preserved": [(item["kind"], item["state"], item["content"]) for item in restored_inputs]
        == [("steer", "pending", "preserve constraints"), ("follow_up", "pending", "later task")],
        "queue_preserved": _loaded_run(engine, tenant, queued)["job_state"] == "queued",
    }
    return {"passed": all(checks.values()), "checks": checks, "rls": rls}


def _missing(engine: Engine, state: Path, fixture: _Fixture) -> JSONDict:
    tenant, source = fixture.tenant, fixture.source["run_id"]
    (state / tenant / source / fixture.output_file).unlink()
    (state / tenant / source / "history.tar").unlink()
    output = operation_output(engine, state, tenant, source, fixture.output_id, "stdout", 0, 50)
    other = operation_output(engine, state, fixture.other_tenant, source, fixture.output_id, "stdout", 0, 50)
    fork_unavailable = False
    try:
        restore_workspace(state, tenant, str(uuid4()), fixture.source["session_id"], source,
                          _snapshots(engine, tenant)[source])
    except ToolError as exc:
        fork_unavailable = exc.code == "HISTORICAL_SNAPSHOT_UNAVAILABLE"
    checks = {"output_preview_only": output is not None and output["source"] == "preview" and not output["complete"],
              "fork_unavailable": fork_unavailable, "no_cross_tenant_output": other is None}
    return {"passed": all(checks.values()), "checks": checks,
            "issues": _snapshot_issues(engine, state, tenant)}


def _advance(engine: Engine, repo: Path, state: Path, fixture: _Fixture) -> str:
    row = _loaded_run(engine, fixture.tenant, fixture.source["run_id"])
    ids, _ = db.submit(engine, fixture.tenant, row["workspace_id"], str(uuid4()), "later completed run", "fake",
                       member=row["member_id"], isolated=True)
    work = task_worktree(state, fixture.tenant, ids["session_id"], repo)
    journal = PgJournal(engine, fixture.tenant, ids["session_id"], ids["run_id"], work, state,
                        isolated=True, snapshot_enabled=True)
    journal.append_event("drill.checkpoint", {"batch_id": uuid4().hex})
    journal.finish_run({"run_status": "completed"}, "run.completed")
    return str(ids["run_id"])


def run_drill(output: Path) -> JSONDict:
    """Create fresh synthetic state, verify the three scenarios and retain the matching bundle."""
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    batch = uuid4().hex
    src, dst, mismatch = (f"sw_drill_{kind}_{batch[:12]}" for kind in ("src", "dst", "mismatch"))
    with TemporaryDirectory(prefix="sw-drill-") as temp, _fresh_postgres() as cluster:
        root = Path(temp).resolve()
        state, repo = root / "src", root / "repo"
        state.mkdir()
        cluster.create(src)
        db.migrate(cluster.dsn(src, admin=True))
        src_admin = db.engine_for(cluster.dsn(src, admin=True))
        src_engine = db.engine_for(cluster.dsn(src))
        try:
            fixture = _seed(src_engine, repo, state, batch)
            counts = _table_counts(src_admin)
            revision = _revision(src_admin)
            dump, archive, config = (output / name for name in ("db.dump", "state.tar.gz", "deploy_config.sanitized.json"))
            cluster.dump(src, dump)
            files = _pack_state(state, archive)
            # Allowlisted synthetic settings, independent of the invoking environment.
            _json(config, {"batch_id": batch, "created_at": datetime.now(UTC).isoformat(),
                           "provider": "fake", "alembic_revision": revision,
                           "postgres_image": _IMAGE, "volumes": {"state": "ephemeral", "database": "ephemeral"}})
            artifacts = {path.name: _sha(path) for path in (dump, archive, config)}
            _json(output / "manifest.json", {"batch_id": batch, "sha256": artifacts, "state_files": files})
            if any(_sha(output / name) != digest for name, digest in artifacts.items()):
                raise RuntimeError("Backup bundle checksum changed before restoration")

            cluster.restore(dst, dump)
            dst_admin = db.engine_for(cluster.dsn(dst, admin=True))
            dst_engine = db.engine_for(cluster.dsn(dst))
            try:
                matching = root / "dst"
                _restore_state(archive, matching, files)
                same_db = _revision(dst_admin) == revision == _VERSION and _table_counts(dst_admin) == counts
                normal = _normal(dst_engine, matching, fixture, batch)
                normal["checks"]["schema_and_counts"] = same_db
                normal["passed"] = normal["passed"] and same_db
                missing = _missing(dst_engine, matching, fixture)
            finally:
                dst_engine.dispose()
                dst_admin.dispose()

            later_run = _advance(src_engine, repo, state, fixture)
            newer_dump = root / "newer.dump"
            cluster.dump(src, newer_dump)
            cluster.restore(mismatch, newer_dump)
            later_engine = db.engine_for(cluster.dsn(mismatch))
            try:
                old_state = root / "older-state"
                _restore_state(archive, old_state, files)
                mismatch_check = _check_batch(later_engine, old_state, fixture.tenant, batch)
                mismatched = {**mismatch_check, "passed": not mismatch_check["restore_accepted"]
                              and mismatch_check["batch_mismatch"]
                              and any(issue["run_id"] == later_run for issue in mismatch_check["issues"])}
            finally:
                later_engine.dispose()
        finally:
            src_engine.dispose()
            src_admin.dispose()
    config_bytes = config.read_bytes()
    leak_free = all(marker not in config_bytes for marker in (
        cluster.admin_password.encode(), cluster.app_password.encode(), b"postgresql+psycopg://",
    ))
    scenarios = {"A_matching": normal, "B_missing_artifacts": missing, "C_batch_mismatch": mismatched}
    result = {"batch_id": batch, "scenarios": scenarios, "elapsed_seconds": round(time.monotonic() - started, 3),
              "sanitized_config_leak_check": "clean" if leak_free else "failed", "sha256": artifacts,
              "passed": leak_free and all(scenario["passed"] for scenario in scenarios.values())}
    _json(output / "report.json", result)
    lines = ["# Web backup and recovery drill", "", f"Batch `{batch}`", ""]
    lines.extend(f"- {name} {'passed' if scenario['passed'] else 'failed'}" for name, scenario in scenarios.items())
    with (output / "report.md").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Create a new report and bundle directory.")
    args = parser.parse_args()
    try:
        result = run_drill(args.output)
    except (OSError, RuntimeError, ValueError, SQLAlchemyError, tarfile.TarError) as exc:
        print(f"Recovery drill could not complete ({type(exc).__name__})")
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return int(not result["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
