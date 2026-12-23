"""Owner-only health and capacity readout. No host environment or socket access."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from threading import Thread

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from stellarweaver.domain import JSONDict
from stellarweaver.web import db
from stellarweaver.web.settings import (
    WebDeploymentSettings,
    WebHarnessSettings,
    WebOperationalSettings,
)


def heartbeat(engine: Engine, tenant: str, member: str, name: str, values: JSONDict) -> None:
    try:
        with db.scoped(engine, tenant) as conn:
            conn.execute(text("SET LOCAL lock_timeout='500ms'"))
            conn.execute(
                text("""
                UPDATE sw.memberships SET web_health=web_health || CAST(:stamp AS jsonb)
                WHERE tenant_id=:tenant AND id=:member
            """),
                dict(
                    tenant=tenant,
                    member=member,
                    stamp=json.dumps({name: {"at": int(time.time()), **values}}),
                ),
            )
    except SQLAlchemyError:
        # Diagnostics must not interfere with dispatch.
        return


def worker_health(engine: Engine, tenant: str, member: str, slots: int, url: str) -> None:
    dep = WebDeploymentSettings.from_env()
    try:
        ok = httpx.get(url.rstrip("/") + "/healthz", timeout=1, trust_env=False).status_code == 200
    except httpx.HTTPError:
        ok = False
    heartbeat(
        engine,
        tenant,
        member,
        "worker",
        dict(
            executor=ok,
            slots=slots,
            direct=dep.direct_enabled,
            revision=dep.build_revision,
            harness=WebHarnessSettings.from_env().model_dump(),
        ),
    )


def storage(root: Path, tenant: str) -> JSONDict:
    result: JSONDict = dict(workspaces=0, artifacts=0, snapshots=0, partial=False)
    end = time.monotonic() + 2

    def failed(exc: OSError) -> None:
        result["partial"] = True

    for path, kind in [
        (root / tenant, "artifacts"),
        (root / "g4" / tenant, "workspaces"),
        (root / "chat" / tenant, "workspaces"),
    ]:
        if not path.is_dir() or path.resolve() != path:
            continue
        for current, _, files in os.walk(path, onerror=failed):
            for filename in files:
                if time.monotonic() > end:
                    return {**result, "partial": True}
                try:
                    entry = Path(current) / filename
                    if not entry.is_symlink():
                        result[
                            "snapshots"
                            if kind == "artifacts" and filename == "history.tar"
                            else kind
                        ] += entry.stat().st_size
                except OSError:
                    result["partial"] = True
    return result


def describe(engine: Engine, tenant: str, member: str, root: Path) -> JSONDict:
    dep = WebDeploymentSettings.from_env()
    with db.scoped(engine, tenant) as conn:
        row = (
            conn.execute(
                text("""
            SELECT web_revision,current_setting('server_version') AS postgres,
              pg_database_size(current_database()) AS database_bytes
            FROM sw.memberships WHERE tenant_id=:tenant AND id=:member
        """),
                dict(tenant=tenant, member=member),
            )
            .mappings()
            .one()
        )
        archived = (
            conn.execute(
                text("""
            SELECT s.id::text,s.title,s.direct_edit,count(*) AS rounds
            FROM sw.sessions s JOIN sw.runs r ON s.id=r.session_id
            WHERE s.member_id=:member AND s.deleted_at IS NULL AND s.archived_at IS NOT NULL
            GROUP BY s.tenant_id,s.id,s.title,s.direct_edit,s.archived_at
            HAVING bool_and(r.status<>'active' AND coalesce(r.writeback->>'status','') NOT IN ('queued','applying'))
            ORDER BY s.archived_at LIMIT 100
        """),
                dict(member=member),
            )
            .mappings()
            .all()
        )
    return {
        **row,
        **activity(engine, tenant, member),
        "port": dep.public_port,
        "pg_port": dep.database_port,
        "revision": dep.build_revision,
        "version": version("stellarweaver"),
        "direct": dep.direct_enabled,
        "storage": storage(root, tenant),
        "archived": [dict(item) for item in archived],
    }


def activity(engine: Engine, tenant: str, member: str) -> JSONDict:
    """Lightweight tenant status. Only the local owner's task names are returned."""
    stale = max(30, WebOperationalSettings.from_env().stale_job_heartbeat_seconds)
    with db.scoped(engine, tenant) as conn:
        params = dict(tenant=tenant, member=member)
        row = (
            conn.execute(
                text("""
            SELECT web_health,
             (SELECT count(*) FROM sw.run_jobs WHERE tenant_id=:tenant AND state='running') AS running,
             (SELECT count(*) FROM sw.run_jobs WHERE tenant_id=:tenant AND state='queued') AS queued,
             (SELECT count(*) FROM sw.approvals a JOIN sw.runs r ON r.id=a.run_id
              JOIN sw.sessions s ON s.id=r.session_id WHERE a.tenant_id=:tenant
              AND a.state='pending' AND a.expires_at>clock_timestamp()
              AND r.status='active' AND s.deleted_at IS NULL) AS pending,
             (SELECT count(*) FROM sw.runs r JOIN sw.sessions s ON s.id=r.session_id
              WHERE r.tenant_id=:tenant AND r.member_id=:member AND s.deleted_at IS NULL AND
              (r.writeback->>'status'='interrupted' OR r.outcome->>'error_code'='DIRECT_RECHECK_REQUIRED'
               OR (s.direct_edit AND r.status='interrupted' AND r.outcome->'recovery'->>'requires_attention'='true'))) AS attention
            FROM sw.memberships WHERE tenant_id=:tenant AND id=:member
        """),
                params,
            )
            .mappings()
            .one()
        )
        tasks = (
            conn.execute(
                text("""
          SELECT r.id::text AS id,s.title,j.state,
            extract(epoch FROM clock_timestamp()-j.queued_at)::int AS age,
            extract(epoch FROM clock_timestamp()-j.heartbeat_at)::int AS heartbeat_age,
            e.event->>'type' AS last_event,e.event->'payload'->>'tool' AS tool,e.event->>'timestamp' AS last_at,
            EXISTS(SELECT 1 FROM sw.approvals a WHERE a.run_id=r.id AND a.state='pending'
                   AND a.expires_at>clock_timestamp()) AS approval,
            EXISTS(SELECT 1 FROM sw.operations o WHERE o.run_id=r.id AND o.direct_request->>'status'
                   IN ('pending','claimed','applying')) AS writing
          FROM sw.run_jobs j JOIN sw.runs r ON j.run_id=r.id JOIN sw.sessions s ON r.session_id=s.id
          LEFT JOIN LATERAL (SELECT event FROM sw.events WHERE run_id=r.id AND session_id=s.id
              ORDER BY seq DESC LIMIT 1) e ON true
          WHERE j.tenant_id=:tenant AND r.member_id=:member AND s.deleted_at IS NULL
            AND r.status='active' AND j.state IN ('running','queued')
          ORDER BY j.queued_at LIMIT 50
        """),
                params,
            )
            .mappings()
            .all()
        )
    now = time.time()
    items = []
    for task in tasks:
        event = task["last_event"] or ""
        phase = (
            "queued"
            if task["state"] == "queued"
            else "approval"
            if task["approval"]
            else "writer"
            if task["writing"]
            else "model"
            if event == "model.started"
            else "verify"
            if event == "tool.started"
            and task["tool"] in {"run_tests", "run_command", "check_syntax", "run_linter"}
            else "tool"
            if event == "tool.started"
            else "running"
        )
        try:
            progress = int(now - datetime.fromisoformat(task["last_at"]).timestamp())
        except (TypeError, ValueError):
            progress = None
        items.append(
            {
                **task,
                "phase": phase,
                "progress_age": progress,
                "stale": phase != "queued"
                and (task["heartbeat_age"] is None or task["heartbeat_age"] > stale),
                "quiet": phase not in {"approval", "queued"}
                and progress is not None
                and progress > stale,
            }
        )
    health = {k: {**v, "fresh": 0 <= now - v["at"] < 45} for k, v in row["web_health"].items()}
    return {**row, "web_health": health, "tasks": items, "sampled": int(now), "threshold": stale}


def capacity(engine: Engine, tenant: str, root: Path, scan: bool) -> JSONDict:
    with db.scoped(engine, tenant) as conn:
        size = conn.execute(text("SELECT pg_database_size(current_database())")).scalar_one()
    return {"database_bytes": size, **({"storage": storage(root, tenant)} if scan else {})}


def recovery_usage(root: Path) -> JSONDict:
    counts: JSONDict = dict(direct=0, writeback=0, bytes=0, partial=False, at=int(time.time()))
    end = time.monotonic() + 2

    def failed(_: OSError) -> None:
        counts["partial"] = True

    for base, _, files in os.walk(root, onerror=failed, followlinks=False):
        for name in files:
            if time.monotonic() > end:
                counts["partial"] = True
                return counts
            path = Path(base) / name
            try:
                if path.is_symlink():
                    continue
                stat = path.stat()
                counts["bytes"] += stat.st_size
                if name == "manifest.json":
                    counts[
                        "direct" if path.relative_to(root).parts[0] == "direct" else "writeback"
                    ] += 1
                    counts["oldest"] = min(counts.get("oldest", stat.st_mtime), stat.st_mtime)
                    counts["latest"] = max(counts.get("latest", 0), stat.st_mtime)
            except OSError as exc:
                failed(exc)
    return counts


# One Writer per deployment. Replace the whole snapshot on the dispatch thread.
_progress: JSONDict = {}


def progress(phase: str, done: int = 0, total: int = 0) -> None:
    global _progress
    if phase != "idle" or _progress.get("phase") != "idle":
        _progress = dict(phase=phase, done=done, total=total, last_progress=int(time.time()))


def start_writer_health(engine: Engine, tenant: str, member: str, direct: bool, root: Path) -> None:
    def pulse() -> None:
        usage: JSONDict = {}
        while True:
            if time.time() - usage.get("at", 0) >= 300:
                usage = recovery_usage(root)
            heartbeat(
                engine, tenant, member, "writer", {"direct": direct, "recovery": usage, **_progress}
            )
            time.sleep(10)

    Thread(target=pulse, name="web-writer-health", daemon=True).start()
