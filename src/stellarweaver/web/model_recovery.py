"""Web-only retry admission and bounded, evidence-only failure summaries."""

from collections import Counter
from dataclasses import dataclass

from stellarweaver.domain import JSONDict
from stellarweaver.providers.base import ProviderError

MAX_RUN_RETRIES = 6
MAX_CONSECUTIVE_FAILURES = 5


@dataclass
class RetryGuard:
    scheduled: int = 0
    consecutive: int = 0
    stopped: bool = False
    search_index: int | None = None
    search_purpose: str = ""

    def observe(self, kind: str, payload: JSONDict) -> JSONDict:
        # Search has a purpose on model.started only. Carry it through the request
        # so its settlement and backoff cannot change the main model's counter.
        if kind == "model.started" and payload.get("purpose") in {"ds_search", "google_search"}:
            self.search_index = payload.get("request_index")
            self.search_purpose = payload["purpose"]
        if self.search_index is not None and kind in {
            "model.failed",
            "model.completed",
            "model.retry_scheduled",
        }:
            if (
                payload.get("after_request_index", payload.get("request_index"))
                == self.search_index
            ):
                return {**payload, "purpose": payload.get("purpose") or self.search_purpose}
        if payload.get("purpose") or payload.get("exploration_id"):
            return payload
        if kind == "model.started" and payload.get("retry_index"):
            return {**payload, "run_retries": self.scheduled, "run_retry_limit": MAX_RUN_RETRIES}
        if kind == "model.failed":
            self.consecutive += 1
        elif kind == "model.completed":
            self.consecutive = 0
        elif kind == "model.retry_scheduled":
            if self.scheduled >= MAX_RUN_RETRIES or self.consecutive >= MAX_CONSECUTIVE_FAILURES:
                self.stopped = True
                # The last model.failed is already settled. No new request, debit or sleep.
                raise ProviderError("Web model retry limit reached")
            self.scheduled += 1
            return {**payload, "run_retries": self.scheduled, "run_retry_limit": MAX_RUN_RETRIES}
        return payload


_STATES = {
    "passed": "通过",
    "failed": "失败",
    "stale": "已过期",
    "skipped": "跳过",
    "zero_tests": "未执行测试",
    "timed_out": "超时",
    "cancelled": "已取消",
    "unconfirmed": "未确认",
    "not_run": "未执行",
}


def local_report(
    outcome: JSONDict, report: JSONDict | None, *, direct: bool, isolated: bool
) -> str:
    """Plain text only. Never include provider messages, tool output or commands."""
    if outcome.get("run_status") != "failed" or outcome.get("error_code") not in {
        "MODEL_REQUEST_FAILED",
        "MODEL_RETRY_LIMIT",
    }:
        return ""
    data = report or {}
    lines = ["模型请求未完成，以下是工作台根据本轮记录生成的摘要。"]
    paths = [p for p in data.get("changed_paths") or [] if isinstance(p, str)]
    if paths:
        scope = "原项目" if direct else "独立工作区" if isolated else "工作区"
        lines.append(f"{scope}检测到 {len(paths)} 个文件变化，请先核对，勿重复修改。")
        lines.extend(
            "· " + "".join(c if c.isprintable() else "?" for c in p[:180]) for p in paths[:8]
        )
        if len(paths) > 8:
            lines.append(f"另有 {len(paths) - 8} 个文件，详见改动面板。")
    elif data.get("baseline_comparable"):
        lines.append("可比较范围内没有发现文件差异。")
    elif direct or report:
        lines.append("无法确认全部文件变化，请核对工作区。")
    counts: Counter[str] = Counter()
    for check in data.get("checks") or []:
        state = (
            "skipped"
            if check.get("skipped")
            else "zero_tests"
            if check.get("zero_tests")
            else check.get("state")
        )
        counts[_STATES.get(state, "未确认")] += 1
    if counts:
        lines.append("检查记录 · " + "，".join(f"{k} {v} 项" for k, v in counts.items()))
    if outcome.get("unfinished_tools"):
        lines.append("有未确认的工具操作，继续前请人工核对。")
    if report:
        lines.append("请核对最新文件和验证结果，仅继续未完成的部分。")
    return "\n".join(lines)
