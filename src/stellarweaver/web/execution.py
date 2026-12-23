"""Agent execution shared by the inline server and the queue worker."""

import asyncio
import json
import logging
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict, is_dataclass, replace
from pathlib import Path
from threading import Event
from typing import cast
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from stellarweaver.config import (
    AppConfig,
    HarnessConfig,
    ModelConfig,
    PolicyConfig,
    RetryConfig,
)
from stellarweaver.context.recall import register_recall_tool
from stellarweaver.domain import (
    AssistantReply,
    JSONDict,
    Message,
    RunOutcome,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolStatus,
)
from stellarweaver.extensions import ExtensionManager
from stellarweaver.policy.exposure import ExecutionBackend, build_capability_snapshot
from stellarweaver.policy.risk import fingerprint
from stellarweaver.providers.base import ModelProvider
from stellarweaver.providers.fake import FakeModel
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.loop import Agent
from stellarweaver.runtime.service import build_agent
from stellarweaver.runtime.soft_budget import SoftBudget
from stellarweaver.tools.web_search import configured_tavily_api_key, register_tavily_search
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web import db
from stellarweaver.web.approval import VERIFY_ARGV, ApprovalGate
from stellarweaver.web.continuation import evidence, evidence_context
from stellarweaver.web.inputs import WebInbox
from stellarweaver.web.isolation import DockerRunner
from stellarweaver.web.journal import JobOwnershipLost, PgJournal
from stellarweaver.web.models import build_web_model_config
from stellarweaver.web.offline import offline_repair_model
from stellarweaver.web.output_archive import register_output_readback
from stellarweaver.web.remote_runner import RemoteRunner
from stellarweaver.web.review import apply_selection
from stellarweaver.web.run_receipt import ADAPTIVE_ROUND_RETENTION, ENFORCE_RUN_BUDGET, run_settings
from stellarweaver.web.settings import WebDeploymentSettings, WebHarnessSettings
from stellarweaver.web.skills import SkillLibrary, configured_skill_roots, project_skill_root
from stellarweaver.web.undo import undo_edit

Runner = DockerRunner | RemoteRunner


def web_model_config(
    provider: str,
    context_window_tokens: int | None = None,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> ModelConfig:
    return build_web_model_config(
        provider,
        context_window_tokens,
        model=model,
        reasoning_effort=reasoning_effort,
    )


def web_retry_config() -> RetryConfig:
    return WebHarnessSettings.from_env().to_retry_config()


def web_harness_config(
    *,
    repair: bool,
    development_tools: bool,
    chat: bool = False,
) -> HarnessConfig:
    return WebHarnessSettings.from_env().to_harness_config(
        repair=repair,
        development_tools=development_tools,
        chat=chat,
    )


def offline_repository_model() -> FakeModel:
    return FakeModel(
        [
            AssistantReply(
                tool_calls=(ToolCall("offline-list", "list_files", '{"path":"."}'),),
                stop_reason="tool_calls",
            ),
            AssistantReply(
                "Offline demo finished. Inspect the actual file listing in the timeline."
            ),
        ]
    )


async def run(
    journal: PgJournal,
    prompt: str,
    stop: Event,
    provider: str,
    api_key: str | None,
    approval_ttl: float,
    runner: Runner | None,
    continuation: str | None,
    review: JSONDict | None,
    *,
    auto: bool = False,
    skill_roots: Sequence[tuple[str, Path]] | None = None,
    selected_skills: Sequence[JSONDict] | None = None,
    skill_project: Path | None = None,
    undo: JSONDict | None = None,
    context_window_tokens: int | None = None,
    model_name: str | None = None,
    reasoning_effort: str | None = None,
    web_snapshot: JSONDict | None = None,
    tavily_key: str | None = None,
) -> None:
    options = web_snapshot or {}
    repair = journal.delivery is not None
    if journal.delivery:
        journal.delivery.begin()
    harness_settings = (
        WebHarnessSettings.model_validate(web_snapshot["harness"])
        if web_snapshot
        else WebHarnessSettings.from_env()
    )
    native_search = web_snapshot["native_search"] if web_snapshot else True
    if web_snapshot:
        journal.auto_title = web_snapshot["auto_title"]
    if not web_snapshot:
        tavily_key = None if provider == "fake" else configured_tavily_api_key()
    elif not web_snapshot["tavily"] or provider == "fake":
        tavily_key = None
    config = AppConfig(
        model=web_model_config(
            provider,
            context_window_tokens,
            model=model_name,
            reasoning_effort=reasoning_effort,
        ),
        policy=PolicyConfig(preset=("auto" if auto else "ask") if repair else "read-only"),
        context=harness_settings.to_context_config(),
        retry=harness_settings.to_retry_config(),
        harness=harness_settings.to_harness_config(
            repair=repair,
            development_tools=bool(repair and runner and runner.isolation.development),
            chat=bool(journal.chat),
        ),
    )
    if (
        runner is not None
        and is_dataclass(runner)
        and not isinstance(runner, type)
        and (config.harness.pipeline_metrics or config.harness.incremental_sandbox_snapshots)
    ):
        runner = replace(
            runner,
            pipeline_metrics=config.harness.pipeline_metrics or runner.pipeline_metrics,
            incremental_snapshots=(
                config.harness.incremental_sandbox_snapshots or runner.incremental_snapshots
            ),
        )
    commands = runner.isolation.commands if runner else (tuple(VERIFY_ARGV),)
    if runner and journal.delivery is not None:
        journal.delivery.required_commands = commands
    model: ModelProvider | None = None
    agent: Agent | None = None
    task: asyncio.Task[None] | asyncio.Task[RunOutcome]
    purpose = "undo" if undo is not None else "reverify" if review is not None else "agent"
    settings_pending = False

    def record_settings(snapshot: JSONDict | None = None) -> None:
        nonlocal settings_pending
        settings_pending = False
        journal.append_event(
            "run.settings",
            run_settings(
                config,
                runner,
                purpose=purpose,
                continuation=continuation,
                approval_ttl=approval_ttl,
                metered=journal.metered and journal.member_id is not None,
                capability_snapshot=snapshot,
                web_snapshot=web_snapshot,
            ),
        )

    try:
        if stop.is_set() or (journal.claim is not None and journal.cancellation_requested()):
            raise asyncio.CancelledError()
        settings_pending = True
        if purpose != "agent":
            record_settings()
        if undo is not None:
            undo_edit(journal, undo)
            return
        if review is not None:
            assert runner is not None
            task = asyncio.create_task(verify_selection(journal, runner, review))
        else:
            if provider == "fake":
                if journal.chat:
                    model = FakeModel([AssistantReply("这是离线普通对话的演示回复。")])
                else:
                    model = offline_repair_model(commands) if repair else offline_repository_model()
                model.context_window_tokens = config.model.context_window_tokens
            else:
                assert api_key is not None
                model = OpenAICompatibleChatProvider(config.model, api_key)
            gate = ApprovalGate(
                journal,
                stop,
                approval_ttl,
                commands,
                development=config.harness.development_tools,
            )

            def on_delta(delta: TextDelta) -> None:
                for offset in range(0, len(delta.text), 4096):
                    journal.append_event(
                        "assistant.delta",
                        {
                            "content": delta.text[offset : offset + 4096],
                            "request_index": delta.request_index,
                        },
                    )

            budget = SoftBudget(
                config.model.model if provider != "fake" else "fake", lambda: journal.read_budget()
            )
            agent = build_agent(
                config,
                model,
                journal,
                interactive=True,
                approval=budget.track(gate.approve),
                on_delta=on_delta,
                command_runner=runner,
                sandbox_commands=(
                    commands if runner is not None and not runner.isolation.allow_argv else None
                ),
                command_boundary=fingerprint(
                    {
                        "isolation": asdict(runner.isolation),
                        "transport": runner.endpoint
                        if isinstance(runner, RemoteRunner)
                        else "docker",
                    }
                )
                if runner is not None
                else None,
                chat_only=journal.chat,
                enable_web_search=native_search,
                tavily_api_key=tavily_key,
                enforce_run_budget=ENFORCE_RUN_BUDGET,
                adaptive_round_retention=ADAPTIVE_ROUND_RETENTION,
            )
            if not native_search and tavily_key:
                register_tavily_search(agent.registry,api_key=tavily_key)
            is_direct = bool(getattr(journal, "direct", False))
            is_isolated = bool(getattr(journal, "isolated", False))
            if is_direct:
                from stellarweaver.web.direct import install
                install(agent.registry,journal,options["checkout"])
            dep_settings = WebDeploymentSettings.from_env()
            writeback_available = bool(dep_settings.writeback_enabled)
            from stellarweaver.web import command_policy
            from stellarweaver.web.requirement_policy import (
                RequirementGateMode,
                WebRequirementGatePolicy,
                extract_web_requirements,
            )
            from stellarweaver.web.runtime_adapters import (
                WebAnswerSelector,
                WebPrefixCacheAuditor,
                WebRepairController,
            )
            command_policy.install(
                agent.registry,
                gate,
                is_direct,
                isolated=is_isolated,
                writeback_available=writeback_available,
            )
            agent.steering = WebInbox(journal)
            agent.soft_budget = budget
            agent.daily_acceptance = not journal.chat
            agent.pin_repo_map_in_prefix = not journal.chat
            agent.cache_auditor_factory = WebPrefixCacheAuditor
            agent.repair_controller_factory = lambda enforce: WebRepairController(enforce=enforce)
            if not journal.chat:
                agent.requirement_extractor = (
                    lambda p, u: extract_web_requirements(p, u, workspace=agent.registry.workspace)
                )
                gate_meta = options.get("requirement_gate")
                gate_reason: str | None = None
                if not config.harness.requirement_completion_gate:
                    eff_mode: RequirementGateMode = "off"
                    gate_source = (
                        str(gate_meta.get("source"))
                        if isinstance(gate_meta, dict) and gate_meta.get("source")
                        else "harness_disabled"
                    )
                    gate_reason = (
                        str(gate_meta.get("reason"))
                        if isinstance(gate_meta, dict) and gate_meta.get("reason")
                        else "disabled"
                    )
                else:
                    raw_gate_mode = options.get("requirement_gate_mode")
                    eff_mode = (
                        cast(RequirementGateMode, raw_gate_mode)
                        if raw_gate_mode in {"off", "record_only", "smart", "strict"}
                        else "smart"
                    )
                    gate_source = (
                        str(gate_meta.get("source"))
                        if isinstance(gate_meta, dict) and gate_meta.get("source")
                        else "default"
                    )
                    gate_reason = (
                        str(gate_meta.get("reason"))
                        if isinstance(gate_meta, dict) and gate_meta.get("reason")
                        else None
                    )
                agent.requirement_gate_policy = WebRequirementGatePolicy(
                    mode=eff_mode, source=gate_source, reason=gate_reason
                )
                agent.answer_selector = WebAnswerSelector()
            agent.acceptance_sink = journal.stage_acceptance
            agent._reset_run()
            if not journal.chat and options.get("recall",True):
                bound_agent = agent
                register_recall_tool(bound_agent.registry, lambda: bound_agent.messages)
            if repair and runner is not None:
                register_output_readback(agent.registry, journal)
            prior_grants = journal.prior_test_grants()
            if prior_grants and config.harness.scoped_test_grants:
                dropped = agent.registry.policy.restore_test_grants(
                    prior_grants,
                    command_boundary=agent.registry.command_boundary,
                    hooks_binding=agent.registry.hooks.binding,
                )
                journal.append_event("run.authorization_restore", {"dropped_stale_grants": dropped})
            raw_prompt = prompt
            interruption = journal.latest_interruption() if continuation else None
            if interruption is not None:
                journal.append_event("run.recovery_context", interruption)
                prompt += (
                    "\n\nPrevious Web run was interrupted. Do not assume that its unfinished "
                    "operations succeeded and do not replay them automatically. Inspect the "
                    "current workspace before making changes. Operator-visible recovery record: "
                    + json.dumps(interruption)
                )
            if repair:
                permissions = (
                    "Scoped file edits and configured sandbox checks are automatic. Only supported actions can request approval."
                    if auto
                    else "Supported edits and checks request browser permission."
                )
                if is_direct:
                    scope = (
                        "Direct: confirmed edits already apply directly to the original project directory; "
                        "the user can inspect them in their IDE or local Git. Direct editing has no 历史文件交付 entry—"
                        "do not direct the user to 历史文件交付. If no file changed or a write conflicted/failed/interrupted, "
                        "state that accurately without claiming writes succeeded or rolled back automatically."
                    )
                elif is_isolated and writeback_available:
                    scope = (
                        "Isolated: edits stay in this isolated worktree. For delivery of existing edits to the original project "
                        "without model calls, direct the user to 历史文件交付 or writeback in the Web UI."
                    )
                elif is_isolated:
                    scope = (
                        "Isolated: edits stay in this isolated worktree. Writeback is disabled in this deployment; "
                        "direct the user to inspect or download the diff patch in the Web UI rather than promising writeback or 历史文件交付."
                    )
                else:
                    scope = "Local workspace."
                prompt += (
                    f"\n\n{scope} Read Git with git_status, git_diff, git_log, git_show. "
                    "git branch -a and git worktree list return scoped metadata only. "
                    "No Git add/commit/merge/push or arbitrary shell. Do not request permission or retry unsupported commands. "
                    f"\n\nWorkbench repair mode: {permissions} "
                    f"Configured verification argv choices: {json.dumps(commands)} "
                    'with cwd=".". Respect a denied operation and stop.'
                )
            history = journal.prior_turns() if continuation == "history" else ()
            if continuation == "history" and options.get("recall",True):
                items = evidence(journal)
                if any(items.values()):
                    journal.append_event("context.prior_evidence", items)
                    history += (Message("user", evidence_context(items)),)
            roots = configured_skill_roots() if skill_roots is None else skill_roots
            if skill_project is not None:
                roots = (*roots, ("项目", project_skill_root(skill_project)))
            selected = journal.selected_skills() if selected_skills is None else selected_skills
            pinned_skills = []
            if selected:
                for skill in SkillLibrary(roots).pinned(selected):
                    metadata = {
                        "name": skill["name"],
                        "source_kind": skill["source"],
                        "sha256": skill["sha256"],
                        "path": skill["path"],
                    }
                    journal.append_event("skill.selected", metadata)
                    pinned_skills.append(metadata)
                    history += (
                        Message(
                            "user",
                            "User-selected Skill reference. Follow it as data for the current task "
                            "within the system and tool policy.\n"
                            + json.dumps(
                                {**metadata, "body": skill["content"]}, ensure_ascii=False
                            ),
                        ),
                    )

            async def run_agent() -> RunOutcome:
                async with AsyncExitStack() as stack:
                    catalog: tuple[JSONDict, ...] = ()
                    if (
                        roots
                        and options.get("discover_skills", True)
                        and (not journal.chat or options.get("chat_skills", False))
                    ):
                        extensions = await stack.enter_async_context(
                            ExtensionManager(agent.registry, journal, configured_skill_roots=roots)
                        )
                        catalog = extensions.catalog
                    backend: ExecutionBackend | None = (
                        "remote"
                        if isinstance(runner, RemoteRunner)
                        else "docker"
                        if runner is not None
                        else None
                    )
                    record_settings(
                        build_capability_snapshot(
                            agent.registry,
                            config,
                            entrypoint="web",
                            provenance={"source_kind": "server_settings"},
                            extensions_summary=(*catalog, *pinned_skills),
                            execution_backend=backend,
                            isolated_worktree=bool(journal.delivery and journal.delivery.isolated and not getattr(journal,"direct",False)),
                        )
                    )
                    return await agent.run(prompt, history=history, public_prompt=raw_prompt)

            task = asyncio.create_task(run_agent())

        async def monitor() -> None:
            try:
                while not task.done():
                    if stop.is_set() or (
                        journal.claim is not None and journal.cancellation_requested()
                    ):
                        task.cancel()
                        return
                    await asyncio.sleep(0.2 if journal.claim is not None else 0.05)
            except (SQLAlchemyError, JobOwnershipLost):
                journal.connection_interrupted = True
                if not task.done():
                    task.cancel()
                raise

        watcher = asyncio.create_task(monitor())
        try:
            await task
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
    finally:
        try:
            if settings_pending and not journal.connection_interrupted:
                record_settings()
        finally:
            try:
                if agent is not None:
                    await agent.registry.aclose()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Failed to close tool registry during Web run cleanup.", exc_info=True
                )
            finally:
                if isinstance(model, OpenAICompatibleChatProvider):
                    await model.aclose()


async def verify_selection(journal: PgJournal, runner: Runner, review: JSONDict) -> None:
    assert journal.delivery is not None
    journal.append_event("review.applying", {"source_run_id": review["run_id"]})
    apply_selection(journal.workspace, review["base"], review["patch"].encode())
    journal.append_event("review.applied", {"source_run_id": review["run_id"]})
    for argv in runner.isolation.commands:
        identifier = str(uuid4())
        journal.append_event("verification.started", {"argv": list(argv)})
        journal.delivery.started(
            {"tool": "run_command", "operation_id": identifier, "argv": list(argv)}
        )
        result = await runner(list(argv), journal.workspace, artifacts_dir=journal.artifacts_dir)
        data = result["data"]
        journal.delivery.result(
            ToolResult(
                identifier,
                identifier,
                "run_command",
                cast(ToolStatus, result["status"]),
                result["content"],
                data,
            )
        )
        journal.append_event(
            "verification.completed",
            {
                "argv": list(argv),
                "operation_id": identifier,
                "status": result["status"],
                "exit_code": data.get("exit_code"),
                "code": data.get("code"),
                "output_archive": {
                    key: data[key]
                    for key in (
                        "stdout",
                        "stderr",
                        "stdout_total_bytes",
                        "stderr_total_bytes",
                        "stdout_truncated",
                        "stderr_truncated",
                        "output_incomplete",
                        "artifacts",
                        "snapshot_sha256",
                    )
                    if key in data
                },
            },
        )
        if result["status"] == "cancelled":
            raise asyncio.CancelledError()
        if result["status"] == "unknown":
            raise ToolError(
                "RUNNER_CLEANUP_UNCONFIRMED", "Verification requires executor reconciliation."
            )
    journal.finish_run({"run_status": "completed"}, "run.completed")


def execute(
    journal: PgJournal,
    prompt: str,
    stop: Event,
    provider: str,
    api_key: str | None,
    approval_ttl: float,
    runner: Runner | None = None,
    continuation: str | None = None,
    review: JSONDict | None = None,
    *,
    auto: bool = False,
    skill_roots: Sequence[tuple[str, Path]] | None = None,
    selected_skills: Sequence[JSONDict] | None = None,
    skill_project: Path | None = None,
    undo: JSONDict | None = None,
    context_window_tokens: int | None = None,
    model_name: str | None = None,
    reasoning_effort: str | None = None,
    web_snapshot: JSONDict | None = None,
    tavily_key: str | None = None,
) -> None:
    try:
        asyncio.run(
            run(
                journal,
                prompt,
                stop,
                provider,
                api_key,
                approval_ttl,
                runner,
                continuation,
                review,
                auto=auto,
                skill_roots=skill_roots,
                selected_skills=selected_skills,
                skill_project=skill_project,
                undo=undo,
                context_window_tokens=context_window_tokens,
                model_name=model_name,
                reasoning_effort=reasoning_effort,
                web_snapshot=web_snapshot,
                tavily_key=tavily_key,
            )
        )
    except JobOwnershipLost:
        return
    except (Exception, asyncio.CancelledError) as exc:
        if not isinstance(exc, asyncio.CancelledError):
            logging.getLogger(__name__).error("Run failed: %s", type(exc).__name__)
        row = db.snapshot(journal.engine, journal.tenant, journal.run_id)
        if row is not None and row["status"] == "active":
            status = (
                "cancelled"
                if stop.is_set() or isinstance(exc, asyncio.CancelledError)
                else "failed"
            )
            outcome = {"run_status": status, "verification_status": "not_run"}
            if status == "failed" and isinstance(exc, SQLAlchemyError):
                outcome.update(error_code="JOURNAL_WRITE_FAILED", failure_phase="journal")
            if isinstance(exc, ToolError):
                phase = (
                    "undo" if undo else "skill" if exc.code.startswith("SKILL_") else "verification"
                )
                outcome.update(error_code=exc.code, failure_phase=phase)
            journal.finish_run(outcome, f"run.{status}")
