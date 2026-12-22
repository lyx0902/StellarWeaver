"""Regression tests covering P0/P1/P2 audit fixes across runtime, critic, web, and context."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI

from stellarweaver.config import ContextConfig, HarnessConfig, ModelConfig
from stellarweaver.context.manager import ContextManager
from stellarweaver.context.recall import (
    RECALL_EVIDENCE_TOOL,
    recall_evidence,
    register_recall_tool,
)
from stellarweaver.domain import (
    AgentEvent,
    AssistantReply,
    Message,
    ModelRequest,
    ToolCall,
    ToolResult,
)
from stellarweaver.evals.harbor_pricing import estimate_model_cost_usd
from stellarweaver.evals.terminal_bench import _summarize_usage_events
from stellarweaver.policy import DS_SEARCH, GOOGLE_SEARCH, TAV_SEARCH, PolicyEngine
from stellarweaver.providers.base import ProviderError
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.providers.streaming import ChatCompletionAccumulator
from stellarweaver.runtime.critic import _parse_pre_probe_output
from stellarweaver.runtime.critic_evidence_v2 import assess_receipt_evidence_v2
from stellarweaver.runtime.loop import Agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.web_search import sanitize_public_url
from stellarweaver.web.app import public_event
from stellarweaver.web.observability import SlidingWindowRateLimiter, WebMetrics
from stellarweaver.web.oidc import OIDC, OIDCConfig


def test_model_config_rejects_http_localhost_prefix_bypass() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        ModelConfig(
            provider="gemini",
            model="gemini-helium",
            base_url="http://localhost.evil.com/v1",
        )
    with pytest.raises(ValueError, match="HTTPS"):
        ModelConfig(
            provider="gemini",
            model="gemini-helium",
            base_url="http://127.0.0.1@evil.com/v1",
        )
    # Genuine loopback HTTP and HTTPS remain valid.
    local = ModelConfig(
        provider="deepseek",
        model="deepseek-flash",
        base_url="http://127.0.0.1:8000/v1",
    )
    assert local.base_url == "http://127.0.0.1:8000/v1"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8080/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "https://service.internal/api",
        "https://user:pass@example.org/",
    ],
)
def test_sanitize_public_url_blocks_private_and_metadata_hosts(bad_url: str) -> None:
    assert sanitize_public_url(bad_url) is None


def test_sanitize_public_url_allows_public_https() -> None:
    assert sanitize_public_url("https://docs.python.org/3/") == "https://docs.python.org/3/"


@pytest.mark.asyncio
async def test_deepseek_non_streaming_complete_allows_disable_thinking_with_tools() -> None:
    cfg = ModelConfig(
        provider="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com/v1",
        thinking="enabled",
    )

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chat-1",
                "object": "chat.completion",
                "created": 0,
                "model": "deepseek-flash",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    async with AsyncOpenAI(
        api_key="fixture",
        base_url=cfg.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        provider = OpenAICompatibleChatProvider(cfg, "fixture", client=client)
        reply = await provider.complete(
            ModelRequest(
                messages=(Message("user", "hello"),),
                tools=({"type": "function", "function": {"name": "read_file", "parameters": {}}},),
                max_output_tokens=64,
                disable_thinking=True,
            )
        )
        assert reply.text == "ok"


@pytest.mark.asyncio
async def test_web_mode_infinite_retry_after_fails_fast_instead_of_hanging(tmp_path: Path) -> None:
    class _InfRetryProvider:
        def capabilities(self) -> Any:
            from stellarweaver.providers.base import ModelCapabilities

            return ModelCapabilities(tool_calling=True, streaming=False, context_window_tokens=32000)

        async def complete(self, _req: ModelRequest) -> AssistantReply:
            raise ProviderError("rate limited", retryable=True, retry_after_seconds=math.inf)

    registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
    with SessionStore(tmp_path, tmp_path / "state") as store:
        agent = Agent(
            _InfRetryProvider(),  # type: ignore[arg-type]
            registry,
            store=store,
            enforce_run_budget=False,
            max_retries=2,
            max_retry_delay_seconds=5.0,
        )
        outcome = await agent.run("say hi")
        assert outcome.run_status == "failed"


def test_agent_init_is_idempotent_on_reused_registry(tmp_path: Path) -> None:
    class _StubProvider:
        def capabilities(self) -> Any:
            from stellarweaver.providers.base import ModelCapabilities

            return ModelCapabilities(tool_calling=True, streaming=False, context_window_tokens=32000)

        async def complete(self, _req: ModelRequest) -> AssistantReply:
            return AssistantReply("ok")

    registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
    harness = HarnessConfig(subagent_exploration=True)
    with SessionStore(tmp_path, tmp_path / "s1") as s1, SessionStore(tmp_path, tmp_path / "s2") as s2:
        Agent(
            _StubProvider(),  # type: ignore[arg-type]
            registry,
            store=s1,
            harness_config=harness,
            enable_web_search=True,
            tavily_api_key="tvly-test-key",
        )
        # Re-initializing a second Agent on the same registry must not raise Duplicate tool.
        Agent(
            _StubProvider(),  # type: ignore[arg-type]
            registry,
            store=s2,
            harness_config=harness,
            enable_web_search=True,
            tavily_api_key="tvly-test-key",
        )


def test_store_reconcile_marks_interrupted_bash_run_tests_and_remote_mutations_unknown(
    tmp_path: Path,
) -> None:
    with SessionStore(tmp_path, tmp_path / "state") as store:
        assistant_id = store.record_assistant(
            Message(
                "assistant",
                "",
                tool_calls=(
                    ToolCall("c1", "bash", '{"command":"rm -rf tmp"}'),
                    ToolCall("c2", "run_tests", '{"target":"tests"}'),
                    ToolCall("c3", "mcp__deploy", '{"env":"prod"}'),
                ),
            )
        )
        op1 = store.operation_id_for(assistant_id, "c1")
        op2 = store.operation_id_for(assistant_id, "c2")
        op3 = store.operation_id_for(assistant_id, "c3")
        for op, cid, tool, extra in (
            (op1, "c1", "bash", {}),
            (op2, "c2", "run_tests", {"authorization_tool": "run_command"}),
            (op3, "c3", "mcp__deploy", {"remote": True, "confirmed_read_only": False}),
        ):
            payload = {"operation_id": op, "call_id": cid, "tool": tool, **extra}
            store.record_approved(assistant_id, {**payload, "decision": "allow"})
            store.record_intent(assistant_id, payload)
        assert store.latest_event_seq() == store.load_events()[-1].seq
        report = store.reconcile()
        assert report["requires_attention"] is True
        by_op = {row["operation_id"]: row for row in report["operations"]}
        for op in (op1, op2, op3):
            assert by_op[op]["status"] == "unknown"
            assert by_op[op]["data"]["code"] == "RECOVERY_COMMAND_UNKNOWN"


def test_critic_probe_exit_127_and_pipefail_assessment() -> None:
    snap = _parse_pre_probe_output("sh: python3: not found\n", return_code=127)
    assert snap.complete is False
    assert snap.reason == "probe_exit_127"

    pipefail_res = ToolResult(
        call_id="c1",
        operation_id="op1",
        tool_name="bash",
        status="ok",
        content="exit_code=0",
        data={
            "command": "set -o pipefail; pytest -q | tee test.log",
            "exit_code": 0,
            "timed_out": False,
            "stdout": "4 passed in 0.2s\n",
            "stderr": "",
        },
    )
    assessed = assess_receipt_evidence_v2(pipefail_res)
    assert assessed.execution_outcome == "ok"
    assert assessed.evidence_strength == "behavioral_verification"


def test_public_event_projects_sources_for_all_web_search_tools() -> None:
    sources = [{"url": "https://example.org", "title": "Example"}]
    for tool_name in (DS_SEARCH, GOOGLE_SEARCH, TAV_SEARCH):
        projected = public_event(
            {
                "type": "tool.completed",
                "payload": {
                    "tool_name": tool_name,
                    "status": "ok",
                    "content": "summary",
                    "data": {"sources": sources},
                },
            }
        )
        assert projected["payload"]["sources"] == sources


def test_rate_limiter_and_prometheus_metrics() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0)
    assert limiter.allow("ip:login", now=100.0) is True
    assert limiter.allow("ip:login", now=101.0) is True
    assert limiter.allow("ip:login", now=102.0) is False
    assert limiter.allow("ip:login", now=161.0) is True

    metrics = WebMetrics()
    metrics.inc("http_requests_total", 3)
    assert metrics.try_acquire_sse(1) is True
    assert metrics.try_acquire_sse(1) is False
    metrics.release_sse()
    body = metrics.render_prometheus()
    assert "sw_web_http_requests_total 3" in body
    assert "sw_web_sse_rejected_total 1" in body


@pytest.mark.asyncio
async def test_oidc_begin_evicts_oldest_flow_instead_of_503_dos() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/.well-known/openid-configuration")
        return httpx.Response(
            200,
            json={
                "issuer": "https://idp.example.org",
                "authorization_endpoint": "https://idp.example.org/authorize",
                "token_endpoint": "https://idp.example.org/token",
                "jwks_uri": "https://idp.example.org/jwks",
            },
        )

    oidc = OIDC(
        OIDCConfig(
            issuer="https://idp.example.org",
            origin="https://app.example.org",
            client_id="cid",
            client_secret="secret",
        ),
        transport=httpx.MockTransport(handle),
    )
    first_state = ""
    for i in range(260):
        _, state = await oidc.begin()
        if i == 0:
            first_state = state
    assert len(oidc._flows) == 256
    assert first_state not in oidc._flows


def test_context_manager_evidence_priority_and_deterministic_recall(tmp_path: Path) -> None:
    messages = [
        Message("system", "sys"),
        Message("user", "Fix parser and never touch schema.sql"),
        Message("assistant", "", tool_calls=(ToolCall("c1", "apply_patch", "{}"),)),
        Message(
            "tool",
            json.dumps(
                {
                    "tool_name": "apply_patch",
                    "operation_id": "op1",
                    "status": "ok",
                    "data": {"paths": ["src/parser.py"]},
                }
            ),
            tool_call_id="c1",
        ),
        Message("assistant", "", tool_calls=(ToolCall("c2", "run_tests", "{}"),)),
        Message(
            "tool",
            json.dumps(
                {
                    "tool_name": "run_tests",
                    "operation_id": "op2",
                    "status": "ok",
                    "data": {"target": "tests/test_parser.py", "exit_code": 0},
                }
            ),
            tool_call_id="c2",
        ),
        Message("assistant", "", tool_calls=(ToolCall("c3", "read_file", "{}"),)),
        Message(
            "tool",
            json.dumps(
                {
                    "tool_name": "read_file",
                    "operation_id": "op3",
                    "status": "ok",
                    "data": {"path": "README.md", "content": "x" * 6000},
                }
            ),
            tool_call_id="c3",
        ),
        Message("assistant", "done"),
    ]
    cm = ContextManager(evidence_priority=True)
    proj = cm.build(
        messages,
        [],
        max_output_tokens=64,
        context_window_tokens=2800,
        context_config=ContextConfig(recent_complete_rounds=1, fresh_tool_rounds=1, reserve_tokens=512),
        force=True,
    )
    assert proj.compacted is True
    changed = {item["tool_name"] for item in proj.summary["changed_files"]}
    verified = {item["tool_name"] for item in proj.summary["verified_commands"]}
    assert "apply_patch" in changed
    assert "run_tests" in verified

    recalled = recall_evidence(messages, "schema.sql")
    assert recalled["shown"] >= 1
    assert recalled["items"][0]["category"] == "user_constraint"

    registry = ToolRegistry(tmp_path, PolicyEngine("read-only", workspace=tmp_path))
    register_recall_tool(registry, lambda: messages)
    assert RECALL_EVIDENCE_TOOL in {s["function"]["name"] for s in registry.schemas()}


def test_stream_accumulator_bounded_tail_detects_repetition() -> None:
    acc = ChatCompletionAccumulator(
        max_output_tokens=256,
        capture_reasoning=True,
        detect_repetition=True,
        repetition_min_chars=64,
        repetition_min_repeats=8,
    )

    class _Delta:
        role = None
        content = None
        function_call = None
        tool_calls = None

        def __init__(self, r: str) -> None:
            self.reasoning_content = r

    class _Choice:
        index = 0
        finish_reason = None

        def __init__(self, r: str) -> None:
            self.delta = _Delta(r)

    class _Chunk:
        usage = None
        model = "deepseek-flash"
        system_fingerprint = "fp"

        def __init__(self, r: str) -> None:
            self.choices = [_Choice(r)]

    with pytest.raises(ProviderError):
        for _ in range(20):
            acc.feed(_Chunk("looping thought segment; "))  # type: ignore[arg-type]


def test_harbor_pricing_returns_none_for_non_deepseek_models() -> None:
    assert (
        estimate_model_cost_usd(
            response_models=["gemini-helium"],
            input_tokens=100_000,
            cached_input_tokens=50_000,
            output_tokens=10_000,
        )
        is None
    )
    summary = _summarize_usage_events(
        [
            AgentEvent(
                session_id="s1",
                run_id="r1",
                seq=1,
                type="model.completed",
                payload={
                    "response_model": "gemini-helium",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "prompt_cache_hit_tokens": 500,
                    "input_estimated": False,
                    "output_estimated": False,
                },
                timestamp="2026-12-22T00:00:00Z",
            )
        ],
        source="test",
    )
    assert summary["reported_estimated_cost_usd"] is None


@pytest.mark.asyncio
async def test_pinned_repo_map_eliminates_per_turn_prefix_divergence(tmp_path: Path) -> None:
    from stellarweaver.providers.fake import FakeModel

    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "alpha.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (workspace / "beta.py").write_text("from alpha import add\n", encoding="utf-8")

    captured: list[ModelRequest] = []
    replies = iter(
        [
            AssistantReply("", (ToolCall("c1", "list_files", '{"path":"."}'),), stop_reason="tool_calls"),
            AssistantReply("", (ToolCall("c2", "read_file", '{"path":"alpha.py"}'),), stop_reason="tool_calls"),
            AssistantReply("", (ToolCall("c3", "read_file", '{"path":"beta.py"}'),), stop_reason="tool_calls"),
            AssistantReply("Done inspecting."),
        ]
    )

    def respond(request: ModelRequest) -> AssistantReply:
        captured.append(request)
        return next(replies)

    with SessionStore(workspace, tmp_path / "state") as store:
        registry = ToolRegistry(workspace, PolicyEngine("read-only", workspace=workspace))
        agent = Agent(
            FakeModel(respond),
            registry,
            store=store,
            project_context=True,
            harness_config=HarnessConfig(sticky_context_checkpoint=True),
        )
        agent.pin_repo_map_in_prefix = True
        outcome = await agent.run("Read alpha.py and beta.py")
        assert outcome.run_status == "completed"
        events = store.load_events()
        assert not any(e.type == "cache.prefix_diverged" for e in events)
        assert len(captured) == 4
        # RepoMap must stay pinned before the user message and byte-identical across all turns.
        first_repo_idx = next(
            i
            for i, m in enumerate(captured[0].messages)
            if m.role == "system" and "Derived workspace repo map" in m.content
        )
        first_user_idx = next(i for i, m in enumerate(captured[0].messages) if m.role == "user")
        assert first_repo_idx < first_user_idx
        pinned_content = captured[0].messages[first_repo_idx].content
        for req in captured[1:]:
            assert req.messages[first_repo_idx].content == pinned_content


def test_run_python_snippet_assertion_verification_and_anti_fraud() -> None:
    from stellarweaver.runtime.acceptance import final_acceptance
    from stellarweaver.runtime.requirement_gate import (
        evaluate_completion_gate,
        extract_public_requirements,
    )
    from stellarweaver.runtime.verification_receipts import (
        classify_delivery_check,
        parse_tool_receipt,
    )

    def _snippet_result(op_id: str, code: str, *, exit_code: int = 0) -> ToolResult:
        return ToolResult(
            call_id=op_id,
            operation_id=op_id,
            tool_name="run_python_snippet",
            status="ok" if exit_code == 0 else "error",
            content="ok" if exit_code == 0 else "AssertionError",
            data={
                "argv": ["python", "-I", "-B", "-c", "runner", "run_python_snippet", code],
                "cwd": ".",
                "exit_code": exit_code,
                "process_management": {"cleanup_confirmed": True},
                "diagnostic": {"action": "run_python_snippet", "target": ".", "framework": "python"},
            },
        )

    # Anti-fraud: print-only and constant-only asserts are NEVER valid verification.
    for fake_code in (
        'print("all tests passed")',
        "import math\nassert True",
        "import math\nassert 1 == 1",
    ):
        fake_res = _snippet_result("op-fake", fake_code, exit_code=0)
        receipt = parse_tool_receipt(fake_res, 0)
        assert receipt.is_verification is False
        assert receipt.valid_pass is False
        obs, _, _ = classify_delivery_check(
            {
                "tool": "run_python_snippet",
                "status": "ok",
                "exit_code": 0,
                "argv": fake_res.data["argv"],
                "cleanup_confirmed": True,
                "input_sha256": "abc",
            },
            isolated=True,
        )
        assert obs == "unconfirmed"

    # Substantive assertion snippet (import + non-constant assert) is valid verification.
    real_code = "import task2\nres = task2.solve(5)\nassert res == 42"
    fail_res = _snippet_result("op-fail", real_code, exit_code=1)
    pass_res = _snippet_result("op-pass", real_code, exit_code=0)
    assert parse_tool_receipt(fail_res, 0).observed == "failed"
    pass_receipt = parse_tool_receipt(pass_res, 1)
    assert pass_receipt.is_verification is True
    assert pass_receipt.observed == "passed"
    assert pass_receipt.valid_pass is True

    obs, _, _ = classify_delivery_check(
        {
            "tool": "run_python_snippet",
            "status": "ok",
            "exit_code": 0,
            "argv": pass_res.data["argv"],
            "cleanup_confirmed": True,
            "input_sha256": "abc",
        },
        isolated=True,
    )
    assert obs == "passed"

    # Passing snippet resolves earlier failing snippet and satisfies generic verification.
    reqs = extract_public_requirements("请验证 task2 优化结果")
    report = evaluate_completion_gate(reqs, [fail_res, pass_res], final_text="验证完成。")
    assert report.passed is True
    acc = final_acceptance("请验证 task2 优化结果", (), [fail_res, pass_res], "验证完成。", None)
    assert acc["verification"] == "passed"


def test_requirement_gate_skips_status_report_clause_and_guides_zero_tests() -> None:
    from stellarweaver.runtime.requirement_gate import (
        evaluate_completion_gate,
        extract_public_requirements,
    )

    reqs = extract_public_requirements("验证状态为未确认。请说明已解决和仍待确认的部分。")
    assert not any(r.kind == "verification" for r in reqs)

    verify_reqs = extract_public_requirements("请验证优化结果")
    zero_test_res = ToolResult(
        call_id="c-zero",
        operation_id="op-zero",
        tool_name="run_command",
        status="error",
        content="Ran 0 tests in 0.000s\n\nNO TESTS RAN",
        data={
            "argv": ["python", "-m", "unittest", "-q"],
            "cwd": ".",
            "exit_code": 5,
            "stdout": "",
            "stderr": "----------------------------------------------------------------------\nRan 0 tests in 0.000s\n\nNO TESTS RAN\n",
        },
    )
    report = evaluate_completion_gate(verify_reqs, [zero_test_res], final_text="已完成。")
    assert report.passed is False
    assert report.zero_tests_observed is True
    reminder = report.reminder_message()
    assert "discovered 0 tests" in reminder
    assert "run_python_snippet" in reminder
