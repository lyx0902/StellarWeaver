import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from stellarweaver.domain import ToolResult
from stellarweaver.providers.base import ProviderError
from stellarweaver.web.answer_resolution import (
    classify_followup_receipts,
    decide_answer,
    resolve_run_answer,
)
from stellarweaver.web.app import public_event
from stellarweaver.web.model_recovery import RetryGuard, local_report
from stellarweaver.web.run_receipt import build_run_receipt


def test_retry_guard_counts_only_main_model_and_keeps_cumulative_limit():
    guard = RetryGuard()
    for n in range(6):
        guard.observe("model.failed", {})
        payload = guard.observe("model.retry_scheduled", {"delay_seconds": 2})
        assert (
            public_event({"type": "model.retry_scheduled", "payload": payload})["payload"][
                "run_retries"
            ]
            == n + 1
        )
        guard.observe("model.completed", {})
    guard.observe("model.retry_scheduled", {"purpose": "delegate_exploration"})
    guard.observe("model.started", {"purpose": "ds_search", "request_index": 42})
    guard.observe("model.failed", {"request_index": 42})
    search = guard.observe("model.retry_scheduled", {"after_request_index": 42})
    assert search["purpose"] == "ds_search" and not guard.consecutive
    started = guard.observe("model.started", {"request_index": 43, "retry_index": 1})
    assert (
        public_event({"type": "model.started", "payload": started})["payload"]["run_retries"] == 6
    )
    assert guard.scheduled == 6
    with pytest.raises(ProviderError):
        guard.observe("model.retry_scheduled", {})
    assert guard.stopped
    fresh = RetryGuard()
    for _ in range(5):
        fresh.observe("model.failed", {})
    with pytest.raises(ProviderError):
        fresh.observe("model.retry_scheduled", {})


def test_recovery_summary_and_failure_estimate_are_safe():
    report = {
        "changed_paths": ["module.py"],
        "checks": [
            {"state": "passed", "argv": ["hidden"]},
            {"state": "stale"},
            {"state": "unconfirmed", "skipped": True},
        ],
    }
    failure = {"run_status": "failed", "error_code": "MODEL_REQUEST_FAILED", "reason": "private"}
    text = local_report(failure, report, direct=True, isolated=True)
    assert all(x in text for x in ("原项目", "module.py", "通过 1 项", "已过期", "跳过"))
    assert "hidden" not in text and "private" not in text
    assert (
        local_report({**failure, "run_status": "cancelled"}, report, direct=True, isolated=True)
        == ""
    )
    events = [{"type": "run.settings", "payload": {}}]
    for i in range(2):
        events.append(
            {
                "type": "model.failed",
                "payload": {
                    "input_tokens": 100 + i,
                    "input_estimated": bool(i),
                    "request_index": i + 1,
                },
            }
        )
    receipt = build_run_receipt(events, failure)
    assert receipt["details"]["failed_input"] == {"reported": 100, "estimated": 101}


def test_long_answer_preserves_critical_corrections_in_bounded_history():
    primary = "检查通过。" * 3000
    correction = "更正：路径误识别，之前的结论错误，实际测试未执行。"
    result = decide_answer(
        status="completed",
        reason="",
        primary_text=primary,
        followup_text=correction,
        followup_results=[],
    )
    persisted = resolve_run_answer(
        run_id="r",
        status="completed",
        outcome={
            "final_text": result.final_text,
            "answer_selection": result.answer_selection,
            "system_supplements": result.system_supplements,
        },
        events=[],
    )
    for answer in (result, persisted):
        text = answer.effective_continuation(limit=12000)
        assert len(text) <= 12000 and correction in text and answer.final_text == primary
    skipped = decide_answer(
        status="completed",
        reason="",
        primary_text="All tests passed.",
        followup_text="Ruff 未安装",
        followup_results=[
            ToolResult(
                "c", "o", "run_linter", "ok", "", {"diagnostic": {"skipped": True}, "exit_code": 0}
            )
        ],
    )
    assert "未安装" in skipped.effective_continuation(limit=12000)


def test_only_matching_latest_valid_check_replaces_failure():
    def check(i, code, cmd="pytest", version="A", **data):
        return ToolResult(
            str(i),
            str(i),
            "run_command",
            "ok" if not code else "error",
            "",
            {
                "argv": [cmd],
                "exit_code": code,
                "input_sha256": version,
                "stdout": "1 failed" if code else "1 passed",
                **data,
            },
        )

    fail, passed = check(1, 1), check(2, 0)
    assert classify_followup_receipts([fail, passed]).verification_failures == 0
    assert classify_followup_receipts([passed, fail]).verification_failures == 1
    for other in [
        check(3, 0, "unittest"),
        check(4, 0, version="B"),
        check(5, 0, diagnostic={"skipped": True}),
        check(6, 0, output_sha256="B"),
        check(7, 0, cleanup_unconfirmed=True),
    ]:
        assert classify_followup_receipts([fail, other]).verification_failures == 1
