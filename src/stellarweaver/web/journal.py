"""PostgreSQL run journal. Each method commits a short, tenant-scoped transaction."""

import asyncio
import json
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from stellarweaver.domain import AgentEvent, JSONDict, Message, ToolResult
from stellarweaver.runtime.acceptance import reconcile
from stellarweaver.runtime.loop import BudgetExceeded
from stellarweaver.session.recovery import inspect_file, recovery_classification
from stellarweaver.session.store import SessionError, now
from stellarweaver.tools.patch_write import inspect_patch
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web import inputs
from stellarweaver.web.continuation import AFTER_CONTEXT_RESET
from stellarweaver.web.db import (
    QuotaReached,
    model_usage,
    scoped,
    unconfirmed_operations,
    update_thread_title,
)
from stellarweaver.web.delivery import (
    Delivery,
    attach_candidate_proof,
    reconcile_final_verification,
)
from stellarweaver.web.history import capture_workspace, publish_staged_workspace
from stellarweaver.web.isolation import saved_worktree
from stellarweaver.web.model_recovery import RetryGuard, local_report
from stellarweaver.web.review import candidate
from stellarweaver.web.run_receipt import read_run_receipt


def _postgres_json(value: object) -> object:
    # JSONB rejects U+0000 even when escaped in JSON. Keep it visible in the
    # browser journal without altering delimiters used by the tool itself.
    if isinstance(value, str):
        return value.replace("\x00", "␀")
    if isinstance(value, dict):
        return {_postgres_json(key): _postgres_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_postgres_json(item) for item in value]
    return value


def pack(value: object) -> str:
    return json.dumps(_postgres_json(value), ensure_ascii=False)


class JobOwnershipLost(SessionError):
    """The worker no longer owns the persisted execution attempt."""


class PgJournal:
    last_event: AgentEvent

    def __init__(
        self,
        engine: Engine,
        tenant: str,
        session_id: str,
        run_id: str,
        workspace: Path,
        state_dir: Path,
        *,
        repair: bool = False,
        claim: tuple[str, int] | None = None,
        isolated: bool = False,
        member_id: str | None = None,
        metered: bool = False,
        chat: bool = False,
        snapshot_enabled: bool = False,
    ) -> None:
        self.engine, self.tenant = engine, tenant
        self.session_id, self.run_id = session_id, run_id
        self.workspace = workspace
        self.auto_title = True
        self.writeback_policy="isolated"
        self.project_checkout: JSONDict | None = None
        self.member_id, self.metered = member_id, metered
        self.chat = chat
        self.pending_acceptance: JSONDict | None = None
        self.model_quota_exhausted = False
        self.artifacts_dir = state_dir / tenant / run_id
        self.directory = self.artifacts_dir if isolated else state_dir
        self.path = Path("postgresql") / run_id
        self.delivery = Delivery(workspace, state_dir, isolated=isolated) if repair else None
        self.isolated = isolated
        self.direct = False
        self.direct_conflict: str | None = None
        self.snapshot_enabled = snapshot_enabled
        self.claim = claim
        self.connection_interrupted = False
        self.model_request_failed = False
        self.retry_guard = RetryGuard()
        self._keys = {"tenant": tenant, "session": session_id, "run": run_id}

    @contextmanager
    def execution_scope(self, *, lock_job: bool = False) -> Iterator[Connection]:
        with scoped(self.engine, self.tenant) as conn:
            if self.claim is not None:
                owner, attempt = self.claim
                owned = conn.execute(
                    text("""
                    SELECT r.id FROM sw.runs r JOIN sw.run_jobs j
                    ON (r.tenant_id,r.id)=(j.tenant_id,j.run_id)
                    WHERE r.id=:run AND r.status='active' AND j.state='running'
                        AND j.owner=:owner AND j.attempt=:attempt
                    FOR UPDATE OF r
                """ + (", j" if lock_job else "")),
                    {**self._keys, "owner": owner, "attempt": attempt},
                ).scalar_one_or_none()
                if owned is None:
                    raise JobOwnershipLost()
            yield conn

    def cancellation_requested(self) -> bool:
        with self.execution_scope() as conn:
            cancelled = conn.execute(
                text("SELECT cancel_requested FROM sw.runs WHERE id=:run"), self._keys
            ).scalar_one()
            conn.execute(
                text("""
                UPDATE sw.run_jobs SET heartbeat_at=clock_timestamp()
                WHERE run_id=:run AND heartbeat_at < clock_timestamp() - interval '2 seconds'
            """),
                self._keys,
            )
            return bool(cancelled)

    def close(self) -> None:
        # All transactions have their own connection scope; the API owns the pool.
        pass

    def read_budget(self) -> JSONDict:
        with self.execution_scope() as conn:
            return inputs.latest_budget(conn, self.run_id)

    def stage_acceptance(self, summary: JSONDict) -> None:
        self.pending_acceptance = summary

    def add_event_in_transaction(
        self, conn: Connection, kind: str, payload: JSONDict
    ) -> AgentEvent:
        seq = conn.execute(
            text("""
            UPDATE sw.sessions SET next_seq=next_seq+1 WHERE id=:session
            RETURNING next_seq
        """),
            self._keys,
        ).scalar_one()
        event = AgentEvent(self.session_id, self.run_id, seq, kind, payload, now())
        conn.execute(
            text("""
            INSERT INTO sw.events(tenant_id,session_id,run_id,seq,event)
            VALUES(:tenant,:session,:run,:seq,CAST(:body AS jsonb))
        """),
            {**self._keys, "seq": seq, "body": pack(asdict(event))},
        )
        self.last_event = event
        return event

    def append_event(self, kind: str, payload: JSONDict) -> AgentEvent:
        payload = self.retry_guard.observe(kind, payload)
        try:
            with self.execution_scope() as conn:
                if (
                    self.member_id
                    and self.metered
                    and kind
                    in {
                        "model.started",
                        "model.completed",
                        "model.failed",
                    }
                ):
                    model_usage(conn, self.tenant, self.member_id, self.run_id, kind, payload)
                window = payload.get("context_window_tokens")
                if (
                    kind == "model.started"
                    and payload.get("purpose") not in {"ds_search", "google_search"}
                    and type(window) is int
                    and window >= 2048
                ):
                    conn.execute(
                        text("""
                        UPDATE sw.runs SET context_window_tokens=:window
                        WHERE id=:run AND context_window_tokens IS NULL
                        """),
                        {**self._keys, "window": window},
                    )
                if kind == "model.started" and not payload.get("purpose"):
                    inputs.mark_requested(self, conn, payload["request_index"])
                event = self.add_event_in_transaction(conn, kind, payload)
        except QuotaReached as exc:
            self.model_quota_exhausted = True
            raise BudgetExceeded("WEEKLY_MODEL_QUOTA") from exc
        if kind in {"model.started", "model.failed", "model.completed"} and not payload.get("purpose"):
            self.model_request_failed = kind == "model.failed"
        return event

    def _message(self, conn: Connection, message: Message) -> str:
        identifier = str(uuid4())
        conn.execute(
            text("""
            INSERT INTO sw.messages(tenant_id,run_id,id,body)
            VALUES(:tenant,:run,:id,CAST(:body AS jsonb))
        """),
            {**self._keys, "id": identifier, "body": pack(message.recorded())},
        )
        return identifier

    def record_input_message(self, conn: Connection, message: Message) -> str:
        return self._message(conn, message)

    def append_message(self, message: Message) -> str:
        if message.role == "assistant":
            return self.record_assistant(message)
        with self.execution_scope() as conn:
            return self._message(conn, message)

    def prior_turns(self) -> tuple[Message, ...]:
        """Include finished user-visible exchanges without reintroducing old tool calls."""
        from stellarweaver.web.answer_resolution import resolve_runs_in_connection

        with scoped(self.engine, self.tenant) as conn:
            rows = (
                conn.execute(
                    text(f"""
                SELECT r.id::text AS run_id, r.status, r.outcome,
                    left(r.prompt,8000) AS prompt,
                    ARRAY(SELECT i.content FROM sw.run_inputs i WHERE i.run_id=r.id
                          AND i.kind='steer' AND i.message_id IS NOT NULL ORDER BY i.position) AS updates,
                    (SELECT m.body->>'content' FROM sw.messages m
                     WHERE m.run_id=r.id AND m.body->>'role'='assistant'
                       AND m.body->'tool_calls'='[]'::jsonb
                     ORDER BY m.position DESC LIMIT 1) AS fallback_answer
                FROM sw.runs r WHERE r.session_id=:session AND r.id<>:run
                    AND r.status='completed' AND r.review IS NULL AND r.undo IS NULL
                    {AFTER_CONTEXT_RESET}
                ORDER BY r.created_at DESC,r.id DESC LIMIT 8
                """),
                    self._keys,
                )
                .mappings()
                .all()
            )
            inputs = [
                {
                    "run_id": row["run_id"],
                    "status": row["status"],
                    "outcome": row["outcome"],
                    "final_text": row["fallback_answer"],
                    "is_review": False,
                    "is_undo": False,
                }
                for row in rows
            ]
            resolved_map = resolve_runs_in_connection(conn, self.tenant, inputs)
        exchanges: list[Message] = []
        for row in reversed(rows):
            resolved = resolved_map.get(row["run_id"])
            raw_answer = (
                resolved.effective_continuation(limit=12000)
                if resolved is not None
                else (row["fallback_answer"] or "")
            )
            answer = raw_answer[:12000] if raw_answer else ""
            if not answer:
                continue
            exchanges.append(Message("user", row["prompt"]))
            for update in row["updates"]:
                exchanges.append(Message("user", update))
            exchanges.append(Message("assistant", answer))
        return tuple(exchanges)

    def selected_skills(self) -> list[JSONDict]:
        with scoped(self.engine, self.tenant) as conn:
            selected: list[JSONDict] = conn.execute(
                text("SELECT skills FROM sw.runs WHERE id=:run"), self._keys
            ).scalar_one()
            return selected

    def prior_test_grants(self) -> list[JSONDict]:
        with scoped(self.engine, self.tenant) as conn:
            return list(
                conn.execute(
                    text("""
                    SELECT o.decision FROM sw.operations o JOIN sw.runs r
                        ON (r.tenant_id,r.id)=(o.tenant_id,o.run_id)
                    WHERE r.session_id=:session AND r.id<>:run AND o.intent IS NOT NULL
                        AND o.decision->'session_test_grant'='true'::jsonb
                    ORDER BY r.created_at DESC LIMIT 256
                """),
                    self._keys,
                ).scalars()
            )

    def latest_interruption(self) -> JSONDict | None:
        with scoped(self.engine, self.tenant) as conn:
            previous = (
                conn.execute(
                    text("""
                SELECT id,status,outcome FROM sw.runs WHERE session_id=:session AND id<>:run
                ORDER BY created_at DESC,id DESC LIMIT 1
                """),
                    self._keys,
                )
                .mappings()
                .first()
            )
            if previous is None or previous["status"] != "interrupted":
                return None
            outcome = previous["outcome"] or {}
            recovery = outcome.get("recovery")
            if isinstance(recovery, dict):
                return {
                    "previous_run_id": str(previous["id"]),
                    "unfinished_tools": outcome.get("unfinished_tools", 0),
                    "operations": recovery["operations"],
                    "requires_attention": recovery["requires_attention"],
                    "cancelled_approvals": recovery["cancelled_approvals"],
                }
            return {
                "previous_run_id": str(previous["id"]),
                "unfinished_tools": outcome.get("unfinished_tools", 0),
                "operations": unconfirmed_operations(conn, str(previous["id"])),
            }

    def record_assistant(self, message: Message) -> str:
        if message.role != "assistant" or len({c.call_id for c in message.tool_calls}) != len(
            message.tool_calls
        ):
            raise SessionError("Invalid assistant tool round")
        with self.execution_scope() as conn:
            identifier = self._message(conn, message)
            for call in message.tool_calls:
                conn.execute(
                    text("""
                    INSERT INTO sw.operations(tenant_id,run_id,id,assistant_id,call_id,tool_name,args)
                    VALUES(:tenant,:run,:id,:assistant,:call,:name,:args)
                """),
                    {
                        **self._keys,
                        "id": str(uuid4()),
                        "assistant": identifier,
                        "call": call.call_id,
                        "name": call.name,
                        "args": call.arguments_json,
                    },
                )
            self.add_event_in_transaction(conn, "assistant.completed", message.recorded())
            return identifier

    def operation_id_for(self, assistant_id: str, call_id: str) -> str:
        with scoped(self.engine, self.tenant) as conn:
            return str(
                conn.execute(
                    text("""
                SELECT id FROM sw.operations WHERE run_id=:run AND assistant_id=:assistant AND call_id=:call
            """),
                    {**self._keys, "assistant": assistant_id, "call": call_id},
                ).scalar_one()
            )

    def _transition(self, assistant: str, payload: JSONDict, *, intent: bool) -> AgentEvent:
        allowed = payload.get("decision") == "allow"
        with self.execution_scope() as conn:
            params = {
                **self._keys,
                "id": payload["operation_id"],
                "assistant": assistant,
                "call": payload["call_id"],
                "payload": pack(payload),
            }
            if intent:
                active = conn.execute(
                    text("""
                    SELECT status='active' AND NOT cancel_requested FROM sw.runs
                    WHERE id=:run FOR UPDATE
                """),
                    params,
                ).scalar_one()
                if not active:
                    raise asyncio.CancelledError()
                # This lock also serializes submission. Never start a stale plan, even
                # if its permission was already consumed while the user was typing.
                if inputs.pending(conn, self.run_id):
                    raise inputs.superseded()
                if self.delivery is not None:
                    self.delivery.started(payload)
                query = """
                    UPDATE sw.operations SET state='started',intent=CAST(:payload AS jsonb)
                    WHERE run_id=:run AND id=:id AND assistant_id=:assistant AND call_id=:call
                      AND state='approved' AND decision->>'decision'='allow' RETURNING id
                """
            else:
                query = """
                    UPDATE sw.operations SET state=:state,decision=CAST(:payload AS jsonb)
                    WHERE run_id=:run AND id=:id AND assistant_id=:assistant AND call_id=:call
                      AND state IN ('planned','approved') RETURNING id
                """
                params["state"] = "approved" if allowed else "planned"
            if conn.execute(text(query), params).scalar_one_or_none() is None:
                raise SessionError("Tool event did not match an eligible operation")
            return self.add_event_in_transaction(
                conn, "tool.started" if intent else "tool.authorization", payload
            )

    def record_approved(self, assistant_id: str, payload: JSONDict) -> AgentEvent:
        return self._transition(assistant_id, payload, intent=False)

    def record_intent(self, assistant_id: str, payload: JSONDict) -> AgentEvent:
        return self._transition(assistant_id, payload, intent=True)

    def record_result(self, assistant_id: str, result: ToolResult) -> AgentEvent:
        params = {**self._keys, "assistant": assistant_id, "id": result.operation_id}
        body = pack(asdict(result))
        with self.execution_scope() as conn:
            row = (
                conn.execute(
                    text("""
                SELECT * FROM sw.operations WHERE run_id=:run AND assistant_id=:assistant AND id=:id FOR UPDATE
            """),
                    params,
                )
                .mappings()
                .one()
            )
            if (row["call_id"], row["tool_name"]) != (result.call_id, result.tool_name):
                raise SessionError("Tool result does not match its planned call")
            if row["result"] is not None:
                if row["result"] != json.loads(body):
                    raise SessionError("A final tool result cannot be overwritten")
                return AgentEvent(**row["result_event"])
            if result.status == "ok" and row["state"] != "started":
                raise SessionError("Successful tool result requires persisted intent")
            event = self.add_event_in_transaction(conn, "tool.completed", asdict(result))
            conn.execute(
                text("""
                UPDATE sw.operations SET state=:status,result=CAST(:body AS jsonb),result_event=CAST(:event AS jsonb)
                WHERE run_id=:run AND id=:id
            """),
                {**params, "status": result.status, "body": body, "event": pack(asdict(event))},
            )
            self._message(conn, Message("tool", body, tool_call_id=result.call_id))
        if self.delivery is not None:
            self.delivery.result(result)
            if (self.direct and result.tool_name in {"create_file","edit_file","apply_patch"}
                    and (result.status=="unknown" or result.data.get("code") in {
                        "FILE_CHANGED","PATCH_BASE_CHANGED","AUTHORIZATION_CHANGED","FILE_EXISTS",
                    })):
                self.direct_conflict=self.direct_conflict or "DIRECT_CONFLICT"
            if not self.direct and (
                (
                    result.tool_name in {"edit_file", "create_file", "apply_patch"}
                    and result.status == "ok"
                )
                or result.tool_name in {"run_command", "run_tests", "check_syntax", "run_linter"}
            ):
                prepared: tuple[JSONDict, str] | None = None
                try:
                    prepared = self.delivery.prepare_live_diff_if_changed()
                except (ToolError, OSError, ValueError):
                    # Live diff calculation is advisory UI telemetry; never fail a run or mask DB errors.
                    prepared = None
                if prepared is not None:
                    live, live_fp = prepared
                    if (
                        live["total_files"] > 0
                        or self.delivery.edits > 0
                        or self.delivery.live_revision > 0  # Publish recovery to an empty worktree.
                        or live.get("diff_status") != "complete"
                    ):
                        with self.execution_scope() as conn:
                            self.add_event_in_transaction(conn, "diff.updated", live)
                        self.delivery.commit_live_diff_fingerprint(live_fp)
        return event

    def load_events(self) -> tuple[AgentEvent, ...]:
        with scoped(self.engine, self.tenant) as conn:
            return tuple(
                AgentEvent(**item)
                for item in conn.execute(
                    text("""
                SELECT event FROM sw.events WHERE run_id=:run ORDER BY seq
            """),
                    self._keys,
                ).scalars()
            )

    def write_checkpoint(self, summary: JSONDict, through_event_seq: int) -> str:
        identifier = str(uuid4())
        with self.execution_scope() as conn:
            conn.execute(
                text("""
                INSERT INTO sw.checkpoints VALUES (:tenant,:run,:id,:seq,CAST(:summary AS jsonb))
            """),
                {
                    **self._keys,
                    "id": identifier,
                    "seq": through_event_seq,
                    "summary": pack(summary),
                },
            )
            self.add_event_in_transaction(
                conn,
                "context.checkpoint",
                {"checkpoint_id": identifier, "through_event_seq": through_event_seq},
            )
        return identifier

    def finish_run(self, outcome: JSONDict, event_type: str) -> AgentEvent:
        if self.model_quota_exhausted:
            outcome = {**outcome, "error_code": "WEEKLY_MODEL_QUOTA", "failure_phase": "model"}
        if self.connection_interrupted:
            with self.execution_scope() as conn:
                return self.interrupt(conn, "WORKER_CONNECTION_LOST")
        if event_type == "run.failed" and self.retry_guard.stopped:
            outcome = {**outcome, "error_code": "MODEL_RETRY_LIMIT", "failure_phase": "model"}
        if event_type == "run.failed" and "error_code" not in outcome:
            outcome = {
                **outcome,
                "error_code": "MODEL_REQUEST_FAILED"
                if self.model_request_failed
                else "RUN_EXECUTION_FAILED",
                "failure_phase": "model" if self.model_request_failed else "runtime",
            }
        if self.direct and self.direct_conflict and event_type in {"run.completed","run.failed"}:
            event_type = "run.failed"
            outcome = {**outcome, "run_status": "failed", "task_assessment": "partial",
                       "error_code": self.direct_conflict, "failure_phase": "runtime"}
        # Compute expensive filesystem/Git delivery reports and snapshots OUTSIDE the DB
        # FOR UPDATE transaction so we never hold row locks or hit 5s statement_timeout.
        delivery = self.delivery
        report = None
        if delivery is not None:
            report = delivery.report(self.run_id, outcome)
            if self.direct:
                report["direct_edit"]=True
                if self.direct_conflict:
                    report["direct_conflict"]=self.direct_conflict
            if self.isolated and not self.direct:
                try:
                    report["review"] = candidate(self.workspace)
                except ToolError as exc:
                    report["review_error"] = exc.code
            attach_candidate_proof(report, delivery)
            outcome = {**outcome, "verification_status": report["verification"]}
        with ExitStack() as cleanup:
            staging = None
            workspace_snapshot = None
            if (
                self.snapshot_enabled
                and outcome["run_status"] == "completed"
                and not outcome.get("unfinished_tools")
                and not self.cancellation_requested()
            ):
                # Keep slow Git and archive work outside the transaction. A stale
                # attempt may finish staging but must never reserve history.tar.
                parent = self.artifacts_dir.parent
                if parent.resolve() == parent:
                    try:
                        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        staging = Path(cleanup.enter_context(
                            tempfile.TemporaryDirectory(dir=parent, prefix=".snapshot-")
                        ))
                    except OSError:
                        pass  # Snapshot unavailability must not discard the primary answer.
                if staging is not None:
                    workspace_snapshot = capture_workspace(
                        self.workspace, staging, expected_sha256=(report or {}).get("final_sha256")
                    )
            request = self._writeback_request(outcome, report, workspace_snapshot)
            with self.execution_scope(lock_job=workspace_snapshot is not None) as conn:
                return self.finish_in_transaction(
                    conn, outcome, event_type, report, workspace_snapshot, request, staging=staging
                )

    def _writeback_request(
        self, outcome: JSONDict, report: JSONDict | None, workspace_snapshot: JSONDict | None
    ) -> JSONDict | None:
        delivery = self.delivery
        request = None
        if self.writeback_policy in {"manual", "auto"} and delivery and report:
            from stellarweaver.web import writeback

            try:
                previous = writeback.outstanding(
                    self.engine, self.tenant, self.session_id, self.run_id
                )
            except ValueError:
                previous = None
            request = writeback.request_for(
                self.writeback_policy,
                delivery.baseline,
                report,
                workspace_snapshot,
                outcome,
                workspace=self.workspace,
                previous=previous,
                checkout=self.project_checkout,
            )
        return request

    def _interrupted_operations(
        self, conn: Connection, unconfirmed: list[JSONDict]
    ) -> list[JSONDict]:
        """Observe unfinished work without manufacturing a final tool result."""
        rows = (
            conn.execute(
                text("""
                SELECT id::text AS operation_id,tool_name,state,intent,direct_request
                FROM sw.operations WHERE run_id=:run
                  AND ((state IN ('planned','approved','started') AND result IS NULL)
                       OR (state='unknown' AND intent IS NOT NULL))
                ORDER BY CASE WHEN state IN ('started','unknown') THEN 0 ELSE 1 END,id
                LIMIT 100
            """),
                self._keys,
            )
            .mappings()
            .all()
        )
        write_tools = {"edit_file", "create_file", "apply_patch"}
        workspace = None
        from stellarweaver.web import direct

        direct_root = direct.recovery_root(conn, self.run_id) if self.direct else None
        if (
            self.isolated
            and not self.direct
            and any(row["state"] == "started" and row["tool_name"] in write_tools for row in rows)
        ):
            try:
                root = saved_worktree(
                    self.artifacts_dir.parent.parent.resolve(), self.tenant, self.session_id
                )
                workspace = Workspace(root)
                workspace.protect(self.directory)
            except (ToolError, OSError, ValueError):
                pass
        operations: list[JSONDict] = []
        for row in rows:
            state, name = row["state"], row["tool_name"]
            intent = row["intent"] or {}
            details: JSONDict = {}
            if self.direct and state in {"started", "unknown"} and name in write_tools:
                operations.append(
                    {
                        "operation_id": row["operation_id"],
                        "tool_name": name,
                        "previous_state": state,
                        "path": intent.get("path"),
                        **direct.observe(direct_root, intent, row["direct_request"]),
                    }
                )
                continue
            if state == "started" and name in write_tools:
                if workspace is None:
                    details = {"code": "RECOVERY_WORKTREE_UNAVAILABLE", "actual_state": "unavailable"}
                elif name == "apply_patch":
                    _, _, details = inspect_patch(workspace, intent)
                else:
                    _, _, details = inspect_file(workspace, intent, require_mode=True)
            classification = recovery_classification(state, details)
            operations.append(
                {
                    "operation_id": row["operation_id"],
                    "tool_name": name,
                    "previous_state": state,
                    "path": intent.get("path"),
                    "recovery_classification": classification,
                    "requires_attention": classification in {"unknown", "conflict"},
                    **{
                        key: details[key]
                        for key in ("code", "actual_state", "actual_sha256", "mode_verified", "files_observed")
                        if key in details
                    },
                }
            )
        captured = {item["operation_id"] for item in operations}
        operations.extend(
            {
                "operation_id": item["operation_id"],
                "tool_name": item["tool_name"],
                "path": item.get("path"),
                "previous_state": "started",
                "recovery_classification": "unknown",
                "requires_attention": True,
            }
            for item in unconfirmed
            if item["operation_id"] not in captured
        )
        return operations

    def interrupt(self, conn: Connection, reason: str) -> AgentEvent:
        counts = conn.execute(
            text("""
            SELECT count(*) FILTER (WHERE state='started') AS unfinished,
                   count(*) FILTER (WHERE result IS NOT NULL) AS recorded
            FROM sw.operations WHERE run_id=:run
        """),
            self._keys,
        ).one()
        cancelled_approvals = conn.execute(
            text("""
            SELECT count(*) FROM sw.approvals WHERE run_id=:run AND state IN ('pending','approved')
        """),
            self._keys,
        ).scalar_one()
        unconfirmed = unconfirmed_operations(conn, self.run_id)
        unfinished = max(counts.unfinished, len(unconfirmed))
        operations = self._interrupted_operations(conn, unconfirmed)
        return self.finish_in_transaction(
            conn,
            {
                "run_status": "interrupted",
                "verification_status": "unknown" if unfinished else "not_run",
                "error_code": reason,
                "failure_phase": "tool" if unfinished else "approval" if cancelled_approvals else "worker",
                "unfinished_tools": unfinished,
                "recorded_results": counts.recorded,
                "recovery": {
                    "operations": operations,
                    "requires_attention": (
                        unfinished > len(operations) or any(item["requires_attention"] for item in operations)
                    ),
                    "cancelled_approvals": cancelled_approvals,
                },
            },
            "run.interrupted",
        )

    def finish_in_transaction(
        self,
        conn: Connection,
        outcome: JSONDict,
        event_type: str,
        report: JSONDict | None = None,
        workspace_snapshot: JSONDict | None = None,
        request: JSONDict | None = None,
        *,
        staging: Path | None = None,
    ) -> AgentEvent:
        cancelled = conn.execute(
            text(
                "SELECT cancel_requested FROM sw.runs WHERE id=:run AND status='active' FOR UPDATE"
            ),
            self._keys,
        ).scalar_one_or_none()
        if cancelled is None:
            raise SessionError("Run is no longer active")
        if event_type == "run.cancelled" or (cancelled and event_type != "run.interrupted"):
            event_type = "run.cancelled"
            outcome = {**outcome, "run_status": "cancelled"}
            workspace_snapshot = None
            if report is not None:
                report["run_status"] = "cancelled"
                reconcile_final_verification(
                    report,
                    outcome,
                    verification=(
                        "stale" if report.get("verification") == "passed" else str(report.get("verification"))
                    ),
                    reason="run_cancelled" if report.get("verification") in {"passed", "stale"} else None,
                    clear_snapshot_binding=True,
                    force_unsafe=True,
                )
            request = None
        if staging is not None and workspace_snapshot is not None:
            if not publish_staged_workspace(staging, self.artifacts_dir):
                workspace_snapshot = None
                if request is not None:
                    request = {"status": "blocked"}
        if event_type == "run.failed":
            summary_text = local_report(outcome, report, direct=self.direct, isolated=self.isolated)
            if summary_text:
                outcome = {**outcome, "local_report": summary_text}
        if (
            conn.execute(
                text("""
            UPDATE sw.runs SET status=:status,outcome=CAST(:outcome AS jsonb),report=CAST(:report AS jsonb),
                workspace_snapshot=CAST(:workspace_snapshot AS jsonb),writeback=CAST(:writeback AS jsonb)
            WHERE id=:run AND status='active' RETURNING id
        """),
                {
                    **self._keys,
                    "status": outcome["run_status"],
                    "outcome": pack(outcome),
                    "report": pack(report) if report is not None else None,
                    "workspace_snapshot": pack(workspace_snapshot)
                    if workspace_snapshot is not None
                    else None,
                    "writeback": pack(request) if request else None,
                },
            ).scalar_one_or_none()
            is None
        ):
            raise SessionError("Run is no longer active")
        conn.execute(
            text("""
            UPDATE sw.approvals SET state='cancelled' WHERE run_id=:run AND state IN ('pending','approved')
        """),
            self._keys,
        )
        conn.execute(
            text("UPDATE sw.run_jobs SET state='done' WHERE run_id=:run AND state<>'done'"),
            self._keys,
        )
        verification_summary = (
            report.get("verification_summary") if isinstance(report, dict) else None
        )
        verification_safe = (
            bool(verification_summary.get("safe_to_continue", True))
            if isinstance(verification_summary, dict)
            else outcome.get("verification_status") not in {"failed", "timed_out", "cancelled"}
        )
        inputs.settle(
            self,
            conn,
            event_type == "run.completed"
            and not outcome.get("unfinished_tools")
            and not outcome.get("error_code")
            and outcome.get("task_assessment") != "partial"
            and outcome.get("verification_status") not in {"failed", "timed_out", "cancelled"}
            and verification_safe,
        )
        summary = self.pending_acceptance
        if summary is not None:
            finished = event_type == "run.completed" and not (
                outcome.get("unfinished_tools") or outcome.get("error_code")
            )
            reconcile(summary, str(outcome["run_status"]) if finished else "incomplete", report)
            self.add_event_in_transaction(conn, "acceptance.finalized", summary)
        receipt = read_run_receipt(conn, self.run_id, outcome)
        if receipt is not None:
            self.add_event_in_transaction(conn, "run.receipt", receipt)
        if (
            event_type == "run.completed"
            and not outcome.get("unfinished_tools")
            and not outcome.get("error_code")
            and self.auto_title
            and outcome.get("task_assessment") != "partial"
        ):
            title = update_thread_title(
                conn, tenant=self.tenant, session=self.session_id, run_id=self.run_id,
                fallback="普通对话" if self.chat else "项目任务",
            )
            if title is not None:
                self.add_event_in_transaction(conn, "thread.title_updated", {"title": title})
        return self.add_event_in_transaction(conn, event_type, outcome)
