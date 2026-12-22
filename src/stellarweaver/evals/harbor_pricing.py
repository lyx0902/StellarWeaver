"""Model-family-aware pricing helpers for Harbor / Terminal-Bench usage accounting."""

from __future__ import annotations

from collections.abc import Iterable

# Published DeepSeek V4.1 Flash standard-hour token pricing (USD per 1M tokens).
DEEPSEEK_CACHE_HIT_USD_PER_M = 0.006
DEEPSEEK_CACHE_MISS_USD_PER_M = 0.30
DEEPSEEK_OUTPUT_USD_PER_M = 1.20


def is_deepseek_model_set(response_models: Iterable[str]) -> bool:
    """Return True if all observed response models belong to DeepSeek (or none were reported)."""
    models = [m.strip().lower() for m in response_models if isinstance(m, str) and m.strip()]
    return not models or all(m.startswith("deepseek") for m in models)


def estimate_deepseek_cost_usd(
    *,
    input_tokens: int,
    cached_input_tokens: int | None,
    output_tokens: int,
    off_peak: bool = False,
) -> float:
    """Estimate USD cost using published DeepSeek API rates (standard or 50% off-peak)."""
    hit = cached_input_tokens if cached_input_tokens is not None else 0
    miss = max(0, input_tokens - hit)
    scale = 0.5 if off_peak else 1.0
    cost = (
        hit * DEEPSEEK_CACHE_HIT_USD_PER_M
        + miss * DEEPSEEK_CACHE_MISS_USD_PER_M
        + max(0, output_tokens) * DEEPSEEK_OUTPUT_USD_PER_M
    ) / 1_000_000.0
    return round(cost * scale, 6)


def estimate_model_cost_usd(
    *,
    response_models: Iterable[str],
    input_tokens: int,
    cached_input_tokens: int | None,
    output_tokens: int,
    off_peak: bool = False,
) -> float | None:
    """Return estimated USD cost when pricing for all response models is known, else None."""
    if is_deepseek_model_set(response_models):
        return estimate_deepseek_cost_usd(
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            off_peak=off_peak,
        )
    return None
