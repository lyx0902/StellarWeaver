import json
from threading import Event
from unittest.mock import Mock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from stellarweaver.domain import ToolCall  # noqa: E402
from stellarweaver.policy import PolicyEngine  # noqa: E402
from stellarweaver.tools.registry import ToolRegistry  # noqa: E402
from stellarweaver.web import command_policy  # noqa: E402
from stellarweaver.web.approval import ApprovalGate  # noqa: E402
from stellarweaver.web.delivery import Delivery  # noqa: E402
from stellarweaver.web.isolation import git  # noqa: E402


@pytest.mark.parametrize("mode", ["auto", "ask"])
async def test_git_read_and_command_limits(tmp_path, mode):
    git(tmp_path, "init")
    git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "--allow-empty",
        "-m",
        "base",
    )
    journal = Mock()
    gate = ApprovalGate(journal, Event(), 30, (("python", "-m", "unittest"),))
    policy = PolicyEngine(mode, workspace=tmp_path, interactive=True, approval=gate.approve)
    runner = Mock()
    delivery = Delivery(tmp_path, tmp_path)
    registry = ToolRegistry(
        tmp_path,
        policy,
        command_runner=runner,
        sandbox_commands=gate.commands,
        journal=lambda kind, payload: delivery.started(payload) if kind == "tool.started" else None,
    )
    command_policy.install(registry, gate, False)

    async def run(*args):
        return await registry.dispatch(ToolCall("call", "run_command", json.dumps({"argv": args})))

    for argv in (("git", "branch", "-a"), ("git", "worktree", "list")):
        reply = await run(*argv)
        assert reply.status == "ok" and reply.data["scope"] == "isolated", reply.content
        assert str(tmp_path) not in reply.content
        delivery.result(reply)
    assert not delivery.checks and not delivery.test_inputs
    bad = await run("git", "branch", "-a", "--delete")
    assert bad.status == "error" and bad.data["code"] == "COMMAND_NOT_CONFIGURED"
    retry = await run("git", "branch", "-a", "--delete")
    assert retry.status == "blocked" and "COMMAND_NOT_CONFIGURED" in retry.content
    journal.execution_scope.assert_not_called()
    runner.assert_not_called()


@pytest.mark.parametrize("code", ["APPROVAL_EXPIRED", "USER_DENIED", "APPROVAL_INVALIDATED"])
async def test_web_gate_distinguishes_user_from_system(tmp_path, code):
    gate = ApprovalGate(Mock(), Event(), 30)

    async def approval(invocation):
        gate.reasons[invocation["operation_id"]] = code
        return "deny"

    registry = ToolRegistry(
        tmp_path, PolicyEngine("ask", workspace=tmp_path, interactive=True, approval=approval)
    )
    command_policy.install(registry, gate, True)
    reply = await registry.dispatch(
        ToolCall("file", "create_file", '{"path":"a","content":"test"}')
    )
    assert reply.status == ("denied" if code == "USER_DENIED" else "blocked")
    assert code in reply.content and not (tmp_path / "a").exists()
