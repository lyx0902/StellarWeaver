"""Daily entry points must not turn successful process exit into a delivery claim."""

import json

import pytest
from pydantic import ValidationError

from stellarweaver.domain import AssistantReply, ToolCall, ToolResult
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.fake import FakeModel
from stellarweaver.runtime.acceptance import final_acceptance, reconcile
from stellarweaver.runtime.loop import Agent
from stellarweaver.runtime.soft_budget import SoftBudget, Targets
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry


def cmd(target="A", output="2 passed", code=0, op="o1"):
    return ToolResult(
        op,
        op,
        "run_command",
        "ok" if not code else "error",
        output,
        {"argv": ["pytest", target], "exit_code": code, "cwd": ".", "stdout": output},
    )


def summary(*results, status="completed", delivery=None):
    report = final_acceptance("Run pytest.", [], results, "All tests passed.", None)
    reconcile(report, status, delivery)
    return report


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            ToolResult(
                "c", "op", "run_command", "ok", "", {"argv": ["git", "status"], "exit_code": 0}
            ),
            "not_run",
        ),
        (cmd(output="3 skipped"), "skipped"),
        (cmd(output="no tests ran", code=5), "unconfirmed"),
        (cmd(output="no tests ran\nImportError: missing", code=5), "failed"),
        (cmd(), "passed"),
        (ToolResult("c", "op", "run_tests", "ok", "", {"exit_code": 0}), "unconfirmed"),
        (ToolResult("c", "op", "run_command", "denied", "", {"argv": ["pytest"]}), "not_executed"),
        (
            ToolResult(
                "c",
                "op",
                "run_command",
                "ok",
                "",
                {"argv": ["pytest"], "exit_code": 0, "stdout_truncated": True},
            ),
            "unconfirmed",
        ),
    ],
)
def test_receipt_boundaries(result, expected):
    data = summary(result)
    assert data["verification"] == expected
    if expected != "passed":
        assert not data["counts"].get("verified")


@pytest.mark.parametrize(
    ("code", "verdict"),
    [
        ("from sample import answer; assert answer == 42", "passed"),
        ("print('passed')", "unconfirmed"),
        ("if False: assert True", "unconfirmed"),
    ],
)
def test_explicit_smoke_check(code, verdict):
    result = ToolResult(
        "c", "op", "run_command", "ok", "", {"argv": ["python", "-c", code], "exit_code": 0}
    )
    assert summary(result)["verification"] == verdict


def test_edit_does_not_clear_failure_or_validate_stale_checks():
    fail = cmd(output="1 failed", code=1)
    other = cmd("B", op="o2")
    edit = ToolResult("c", "edit", "edit_file", "ok", "", {"path": "other.py"})
    assert summary(fail, other, edit)["verification"] == "failed"
    assert summary(fail, edit, cmd(op="o3"))["verification"] == "passed"
    data = summary(other, edit)
    assert data["verification"] == "stale" and data["checks"][0]["observed"] == "passed"
    assert summary(cmd(), status="cancelled")["verification"] == "unconfirmed"
    report = {
        "verification": "stale",
        "checks": [{"operation_id": "o1", "state": "stale"}],
        "final_sha256": "f" * 64,
    }
    assert summary(cmd(), delivery=report)["verification"] == "stale"
    assert summary(cmd(), delivery={"verification": "passed"})["verification"] == "unconfirmed"


def test_user_sources_only_and_bounded_refs():
    data = final_acceptance("Do not run tests.", [(1, "Run pytest.")], [cmd()], "", None)
    reconcile(data, "completed")
    assert data["counts"]["violated"] == 1
    assert any(
        item["source_index"] == 1 and item["status"] == "unverified" for item in data["items"]
    )
    many = summary(*(cmd(str(i), op=str(i)) for i in range(80)))
    assert len(many["checks"]) == 64 and many["checks_omitted"] == 16
    assert many["items"][0]["omitted_operations"] == 72
    assert set(many["items"][0]["operations"]) <= {row["operation_id"] for row in many["checks"]}


async def test_advisory_time_approval_price_and_recovery(monkeypatch):
    clock = [0.0]
    settings = {"targets": {"minutes": 1}, "revision": 1}
    monkeypatch.setenv(
        "SW_SOFT_BUDGET_RATES",
        json.dumps(
            {
                "model": {
                    "version": "v1",
                    "input": 2,
                    "cached": 1,
                    "output": 3,
                    "valid_from": "2020-01-01T00:00:00Z",
                    "valid_until": "2099-01-01T00:00:00Z",
                }
            }
        ),
    )
    budget = SoftBudget("model", lambda: settings, clock=lambda: clock[0])

    async def approve(_):
        clock[0] += 60
        return "deny"

    await budget.track(approve)({})
    clock[0] += 43
    assert budget.snapshot()["level"] == 70
    settings.update(targets={"input_tokens": 100}, revision=2)
    event = {
        "input_tokens": 96,
        "output_tokens": 10,
        "prompt_cache_hit_tokens": 2,
        "request_index": 1,
    }
    budget.observe(event, False)
    budget.observe(event, False)
    saved = budget.snapshot()
    assert saved["level"] == 95 and saved["requests"] == 1 and saved["estimated_usd"] == 0.00022
    budget.reset()
    budget.restore({**saved, "notified": 95})
    assert budget.snapshot()["active_seconds"] == 43 and budget.notified == 95
    budget.observe({"request_index": 2}, True)
    assert budget.snapshot()["estimated_usd"] is None
    assert SoftBudget("unknown", lambda: {}).snapshot()["estimated_usd"] is None
    with pytest.raises(ValidationError):
        Targets(minutes=0)


@pytest.mark.parametrize("target", [None, {}, {"input_tokens": 1}])
async def test_daily_finalization_no_extra_sampling_and_sqlite(tmp_path, target):
    (tmp_path / "a.txt").write_text("test")
    model = FakeModel(
        [
            AssistantReply(
                tool_calls=(ToolCall("one", "read_file", '{"path":"a.txt"}'),),
                stop_reason="tool_calls",
                usage={"prompt_tokens": 100, "completion_tokens": 1},
            ),
            AssistantReply("Done."),
        ]
    )
    with SessionStore(tmp_path, data_dir=tmp_path / "state") as store:
        registry = ToolRegistry(
            tmp_path, PolicyEngine("auto", workspace=tmp_path), artifacts_dir=store.artifacts_dir
        )
        agent = Agent(model, registry, store=store)
        if target is not None:
            agent.daily_acceptance = True
            agent.soft_budget = SoftBudget("fake", lambda: {"targets": target})
        outcome = await agent.run("Read a.txt.")
        events = store.load_events()
        assert outcome.model_calls == 2 and outcome.verification_status == "not_run"
        assert sum(e.type == "acceptance.finalized" for e in events) == int(target is not None)
        assert sum("[Soft budget]" in m.content for m in model.requests[-1].messages) == int(
            bool(target)
        )
        if target is None:
            assert not any(e.type.startswith("budget.") for e in events)


def test_public_projections_and_deduplicated_usage():
    pytest.importorskip("fastapi")
    from stellarweaver.web.app import public_event
    from stellarweaver.web.run_export import _event
    from stellarweaver.web.run_receipt import build_run_receipt

    gate = {"type": "requirement_gate.evaluated", "payload": {"gap_count": 2, "private": "secret"}}
    assert public_event(gate)["payload"] == _event(gate)["payload"] == {"gap_count": 2}
    data = summary(cmd())
    data["checks"][0]["stdout"] = "secret"
    event = {"type": "acceptance.finalized", "payload": data}
    assert _event(event)["payload"] == public_event(event)["payload"]
    assert "secret" not in json.dumps(_event(event))
    request = {
        "type": "model.completed",
        "payload": {"request_index": 1, "input_tokens": 12, "input_estimated": False},
    }
    tool = {"type": "tool.completed", "payload": {"operation_id": "o", "status": "denied"}}
    receipt = build_run_receipt(
        [
            {"type": "run.settings", "payload": {}},
            request,
            request,
            tool,
            tool,
            {"type": "model.started", "payload": {"request_index": 2, "exploration_id": "e"}},
            {"type": "model.failed", "payload": {"request_index": 2, "exploration_id": "e"}},
        ],
        {},
    )
    assert receipt["usage"]["input"]["unknown_requests"] == 1
    assert receipt["usage"]["input"]["reported_tokens"] == 12
    assert receipt["details"]["denied"] == 1 and receipt["details"]["explorations"] == 1
