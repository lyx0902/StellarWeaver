"""Local CLI steering inbox, follow-up queue, and terminal approval focus gate."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from stellarweaver.domain import JSONDict, Message
from stellarweaver.session.store import SessionStore, now
from stellarweaver.tools.workspace import ToolError

MAX_INPUT_LENGTH = 8000
MAX_QUEUE_ITEMS = 64

ApprovalCallable = Callable[[dict[str, Any]], Awaitable[str]]


def _validate_content(value: str) -> str:
    if not value.strip() or "\x00" in value or len(value) > MAX_INPUT_LENGTH:
        raise ValueError(f"Input must be non-empty, without NUL bytes, and <= {MAX_INPUT_LENGTH} chars.")
    return value.strip()


class CliSteeringInbox:
    """SQLite-backed (or in-memory) CLI steering + follow-up queue implementing SteeringSource."""

    def __init__(self, store: SessionStore | None = None) -> None:
        self.store = store
        self._closed = False
        self._memory_items: list[JSONDict] = []
        self._steer_notify: asyncio.Event | None = None

    def _run_id(self) -> str:
        return self.store.run_id if self.store is not None else "local"

    def _event_signal(self) -> asyncio.Event:
        if self._steer_notify is None:
            self._steer_notify = asyncio.Event()
        return self._steer_notify

    def reset_for_run(self) -> None:
        self._closed = False
        if self._steer_notify is not None and not self.pending():
            self._steer_notify.clear()

    def _emit(self, kind: str, payload: JSONDict) -> None:
        if self.store is not None:
            self.store.append_event(kind, payload)

    def submit_steer(self, content: str) -> JSONDict:
        body = _validate_content(content)
        if self._closed:
            raise ValueError("Current run is closing and no longer accepts steering updates.")
        run_id = self._run_id()
        if self.store is not None:
            if len(self.store.list_run_inputs(run_id=run_id)) >= MAX_QUEUE_ITEMS:
                raise ValueError(f"Run input limit ({MAX_QUEUE_ITEMS}) reached.")
            item = self.store.add_run_input("steer", body, run_id=run_id)
        else:
            if len([i for i in self._memory_items if i["run_id"] == run_id]) >= MAX_QUEUE_ITEMS:
                raise ValueError(f"Run input limit ({MAX_QUEUE_ITEMS}) reached.")
            item = {
                "id": uuid4().hex,
                "run_id": run_id,
                "kind": "steer",
                "content": body,
                "state": "pending",
                "created_at": now(),
                "injected_at": None,
                "message_id": None,
                "reason": None,
            }
            self._memory_items.append(item)
        self._emit("input.accepted", {"id": item["id"], "kind": "steer"})
        self._event_signal().set()
        return item

    def submit_follow_up(self, content: str) -> JSONDict:
        body = _validate_content(content)
        if len(self.list_queue()) >= MAX_QUEUE_ITEMS:
            raise ValueError(f"Follow-up queue limit ({MAX_QUEUE_ITEMS}) reached.")
        run_id = self._run_id()
        if self.store is not None:
            item = self.store.add_run_input("follow_up", body, run_id=run_id)
        else:
            item = {
                "id": uuid4().hex,
                "run_id": run_id,
                "kind": "follow_up",
                "content": body,
                "state": "pending",
                "created_at": now(),
                "injected_at": None,
                "message_id": None,
                "reason": None,
            }
            self._memory_items.append(item)
        self._emit("input.accepted", {"id": item["id"], "kind": "follow_up"})
        return item

    def _pending_steers(self) -> list[JSONDict]:
        run_id = self._run_id()
        if self.store is not None:
            return self.store.list_run_inputs(run_id=run_id, kind="steer", state="pending")
        return [
            item
            for item in self._memory_items
            if item["run_id"] == run_id and item["kind"] == "steer" and item["state"] == "pending"
        ]

    def pending(self) -> bool:
        return bool(self._pending_steers())

    def drain(self, *, closing: bool = False) -> list[Message]:
        batch = self._pending_steers()
        if not batch:
            if closing:
                self._closed = True
            if self._steer_notify is not None:
                self._steer_notify.clear()
            return []
        messages: list[Message] = []
        timestamp = now()
        for item in batch:
            msg = Message("user", str(item["content"]))
            message_id: str | None = None
            if self.store is not None:
                message_id = self.store.append_message(msg)
                self.store.update_run_input(
                    str(item["id"]),
                    "injected",
                    message_id=message_id,
                    injected_at=timestamp,
                )
            else:
                item["state"] = "injected"
                item["injected_at"] = timestamp
            self._emit("input.injected", {"id": item["id"], "kind": "steer"})
            messages.append(msg)
        if self._steer_notify is not None and not self.pending():
            self._steer_notify.clear()
        return messages

    def list_queue(self) -> list[JSONDict]:
        if self.store is not None:
            return self.store.list_run_inputs(kind="follow_up", state="pending")
        return [
            item
            for item in self._memory_items
            if item["kind"] == "follow_up" and item["state"] == "pending"
        ]

    def unqueue(self, selector: str) -> list[JSONDict]:
        queued = self.list_queue()
        arg = selector.strip().lower()
        if not queued:
            raise ValueError("Follow-up queue is empty.")
        if arg == "all":
            targets = list(queued)
        else:
            try:
                idx = int(arg)
            except ValueError as exc:
                raise ValueError("Use /unqueue <1-based-index> or /unqueue all.") from exc
            if idx < 1 or idx > len(queued):
                raise ValueError(f"Queue index {idx} out of range (1..{len(queued)}).")
            targets = [queued[idx - 1]]
        for item in targets:
            if self.store is not None:
                self.store.update_run_input(str(item["id"]), "withdrawn", reason="user_unqueued")
            else:
                item["state"] = "withdrawn"
                item["reason"] = "user_unqueued"
            self._emit("input.withdrawn", {"id": item["id"], "kind": "follow_up"})
        return targets

    def pop_next_follow_up(self) -> JSONDict | None:
        queued = self.list_queue()
        if not queued:
            return None
        first = queued[0]
        if self.store is not None:
            self.store.update_run_input(str(first["id"]), "scheduled")
        else:
            first["state"] = "scheduled"
        self._emit("input.scheduled", {"id": first["id"], "kind": "follow_up"})
        return first

    def pause_queue(self, reason: str) -> list[JSONDict]:
        queued = self.list_queue()
        if not queued:
            return []
        for item in queued:
            if self.store is not None:
                self.store.update_run_input(str(item["id"]), "paused", reason=reason)
            else:
                item["state"] = "paused"
                item["reason"] = reason
        self._emit("input.paused", {"reason": reason, "count": len(queued)})
        return queued

    def expire_pending_steers(self, reason: str = "run_ended") -> list[JSONDict]:
        pending_items = self._pending_steers()
        for item in pending_items:
            if self.store is not None:
                self.store.update_run_input(str(item["id"]), "expired", reason=reason)
            else:
                item["state"] = "expired"
                item["reason"] = reason
            self._emit("input.expired", {"id": item["id"], "kind": "steer", "reason": reason})
        if self._steer_notify is not None:
            self._steer_notify.clear()
        return pending_items

    async def wait_for_steer(self) -> None:
        if self.pending():
            return
        await self._event_signal().wait()

    def before_intent(self) -> None:
        """Synchronously fence tool start right before SQLite record_intent."""
        if self.pending():
            raise ToolError(
                "SUPERSEDED_BY_USER_INPUT",
                "Not executed. Replan after the user's update.",
            )


class TerminalFocusController:
    """Coordinate terminal stdin focus between concurrent ChatLoop input and tool approval."""

    def __init__(
        self,
        inbox: CliSteeringInbox,
        base_approve: ApprovalCallable,
    ) -> None:
        self.inbox = inbox
        self.base_approve = base_approve
        self._released = asyncio.Event()
        self._released.set()
        self._pause_reader: Callable[[], Awaitable[None]] | None = None

    def bind_reader_pause(self, callback: Callable[[], Awaitable[None]] | None) -> None:
        self._pause_reader = callback

    @property
    def approval_active(self) -> bool:
        return not self._released.is_set()

    async def wait_until_released(self) -> None:
        await self._released.wait()

    async def approve(self, invocation: dict[str, Any]) -> str:
        if self.inbox.pending():
            raise ToolError(
                "SUPERSEDED_BY_USER_INPUT",
                "Not executed. Replan after the user's update.",
            )
        self._released.clear()
        try:
            if self._pause_reader is not None:
                await self._pause_reader()
            if self.inbox.pending():
                raise ToolError(
                    "SUPERSEDED_BY_USER_INPUT",
                    "Not executed. Replan after the user's update.",
                )
            async def _run_approve() -> str:
                return await self.base_approve(invocation)

            approve_task: asyncio.Task[str] = asyncio.create_task(_run_approve())
            steer_task: asyncio.Task[None] = asyncio.create_task(self.inbox.wait_for_steer())
            try:
                done, pending = await asyncio.wait(
                    {approve_task, steer_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if steer_task in done and not approve_task.done():
                    raise ToolError(
                        "SUPERSEDED_BY_USER_INPUT",
                        "Not executed. Replan after the user's update.",
                    )
                if steer_task in done and self.inbox.pending():
                    raise ToolError(
                        "SUPERSEDED_BY_USER_INPUT",
                        "Not executed. Replan after the user's update.",
                    )
                return approve_task.result()
            finally:
                for task in (approve_task, steer_task):
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
        finally:
            self._released.set()
