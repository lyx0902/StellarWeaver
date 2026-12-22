"""Single local worker for durable workbench jobs."""

import logging
from collections import deque
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from stellarweaver.domain import JSONDict
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web import db, local_accounts
from stellarweaver.web.execution import execute
from stellarweaver.web.history import restore_workspace
from stellarweaver.web.isolation import DockerRunner, Isolation, saved_worktree, task_worktree
from stellarweaver.web.journal import PgJournal
from stellarweaver.web.models import ModelSelectionError, available_web_providers, resolve_selection
from stellarweaver.web.remote_runner import RemoteRunner
from stellarweaver.web.settings import WebOperationalSettings
from stellarweaver.web.thread_cleanup import purge_deleted_thread

logger = logging.getLogger("stellarweaver.web.worker")


def recover_stale_jobs(
    engine: Engine,
    tenant: str,
    *,
    stale_seconds: int = 300,
    state_dir: Path | None = None,
) -> int:
    """Interrupt claimed running jobs whose heartbeat_at stopped updating past stale_seconds."""
    recovered = 0
    with db.scoped(engine, tenant) as conn:
        runs = (
            conn.execute(
                text("""
            SELECT r.id, r.session_id, s.isolated
            FROM sw.runs r
            JOIN sw.sessions s ON (r.tenant_id, r.session_id) = (s.tenant_id, s.id)
            JOIN sw.run_jobs j ON (r.tenant_id, r.id) = (j.tenant_id, j.run_id)
            WHERE r.status = 'active'
              AND j.state = 'running'
              AND j.heartbeat_at IS NOT NULL
              AND j.heartbeat_at < now() - make_interval(secs => :stale)
            FOR UPDATE OF r SKIP LOCKED
        """),
                {"stale": max(30, int(stale_seconds))},
            )
            .mappings()
            .all()
        )
        for row in runs:
            journal = PgJournal(
                engine,
                tenant,
                str(row["session_id"]),
                str(row["id"]),
                Path("."),
                state_dir if state_dir is not None else Path("."),
                isolated=bool(row["isolated"] and state_dir is not None),
            )
            journal.interrupt(conn, "WORKER_HEARTBEAT_STALE")
            recovered += 1
    if recovered:
        logger.warning("Reaped %d stale worker job(s) for tenant=%s", recovered, tenant)
    return recovered


def recover_interrupted(
    engine: Engine, tenant: str, *, include_claimed: bool, state_dir: Path | None = None
) -> None:
    with db.scoped(engine, tenant) as conn:
        runs = (
            conn.execute(
                text("""
            SELECT r.id,r.session_id,s.isolated,j.state='running' AS claimed
            FROM sw.runs r JOIN sw.sessions s ON (r.tenant_id,r.session_id)=(s.tenant_id,s.id)
            LEFT JOIN sw.run_jobs j ON (r.tenant_id,r.id)=(j.tenant_id,j.run_id)
            WHERE r.status='active' AND (j.run_id IS NULL OR (:recover_jobs AND j.state='running'))
            FOR UPDATE OF r
        """),
                {"recover_jobs": include_claimed},
            )
            .mappings()
            .all()
        )
        for row in runs:
            journal = PgJournal(
                engine, tenant, str(row["session_id"]), str(row["id"]), Path("."),
                state_dir if state_dir is not None else Path("."),
                isolated=bool(row["isolated"] and state_dir is not None),
            )
            journal.interrupt(
                conn, "WORKER_INTERRUPTED" if row["claimed"] else "SERVER_INTERRUPTED"
            )


def run_worker(
    engine: Engine,
    tenant: str,
    workspaces: Mapping[str, Path],
    state_dir: Path,
    *,
    provider: str,
    api_key: str | None = None,
    api_keys: Mapping[str, str] | None = None,
    enable_repair: bool = False,
    once: bool = False,
    shutdown: Event | None = None,
    isolation: Isolation | None = None,
) -> None:
    key_map = {k: v for k, v in (api_keys or {}).items() if isinstance(v, str) and v.strip()}
    if api_key and api_key.strip() and provider not in key_map:
        key_map[provider] = api_key.strip()
    if provider not in {"fake", "deepseek", "gemini"} or (
        provider != "fake" and not key_map.get(provider)
    ):
        raise ValueError("Choose FakeModel or configure the provider API key")
    if any(root.is_relative_to(state_dir) for root in workspaces.values()):
        raise ValueError("Web state directory cannot contain a registered workspace")
    owner = str(uuid4())
    stop = shutdown if shutdown is not None else Event()
    with db.service_lock(engine, queued=True, worker=True) as lock:
        if isolation is not None:
            isolation.reap()
        recover_interrupted(engine, tenant, include_claimed=True, state_dir=state_dir)
        next_purge = 0.0
        while not stop.is_set():
            if monotonic() >= next_purge:
                purge_deleted_thread(engine, state_dir, tenant)
                next_purge = monotonic() + 1
            job = db.claim(engine, tenant, owner, lease=lock)
            if job is None:
                if once:
                    return
                stop.wait(0.25)
                continue
            _execute_claimed(
                engine,
                tenant,
                workspaces,
                state_dir,
                provider,
                key_map.get(provider),
                enable_repair,
                stop,
                isolation,
                owner,
                job,
                api_keys=key_map,
            )
            if once:
                return


def _execute_claimed(
    engine: Engine,
    tenant: str,
    workspaces: Mapping[str, Path],
    state_dir: Path,
    provider: str,
    api_key: str | None,
    enable_repair: bool,
    stop: Event,
    isolation: Isolation | None,
    owner: str,
    job: JSONDict,
    remote: tuple[str, str] | None = None,
    local: local_accounts.LocalConfig | None = None,
    api_keys: Mapping[str, str] | None = None,
) -> None:
    root = workspaces.get(job["workspace_id"])
    chat = False
    setup_error = None
    if local is not None and job["member_id"]:
        project = local_accounts.project_for_job(
            engine, tenant, job["member_id"], job["workspace_id"]
        )
        if project is not None:
            chat = project["relative_path"] is None
            try:
                if chat:
                    root = state_dir / "chat" / tenant / job["session_id"]
                    root.mkdir(parents=True, exist_ok=True, mode=0o700)
                else:
                    root = local.folder(project["relative_path"])
            except (OSError, ValueError):
                setup_error = "WORKSPACE_UNAVAILABLE"
    repair = job["mode"] in db.REPAIR_MODES
    skill_project = (
        root
        if not chat
        and root is not None
        and db.project_skill_trust(engine, tenant, job["member_id"], job["workspace_id"])
        else None
    )
    key_map = {k: v for k, v in (api_keys or {}).items() if isinstance(v, str) and v.strip()}
    if api_key and api_key.strip() and provider not in key_map:
        key_map[provider] = api_key.strip()
    worker_providers = available_web_providers(provider, api_keys=key_map)
    if provider != "fake":
        worker_providers = frozenset(p for p in worker_providers if p == "fake" or key_map.get(p))
    job_provider = str(job["provider"])
    job_model = job.get("model")
    job_effort = job.get("reasoning_effort")
    resolved_model: str | None = None
    resolved_effort: str | None = None
    model_error = None
    if job["review"] is None and job["undo"] is None:
        try:
            job_provider, resolved_model, resolved_effort = resolve_selection(
                provider,
                provider=job_provider,
                model=job_model if isinstance(job_model, str) else None,
                reasoning_effort=job_effort if isinstance(job_effort, str) else None,
                available_providers=worker_providers,
            )
        except ModelSelectionError as exc:
            model_error = exc.code
        except ValueError:
            model_error = "WORKER_CONFIGURATION_MISMATCH"
        if not model_error and job_provider != "fake" and not key_map.get(job_provider):
            model_error = "MODEL_UNAVAILABLE"
    else:
        if job_provider not in worker_providers:
            model_error = "WORKER_CONFIGURATION_MISMATCH"
    configured = (
        root is not None
        and root.is_dir()
        and root.resolve() == root
        and (not repair or (enable_repair and not chat))
        and model_error is None
        and job["isolated"] == (isolation is not None and not chat)
    )
    if (
        configured
        and isolation is not None
        and root is not None
        and not chat
        and setup_error is None
    ):
        try:
            fork = job.get("fork")
            if fork is not None:
                snapshot = job.get("fork_snapshot")
                if not isinstance(snapshot, dict):
                    raise ToolError("FORK_SNAPSHOT_UNAVAILABLE", "The round snapshot is unavailable.")
                root = restore_workspace(
                    state_dir, tenant, job["session_id"], fork["session_id"], fork["run_id"], snapshot
                )
            elif job["continuation"] is not None:
                root = saved_worktree(state_dir, tenant, job["session_id"])
            else:
                if job["review"] is not None:
                    root = saved_worktree(state_dir, tenant, job["review"]["session_id"])
                root = task_worktree(state_dir, tenant, job["session_id"], root)
        except ToolError as exc:
            setup_error = exc.code
        except (OSError, ValueError):
            setup_error = "WORKTREE_SETUP_FAILED"
    journal = PgJournal(
        engine,
        tenant,
        job["session_id"],
        job["run_id"],
        root or Path("."),
        state_dir,
        repair=repair and configured and setup_error is None,
        claim=(owner, job["attempt"]),
        isolated=job["isolated"],
        member_id=job["member_id"],
        metered=job_provider != "fake",
        chat=chat,
        snapshot_enabled=configured and not chat and job["isolated"] and job["review"] is None,
    )
    journal.append_event("run.claimed", {})
    if not configured or setup_error is not None:
        journal.finish_run(
            {
                "run_status": "failed",
                "verification_status": "not_run",
                "error_code": setup_error or model_error or "WORKER_CONFIGURATION_MISMATCH",
            },
            "run.failed",
        )
    else:
        runner: DockerRunner | RemoteRunner | None = None
        if root is not None and isolation is not None and not chat:
            runner = (
                RemoteRunner(root, isolation, *remote) if remote else DockerRunner(root, isolation)
            )
        execute(
            journal,
            job["prompt"],
            stop,
            job_provider,
            key_map.get(job_provider),
            90,
            runner,
            job["continuation"],
            job["review"],
            auto=job["mode"] == "auto",
            selected_skills=job["skills"],
            skill_project=skill_project,
            undo=job["undo"],
            context_window_tokens=job["context_window_tokens"],
            model_name=resolved_model,
            reasoning_effort=resolved_effort,
        )


def run_team_worker(
    engine: Engine,
    workspaces: Mapping[str, Mapping[str, Path]],
    state_dir: Path,
    *,
    provider: str,
    api_key: str | None,
    api_keys: Mapping[str, str] | None = None,
    enable_repair: bool,
    isolation: Isolation,
    remote: tuple[str, str],
    slots: int,
    shutdown: Event,
    once: bool = False,
    local: local_accounts.LocalConfig | None = None,
) -> None:
    key_map = {k: v for k, v in (api_keys or {}).items() if isinstance(v, str) and v.strip()}
    if api_key and api_key.strip() and provider not in key_map:
        key_map[provider] = api_key.strip()
    if (
        not 1 <= slots <= 8
        or (not workspaces and local is None)
        or provider not in {"fake", "deepseek", "gemini"}
        or (provider != "fake" and not key_map.get(provider))
    ):
        raise ValueError("Invalid shared worker configuration")
    if any(
        root.is_relative_to(state_dir) for paths in workspaces.values() for root in paths.values()
    ):
        raise ValueError("Web state directory cannot contain a registered workspace")
    order = deque(workspaces)
    owner = str(uuid4())
    running: set[Future[None]] = set()
    ops = WebOperationalSettings.from_env()
    next_refresh = 0.0
    next_stale_sweep = monotonic() + 30.0
    with db.service_lock(engine, queued=True, worker=True) as lease:
        for tenant in order:
            recover_interrupted(engine, tenant, include_claimed=True, state_dir=state_dir)
        with ThreadPoolExecutor(
            max_workers=slots, thread_name_prefix="stellarweaver-job"
        ) as workers:
            try:
                while not shutdown.is_set():
                    if monotonic() >= next_refresh:
                        if local is not None:
                            for tenant in local_accounts.tenants(engine):
                                if tenant not in order:
                                    recover_interrupted(
                                        engine, tenant, include_claimed=True, state_dir=state_dir
                                    )
                                    order.append(tenant)
                        for tenant in order:
                            purge_deleted_thread(engine, state_dir, tenant)
                        if monotonic() >= next_stale_sweep:
                            for tenant in order:
                                try:
                                    recover_stale_jobs(
                                        engine,
                                        tenant,
                                        stale_seconds=ops.stale_job_heartbeat_seconds,
                                        state_dir=state_dir,
                                    )
                                except Exception:
                                    logger.exception("Stale job sweep failed for tenant=%s", tenant)
                            next_stale_sweep = monotonic() + 30.0
                        next_refresh = monotonic() + 1
                    for future in tuple(running):
                        if future.done():
                            running.remove(future)
                            try:
                                future.result()
                            except Exception:
                                logger.exception("Team worker job failed unexpectedly; isolating failure")
                    if len(running) < slots:
                        for _ in range(len(order)):
                            tenant = order[0]
                            order.rotate(-1)
                            job = db.claim(engine, tenant, owner, lease=lease, one_per_member=True)
                            if job is None:
                                continue
                            future = workers.submit(
                                _execute_claimed,
                                engine,
                                tenant,
                                workspaces.get(tenant, {}),
                                state_dir,
                                provider,
                                key_map.get(provider),
                                enable_repair,
                                shutdown,
                                isolation,
                                owner,
                                job,
                                remote,
                                local,
                                key_map,
                            )
                            if once:
                                future.result()
                                return
                            running.add(future)
                            break
                        else:
                            if once:
                                return
                            shutdown.wait(0.15)
                    else:
                        shutdown.wait(0.10)
            finally:
                shutdown.set()
