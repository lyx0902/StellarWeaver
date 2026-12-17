"""Small asynchronous chat controller with testable, cleanup-aware cancellation."""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Awaitable, Callable
from types import FrameType
from typing import Any

from stellarweaver.domain import RunOutcome
from stellarweaver.ui.console import TerminalUI
from stellarweaver.ui.steering import CliSteeringInbox, TerminalFocusController

PromptReader = Callable[[str], Awaitable[str]]
RunCaller = Callable[[str, bool], Awaitable[RunOutcome]]
StatusReader = Callable[[], str]
CommandCaller = Callable[[str, str], Awaitable[str]]


class ChatLoop:
    """Keep input and one managed agent task in one event loop.

    The injected run caller reuses the same agent, policy and session. A second
    interrupt requests exit *after* the first cancellation's cleanup finishes.
    """

    def __init__(
        self,
        reader: PromptReader,
        run: RunCaller,
        ui: TerminalUI,
        status: StatusReader,
        *,
        install_signal_handler: bool = True,
        command: CommandCaller | None = None,
        steering: CliSteeringInbox | None = None,
        concurrent_input: bool = False,
        focus: TerminalFocusController | None = None,
    ) -> None:
        self.reader = reader
        self.run_task = run
        self.ui = ui
        self.status = status
        self.install_signal_handler = install_signal_handler
        self.command = command
        self.steering = steering
        self.concurrent_input = concurrent_input and steering is not None
        self.focus = focus
        self.active: asyncio.Task[RunOutcome | str] | None = None
        self.exit_requested = False
        self._interrupts = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._signal_wakeup: asyncio.TimerHandle | None = None
        self._input_reader_task: asyncio.Task[str] | None = None

    def interrupt(self) -> None:
        """Run on the event-loop thread; never interrupt cleanup a second time."""
        if self.active is None or self.active.done():
            return
        self._interrupts += 1
        if self._interrupts == 1:
            self.active.cancel()
        else:
            self.exit_requested = True

    def _signal(self, signum: int, frame: FrameType | None) -> None:
        del signum, frame
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self.interrupt)

    def _signal_tick(self) -> None:
        """Wake a Windows Proactor wait so Python can dispatch pending SIGINT.

        A timer callback keeps the interpreter responsive while the only work
        is an otherwise idle network request or child-process pipe. It does not
        cancel the task and remains active during cancellation cleanup.
        """
        self._signal_wakeup = None
        if self._loop is not None and self.active is not None and not self.active.done():
            self._signal_wakeup = self._loop.call_later(0.1, self._signal_tick)

    async def _run(
        self, text: str, continued: bool, *, is_command: bool = False
    ) -> RunOutcome | str:
        if is_command:
            parts = text.split(maxsplit=1)
            name, argument = parts[0], parts[1] if len(parts) == 2 else ""
            if self.command is None:
                return "This command is unavailable in this chat."
            return await self.command(name, argument.strip())
        return await self.run_task(text, continued)

    def _format_queue(self) -> str:
        if self.steering is None:
            return "Follow-up queue is unavailable in this chat."
        queued = self.steering.list_queue()
        if not queued:
            return "Follow-up queue is empty."
        lines = [f"Queued follow-ups ({len(queued)}):"]
        for idx, item in enumerate(queued, start=1):
            lines.append(f"  {idx}. {item['content']}")
        return "\n".join(lines)

    def _handle_queue_command(self, text: str, *, active: bool) -> bool:
        if self.steering is None:
            return False
        parts = text.split(maxsplit=1)
        cmd = parts[0]
        arg = parts[1].strip() if len(parts) == 2 else ""
        if cmd == "/steer":
            if not active:
                self.ui.notice("No active task to steer. Send a prompt directly or use /queue.")
                return True
            if not arg:
                self.ui.notice("Use /steer TEXT to adjust the active run.")
                return True
            try:
                self.steering.submit_steer(arg)
                self.ui.notice("Steering update accepted for the current run.")
            except ValueError as exc:
                self.ui.notice(str(exc))
            return True
        if cmd == "/queue":
            if not arg:
                self.ui.notice(self._format_queue())
                return True
            try:
                self.steering.submit_follow_up(arg)
                count = len(self.steering.list_queue())
                self.ui.notice(f"Queued follow-up #{count}.")
            except ValueError as exc:
                self.ui.notice(str(exc))
            return True
        if cmd == "/unqueue":
            if not arg:
                self.ui.notice("Use /unqueue INDEX or /unqueue all.")
                return True
            try:
                removed = self.steering.unqueue(arg)
                self.ui.notice(f"Removed {len(removed)} queued follow-up(s).")
            except ValueError as exc:
                self.ui.notice(str(exc))
            return True
        if cmd == "/cancel":
            if active:
                self.interrupt()
                self.ui.notice("Cancellation requested for the current run.")
            else:
                self.ui.notice("No active task to cancel.")
            return True
        return False

    async def _pause_active_reader(self) -> None:
        task = self._input_reader_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _active_input_pump(self) -> None:
        assert self.steering is not None
        while self.active is not None and not self.active.done():
            if self.focus is not None:
                await self.focus.wait_until_released()
            if self.active is None or self.active.done():
                return
            async def _read_line() -> str:
                return await self.reader("[active] /steer|/queue|/cancel> ")

            read_task: asyncio.Task[str] = asyncio.create_task(_read_line())
            self._input_reader_task = read_task
            try:
                raw = await read_task
            except asyncio.CancelledError:
                if self.focus is not None and self.focus.approval_active:
                    # Yield terminal focus to the approval prompt, then resume once released.
                    continue
                return
            except EOFError:
                return
            except KeyboardInterrupt:
                self.interrupt()
                continue
            finally:
                if self._input_reader_task is read_task:
                    self._input_reader_task = None
            text = raw.strip()
            if not text:
                continue
            if text == "/status":
                self.ui.notice(self.status())
                continue
            if text.startswith("/"):
                if self._handle_queue_command(text, active=True):
                    continue
                self.ui.notice("During a run, use /steer, /queue, /unqueue, /cancel, or /status.")
                continue
            try:
                self.steering.submit_steer(text)
                self.ui.notice("Steering update accepted for the current run.")
            except ValueError as exc:
                self.ui.notice(str(exc))

    async def _execute_one(self, text: str, continued: bool, *, is_command: bool) -> RunOutcome | str | None:
        self._interrupts = 0
        self.active = asyncio.create_task(self._run(text, continued, is_command=is_command))
        pump: asyncio.Task[None] | None = None
        if self.concurrent_input and not is_command:
            if self.focus is not None:
                self.focus.bind_reader_pause(self._pause_active_reader)
            pump = asyncio.create_task(self._active_input_pump())
        previous_handler: Any = None
        owns_handler = self.install_signal_handler and (
            threading.current_thread() is threading.main_thread()
        )
        if owns_handler:
            previous_handler = signal.signal(signal.SIGINT, self._signal)
            self._signal_tick()
        outcome: RunOutcome | str | None = None
        try:
            outcome = await self.active
            if isinstance(outcome, RunOutcome):
                self.ui.outcome(outcome)
            else:
                self.ui.notice(outcome)
        except asyncio.CancelledError:
            # A conforming Agent returns a cancelled outcome after cleanup.
            # Still restore the signal handler when an injected caller raises.
            self.ui.notice("Task cancelled.")
        finally:
            if pump is not None:
                pump.cancel()
                await self._pause_active_reader()
                await asyncio.gather(pump, return_exceptions=True)
                if self.focus is not None:
                    self.focus.bind_reader_pause(None)
            if self._signal_wakeup is not None:
                self._signal_wakeup.cancel()
                self._signal_wakeup = None
            if owns_handler:
                signal.signal(signal.SIGINT, previous_handler)
            self.active = None
        return outcome

    async def run(self) -> int:
        self._loop = asyncio.get_running_loop()
        continued = False
        idle_interrupts = 0
        self.ui.notice(
            "Persistent chat. /help for commands; /exit to finish. "
            "Budgets reset for each submitted task; conversation and scoped approvals persist."
        )
        pending_auto_task: str | None = None
        while True:
            if pending_auto_task is not None:
                text = pending_auto_task
                pending_auto_task = None
                is_command = False
            else:
                try:
                    text = (await self.reader("StellarWeaver> ")).strip()
                except EOFError:
                    return 0
                except KeyboardInterrupt:
                    idle_interrupts += 1
                    if idle_interrupts >= 2:
                        return 130
                    self.ui.notice("Input cleared. Press Ctrl+C again to exit.")
                    continue
                if not text:
                    continue
                idle_interrupts = 0
                if text in {"/exit", "/quit"}:
                    return 0
                if text == "/help":
                    self.ui.notice(
                        "/help: show commands; /status: show model, session and budgets; "
                        "/model [NAME]: inspect or switch model; /plan [build]: select read-only or restore initial policy; "
                        "/diff: inspect changes; /compact: compress current context; /undo: undo verified built-in edits; "
                        "/skill NAME: load an explicit skill; /clear: begin a new context boundary; "
                        "/steer TEXT: adjust an active run; /queue [TEXT]: list or enqueue follow-up tasks; "
                        "/unqueue INDEX|all: remove queued follow-ups; /cancel: stop an active run; "
                        "/exit: close chat. Ctrl+C cancels a task and returns to input."
                    )
                    continue
                if text == "/status":
                    self.ui.notice(self.status())
                    continue
                if text.split(maxsplit=1)[0] in {"/steer", "/queue", "/unqueue", "/cancel"}:
                    if self._handle_queue_command(text, active=False):
                        continue
                    self.ui.notice("Steering and queue commands require an interactive chat inbox.")
                    continue
                is_command = text.startswith("/")
                if is_command and text.split(maxsplit=1)[0] not in {
                    "/model",
                    "/plan",
                    "/diff",
                    "/compact",
                    "/undo",
                    "/skill",
                    "/clear",
                }:
                    self.ui.notice("Unknown command. Use /help.")
                    continue

            outcome = await self._execute_one(text, continued, is_command=is_command)
            if not is_command:
                continued = True
                if self.steering is not None:
                    self.steering.expire_pending_steers("run_ended")
                    succeeded = (
                        isinstance(outcome, RunOutcome)
                        and outcome.run_status == "completed"
                        and outcome.task_assessment != "partial"
                        and outcome.verification_status != "failed"
                        and not self.exit_requested
                    )
                    if succeeded:
                        next_item = self.steering.pop_next_follow_up()
                        if next_item is not None:
                            pending_auto_task = str(next_item["content"])
                            self.ui.notice(f"Starting queued follow-up: {pending_auto_task}")
                    else:
                        reason = (
                            outcome.run_status
                            if isinstance(outcome, RunOutcome)
                            else "cancelled"
                        )
                        paused = self.steering.pause_queue(reason)
                        if paused:
                            self.ui.notice(
                                f"Paused {len(paused)} queued follow-up(s) because the run ended with {reason}."
                            )
            if self.exit_requested:
                return 130
