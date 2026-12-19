"""Offline provider selection, stream assembly, public search and LSP timing."""

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from stellarweaver.cli import effective_config
from stellarweaver.config import GEMINI_OPENAI_BASE_URL, AppConfig, ModelConfig, load_config
from stellarweaver.domain import AssistantReply, ToolCall
from stellarweaver.policy import WEB_SEARCH_TOOLS, PolicyEngine
from stellarweaver.policy.risk import assess
from stellarweaver.providers.base import ProviderError
from stellarweaver.providers.streaming import ChatCompletionAccumulator
from stellarweaver.tools import lsp_diagnostics as lsp
from stellarweaver.tools.registry import ToolRegistry
from stellarweaver.tools.web_search import register_search
from stellarweaver.web.models import (
    ModelSelectionError,
    available_web_providers,
    catalog_payload,
    resolve_selection,
)


def test_minimal_boundary_in_cli_and_shared_configuration(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="DeepSeek does not support minimal"):
        ModelConfig(provider="deepseek", reasoning_effort="minimal")
    config_path = tmp_path / "settings.toml"
    config_path.write_text('[model]\nprovider="deepseek"\nreasoning_effort="minimal"\n')
    with pytest.raises(ValueError, match="DeepSeek does not support minimal"):
        load_config(tmp_path, config_path)
    helium = ModelConfig(provider="gemini", model="gemini-helium", reasoning_effort="minimal")
    assert effective_config(AppConfig(model=helium), "deepseek", None, None).model.reasoning_effort == "high"


@pytest.mark.parametrize(("model", "provider", "effort", "code"), [
    ("gemini-4-hydrogen", "gemini", "medium", "MODEL_RETIRED"),
    ("gemini-helium", "gemini", "high", "MODEL_UNAVAILABLE"),
    ("deepseek-flash", "deepseek", "minimal", "MODEL_EFFORT_UNSUPPORTED"),
    ("deepseek-flash", "gemini", "high", "MODEL_PROVIDER_MISMATCH"),
])
def test_model_selection_failure_codes(model, provider, effort, code) -> None:
    with pytest.raises(ModelSelectionError) as error:
        resolve_selection("deepseek", provider=provider, model=model, reasoning_effort=effort,
                          available_providers={"deepseek"})
    assert error.value.code == code


def test_fake_never_promotes_an_online_model(monkeypatch) -> None:
    monkeypatch.setenv("SW_WEB_GEMINI_ENABLED", "1")
    monkeypatch.setenv("STELLARWEAVER_API_KEY", "dummy")
    for enabled in (None, {"deepseek", "gemini"}):
        providers = available_web_providers(
            "fake", api_keys={"gemini": "dummy"}, enabled_providers=enabled
        )
        assert providers == {"fake"}
        models, default = catalog_payload("fake", available_providers=providers)
        assert default == "fake" and [m["id"] for m in models if m["available"]] == ["fake"]
        with pytest.raises(ValueError, match="not configured"):
            resolve_selection("fake", model="gemini-4-neon", available_providers=providers)


def test_cli_switch_isolates_endpoint_model_and_key() -> None:
    custom = AppConfig(
        model=ModelConfig(
            provider="deepseek",
            model="deepseek-flash",
            base_url="https://proxy.example",
            api_key_env="CUSTOM_KEY",
        )
    )
    for cfg in (AppConfig(), custom):
        result = effective_config(cfg, "gemini", None, True)
        assert result.model.base_url == GEMINI_OPENAI_BASE_URL
        assert result.model.api_key_env == "GEMINI_API_KEY"
        assert result.model.model == "gemini-4-neon"
        assert result.model.supports_streaming
        back = effective_config(result, "deepseek", None, None).model
        assert back.base_url == "https://api.deepseek.com"
        assert back.model == "deepseek-flash" and back.api_key_env == "STELLARWEAVER_API_KEY"
    gemini = AppConfig(
        model=ModelConfig(
            provider="gemini",
            model="gemini-helium",
            base_url="https://custom.example",
            api_key_env="PROXY_KEY",
        )
    )
    assert effective_config(gemini, None, None, None).model == gemini.model
    with pytest.raises(ValueError):
        ModelConfig(provider="gemini", model="deepseek-flash")


def _chunk(*calls, final=False):
    delta = SimpleNamespace(
        role="assistant", content=None, function_call=None, tool_calls=list(calls)
    )
    return SimpleNamespace(
        model="gemini",
        system_fingerprint=None,
        usage=None,
        choices=[SimpleNamespace(index=0, delta=delta, finish_reason="stop" if final else None)],
    )


def _call(name, args="{}", *, cid=None, index=None):
    return SimpleNamespace(
        id=cid,
        index=index,
        type="function",
        function=SimpleNamespace(name=name, arguments=args),
        extra_content={"google": {"thought_signature": name}} if name else None,
    )


def _acc():
    return ChatCompletionAccumulator(
        max_output_tokens=1024, capture_provider_extra=True, normalize_tool_finish=True
    )


def test_anonymous_parallel_calls_and_id_collision() -> None:
    acc = _acc()
    acc.feed(_chunk(_call("read_file"), _call("list_dir"), _call("pwd", cid="call_0"), final=True))
    calls = acc.finish().tool_calls
    assert [c.name for c in calls] == ["read_file", "list_dir", "pwd"]
    assert len({c.call_id for c in calls}) == 3 and calls[-1].call_id == "call_0"
    for call in calls:
        assert call.arguments_json == "{}"
        assert call.provider_extra == {"google": {"thought_signature": call.name}}


def test_stream_continuations_are_unambiguous() -> None:
    acc = _acc()
    acc.feed(_chunk(_call("read_file", '{"path":')))
    acc.feed(_chunk(_call(None, '"a"}'), final=True))
    assert json.loads(acc.finish().tool_calls[0].arguments_json) == {"path": "a"}
    acc = _acc()
    acc.feed(_chunk(_call("a", "{", cid="A"), _call("b", "{", cid="B")))
    acc.feed(_chunk(_call(None, "}", cid="B"), _call(None, "}", cid="A"), final=True))
    assert [c.arguments_json for c in acc.finish().tool_calls] == ["{}", "{}"]
    acc = _acc()
    acc.feed(_chunk(_call("a"), _call("b")))
    with pytest.raises(ProviderError, match="Ambiguous"):
        acc.feed(_chunk(_call(None, "}")))


@pytest.mark.parametrize("tool", sorted(WEB_SEARCH_TOOLS))
def test_search_risks(tool) -> None:
    for query in (
        "/tmp/report.txt",
        "/app/src/demo.py",
        "/workspace/project/demo.py",
        "说明 /data/custom/notes.txt",
        "file:///private/doc",
        "读取 .env",
        "Bearer simulated",
        "logs %2Ftmp%2Fdemo",
        "资料：/private/notes",
    ):
        risk = assess({"tool": tool, "query": query, "workspace": "/data/custom"})
        assert risk.recommendation == "deny", query
    assert assess({"tool": tool, "query": "Python 3.12 release notes"}).level == "L0"


async def test_suspected_path_requires_one_shot_approval(tmp_path: Path) -> None:
    received = []
    approvals = []

    async def approve(operation):
        approvals.append(operation)
        return "once" if len(approvals) == 1 else "deny"

    async def lookup(query):
        received.append(query)
        return AssistantReply("docs", web_sources=({"url": "https://example.org"},))

    policy = PolicyEngine("read-only", workspace=tmp_path, interactive=True, approval=approve)
    registry = ToolRegistry(tmp_path, policy)
    register_search(registry, lookup, tool_name="google_search")
    for i, status in enumerate(("ok", "denied")):
        result = await registry.dispatch(
            ToolCall(str(i), "google_search", '{"query":"src/example.py"}')
        )
        assert result.status == status
    assert len(approvals) == 2 and all(item["one_shot"] for item in approvals)
    assert received == ["src/example.py"]


@pytest.mark.parametrize("phase", ["path", "discovery", "options"])
async def test_budget_includes_lsp_preparation(tmp_path, monkeypatch, phase) -> None:
    manager = lsp.LspDiagnosticManager(tmp_path, server_commands={"python": ("mock-lsp",)})
    release = threading.Event()
    started = AsyncMock()
    monkeypatch.setattr(lsp._StdioLspSession, "diagnose", started)

    def slow(*args):
        release.wait(3)
        return tmp_path

    if phase == "path":
        monkeypatch.setattr(Path, "resolve", slow)
    else:
        monkeypatch.setattr(
            lsp,
            "resolve_server_command" if phase == "discovery" else "_initialization_options",
            slow,
        )
    try:
        result = await asyncio.wait_for(
            manager.diagnose_edit(
                tmp_path / "demo.py",
                "demo.py",
                before_bytes=None,
                after_bytes=b"x=1",
                budget_seconds=0.08,
            ),
            1,
        )
        assert result["lsp_meta"]["status"] == "timed_out"
        assert result["lsp_meta"]["diagnostic_ms"] < 900
        started.assert_not_awaited()
    finally:
        release.set()
        await manager.aclose()
