"""Web-only command routing. Never pass a model-supplied Git command to a shell."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from stellarweaver.domain import JSONDict, ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.policy.risk import assess
from stellarweaver.tools.commands import RunCommandArgs
from stellarweaver.tools.development import SnippetArgs
from stellarweaver.tools.registry import PreparedTool, ReadDispatch, ToolContext, ToolRegistry
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web.approval import ApprovalGate
from stellarweaver.web.isolation import git

_WEB_READ_ONLY_TOOLS = frozenset({"recall_evidence", "read_archived_output"})

_QUERIES = {
    ("git", "branch"): "branches",
    ("git", "branch", "-a"): "all_branches",
    ("git", "branch", "--all"): "all_branches",
    ("git", "branch", "--show-current"): "current",
    ("git", "worktree", "list"): "worktrees",
}


def git_context(root: Path, query: str, direct: bool) -> JSONDict:
    data: JSONDict = {"scope": "original" if direct else "isolated", "query": query}
    data["head"] = git(root, "rev-parse", "HEAD").decode().strip()
    data["current"] = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    if query == "worktrees":
        # Do not expose paths for sibling worktrees or inspect their contents.
        raw = git(root, "worktree", "list", "--porcelain", "-z")
        data["worktrees"] = [
            [
                v.decode("utf8", "replace")[:256]
                for v in row.split(b"\0")
                if v.startswith((b"HEAD ", b"branch ", b"detached", b"bare"))
            ]
            for row in raw.split(b"\0\0")[:64]
            if row
        ]
    elif query != "current":
        refs = ["refs/heads"]
        if query == "all_branches":
            refs.append("refs/remotes")
        raw = git(root, "for-each-ref", "--count=128", "--format=%(refname)", *refs)
        data["branches"] = [v[:256] for v in raw.decode("utf8", "replace").splitlines()]
    return {"content": json.dumps(data, ensure_ascii=False), "data": data}


def delivery_guidance_for_command(
    *,
    direct: bool,
    isolated: bool,
    writeback_available: bool,
) -> str:
    """Return truthful delivery guidance matching the run's real capability."""
    if direct:
        return "直接编辑模式下的已生效修改已写入原项目目录，请直接在 IDE 或本地 Git 中查看与提交。"
    if isolated and writeback_available:
        return "交付已有修改请使用「历史文件交付」或写回功能，提交和合并请在本地进行。"
    if isolated:
        return "当前工作区处于隔离模式且未开启写回，请通过查看或下载差异补丁获取修改，提交和合并请在本地进行。"
    return "请在本地查看或处理文件修改，提交和合并请在本地进行。"


class WebPolicy:
    """Keep the existing policy, grants and hooks. Only adapt the Web gate's own answers."""

    def __init__(
        self,
        base: PolicyEngine,
        gate: ApprovalGate,
        *,
        registry: ToolRegistry | None = None,
        delivery_hint: str = "交付已有修改请使用「历史文件交付」，提交和合并请在本地进行。",
    ) -> None:
        self.base, self.gate = base, gate
        self.registry = registry
        self.delivery_hint = delivery_hint
        self.unsupported: set[tuple[str, ...]] = set()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.base, name)

    def _is_authorized_web_read_tool(self, invocation: JSONDict) -> bool:
        tool_name = invocation.get("tool")
        if tool_name not in _WEB_READ_ONLY_TOOLS or self.registry is None:
            return False
        registered = self.registry._tools.get(str(tool_name))
        if registered is None or not registered.read_only or registered.remote:
            return False
        if self.base.preset == "benchmark":
            return False
        if self.base.workspace is not None:
            inv_workspace = invocation.get("workspace")
            if not inv_workspace or Path(str(inv_workspace)) != self.base.workspace:
                return False
        if assess(invocation, read_only=True).recommendation == "deny":
            return False
        return True

    async def decide(self, invocation: JSONDict, **options: Any) -> JSONDict:
        if (
            not options.get("force_approval")
            and self._is_authorized_web_read_tool(invocation)
        ):
            return {"decision": "allow", "reason": "Web read-only session tool"}
        if (
            invocation.get("web_git_query")
            and invocation["tool"] == "run_command"
            and invocation.get("cwd") == "."
            and not options.get("force_approval")
            and _QUERIES.get(tuple(invocation["argv"])) == invocation["web_git_query"]
            and self.base.prohibition(invocation) is None
        ):
            return {"decision": "allow", "reason": "Web read-only Git metadata"}
        decision = await self.base.decide(invocation, **options)
        code = self.gate.reasons.pop(invocation["operation_id"], None)
        if not code or decision["decision"] == "allow":
            return decision
        if code == "COMMAND_NOT_CONFIGURED":
            key = tuple(invocation["argv"])
            if key not in self.unsupported and len(self.unsupported) < 2:
                self.unsupported.add(key)
                raise ToolError(
                    code,
                    "工作台未登记该命令，无法通过审批执行。不要重试。"
                    "请用 git_status、git_diff、文件编辑工具或登记的验证命令。"
                    + self.delivery_hint,
                )
        reason = {
            "COMMAND_NOT_CONFIGURED": f"已停止重复调用未登记的命令。{self.delivery_hint}",
            "APPROVAL_EXPIRED": "本次审批已过期，请核对后重新提交。",
            "APPROVAL_INVALIDATED": "审批已失效，操作未执行。",
            "USER_DENIED": "用户已拒绝本次操作。",
            "PREVIEW_UNAVAILABLE": "无法完整显示审批内容，请拆分为较小的修改。",
        }.get(code, "工作台不支持此操作。")
        return {
            "decision": "deny" if code == "USER_DENIED" else "blocked",
            "reason": f"{code} · {reason}",
            "web_reason": code,
        }


def _snippet_code_max_length() -> int:
    schema = SnippetArgs.model_json_schema()
    code_schema = schema.get("properties", {}).get("code", {})
    raw_limit = code_schema.get("maxLength")
    return int(raw_limit) if isinstance(raw_limit, int) and raw_limit > 0 else 4096


def _snippet_too_long_result(
    registry: ToolRegistry,
    call: ToolCall,
    *,
    operation_id: str | None,
    read: ReadDispatch | None,
) -> ToolResult | None:
    if call.name != "run_python_snippet" or read is not None:
        return None
    tool = registry._tools.get("run_python_snippet")
    if tool is None or tool.schema is not None:
        return None
    try:
        raw = json.loads(call.arguments_json)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("code"), str):
        return None
    limit = _snippet_code_max_length()
    actual = len(raw["code"])
    if actual <= limit:
        return None
    try:
        tool.arguments.model_validate(raw)
        return None
    except ValidationError as exc:
        errors = json.loads(exc.json(include_context=False, include_input=False))
    is_code_too_long = any(
        isinstance(err, dict)
        and isinstance(err.get("loc"), (list, tuple))
        and list(err["loc"]) == ["code"]
        and (
            "too_long" in str(err.get("type") or "")
            or "max_length" in str(err.get("type") or "")
        )
        for err in errors
    )
    if not is_code_too_long:
        return None
    message = (
        f"参数 code 长度为 {actual}，最多 {limit} 字符。"
        "请缩短脚本，或拆成能独立执行的验证步骤。"
    )
    safe_data: JSONDict = {
        "code": "INVALID_ARGUMENTS",
        "field": "code",
        "actual_length": actual,
        "max_length": limit,
        "message": message,
        "retryable": False,
    }
    return ToolResult(
        call.call_id,
        operation_id or uuid.uuid4().hex,
        call.name,
        "error",
        message,
        safe_data,
        (),
        0,
    )


def install(
    registry: ToolRegistry,
    gate: ApprovalGate,
    direct: bool,
    *,
    isolated: bool = True,
    writeback_available: bool = True,
) -> None:
    hint = delivery_guidance_for_command(
        direct=direct,
        isolated=isolated,
        writeback_available=writeback_available,
    )
    registry.policy = cast(
        PolicyEngine,
        WebPolicy(registry.policy, gate, registry=registry, delivery_hint=hint),
    )
    if "run_python_snippet" in registry._tools:
        original_dispatch = registry.dispatch

        async def wrapped_dispatch(
            call: ToolCall,
            *,
            operation_id: str | None = None,
            read: ReadDispatch | None = None,
        ) -> ToolResult:
            short_circuit = _snippet_too_long_result(
                registry, call, operation_id=operation_id, read=read
            )
            if short_circuit is not None:
                await registry._record(
                    "tool.finished",
                    {
                        "call_id": short_circuit.call_id,
                        "operation_id": short_circuit.operation_id,
                        "tool_name": short_circuit.tool_name,
                        "status": short_circuit.status,
                        "content": short_circuit.content,
                        "data": short_circuit.data,
                        "artifact_ids": list(short_circuit.artifact_ids),
                        "duration_ms": short_circuit.duration_ms,
                    },
                )
                return short_circuit
            return await original_dispatch(call, operation_id=operation_id, read=read)

        registry.dispatch = wrapped_dispatch  # type: ignore[method-assign]
    command = registry._tools.get("run_command")
    if not command or registry.policy.preset == "read-only":
        return

    async def prepare(args: RunCommandArgs, ctx: ToolContext) -> PreparedTool:
        prepared = await command.prepare(args, ctx)
        query = _QUERIES.get(tuple(args.argv))
        if not query or args.cwd != "." or prepared.invocation.get("sandbox_command_configured"):
            return prepared

        async def execute() -> JSONDict:
            return await asyncio.to_thread(git_context, ctx.workspace.root, query, direct)

        return replace(
            prepared,
            execute=execute,
            command_executor="configured",
            invocation={**prepared.invocation, "web_git_query": query},
        )

    registry._tools["run_command"] = replace(
        command,
        prepare=prepare,
        description="Web: only registered verification argv or read-only git branch -a / git worktree list in cwd '.'. No interactive shell or Git mutations.",
    )
