"""Owner-only health and capacity readout. No host environment or socket access."""

from __future__ import annotations

import json
import os
import time
from importlib.metadata import version
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from stellarweaver.domain import JSONDict
from stellarweaver.web import db
from stellarweaver.web.settings import WebDeploymentSettings, WebHarnessSettings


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
            SELECT web_health,web_revision,current_setting('server_version') AS postgres,
              pg_database_size(current_database()) AS database_bytes,
              (SELECT count(*) FROM sw.run_jobs WHERE state='running') AS running,
              (SELECT count(*) FROM sw.run_jobs WHERE state='queued') AS queued,
              (SELECT count(*) FROM sw.approvals WHERE state='pending') AS pending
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
    health = {
        k: {**v, "fresh": 0 <= time.time() - v["at"] < 45} for k, v in row["web_health"].items()
    }
    return {
        **row,
        "web_health": health,
        "port": dep.public_port,
        "pg_port": dep.database_port,
        "revision": dep.build_revision,
        "version": version("stellarweaver"),
        "direct": dep.direct_enabled,
        "storage": storage(root, tenant),
        "archived": [dict(item) for item in archived],
    }
