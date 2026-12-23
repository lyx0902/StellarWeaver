"""Web-only command routing. Never pass a model-supplied Git command to a shell."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from stellarweaver.domain import JSONDict
from stellarweaver.policy import PolicyEngine
from stellarweaver.tools.commands import RunCommandArgs
from stellarweaver.tools.registry import PreparedTool, ToolContext, ToolRegistry
from stellarweaver.tools.workspace import ToolError
from stellarweaver.web.approval import ApprovalGate
from stellarweaver.web.isolation import git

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


class WebPolicy:
    """Keep the existing policy, grants and hooks. Only adapt the Web gate's own answers."""

    def __init__(self, base: PolicyEngine, gate: ApprovalGate) -> None:
        self.base, self.gate = base, gate
        self.unsupported: set[tuple[str, ...]] = set()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.base, name)

    async def decide(self, invocation: JSONDict, **options: Any) -> JSONDict:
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
                    "交付已有修改请使用「历史文件交付」，提交和合并请在本地进行。",
                )
        reason = {
            "COMMAND_NOT_CONFIGURED": "已停止重复调用未登记的命令。交付已有修改请使用「历史文件交付」。",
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


def install(registry: ToolRegistry, gate: ApprovalGate, direct: bool) -> None:
    registry.policy = cast(PolicyEngine, WebPolicy(registry.policy, gate))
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
