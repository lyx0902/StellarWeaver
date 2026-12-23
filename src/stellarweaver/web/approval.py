"""Run-bound one-shot approval, backed by the same durable event log."""

import asyncio
import sys
from threading import Event
from typing import Literal

from sqlalchemy import text
from sqlalchemy.engine import Connection

from stellarweaver.domain import JSONDict
from stellarweaver.policy import WEB_SEARCH_TOOLS
from stellarweaver.policy.risk import fingerprint
from stellarweaver.tools.development import SnippetArgs, decode_development
from stellarweaver.web import inputs
from stellarweaver.web.db import audit, scoped
from stellarweaver.web.journal import PgJournal, pack

# Exact host command for explicitly trusted local repositories only.
VERIFY_ARGV = [sys.executable, "-B", "-m", "unittest", "-q"]


class DecisionConflict(Exception):
    """Operation changed, expired, or no longer awaits a decision."""


def lock_run(conn: Connection, run_id: str) -> JSONDict:
    row = (
        conn.execute(
            text("SELECT status,cancel_requested FROM sw.runs WHERE id=:run FOR UPDATE"),
            {"run": run_id},
        )
        .mappings()
        .one_or_none()
    )
    return {} if row is None else dict(row)


def pending(conn: Connection, run_id: str) -> JSONDict | None:
    row = (
        conn.execute(
            text("""
        SELECT id, preview, expires_at FROM sw.approvals
        WHERE run_id=:run AND state='pending' AND expires_at>clock_timestamp()
    """),
            {"run": run_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return {**row["preview"], "id": str(row["id"]), "expires_at": row["expires_at"].isoformat()}


def decide(
    journal: PgJournal, identifier: str, decision: Literal["approve", "approve-session", "deny"]
) -> None:
    with scoped(journal.engine, journal.tenant) as conn:
        status = lock_run(conn, journal.run_id)
        if status.get("status") != "active" or status.get("cancel_requested"):
            raise DecisionConflict()
        session = decision == "approve-session"
        state = "denied" if decision == "deny" else "approved"
        accepted = conn.execute(
            text("""
            UPDATE sw.approvals
            SET state=:state, preview=CASE WHEN :session
                THEN preview || '{"approved_scope":"session"}'::jsonb ELSE preview END
            WHERE tenant_id=:tenant AND run_id=:run AND id=:id
              AND state='pending' AND expires_at>clock_timestamp()
              AND (NOT :session OR preview->'offer_test_scope'='true'::jsonb)
            RETURNING id
        """),
            {
                "state": state,
                "tenant": journal.tenant,
                "run": journal.run_id,
                "id": identifier,
                "session": session,
            },
        ).scalar_one_or_none()
        if accepted is None:
            raise DecisionConflict()
        journal.add_event_in_transaction(
            conn,
            "approval.decided",
            {
                "id": identifier,
                "decision": state,
                **({"scope": "session"} if session else {}),
            },
        )
        audit(
            conn,
            journal.tenant,
            journal.member_id,
            journal.run_id,
            f"approval.{decision}",
            identifier,
        )


def request_cancel(journal: PgJournal) -> None:
    with scoped(journal.engine, journal.tenant) as conn:
        status = lock_run(conn, journal.run_id)
        if status.get("status") != "active":
            raise DecisionConflict()
        if status["cancel_requested"]:
            return
        conn.execute(
            text("UPDATE sw.runs SET cancel_requested=true WHERE id=:run"), {"run": journal.run_id}
        )
        conn.execute(
            text("""
            UPDATE sw.approvals SET state='cancelled' WHERE run_id=:run AND state IN ('pending','approved')
        """),
            {"run": journal.run_id},
        )
        journal.add_event_in_transaction(conn, "run.cancel_requested", {})
        audit(conn, journal.tenant, journal.member_id, journal.run_id, "run.cancel")
        queued = conn.execute(
            text("SELECT state='queued' FROM sw.run_jobs WHERE run_id=:run"),
            {"run": journal.run_id},
        ).scalar_one_or_none()
        if queued:
            journal.finish_in_transaction(
                conn, {"run_status": "cancelled", "verification_status": "not_run"}, "run.cancelled"
            )


class ApprovalGate:
    def __init__(
        self,
        journal: PgJournal,
        stop: Event,
        ttl: float,
        commands: tuple[tuple[str, ...], ...] = (tuple(VERIFY_ARGV),),
        *,
        development: bool = False,
    ) -> None:
        self.journal, self.stop, self.ttl = journal, stop, ttl
        self.commands = commands
        self.development = development
        self.reasons: dict[str, str] = {}

    async def approve(self, invocation: JSONDict) -> str:
        def reject(code: str) -> str:
            self.reasons[str(invocation.get("operation_id", ""))] = code
            return "deny"

        tool = invocation["tool"]
        if tool == "run_command":
            argv = invocation["argv"]
            check = decode_development(argv) if self.development else None
            if (
                invocation.get("cwd") != "."
                or (check is None and tuple(argv) not in self.commands)
                or (check is not None and invocation.get("development_action") != check[0])
            ):
                return reject("COMMAND_NOT_CONFIGURED")
            if check is None:
                preview_argv: list[str] = argv
            elif isinstance(check[1], SnippetArgs):
                preview_argv = ["python", "-c", check[1].code]
            else:
                preview_argv = [check[1].framework, check[1].target]
                if check[1].selector:
                    preview_argv.append(check[1].selector)
                if check[1].keyword:
                    preview_argv.extend(["-k", check[1].keyword])
            preview = {
                "tool": check[0] if check else tool,
                "argv": preview_argv,
                "cwd": ".",
                "timeout_seconds": invocation["timeout_seconds"],
            }
            if check is not None and invocation.get("offer_test_scope") is True:
                preview["offer_test_scope"] = True
        elif tool in {"edit_file", "create_file", "stage_patch", "apply_patch"}:
            patch = invocation.get("preview")
            if not isinstance(patch, str) or len(patch.encode()) > 64 * 1024:
                # A partial patch is not a sufficient consent preview.
                return reject("PREVIEW_UNAVAILABLE")
            preview = {
                "tool": tool,
                "diff": patch,
            }
            if tool in {"stage_patch", "apply_patch"}:
                preview.update(
                    {key: invocation[key] for key in ("base_commit", "patch_sha256", "paths")}
                )
            else:
                preview.update(
                    path=invocation["path"],
                    before_sha256=invocation.get("before_sha256"),
                    after_sha256=invocation.get("after_sha256"),
                )
        elif tool in WEB_SEARCH_TOOLS:
            preview = {"tool": tool, "query": invocation["query"]}
        else:
            return reject("OPERATION_UNSUPPORTED")
        if "security" in invocation:
            preview["security"] = invocation["security"]
        operation = invocation["operation_id"]
        params = {
            "tenant": self.journal.tenant,
            "run": self.journal.run_id,
            "id": operation,
            "preview": pack(preview),
            "fingerprint": fingerprint(
                {
                    "tenant": self.journal.tenant,
                    "run": self.journal.run_id,
                    "invocation": invocation,
                }
            ),
            "ttl": self.ttl,
        }
        with self.journal.execution_scope() as conn:
            status = lock_run(conn, self.journal.run_id)
            if (
                self.stop.is_set()
                or status.get("status") != "active"
                or status.get("cancel_requested")
            ):
                raise asyncio.CancelledError()
            if inputs.pending(conn, self.journal.run_id):
                raise inputs.superseded()
            expiry = conn.execute(
                text("""
                INSERT INTO sw.approvals(tenant_id,run_id,id,state,expires_at,preview,fingerprint)
                VALUES(:tenant,:run,:id,'pending',clock_timestamp()+CAST(:ttl AS double precision)*interval '1 second',
                       CAST(:preview AS jsonb),:fingerprint)
                ON CONFLICT (tenant_id,run_id,id) DO NOTHING RETURNING expires_at
            """),
                params,
            ).scalar_one_or_none()
            if expiry is None:
                return reject("APPROVAL_INVALIDATED")
            self.journal.add_event_in_transaction(
                conn,
                "approval.requested",
                {
                    **preview,
                    "id": operation,
                    "expires_at": expiry.isoformat(),
                },
            )
        while not self.stop.is_set():
            with self.journal.execution_scope() as conn:
                status = lock_run(conn, self.journal.run_id)
                if status.get("status") != "active" or status.get("cancel_requested"):
                    raise asyncio.CancelledError()
                if conn.execute(text("""
                    SELECT superseded FROM sw.approvals WHERE run_id=:run AND id=:id
                """), params).scalar_one_or_none():
                    raise inputs.superseded()
                expired = conn.execute(
                    text("""
                    UPDATE sw.approvals SET state='expired'
                    WHERE tenant_id=:tenant AND run_id=:run AND id=:id AND state IN ('pending','approved')
                        AND expires_at<=clock_timestamp() RETURNING id
                """),
                    params,
                ).scalar_one_or_none()
                if expired is not None:
                    self.journal.add_event_in_transaction(
                        conn, "approval.expired", {"id": operation}
                    )
                    return reject("APPROVAL_EXPIRED")
                used = conn.execute(
                    text("""
                    UPDATE sw.approvals SET state='consumed'
                    WHERE tenant_id=:tenant AND run_id=:run AND id=:id AND state='approved'
                        AND fingerprint=:fingerprint AND expires_at>clock_timestamp()
                        RETURNING COALESCE(preview->>'approved_scope','once')
                """),
                    params,
                ).scalar_one_or_none()
                if used is not None:
                    self.journal.add_event_in_transaction(
                        conn, "approval.consumed", {"id": operation}
                    )
                    return str(used)
                state = conn.execute(
                    text("""
                    SELECT state FROM sw.approvals WHERE tenant_id=:tenant AND run_id=:run AND id=:id
                """),
                    params,
                ).scalar_one()
                if state == "approved":
                    conn.execute(
                        text("""
                        UPDATE sw.approvals SET state='cancelled'
                        WHERE tenant_id=:tenant AND run_id=:run AND id=:id AND state='approved'
                        """),
                        params,
                    )
                    self.journal.add_event_in_transaction(
                        conn, "approval.invalidated", {"id": operation}
                    )
                if state != "pending":
                    return reject({"denied": "USER_DENIED", "expired": "APPROVAL_EXPIRED"}.get(state, "APPROVAL_INVALIDATED"))
            await asyncio.sleep(0.15)
        raise asyncio.CancelledError()
