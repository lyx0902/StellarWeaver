"""Regression cases for the cd1ca7c budget contract and Web completion checks."""

from pathlib import Path

import pytest

from stellarweaver.config import ContextConfig
from stellarweaver.context.manager import ContextManager, budget_payload, estimate_tokens
from stellarweaver.domain import AssistantReply, Message, ToolCall, ToolResult
from stellarweaver.runtime.requirement_gate import (
    evaluate_completion_gate,
    extract_public_requirements,
)
from stellarweaver.runtime.verification_receipts import parse_tool_receipt
from stellarweaver.web.delivery import Delivery


def test_budget_matches_frozen_pre_gemini_boundary() -> None:
    # Captured from cd1ca7c, including legacy nulls, 20 complete bash groups and no schema.
    messages = [Message("system", "s"), Message("user", "q")]
    for i in range(20):
        call = ToolCall(str(i), "bash", '{"command":"pwd"}')
        messages.extend(
            [
                Message("assistant", "", (call,)),
                Message("tool", '{"output":"' + "t" * 17433 + '"}', tool_call_id=str(i)),
            ]
        )
    result = ContextManager(smart_tool_truncation=True, protect_fresh_tool_output=True).build(
        messages, [], 65536, 512000, ContextConfig()
    )
    assert result.before.tokens == result.size.tokens == 354831
    assert not result.compacted and result.messages == tuple(messages)
    assert estimate_tokens(budget_payload(AssistantReply("ok"))) == 170


def test_budget_keeps_actual_vendor_data_and_reasoning() -> None:
    extra = {"google": {"thought_signature": "signature"}}
    calls = (ToolCall("a", "bash", "{}"), ToolCall("b", "bash", "{}", extra))
    for value in (
        AssistantReply(tool_calls=calls, provider_extra=extra, reasoning_content="r"),
        Message("assistant", tool_calls=calls, provider_extra=extra, reasoning_content="r"),
    ):
        payload = budget_payload(value)
        assert payload["reasoning_content"] == "r"
        assert payload["provider_extra"] == payload["tool_calls"][1]["provider_extra"] == extra
        assert "provider_extra" not in payload["tool_calls"][0]


@pytest.mark.parametrize(
    ("argv", "summary", "excluded"),
    [
        (["pytest"], "1 skipped in 0.04s", True),
        (["pytest"], "======== 2 xfailed in 1.0s ========", True),
        (["pytest"], "0 passed, 2 skipped", True),
        (["pytest"], "1 passed, 2 skipped", False),
        (["python", "-m", "unittest", "-q"], "Ran 1 test in 0.1s\nOK (skipped=1)", True),
        (
            ["python", "-m", "unittest", "-q"],
            "Ran 2 tests in 0.1s\nOK (skipped=1, expected failures=1)",
            True,
        ),
        (["python", "-m", "unittest", "-q"], "Ran 2 tests in 0.1s\nOK (skipped=1)", False),
    ],
)
def test_verification_rerun_and_queue(tmp_path: Path, monkeypatch, argv, summary, excluded) -> None:
    delivery = Delivery(tmp_path, tmp_path, isolated=True, required_commands=(tuple(argv),))
    monkeypatch.setattr(delivery, "snapshot", lambda: {"x": "digest"})
    delivery.begin()
    for i, output in enumerate(("1 failed", "x" * 8000 + "\n" + summary)):
        delivery.started({"tool": "run_command", "argv": argv, "operation_id": str(i)})
        result = ToolResult(
            str(i),
            str(i),
            "run_command",
            "ok" if i else "error",
            output,
            {
                "argv": argv,
                "exit_code": 0 if i else 1,
                "stderr" if "unittest" in argv else "stdout": output,
                "process_management": {"cleanup_confirmed": True},
            },
        )
        delivery.result(result)
    receipt = parse_tool_receipt(result, 1)
    assert receipt.valid_pass is not excluded
    report = delivery.report("run", {"run_status": "completed"})
    assert report["proof"]["covered_checks"] == int(not excluded)
    assert report["verification_summary"]["has_unresolved_failure"] is excluded
    assert report["verification_summary"]["safe_to_continue"] is not excluded
    assert (report["verification"] == "passed") is not excluded


@pytest.mark.parametrize(
    "prompt",
    [
        "不要修改README.md。",
        "禁止修改 README.md。",
        "不要修改\x60README.md\x60。",
        "Do not edit README.md.",
        "Do not edit 'README.md'.",
    ],
)
def test_exact_path_with_prose_and_punctuation(prompt: str) -> None:
    edit = ToolResult(
        "a",
        "a",
        "edit_file",
        "ok",
        "",
        {"path": "README.md", "before_sha256": "a", "after_sha256": "b"},
    )
    req = extract_public_requirements(prompt)
    assert req[0].paths == ("README.md",)
    report = evaluate_completion_gate(req, [edit], final_text="done")
    assert "NEGATIVE_CONSTRAINT_VIOLATION" in {g.code for g in report.gaps}
    allowed = extract_public_requirements(prompt, [(0, "允许修改README.md。")])
    assert evaluate_completion_gate(allowed, [edit], final_text="done").passed


def test_mixed_chinese_and_command_boundaries() -> None:
    paths = extract_public_requirements("不要修改README.md、src/demo.py。")
    assert paths[0].paths == ("README.md", "src/demo.py")
    rules = extract_public_requirements("别跑pytest和build了。", [(1, "现在请运行pytest。")])
    bans = {r.categories: r.ended_at_result_index for r in rules if r.kind == "forbid_verification"}
    assert bans == {("test",): 1, ("build",): None}


@pytest.mark.parametrize(
    ("prompt", "category", "kind"),
    [
        ("不要运行 pytest。", "test", "forbid_verification"),
        ("不要跑pytest。", "test", "forbid_verification"),
        ("不用跑 pytest。", "test", "no_verification"),
        ("不要执行 npm run build。", "build", "forbid_verification"),
        ("不要运行 lint。", "lint", "forbid_verification"),
        ("Do not run \x60npm run build\x60.", "build", "forbid_verification"),
        ("无需运行 mypy。", "typecheck", "no_verification"),
    ],
)
def test_negated_commands_are_not_requirements(prompt, category, kind) -> None:
    reqs = extract_public_requirements(prompt)
    assert [(r.kind, r.categories) for r in reqs] == [(kind, (category,))]
    assert evaluate_completion_gate(reqs, [], final_text="done").passed


@pytest.mark.parametrize(
    "prompt", ["不要运行测试和构建。", "Do not run tests or build.", "禁止执行任何验证。"]
)
def test_lifting_only_test_ban_preserves_build_and_prior_violations(prompt: str) -> None:
    test = ToolResult("t", "t", "run_tests", "ok", "1 passed", {"exit_code": 0})
    build = ToolResult(
        "b", "b", "run_command", "ok", "", {"argv": ["npm", "run", "build"], "exit_code": 0}
    )
    reqs = extract_public_requirements(prompt, [(0, "现在请运行测试。")])
    assert evaluate_completion_gate(reqs, [test], final_text="done").passed
    report = evaluate_completion_gate(reqs, [test, build], final_text="done")
    assert "FORBIDDEN_VERIFICATION_EXECUTED" in {g.code for g in report.gaps}
    later = extract_public_requirements(prompt, [(1, "现在请运行测试。"), (2, "请运行构建。")])
    assert not evaluate_completion_gate(later, [test, test, build], final_text="done").passed
