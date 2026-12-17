"""Unit tests for Gemini Google Search grounding and Tavily `tav_search`."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI

from stellarweaver.config import AppConfig, LimitsConfig, ModelConfig, PolicyConfig, RetryConfig
from stellarweaver.domain import AssistantReply, JSONDict, ToolCall
from stellarweaver.policy import BENCHMARK_TOOLS, GOOGLE_SEARCH, TAV_SEARCH, PolicyEngine
from stellarweaver.providers.openai_compatible import OpenAICompatibleChatProvider
from stellarweaver.runtime.service import build_agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.web_search import (
    TavilySearchArgs,
    configured_tavily_api_key,
    register_tavily_search,
    tavily_lookup,
)
from stellarweaver.tools.workspace import ToolError


def _openai_completion(message: JSONDict, stop: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chat-gemini",
            "object": "chat.completion",
            "created": 0,
            "model": "gemini-4-hydrogen",
            "choices": [
                {"index": 0, "finish_reason": stop, "message": {"role": "assistant", **message}}
            ],
            "usage": {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42},
        },
    )


@pytest.mark.parametrize("case", ["found", "no_sources", "http_429"])
async def test_gemini_google_search_round_trip(tmp_path: Path, case: str) -> None:
    openai_requests: list[JSONDict] = []
    native_requests: list[tuple[str, dict[str, str], JSONDict]] = []
    cited_url = "https://ai.google.dev/gemini-api/docs/google-search"
    other_url = "https://example.org/background"
    signature = "sig-gemini-search-turn-1"

    def handle(request: httpx.Request) -> httpx.Response:
        wire = json.loads(request.content)
        url = str(request.url)
        if ":generateContent" in url:
            native_requests.append((url, dict(request.headers), wire))
            assert url == (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-4-hydrogen:generateContent"
            )
            assert request.headers["x-goog-api-key"] == "gemini-fixture-secret"
            assert wire["tools"] == [{"googleSearch": {}}]
            assert wire["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
            assert len(wire["contents"]) == 1
            assert wire["contents"][0]["parts"][0]["text"].endswith("Gemini 4 pricing")
            assert "keep private" not in wire["contents"][0]["parts"][0]["text"]
            if case == "http_429":
                return httpx.Response(
                    429,
                    headers={"retry-after": "1"},
                    json={"error": {"message": "gemini-fixture-secret leaked body"}},
                )
            if case == "no_sources":
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {
                                "content": {"parts": [{"text": "Uncited response"}], "role": "model"},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 18,
                            "candidatesTokenCount": 8,
                            "totalTokenCount": 26,
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "modelVersion": "gemini-4-hydrogen",
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "PRIVATE_GEMINI_THOUGHT", "thought": True},
                                    {"text": "Gemini 4 supports Google Search grounding."},
                                ],
                            },
                            "finishReason": "STOP",
                            "groundingMetadata": {
                                "webSearchQueries": ["Gemini 4 pricing", "Gemini grounding"],
                                "groundingChunks": [
                                    {"web": {"uri": "javascript:alert(1)", "title": "Bad"}},
                                    {"web": {"uri": other_url, "title": "Background"}},
                                    {"web": {"uri": cited_url, "title": "Official Docs"}},
                                    {"web": {"uri": cited_url, "title": "Duplicate"}},
                                ],
                                "groundingSupports": [
                                    {"groundingChunkIndices": [2]},
                                ],
                            },
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 20,
                        "toolUsePromptTokenCount": 15,
                        "candidatesTokenCount": 25,
                        "thoughtsTokenCount": 10,
                        "totalTokenCount": 70,
                        "cachedContentTokenCount": 5,
                    },
                },
            )

        openai_requests.append(wire)
        if len(openai_requests) == 1:
            assert [tool["function"]["name"] for tool in wire["tools"]] == [GOOGLE_SEARCH]
            return _openai_completion(
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_gsearch",
                            "type": "function",
                            "function": {
                                "name": GOOGLE_SEARCH,
                                "arguments": '{"query": "  Gemini 4 pricing  "}',
                            },
                            "extra_content": {"google": {"thought_signature": signature}},
                        }
                    ],
                },
                "tool_calls",
            )
        # Second OpenAI turn must echo thought_signature and hide private search thought.
        assistant_msg = wire["messages"][-2]
        assert assistant_msg["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": signature}
        }
        tool_msg = json.loads(wire["messages"][-1]["content"])
        assert "PRIVATE_GEMINI_THOUGHT" not in wire["messages"][-1]["content"]
        assert "gemini-fixture-secret" not in wire["messages"][-1]["content"]
        assert tool_msg["status"] == ("ok" if case == "found" else "error")
        return _openai_completion({"content": "Final grounded answer."})

    root = tmp_path / "chat"
    root.mkdir()
    model_config = ModelConfig(
        provider="gemini",
        model="gemini-4-hydrogen",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        reasoning_effort="medium",
    )
    config = AppConfig(
        model=model_config,
        limits=LimitsConfig(max_model_calls=4),
        policy=PolicyConfig(preset="read-only"),
        retry=RetryConfig(max_retries=0),
    )
    async with AsyncOpenAI(
        api_key="gemini-fixture-secret",
        base_url=model_config.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    ) as client:
        provider = OpenAICompatibleChatProvider(
            model_config, "gemini-fixture-secret", client=client
        )
        with SessionStore(root, tmp_path / "state") as store:
            agent = build_agent(
                config,
                provider,
                store,
                chat_only=True,
                enable_web_search=True,
                stream=False,
            )
            outcome = await agent.run("Check pricing. keep private.")
            assert outcome.run_status == "completed"
            assert len(native_requests) == 1
            (result,) = store.load_results()
            events = store.load_events()
            if case == "found":
                assert result.status == "ok"
                # Cited chunk appears first, invalid URL dropped, duplicate deduplicated.
                assert result.data["sources"] == [
                    {"url": cited_url, "title": "Official Docs"},
                    {"url": other_url, "title": "Background"},
                ]
                assert "PRIVATE_GEMINI_THOUGHT" not in result.data["summary"]
                (assessment,) = [e for e in events if e.type == "security.assessed"]
                assert assessment.payload["level"] == "L0"
                assert assessment.payload["executor"] == "provider"
                (lookup_started,) = [
                    e
                    for e in events
                    if e.type == "model.started" and e.payload.get("purpose") == GOOGLE_SEARCH
                ]
                assert lookup_started.payload["thinking"] == "enabled"
                assert lookup_started.payload["reasoning_effort"] == "low"
                assert any(
                    (e.payload.get("usage") or {}).get("tool_search") == 2
                    and (e.payload.get("usage") or {}).get("prompt_tokens") == 35
                    and (e.payload.get("usage") or {}).get("completion_tokens") == 35
                    for e in events
                    if e.type == "model.completed"
                )
            elif case == "no_sources":
                assert result.data["code"] == "WEB_SEARCH_NO_SOURCES"
            else:
                assert result.data["code"] == "WEB_SEARCH_FAILED"
                assert "gemini-fixture-secret" not in result.content


def test_configured_tavily_api_key_prefers_standard_name_and_accepts_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_KEY", raising=False)
    assert configured_tavily_api_key() is None

    monkeypatch.setenv("TAVILY_KEY", "tvly-legacy")
    assert configured_tavily_api_key() == "tvly-legacy"

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-primary")
    assert configured_tavily_api_key() == "tvly-primary"


async def test_tav_search_round_trip_sanitization_and_errors(tmp_path: Path) -> None:
    captured: list[tuple[str, dict[str, str], JSONDict]] = []
    status_to_return = 200

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append((str(request.url), dict(request.headers), body))
        if status_to_return == 401:
            return httpx.Response(401, json={"error": "invalid tvly-secret-token"})
        if status_to_return == 204:
            return httpx.Response(200, json={"results": [], "answer": ""})
        return httpx.Response(
            200,
            json={
                "query": body["query"],
                "answer": "Tavily synthesized answer.",
                "response_time": 0.81234,
                "results": [
                    {
                        "title": "Bad JS",
                        "url": "javascript:alert(1)",
                        "content": "skip",
                        "score": 0.99,
                    },
                    {
                        "title": "Bad Creds",
                        "url": "https://user:pass@example.com/private",
                        "content": "skip",
                        "score": 0.95,
                    },
                    {
                        "title": "Official Tavily Docs",
                        "url": "https://docs.tavily.com/documentation/api-reference/endpoint/search",
                        "content": "Search endpoint documentation snippet.",
                        "published_date": "2026-12-01",
                        "score": 0.94123,
                    },
                    {
                        "title": "Duplicate",
                        "url": "https://docs.tavily.com/documentation/api-reference/endpoint/search",
                        "content": "dup",
                        "score": 0.5,
                    },
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http_client:
        args = TavilySearchArgs(
            query="Tavily REST search API",
            topic="news",
            search_depth="advanced",
            max_results=3,
            time_range="week",
        )
        result = await tavily_lookup(args, api_key="tvly-secret-token", http_client=http_client)
        assert len(captured) == 1
        url, headers, payload = captured[0]
        assert url == "https://api.tavily.com/search"
        assert headers["authorization"] == "Bearer tvly-secret-token"
        assert payload == {
            "query": "Tavily REST search API",
            "topic": "news",
            "search_depth": "advanced",
            "max_results": 3,
            "time_range": "week",
            "include_answer": True,
            "include_raw_content": False,
            "include_images": False,
        }
        data = result["data"]
        assert data["summary"] == "Tavily synthesized answer."
        assert data["response_time_seconds"] == 0.812
        assert data["sources"] == [
            {
                "url": "https://docs.tavily.com/documentation/api-reference/endpoint/search",
                "title": "Official Tavily Docs",
                "snippet": "Search endpoint documentation snippet.",
                "published_at": "2026-12-01",
                "score": 0.9412,
            }
        ]

        # 401 error never leaks API key.
        status_to_return = 401
        with pytest.raises(ToolError) as exc_info:
            await tavily_lookup(args, api_key="tvly-secret-token", http_client=http_client)
        assert exc_info.value.code == "TAVILY_SEARCH_FAILED"
        assert "tvly-secret-token" not in exc_info.value.message

        # Empty results + empty answer raises WEB_SEARCH_NO_SOURCES.
        status_to_return = 204
        with pytest.raises(ToolError) as exc_empty:
            await tavily_lookup(args, api_key="tvly-secret-token", http_client=http_client)
        assert exc_empty.value.code == "WEB_SEARCH_NO_SOURCES"


async def test_web_search_security_and_benchmark_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-should-not-leak-to-benchmark")

    # 1) BENCHMARK_TOOLS excludes both google_search and tav_search.
    assert GOOGLE_SEARCH not in BENCHMARK_TOOLS
    assert TAV_SEARCH not in BENCHMARK_TOOLS

    # 2) Non-public queries are L3 denied on both google_search and tav_search.
    engine = PolicyEngine("read-only", workspace=repo)
    registry = ToolRegistry(repo, engine)
    async def dummy_lookup(_q: str) -> AssistantReply:
        return AssistantReply("ok", web_sources=({"url": "https://example.org"},))

    from stellarweaver.tools.web_search import register_search

    register_search(registry, dummy_lookup, tool_name=GOOGLE_SEARCH)
    assert register_tavily_search(registry, api_key="tvly-test") is True
    for tool_name in (GOOGLE_SEARCH, TAV_SEARCH):
        for bad_query in (
            r"C:\Users\alice\secret.txt",
            "/etc/passwd",
            "api_key=sk-12345",
            "postgres://admin:pass@db.internal/prod",
        ):
            blocked = await registry.dispatch(
                ToolCall("bad", tool_name, json.dumps({"query": bad_query}))
            )
            assert blocked.status == "denied", (tool_name, bad_query, blocked)

    # 3) Benchmark preset hard-denies both google_search and tav_search even for public queries.
    bench_registry = ToolRegistry(repo, PolicyEngine("benchmark", workspace=repo))
    register_search(bench_registry, dummy_lookup, tool_name=GOOGLE_SEARCH)
    register_tavily_search(bench_registry, api_key="tvly-test")
    for tool_name in (GOOGLE_SEARCH, TAV_SEARCH):
        denied = await bench_registry.dispatch(
            ToolCall("bench", tool_name, json.dumps({"query": "Python 3.12 release notes"}))
        )
        assert denied.status == "denied"

    # 4) Agent with enable_web_search=False never registers google_search or tav_search,
    #    while enable_web_search=True registers both when Gemini + tavily_api_key are supplied.
    model_cfg = ModelConfig(
        provider="gemini",
        model="gemini-4-hydrogen",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    )
    app_cfg = AppConfig(model=model_cfg, policy=PolicyConfig(preset="read-only"))
    async with AsyncOpenAI(
        api_key="fixture",
        base_url=model_cfg.base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200))),
    ) as client:
        provider = OpenAICompatibleChatProvider(model_cfg, "fixture", client=client)
        with SessionStore(repo, tmp_path / "state-off") as store_off:
            agent_off = build_agent(
                app_cfg,
                provider,
                store_off,
                chat_only=True,
                enable_web_search=False,
                tavily_api_key="tvly-ignored-when-disabled",
            )
            names_off = {s["function"]["name"] for s in agent_off.registry.schemas()}
            assert GOOGLE_SEARCH not in names_off and TAV_SEARCH not in names_off

        with SessionStore(repo, tmp_path / "state-on") as store_on:
            agent_on = build_agent(
                app_cfg,
                provider,
                store_on,
                chat_only=True,
                enable_web_search=True,
                tavily_api_key="tvly-enabled",
            )
            names_on = {s["function"]["name"] for s in agent_on.registry.schemas()}
            assert names_on == {GOOGLE_SEARCH, TAV_SEARCH}
