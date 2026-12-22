"""Lightweight structured logging, auth rate limiting, and Prometheus metrics for Web API."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from typing import Any

logger = logging.getLogger("stellarweaver.web")


def log_structured(level: int, event: str, **fields: Any) -> None:
    """Emit a single-line JSON log entry without leaking credentials."""
    record = {"event": event, **fields}
    logger.log(level, json.dumps(record, ensure_ascii=False, default=str))


class SlidingWindowRateLimiter:
    """Thread-safe in-memory per-key sliding-window rate limiter."""

    def __init__(self, *, max_requests: int, window_seconds: float = 60.0, max_keys: int = 4096) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1.0, window_seconds)
        self.max_keys = max(64, max_keys)
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, *, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        with self._lock:
            if len(self._buckets) >= self.max_keys and key not in self._buckets:
                # Evict expired buckets first, then oldest key.
                expired = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
                for k in expired:
                    self._buckets.pop(k, None)
                if len(self._buckets) >= self.max_keys:
                    oldest = next(iter(self._buckets))
                    self._buckets.pop(oldest, None)
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(ts)
            return True


class WebMetrics:
    """Thread-safe in-process counters and gauges rendered as Prometheus text."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_requests_total = 0
        self.http_errors_5xx_total = 0
        self.auth_failures_total = 0
        self.auth_rate_limited_total = 0
        self.sse_active_streams = 0
        self.sse_rejected_total = 0
        self.db_pool_timeouts_total = 0

    def inc(self, name: str, delta: int = 1) -> None:
        with self._lock:
            current = int(getattr(self, name, 0))
            setattr(self, name, max(0, current + delta))

    def try_acquire_sse(self, limit: int) -> bool:
        with self._lock:
            if self.sse_active_streams >= limit:
                self.sse_rejected_total += 1
                return False
            self.sse_active_streams += 1
            return True

    def release_sse(self) -> None:
        with self._lock:
            self.sse_active_streams = max(0, self.sse_active_streams - 1)

    def render_prometheus(self) -> str:
        with self._lock:
            lines = [
                "# HELP sw_web_http_requests_total Total HTTP requests handled by StellarWeaver Web API.",
                "# TYPE sw_web_http_requests_total counter",
                f"sw_web_http_requests_total {self.http_requests_total}",
                "# HELP sw_web_http_errors_5xx_total Total HTTP 5xx responses.",
                "# TYPE sw_web_http_errors_5xx_total counter",
                f"sw_web_http_errors_5xx_total {self.http_errors_5xx_total}",
                "# HELP sw_web_auth_failures_total Total failed authentication attempts.",
                "# TYPE sw_web_auth_failures_total counter",
                f"sw_web_auth_failures_total {self.auth_failures_total}",
                "# HELP sw_web_auth_rate_limited_total Total rate-limited auth requests.",
                "# TYPE sw_web_auth_rate_limited_total counter",
                f"sw_web_auth_rate_limited_total {self.auth_rate_limited_total}",
                "# HELP sw_web_sse_active_streams Current open SSE event streams.",
                "# TYPE sw_web_sse_active_streams gauge",
                f"sw_web_sse_active_streams {self.sse_active_streams}",
                "# HELP sw_web_sse_rejected_total Total SSE streams rejected due to concurrency cap.",
                "# TYPE sw_web_sse_rejected_total counter",
                f"sw_web_sse_rejected_total {self.sse_rejected_total}",
                "# HELP sw_web_db_pool_timeouts_total Total DB connection pool timeouts.",
                "# TYPE sw_web_db_pool_timeouts_total counter",
                f"sw_web_db_pool_timeouts_total {self.db_pool_timeouts_total}",
                "",
            ]
        return "\n".join(lines)
