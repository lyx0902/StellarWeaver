"""Run-bound Web input. Writers, dispatch, injection and closing serialize on sw.runs."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection

from stellarweaver.domain import JSONDict, Message
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web import db

if TYPE_CHECKING:
    from stellarweaver.web.journal import PgJournal


class InputConflict(Exception):
    """Refresh the queue before retrying a conflicting edit."""


def _lock(conn: Connection, run: str) -> JSONDict:
    row = (
        conn.execute(
            text("""
        SELECT r.status,r.cancel_requested,r.inputs_closed,r.member_id::text AS actor,
               r.review IS NULL AND r.undo IS NULL AS ordinary,
               EXISTS(SELECT 1 FROM sw.run_jobs WHERE run_id=r.id) AS queued
        FROM sw.runs r WHERE r.id=:run FOR UPDATE
    """),
            {"run": run},
        )
        .mappings()
        .one()
    )
    return dict(row)


def _check(row: JSONDict, journal: PgJournal) -> None:
    if not row["ordinary"] or row["actor"] != journal.member_id:
        raise InputConflict("该轮次不允许追加消息。")
    if row["status"] != "active" or row["cancel_requested"] or row["inputs_closed"]:
        raise InputConflict("任务已结束或正在收尾，输入已保留。")


def latest_budget(conn: Connection, run: str) -> JSONDict:
    data = conn.execute(
        text("""
        SELECT event->'payload' FROM sw.events WHERE run_id=:run
        AND event->>'type'='budget.updated' ORDER BY seq DESC LIMIT 1
    """),
        {"run": run},
    ).scalar_one_or_none()
    return dict(data) if data else {"revision": 0, "targets": {}}


def change_budget(journal: PgJournal, revision: int, targets: JSONDict) -> JSONDict:
    with db.scoped(journal.engine, journal.tenant) as conn:
        _check(_lock(conn, journal.run_id), journal)
        if latest_budget(conn, journal.run_id)["revision"] != revision:
            raise InputConflict("预算已更新，请刷新后重试。")
        settings = {"revision": revision + 1, "targets": targets}
        journal.add_event_in_transaction(conn, "budget.updated", settings)
        db.audit(conn, journal.tenant, journal.member_id, journal.run_id, "budget.update")
        return settings


def _content(value: str) -> str:
    if not value.strip() or "\x00" in value or len(value) > 8000:
        raise InputConflict("消息不能为空、包含空字符或超过 8000 字。")
    return value.strip()


def _event(journal: PgJournal, conn: Connection, action: str, item: JSONDict) -> None:
    # The input body is available through owner-scoped snapshots. Keep the event log
    # free of withdrawn/edited drafts and future prompts.
    journal.add_event_in_transaction(conn, "input." + action, item)
    db.audit(conn, journal.tenant, journal.member_id, journal.run_id, "input." + action)


def submit(journal: PgJournal, client: str, kind: str, content: str) -> JSONDict:
    content = _content(content)
    digest = sha256(content.encode()).hexdigest()
    run = journal.run_id
    with db.scoped(journal.engine, journal.tenant) as conn:
        row = _lock(conn, run)
        params = {
            "run": run,
            "tenant": journal.tenant,
            "session": journal.session_id,
            "actor": journal.member_id,
            "client": client,
            "kind": kind,
            "body": content,
            "digest": digest,
            "id": str(uuid4()),
        }
        existing = (
            conn.execute(
                text("""
            SELECT id::text,kind,digest,state,actor_id::text AS actor FROM sw.run_inputs
            WHERE run_id=:run AND client_id=:client
        """),
                params,
            )
            .mappings()
            .first()
        )
        if existing:
            if (existing["actor"], existing["kind"], existing["digest"]) != (
                journal.member_id,
                kind,
                digest,
            ):
                raise InputConflict("消息标识已使用。")
            return {"id": existing["id"], "state": existing["state"]}
        _check(row, journal)
        if kind == "follow_up" and not row["queued"]:
            raise InputConflict("排队追问需要独立 Worker。")
        if (
            conn.execute(
                text("""
            SELECT count(*) FROM sw.run_inputs WHERE waiting_on=:run OR run_id=:run
        """),
                params,
            ).scalar_one()
            >= 64
        ):
            raise InputConflict("本轮消息已达 64 条上限。")
        conn.execute(
            text("""
            INSERT INTO sw.run_inputs(tenant_id,id,session_id,run_id,waiting_on,actor_id,
                client_id,kind,content,digest)
            VALUES(:tenant,:id,:session,:run,:run,:actor,:client,:kind,:body,:digest)
        """),
            params,
        )
        _event(journal, conn, "accepted", {"id": params["id"], "kind": kind})
        if kind == "steer":
            for approval in conn.execute(
                text("""
                UPDATE sw.approvals SET state='cancelled',superseded=true
                WHERE run_id=:run AND state IN ('pending','approved') RETURNING id::text
            """),
                params,
            ).scalars():
                journal.add_event_in_transaction(
                    conn, "approval.invalidated", {"id": approval, "reason": "steering"}
                )
        return {"id": params["id"], "state": "pending"}


def change(journal: PgJournal, item: str, version: int, content: str | None) -> None:
    with db.scoped(journal.engine, journal.tenant) as conn:
        row = _lock(conn, journal.run_id)
        _check(row, journal)
        state = "withdrawn" if content is None else "pending"
        updated = conn.execute(
            text("""
            UPDATE sw.run_inputs SET version=version+1, state=:state,content=COALESCE(:body,content)
            WHERE waiting_on=:run AND id=:id AND version=:version AND state='pending' RETURNING id
        """),
            {
                "run": journal.run_id,
                "id": item,
                "version": version,
                "state": state,
                "body": _content(content) if content is not None else None,
            },
        ).scalar_one_or_none()
        if updated is None:
            raise InputConflict("消息已更新或被处理，请刷新后重试。")
        _event(journal, conn, "withdrawn" if content is None else "edited", {"id": item})


def listing(conn: Connection, run: str, *, owner: bool) -> list[JSONDict]:
    rows = conn.execute(
        text("""
        SELECT id::text,kind,content,version,state,position,reason,next_run_id::text,
               run_id::text,created_at,injected_at
        FROM sw.run_inputs WHERE waiting_on=:run AND state<>'withdrawn'
            AND (:owner OR (kind='steer' AND message_id IS NOT NULL))
        ORDER BY position
    """),
        {"run": run, "owner": owner},
    ).mappings()
    return [dict(row) for row in rows]


def pending(conn: Connection, run: str) -> bool:
    return bool(
        conn.execute(
            text("""
        SELECT EXISTS(SELECT 1 FROM sw.run_inputs
            WHERE waiting_on=:run AND kind='steer' AND state='pending')
    """),
            {"run": run},
        ).scalar_one()
    )


def superseded() -> ToolError:
    return ToolError("SUPERSEDED_BY_USER_INPUT", "Not executed. Replan after the user's update.")


class WebInbox:
    """Only the main Web Agent receives this adapter. Consume whole batches in order."""

    def __init__(self, journal: PgJournal) -> None:
        self.journal = journal

    def pending(self) -> bool:
        with self.journal.execution_scope() as conn:
            return pending(conn, self.journal.run_id)

    def before_intent(self) -> None:
        """Web enforces steering serialization atomically inside PgJournal.record_intent."""
        return None

    def drain(self, *, closing: bool = False) -> list[Message]:
        journal = self.journal
        run = journal.run_id
        with journal.execution_scope() as conn:
            row = _lock(conn, run)
            if row["status"] != "active" or row["cancel_requested"]:
                raise asyncio.CancelledError()
            batch = (
                conn.execute(
                    text("""
                SELECT id::text,content FROM sw.run_inputs WHERE waiting_on=:run
                AND state='pending' AND kind='steer' ORDER BY position
            """),
                    {"run": run},
                )
                .mappings()
                .all()
            )
            if not batch and closing:
                conn.execute(
                    text("UPDATE sw.runs SET inputs_closed=true WHERE id=:run"), {"run": run}
                )
            messages = []
            for item in batch:
                message = Message("user", item["content"])
                message_id = journal.record_input_message(conn, message)
                conn.execute(
                    text("""
                    UPDATE sw.run_inputs SET state='injected',message_id=:message,
                        injected_at=clock_timestamp() WHERE id=:id
                """),
                    {"message": message_id, "id": item["id"]},
                )
                _event(journal, conn, "injected", {"id": item["id"], "kind": "steer"})
                messages.append(message)
            return messages


def mark_requested(journal: PgJournal, conn: Connection, index: int) -> None:
    for item in conn.execute(
        text("""
        UPDATE sw.run_inputs SET state='requested'
        WHERE waiting_on=:run AND state='injected' RETURNING id::text
    """),
        {"run": journal.run_id},
    ).scalars():
        _event(journal, conn, "requested", {"id": item, "request_index": index})


def settle(journal: PgJournal, conn: Connection, success: bool) -> None:
    """Finish the parent and enqueue at most one successor in the same transaction."""
    params = {"run": journal.run_id}
    for item in conn.execute(
        text("""
        UPDATE sw.run_inputs SET state='expired',reason='run_ended'
        WHERE waiting_on=:run AND kind='steer' AND state='pending' RETURNING id::text
    """),
        params,
    ).scalars():
        _event(journal, conn, "expired", {"id": item})
    first = (
        conn.execute(
            text("""
        SELECT i.id::text,i.content,r.web_snapshot,r.provider,r.model,r.reasoning_effort,r.mode,r.context_window_tokens,
               s.workspace_id::text,s.isolated,r.member_id::text AS member,
               r.member_id IS NULL OR m.role IN ('admin','member') AS writable
        FROM sw.run_inputs i JOIN sw.runs r ON r.id=i.waiting_on
        JOIN sw.sessions s ON s.id=r.session_id
        LEFT JOIN sw.memberships m ON m.id=r.member_id
        WHERE i.waiting_on=:run AND i.state='pending' AND i.kind='follow_up'
        ORDER BY i.position LIMIT 1
    """),
            params,
        )
        .mappings()
        .first()
    )
    if not first:
        return
    reason = "run_not_successful"
    if success and db.unconfirmed_operations(conn, journal.run_id):
        success = False
        reason = "unconfirmed_operation"
    if success and first["writable"]:
        try:
            with conn.begin_nested():
                ids, created = db.submit(
                    journal.engine,
                    journal.tenant,
                    first["workspace_id"],
                    str(uuid4()),
                    first["content"],
                    first["provider"],
                    first["mode"],
                    enqueue=True,
                    session_id=journal.session_id,
                    continuation="history",
                    expected_previous_run=journal.run_id,
                    isolated=first["isolated"],
                    member=first["member"],
                    context_window_tokens=first["context_window_tokens"],
                    model=first["model"],
                    reasoning_effort=first["reasoning_effort"],
                    web_snapshot={**first["web_snapshot"], "source": "session"}
                    if first["web_snapshot"] and first["web_snapshot"].get("source") and first["web_snapshot"].get("delivery")!="direct"
                    else first["web_snapshot"],
                    soft_budget=(first["web_snapshot"] or {}).get("budget") or None,
                    transaction=conn,
                )
                if not created:
                    raise db.RequestConflict()
        except (
            db.RequestConflict,
            db.ExecutionModeConflict,
            db.ThreadUnavailable,
            db.QuotaReached,
            db.RunUnavailable,
            db.InterruptedConfirmationRequired,
        ) as exc:
            reason = type(exc).__name__
        else:
            child = ids["run_id"]
            conn.execute(
                text("""
                UPDATE sw.run_inputs SET state='scheduled',next_run_id=:next WHERE id=:id
            """),
                {"id": first["id"], "next": child},
            )
            conn.execute(
                text("""
                UPDATE sw.run_inputs SET waiting_on=:next
                WHERE waiting_on=:run AND state='pending' AND kind='follow_up'
            """),
                {**params, "next": child},
            )
            _event(journal, conn, "scheduled", {"id": first["id"], "next_run_id": child})
            return
    elif success:
        reason = "permission_changed"
    conn.execute(
        text("""
        UPDATE sw.run_inputs SET state='paused',reason=:reason
        WHERE waiting_on=:run AND state='pending' AND kind='follow_up'
    """),
        {**params, "reason": reason},
    )
    _event(journal, conn, "paused", {"reason": reason})
