"""Web-workbench model catalog, thinking-level options, and credential-free projection."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from stellarweaver.config import (
    GEMINI_DEFAULT_MODEL,
    GEMINI_OPENAI_BASE_URL,
    ModelConfig,
    get_api_key,
)
from stellarweaver.domain import JSONDict
from stellarweaver.web.settings import WebModelSettings

WebProvider = Literal["fake", "deepseek", "gemini"]
DEEPSEEK_BASE_URL = "https://api.deepseek.com"


@dataclass(frozen=True)
class ThinkingOption:
    id: str
    label: str
    thinking: Literal["enabled", "disabled"]
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class WebModelSpec:
    id: str
    provider: WebProvider
    model: str
    label: str
    base_url: str
    api_key_env: str
    thinking_options: tuple[ThinkingOption, ...]
    default_thinking: str | None


DEEPSEEK_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    ThinkingOption("off", "null", "disabled", "low"),
    ThinkingOption("low", "low", "enabled", "low"),
    ThinkingOption("high", "high", "enabled", "high"),
    ThinkingOption("max", "max", "enabled", "max"),
)

GEMINI_4_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    ThinkingOption("low", "low", "enabled", "low"),
    ThinkingOption("medium", "medium", "enabled", "medium"),
    ThinkingOption("high", "high", "enabled", "high"),
    ThinkingOption("xhigh", "extra high", "enabled", "xhigh"),
)

GEMINI_HELIUM_THINKING_OPTIONS: tuple[ThinkingOption, ...] = (
    ThinkingOption("minimal", "minimal", "enabled", "minimal"),
    ThinkingOption("low", "low", "enabled", "low"),
    ThinkingOption("medium", "medium", "enabled", "medium"),
    ThinkingOption("high", "high", "enabled", "high"),
    ThinkingOption("xhigh", "extra high", "enabled", "xhigh"),
)

ONLINE_MODEL_SPECS: tuple[WebModelSpec, ...] = (
    WebModelSpec(
        id="deepseek-flash",
        provider="deepseek",
        model="deepseek-flash",
        label="DeepSeek Flash",
        base_url=DEEPSEEK_BASE_URL,
        api_key_env="STELLARWEAVER_API_KEY",
        thinking_options=DEEPSEEK_THINKING_OPTIONS,
        default_thinking="high",
    ),
    WebModelSpec(
        id="gemini-4-neon",
        provider="gemini",
        model="gemini-4-neon",
        label="Gemini 4 Neon",
        base_url=GEMINI_OPENAI_BASE_URL,
        api_key_env="GEMINI_API_KEY",
        thinking_options=GEMINI_4_THINKING_OPTIONS,
        default_thinking="high",
    ),
    WebModelSpec(
        id="gemini-helium",
        provider="gemini",
        model="gemini-helium",
        label="Gemini Helium",
        base_url=GEMINI_OPENAI_BASE_URL,
        api_key_env="GEMINI_API_KEY",
        thinking_options=GEMINI_HELIUM_THINKING_OPTIONS,
        default_thinking="high",
    ),
)

FAKE_MODEL_SPEC = WebModelSpec(
    id="fake",
    provider="fake",
    model="fake",
    label="FakeModel · 离线",
    base_url=DEEPSEEK_BASE_URL,
    api_key_env="STELLARWEAVER_API_KEY",
    thinking_options=(),
    default_thinking=None,
)

_SPECS_BY_ID: dict[str, WebModelSpec] = {
    spec.id: spec for spec in (*ONLINE_MODEL_SPECS, FAKE_MODEL_SPEC)
}
_DEFAULT_MODEL_BY_PROVIDER: dict[str, str] = {
    "deepseek": "deepseek-flash",
    "gemini": GEMINI_DEFAULT_MODEL,
    "fake": "fake",
}


def default_thinking_for_spec(spec: WebModelSpec) -> str | None:
    """Resolve the default thinking option for a catalog model from environment."""
    model_cfg = WebModelSettings.from_env()
    if spec.provider == "deepseek":
        thinking_env = model_cfg.deepseek_thinking
        effort_env = model_cfg.deepseek_reasoning_effort
        if thinking_env is not None and thinking_env not in {"enabled", "disabled"}:
            raise ValueError("SW_WEB_DEEPSEEK_THINKING must be enabled or disabled")
        if effort_env is not None and effort_env not in {"low", "high", "max"}:
            raise ValueError("SW_WEB_DEEPSEEK_REASONING_EFFORT must be low, high or max")
        if thinking_env == "disabled":
            return "off"
        return effort_env or spec.default_thinking
    if spec.provider == "gemini":
        effort_env = model_cfg.gemini_reasoning_effort
        if effort_env is not None and effort_env not in {
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
        }:
            raise ValueError(
                "SW_WEB_GEMINI_REASONING_EFFORT must be minimal, low, medium, high or xhigh"
            )
        if effort_env is not None:
            valid_ids = {opt.id for opt in spec.thinking_options}
            if effort_env in valid_ids:
                return effort_env
            return "low" if "low" in valid_ids else spec.default_thinking
        return spec.default_thinking
    return spec.default_thinking


def available_web_providers(
    default_provider: str,
    *,
    api_keys: Mapping[str, str] | None = None,
    enabled_providers: Collection[str] | None = None,
) -> frozenset[str]:
    """Return the set of providers enabled for this workbench process."""
    if default_provider == "fake":
        return frozenset({"fake"})
    if enabled_providers is not None:
        return frozenset(p for p in enabled_providers if p in _DEFAULT_MODEL_BY_PROVIDER) | {
            default_provider
        }
    enabled: set[str] = {default_provider}
    keys = api_keys or {}
    model_cfg = WebModelSettings.from_env()
    if (
        (keys.get("deepseek") or "").strip()
        or model_cfg.deepseek_enabled
        or bool((os.getenv("STELLARWEAVER_API_KEY") or "").strip())
    ):
        enabled.add("deepseek")
    if (
        (keys.get("gemini") or "").strip()
        or model_cfg.gemini_enabled
        or bool((os.getenv("GEMINI_API_KEY") or "").strip())
    ):
        enabled.add("gemini")
    return frozenset(enabled)


def resolve_provider_keys(workspace: Path, env_file: Path | None = None) -> dict[str, str]:
    """Load configured API keys for all known online Web providers without exposing .env."""
    keys: dict[str, str] = {}
    providers: tuple[tuple[WebProvider, str], ...] = (
        ("deepseek", "STELLARWEAVER_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    )
    for provider, env_name in providers:
        probe = ModelConfig(provider=provider, api_key_env=env_name)
        value = get_api_key(probe, workspace, env_file)
        if value and value.strip():
            keys[provider] = value.strip()
    return keys


def catalog_payload(
    default_provider: str, *, available_providers: Collection[str]
) -> tuple[list[JSONDict], str]:
    """Build credential-free frontend catalog metadata and default model ID."""
    avail = set(available_providers)
    if default_provider == "fake":
        avail = {"fake"}
        specs: tuple[WebModelSpec, ...] = (FAKE_MODEL_SPEC,)
    else:
        specs = ONLINE_MODEL_SPECS
    default_model = _DEFAULT_MODEL_BY_PROVIDER.get(default_provider, "deepseek-flash")
    items: list[JSONDict] = []
    for spec in specs:
        items.append(
            {
                "id": spec.id,
                "provider": spec.provider,
                "model": spec.model,
                "label": spec.label,
                "available": spec.provider in avail,
                "thinking_options": [
                    {"id": opt.id, "label": opt.label} for opt in spec.thinking_options
                ],
                "default_thinking": default_thinking_for_spec(spec),
            }
        )
    return items, default_model


class ModelSelectionError(ValueError):
    """Stable reason for rejected workbench selections, including persisted jobs."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def resolve_selection(
    default_provider: str,
    *,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    available_providers: Collection[str] | None = None,
) -> tuple[str, str, str | None]:
    """Validate and normalize a run's (provider, model, reasoning_effort) selection."""
    spec: WebModelSpec | None = None
    if model is not None:
        spec = _SPECS_BY_ID.get(model)
        if spec is None:
            raise ModelSelectionError("MODEL_RETIRED", f"Unsupported model: {model}")
        if provider is not None and provider != spec.provider:
            raise ModelSelectionError(
                "MODEL_PROVIDER_MISMATCH", f"Model {model} does not belong to provider {provider}"
            )
    else:
        chosen_provider = provider or default_provider
        default_id = _DEFAULT_MODEL_BY_PROVIDER.get(chosen_provider)
        if default_id is None:
            raise ModelSelectionError("MODEL_UNAVAILABLE", f"Unsupported provider: {chosen_provider}")
        spec = _SPECS_BY_ID[default_id]

    if available_providers is not None and spec.provider not in available_providers:
        raise ModelSelectionError(
            "MODEL_UNAVAILABLE", f"Model {spec.label} is not configured on this workbench"
        )

    if not spec.thinking_options:
        if reasoning_effort is not None:
            raise ModelSelectionError(
                "MODEL_EFFORT_UNSUPPORTED", f"Model {spec.label} does not accept thinking levels"
            )
        return spec.provider, spec.model, None

    if reasoning_effort is None:
        chosen_effort = default_thinking_for_spec(spec)
    else:
        valid_ids = {opt.id for opt in spec.thinking_options}
        if reasoning_effort not in valid_ids:
            raise ModelSelectionError(
                "MODEL_EFFORT_UNSUPPORTED",
                f"Thinking level {reasoning_effort!r} is not supported for {spec.label}"
            )
        chosen_effort = reasoning_effort
    return spec.provider, spec.model, chosen_effort


def build_web_model_config(
    provider: str,
    context_window_tokens: int | None = None,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> ModelConfig:
    """Build a validated ModelConfig for Web execution while preserving the 200k default window."""
    resolved_provider, resolved_model, resolved_effort = resolve_selection(
        provider, provider=provider, model=model, reasoning_effort=reasoning_effort
    )
    spec = _SPECS_BY_ID[resolved_model]
    model_cfg = WebModelSettings.from_env()
    base_url = spec.base_url
    if resolved_provider == "gemini" and model_cfg.gemini_base_url:
        base_url = model_cfg.gemini_base_url
    fields: dict[str, str | int | bool] = {
        "provider": resolved_provider,
        "model": resolved_model,
        "base_url": base_url,
        "api_key_env": spec.api_key_env,
        "supports_streaming": True,
    }
    if resolved_effort is not None:
        opt = next(item for item in spec.thinking_options if item.id == resolved_effort)
        fields["thinking"] = opt.thinking
        fields["reasoning_effort"] = opt.reasoning_effort
    if context_window_tokens is None and (value := model_cfg.context_window_tokens_raw):
        try:
            context_window_tokens = int(value)
        except ValueError as exc:
            raise ValueError("SW_WEB_CONTEXT_WINDOW_TOKENS must be an integer") from exc
    if context_window_tokens is not None:
        if context_window_tokens > 1_048_576:
            raise ValueError("Workbench context window must not exceed 1048576 tokens")
        fields["context_window_tokens"] = context_window_tokens
    return ModelConfig.model_validate(fields)
