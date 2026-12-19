"""Offline tests for Gemini 4 Neon / Gemini Helium OpenAI-compatible protocol and Web model catalog."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIStatusError

from stellarweaver.config import AppConfig, ModelConfig
from stellarweaver.domain import DEFAULT_CONTEXT_WINDOW_TOKENS, Message, ModelRequest, ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.providers.openai_compatible import (
    OpenAICompatibleChatProvider,
    _context_length_failure,
    serialize_message,
)
from stellarweaver.providers.streaming import ChatCompletionAccumulator
from stellarweaver.runtime.loop import Agent
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.web.models import (
    GEMINI_OPENAI_BASE_URL,
    available_web_providers,
    build_web_model_config,
    catalog_payload,
    resolve_selection,
)


class _FakeStreamResponse:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def __aiter__(self) -> _FakeStreamResponse:
        self._iter = iter(self._chunks)
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _FakeCompletions:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeOpenAIClient:
    def __init__(self, responses: list[Any]) -> None:
        self.completions = _FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)

    def with_options(self, **kwargs: Any) -> _FakeOpenAIClient:
        del kwargs
        return self

    async def close(self) -> None:
        return None


def _gemini_config(model: str = "gemini-4-neon", effort: str = "high") -> ModelConfig:
    return ModelConfig(
        provider="gemini",
        base_url=GEMINI_OPENAI_BASE_URL,
        model=model,
        api_key_env="GEMINI_API_KEY",
        thinking="enabled",
        reasoning_effort=effort,  # type: ignore[arg-type]
        supports_streaming=True,
        supports_tools=True,
    )


def test_gemini_catalog_and_thinking_options_keep_200k_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SW_WEB_CONTEXT_WINDOW_TOKENS", raising=False)
    monkeypatch.delenv("SW_WEB_DEEPSEEK_THINKING", raising=False)
    monkeypatch.delenv("SW_WEB_DEEPSEEK_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("SW_WEB_GEMINI_REASONING_EFFORT", raising=False)

    avail = available_web_providers("deepseek", api_keys={"deepseek": "k1", "gemini": "k2"})
    assert avail == frozenset({"deepseek", "gemini"})
    models, default_model = catalog_payload("deepseek", available_providers=avail)
    assert default_model == "deepseek-flash"
    by_id = {m["id"]: m for m in models}
    assert set(by_id) == {"deepseek-flash", "gemini-4-neon", "gemini-helium"}
    assert [o["id"] for o in by_id["deepseek-flash"]["thinking_options"]] == [
        "off",
        "low",
        "high",
        "max",
    ]
    assert [o["label"] for o in by_id["deepseek-flash"]["thinking_options"]] == [
        "null",
        "low",
        "high",
        "max",
    ]
    assert [o["id"] for o in by_id["gemini-4-neon"]["thinking_options"]] == [
        "low",
        "medium",
        "high",
        "xhigh",
    ]
    assert [o["label"] for o in by_id["gemini-4-neon"]["thinking_options"]] == [
        "low",
        "medium",
        "high",
        "extra high",
    ]
    assert [o["id"] for o in by_id["gemini-helium"]["thinking_options"]] == [
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
    ]
    assert [o["label"] for o in by_id["gemini-helium"]["thinking_options"]] == [
        "minimal",
        "low",
        "medium",
        "high",
        "extra high",
    ]
    assert all(m["available"] is True for m in models)

    # Context window stays 200k by default for Gemini 4 Neon & Gemini Helium
    neon_cfg = build_web_model_config("gemini", model="gemini-4-neon", reasoning_effort="xhigh")
    assert neon_cfg.provider == "gemini"
    assert neon_cfg.model == "gemini-4-neon"
    assert neon_cfg.base_url == GEMINI_OPENAI_BASE_URL
    assert neon_cfg.api_key_env == "GEMINI_API_KEY"
    assert neon_cfg.reasoning_effort == "xhigh"
    assert neon_cfg.context_window_tokens == DEFAULT_CONTEXT_WINDOW_TOKENS
    assert neon_cfg.max_output_tokens == 16384

    helium_cfg = build_web_model_config("gemini", model="gemini-helium", reasoning_effort="minimal")
    assert helium_cfg.provider == "gemini"
    assert helium_cfg.model == "gemini-helium"
    assert helium_cfg.base_url == GEMINI_OPENAI_BASE_URL
    assert helium_cfg.api_key_env == "GEMINI_API_KEY"
    assert helium_cfg.thinking == "enabled"
    assert helium_cfg.reasoning_effort == "minimal"
    assert helium_cfg.context_window_tokens == DEFAULT_CONTEXT_WINDOW_TOKENS
    assert helium_cfg.max_output_tokens == 16384

    # Env override to 'minimal' applies to Helium and degrades safely to 'low' on Neon
    monkeypatch.setenv("SW_WEB_GEMINI_REASONING_EFFORT", "minimal")
    env_models, _ = catalog_payload("deepseek", available_providers=avail)
    env_by_id = {m["id"]: m for m in env_models}
    assert env_by_id["gemini-helium"]["default_thinking"] == "minimal"
    assert env_by_id["gemini-4-neon"]["default_thinking"] == "low"
    assert build_web_model_config("gemini", model="gemini-4-neon").reasoning_effort == "low"
    assert build_web_model_config("gemini", model="gemini-helium").reasoning_effort == "minimal"
    monkeypatch.delenv("SW_WEB_GEMINI_REASONING_EFFORT", raising=False)

    ds_off = build_web_model_config("deepseek", model="deepseek-flash", reasoning_effort="off")
    assert ds_off.thinking == "disabled"

    # Strict validation rejects removed models, mismatched provider/model, invalid tiers, and missing keys
    with pytest.raises(ValueError, match="Unsupported model"):
        resolve_selection("deepseek", model="gemini-4-hydrogen")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="deepseek-flash", reasoning_effort="xhigh")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="deepseek-flash", reasoning_effort="minimal")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="gemini-4-neon", reasoning_effort="off")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="gemini-4-neon", reasoning_effort="minimal")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="gemini-helium", reasoning_effort="off")
    with pytest.raises(ValueError, match="not supported"):
        resolve_selection("deepseek", model="gemini-helium", reasoning_effort="max")
    with pytest.raises(ValueError, match="does not belong"):
        resolve_selection("deepseek", provider="deepseek", model="gemini-4-neon")
    with pytest.raises(ValueError, match="does not belong"):
        resolve_selection("deepseek", provider="deepseek", model="gemini-helium")
    with pytest.raises(ValueError, match="not configured"):
        resolve_selection(
            "deepseek",
            model="gemini-helium",
            available_providers=frozenset({"deepseek"}),
        )


def test_gemini_streaming_accumulator_captures_thought_signature_handles_missing_index_and_stop() -> None:
    acc = ChatCompletionAccumulator(
        max_output_tokens=4096,
        capture_provider_extra=True,
        normalize_tool_finish=True,
    )
    # Chunk matches Google's official Gemini OpenAI compatibility format:
    # omitted tool_calls[0].index, extra_content.google.thought_signature, finish_reason='stop'.
    sig = "CvcQAdHN2OekY10ClPFkYA=="
    chunk1 = SimpleNamespace(
        usage=None,
        model="gemini-4-neon",
        system_fingerprint=None,
        choices=[
            SimpleNamespace(
                index=0,
                finish_reason=None,
                delta=SimpleNamespace(
                    role="assistant",
                    content=None,
                    function_call=None,
                    extra_content={"google": {"thought_signature": "msg-sig"}},
                    tool_calls=[
                        SimpleNamespace(
                            id="function-call-1",
                            type="function",
                            function=SimpleNamespace(
                                name="read_file", arguments='{"path":"a.py"}'
                            ),
                            extra_content={"google": {"thought_signature": sig}},
                        )
                    ],
                ),
            )
        ],
    )
    chunk2 = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=120,
            completion_tokens=45,
            total_tokens=165,
            prompt_tokens_details=SimpleNamespace(cached_tokens=80),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=30),
        ),
        model="gemini-4-neon",
        system_fingerprint=None,
        choices=[
            SimpleNamespace(
                index=0,
                finish_reason="stop",
                delta=SimpleNamespace(role=None, content=None, function_call=None, tool_calls=None),
            )
        ],
    )
    acc.feed(chunk1)
    acc.feed(chunk2)
    reply = acc.finish()
    assert reply.stop_reason == "tool_calls"
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].call_id == "function-call-1"
    assert reply.tool_calls[0].provider_extra == {"google": {"thought_signature": sig}}
    assert reply.provider_extra == {"google": {"thought_signature": "msg-sig"}}
    assert reply.usage == {
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "total_tokens": 165,
        "prompt_cache_hit_tokens": 80,
        "reasoning_tokens": 30,
    }


async def test_gemini_multi_turn_agent_loop_echoes_thought_signature_and_excludes_from_storage(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "hello.py").write_text("x = 1\n", encoding="utf-8")

    sig = "CrICAdHtim827fQ=="
    stream_turn1 = _FakeStreamResponse(
        [
            SimpleNamespace(
                usage=None,
                model="gemini-helium",
                system_fingerprint=None,
                choices=[
                    SimpleNamespace(
                        index=0,
                        finish_reason="tool_calls",
                        delta=SimpleNamespace(
                            role="assistant",
                            content=None,
                            function_call=None,
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id="fc-1",
                                    type="function",
                                    function=SimpleNamespace(
                                        name="read_file", arguments='{"path":"hello.py"}'
                                    ),
                                    extra_content={"google": {"thought_signature": sig}},
                                )
                            ],
                        ),
                    )
                ],
            )
        ]
    )
    stream_turn2 = _FakeStreamResponse(
        [
            SimpleNamespace(
                usage=None,
                model="gemini-helium",
                system_fingerprint=None,
                choices=[
                    SimpleNamespace(
                        index=0,
                        finish_reason="stop",
                        delta=SimpleNamespace(
                            role="assistant",
                            content="hello.py sets x = 1.",
                            function_call=None,
                            tool_calls=None,
                        ),
                    )
                ],
            )
        ]
    )
    fake_client = _FakeOpenAIClient([stream_turn1, stream_turn2])
    cfg = _gemini_config(model="gemini-helium", effort="minimal")
    provider = OpenAICompatibleChatProvider(cfg, "fake-gemini-key", client=fake_client)  # type: ignore[arg-type]

    assert provider.capabilities().web_search is True
    assert provider.capabilities().web_search_tool_name == "google_search"
    assert provider.capabilities().requires_reasoning_history is False
    assert provider.capabilities().request_settings == {
        "model": "gemini-helium",
        "thinking": "enabled",
        "reasoning_effort": "minimal",
    }

    with SessionStore(repo, data_dir=tmp_path / "state") as store:
        registry = ToolRegistry(repo, PolicyEngine("read-only", workspace=repo), artifacts_dir=store.artifacts_dir)
        agent = Agent(provider, registry, store=store, stream=True)
        outcome = await agent.run("inspect hello.py")

        assert outcome.run_status == "completed"
        assert "x = 1" in outcome.final_text
        assert len(fake_client.completions.calls) == 2

        # Turn 1 sends reasoning_effort='minimal'
        req1 = fake_client.completions.calls[0]
        assert req1["model"] == "gemini-helium"
        assert req1["extra_body"] == {"reasoning_effort": "minimal"}

        # Turn 2 echoes extra_content.google.thought_signature verbatim on the assistant tool_call
        req2 = fake_client.completions.calls[1]
        assistant_msgs = [m for m in req2["messages"] if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        assert assistant_msgs[0]["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": sig}
        }

        # Persisted SQLite session database MUST NOT leak opaque thought_signature!
        snap = SessionStore.inspect(store.path, workspace=repo)
        persisted_json = json.dumps([m.recorded() for m in snap.messages])
        assert sig not in persisted_json
        assert "provider_extra" not in persisted_json
        assert "extra_content" not in persisted_json
        assert sig.encode() not in store.path.read_bytes()


def test_gemini_disable_thinking_and_minimal_boundaries_and_deepseek_excludes_extra_content() -> None:
    fake_client = _FakeOpenAIClient([])
    neon_provider = OpenAICompatibleChatProvider(
        _gemini_config("gemini-4-neon", "xhigh"), "k", client=fake_client  # type: ignore[arg-type]
    )
    assert neon_provider._vendor_parameters(disable_thinking=False) == {"reasoning_effort": "xhigh"}
    assert neon_provider._vendor_parameters(disable_thinking=True) == {"reasoning_effort": "low"}

    # Neon degrades 'minimal' to 'low' if constructed directly via ModelConfig
    neon_min = OpenAICompatibleChatProvider(
        _gemini_config("gemini-4-neon", "minimal"), "k", client=fake_client  # type: ignore[arg-type]
    )
    assert neon_min._vendor_parameters(disable_thinking=False) == {"reasoning_effort": "low"}
    assert neon_min.capabilities().request_settings["reasoning_effort"] == "low"

    # Helium supports 'minimal' directly and maps disable_thinking=True to 'minimal'
    helium_provider = OpenAICompatibleChatProvider(
        _gemini_config("gemini-helium", "xhigh"), "k", client=fake_client  # type: ignore[arg-type]
    )
    assert helium_provider._vendor_parameters(disable_thinking=False) == {"reasoning_effort": "xhigh"}
    assert helium_provider._vendor_parameters(disable_thinking=True) == {"reasoning_effort": "minimal"}
    assert helium_provider.capabilities().web_search is True

    # Removed Hydrogen model is excluded from Gemini Google Search allowlist
    retired_provider = OpenAICompatibleChatProvider(
        _gemini_config("gemini-4-hydrogen", "high"), "k", client=fake_client  # type: ignore[arg-type]
    )
    assert retired_provider.capabilities().web_search is False

    # DeepSeek serialization never emits extra_content
    msg = Message(
        "assistant",
        "",
        (ToolCall("c1", "read_file", '{"path":"a"}', provider_extra={"google": {"thought_signature": "s"}}),),
        provider_extra={"google": {"thought_signature": "m"}},
    )
    ds_serialized = serialize_message(msg, include_reasoning=False, include_provider_extra=False)
    assert "extra_content" not in ds_serialized
    assert "extra_content" not in ds_serialized["tool_calls"][0]

    # Gemini context length error detection
    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    resp = httpx.Response(
        400,
        request=req,
        json={"error": {"message": "The input token count (250000) exceeds the maximum number of tokens allowed."}},
    )
    exc = APIStatusError("bad request", response=resp, body=resp.json())
    assert _context_length_failure(exc) is True
    assert AppConfig().model.provider == "fake"
    assert ModelRequest(messages=(Message("user", "hi"),)).disable_thinking is False
