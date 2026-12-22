"""Opt-in advisory targets. Never reserve quota or abort model/tool work."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from stellarweaver.domain import JSONDict


class Targets(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    minutes: Annotated[int, Field(ge=1, le=10080)] | None = None
    input_tokens: Annotated[int, Field(ge=1, le=10**10)] | None = None
    output_tokens: Annotated[int, Field(ge=1, le=10**10)] | None = None
    usd: Annotated[float, Field(gt=0, le=100000)] | None = None


class Rate(BaseModel):
    """Operator-supplied flat USD per million tokens for one exact model."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    version: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,48}$")
    valid_from: datetime
    valid_until: datetime
    input: float = Field(ge=0, le=100000)
    cached: float = Field(ge=0, le=100000)
    output: float = Field(ge=0, le=100000)


def rate_for(model: str) -> Rate | None:
    try:
        raw = json.loads(os.getenv("SW_SOFT_BUDGET_RATES", "{}"))[model]
        rate = Rate.model_validate_json(json.dumps(raw))
        return rate if rate.valid_from <= datetime.now(UTC) < rate.valid_until else None
    except (KeyError, TypeError, ValueError):
        return None


class SoftBudget:
    def __init__(
        self,
        model: str,
        read: Callable[[], JSONDict],
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.model = model
        self.rate = rate_for(model)
        self.read = read
        self.clock = clock
        self.reset()

    def reset(self) -> None:
        self.start = self.clock()
        self.wait = 0.0
        self.previous = 0.0
        self.amount = 0.0
        self.unknown = False
        self.notified = 0
        self.announced = 0
        self.cached = 0
        self.requests = 0
        self.failures = 0
        self.tokens_in = self.tokens_out = 0
        self.estimated = False
        self.seen: set[tuple[object, ...]] = set()

    def restore(self, saved: JSONDict) -> None:
        """Resume a CLI task from elapsed durations, never a foreign monotonic clock."""
        self.previous = saved["active_seconds"]
        self.wait = saved["approval_seconds"]
        self.previous += self.wait
        self.tokens_in = saved["input_tokens"]
        self.tokens_out = saved["output_tokens"]
        self.requests = saved["requests"]
        self.failures = saved["failed"]
        self.cached = saved["cache_hit_tokens"]
        self.estimated = saved["estimated"]
        self.unknown = saved.get("incomplete", False)
        self.amount = saved.get("estimated_usd") or 0.0
        if self.rate and (
            saved.get("rate_version") != self.rate.version or saved.get("model") != self.model
        ):
            self.unknown = True
        self.notified = saved.get("notified", 0)
        self.announced = saved.get("level", 0)

    def track(
        self, approve: Callable[[JSONDict], Awaitable[str]]
    ) -> Callable[[JSONDict], Awaitable[str]]:
        async def wrapper(invocation: JSONDict) -> str:
            before = self.clock()
            try:
                return await approve(invocation)
            finally:
                self.wait += self.clock() - before

        return wrapper

    def observe(self, payload: JSONDict, failed: bool) -> None:
        if payload.get("request_index") is not None:
            key = (payload.get("purpose"), payload.get("exploration_id"), payload["request_index"])
            if key in self.seen:
                return
            self.seen.add(key)
        self.requests += 1
        self.failures += int(failed)
        inp, out = payload.get("input_tokens"), payload.get("output_tokens")
        hit = payload.get("prompt_cache_hit_tokens")
        if type(inp) is int:
            self.tokens_in += inp
        if type(out) is int:
            self.tokens_out += out
        if type(hit) is int:
            self.cached += hit
        self.estimated |= bool(payload.get("estimated") or payload.get("usage_incomplete"))
        if type(inp) is not int or type(out) is not int or payload.get("usage_incomplete"):
            self.unknown = True
        elif self.rate:
            if not self.rate.valid_from <= datetime.now(UTC) < self.rate.valid_until:
                self.unknown = True
                return
            if self.rate.input != self.rate.cached and (
                type(hit) is not int or not 0 <= hit <= inp
            ):
                self.unknown = True
                return
            cached = hit if type(hit) is int else 0
            self.amount += (
                (inp - cached) * self.rate.input
                + cached * self.rate.cached
                + out * self.rate.output
            ) / 1e6

    def snapshot(self) -> JSONDict:
        settings = self.read()
        targets = settings.get("targets", {})
        active = max(0.0, self.previous + self.clock() - self.start - self.wait)
        usage = {
            "minutes": active / 60,
            "input_tokens": self.tokens_in,
            "output_tokens": self.tokens_out,
            "usd": self.amount if self.rate and not self.unknown else None,
        }
        percent, resource = max(
            (
                (min(1000000.0, value / targets[key] * 100), key)
                for key, value in usage.items()
                if targets.get(key) and value is not None
            ),
            default=(0.0, ""),
        )
        return {
            "model": self.model,
            "targets": targets,
            "revision": settings.get("revision", 0),
            "incomplete": self.unknown,
            "elapsed_seconds": round(active + self.wait, 2),
            "active_seconds": round(active, 2),
            "approval_seconds": round(self.wait, 2),
            "input_tokens": self.tokens_in,
            "output_tokens": self.tokens_out,
            "cache_hit_tokens": self.cached,
            "estimated": self.estimated,
            "requests": self.requests,
            "failed": self.failures,
            "estimated_usd": round(self.amount, 6) if usage["usd"] is not None else None,
            "rate_version": self.rate.version if self.rate else None,
            "percent": int(percent),
            "resource": resource,
            "level": next((x for x in (100, 95, 80, 70) if percent >= x), 0),
        }


def cli_budget(model: str) -> SoftBudget | None:
    value = os.getenv("SW_CLI_SOFT_BUDGET")
    if not value:
        return None
    targets = Targets.model_validate_json(value).model_dump(exclude_none=True)
    return SoftBudget(model, lambda: {"targets": targets}) if targets else None
