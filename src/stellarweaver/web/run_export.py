"""Portable, redacted run records with a self-contained offline reader."""

import json
from html import escape
from typing import cast

from sqlalchemy import text
from sqlalchemy.engine import Connection

from stellarweaver.domain import JSONDict
from stellarweaver.web.experiment_records import redact
from stellarweaver.web.run_receipt import model_telemetry, public_receipt_event

MAX_RECORDS = 10_000
MAX_EXPORT_BYTES = 16 * 1024 * 1024


class ExportLimitExceeded(ValueError):
    pass


def _pick(item: JSONDict, *keys: str) -> JSONDict:
    return {key: item[key] for key in keys if key in item}


def _tool_data(result: JSONDict) -> JSONDict:
    data = result.get("data", {})
    summary = _pick(
        data,
        "path",
        "paths",
        "before_sha256",
        "after_sha256",
        "patch_sha256",
        "sha256",
        "mode",
        "exit_code",
        "code",
        "name",
        "source_kind",
        "timeout_seconds",
    )
    if result.get("tool_name") == "apply_patch":
        summary["files"] = [
            _pick(item, "path", "action", "before_sha256", "after_sha256")
            for item in data.get("files", [])
        ]
    return summary


def _event(event: JSONDict) -> JSONDict:
    body = event["payload"]
    if (projected := public_receipt_event(event["type"], body)) is not None:
        return {**event, "payload": projected}
    if event["type"] == "tool.completed":
        payload = {
            **_pick(body, "tool_name", "status", "operation_id", "call_id"),
            "data": _tool_data(body),
        }
    elif event["type"].startswith("input."):
        payload = _pick(body, "id", "kind", "next_run_id", "reason", "request_index")
    elif event["type"] == "plan.updated":
        payload = _pick(body, "revision", "explanation", "steps", "completed", "in_progress", "total")
    elif event["type"] == "diff.updated":
        raw_files = body.get("files") if isinstance(body.get("files"), list) else []
        payload = {
            **_pick(
                body,
                "revision",
                "base",
                "edits",
                "verification_state",
                "diff_status",
                "diff_reason",
                "total_files",
                "total_additions",
                "total_deletions",
                "truncated",
                "stats_partial",
            ),
            "files": [
                _pick(item, "path", "status", "read_status", "additions", "deletions", "truncated")
                for item in raw_files
                if isinstance(item, dict)
            ],
        }
    elif event["type"] in {"assistant.completed", "run.started"}:
        payload = _pick(body, "content", "task", "request_index")
    else:
        payload = _pick(
            body,
            "status",
            "run_status",
            "error_code",
            "verification_status",
            "failure_phase",
            "recovery",
            "tool_name",
            "tool",
            "operation_id",
            "target_operation_id",
            "path",
            "code",
            "request_index",
            "input_tokens",
            "output_tokens",
            "estimated",
            "context_window_tokens",
            "input_budget",
            "before_tokens_estimated",
            "after_tokens_estimated",
            "strategy",
            "duration_ms",
            "decision",
            "name",
            "source_kind",
            "sha256",
            "files",
            "checks",
            "skills",
        )
    if event["type"] in {"model.started", "model.completed", "model.failed"}:
        payload.update(model_telemetry(body))
    return {**event, "payload": payload}


def build(conn: Connection, run: JSONDict) -> JSONDict:
    params = {"id": run["run_id"], "limit": MAX_RECORDS + 1}

    def records(query: str) -> list[JSONDict]:
        rows = conn.execute(text(query), params).mappings().all()
        if len(rows) > MAX_RECORDS:
            raise ExportLimitExceeded()
        return [dict(row) for row in rows]

    raw_event_rows = records("""
        SELECT seq, event FROM sw.events WHERE run_id=:id ORDER BY seq LIMIT :limit
    """)
    raw_events = [{**row["event"], "seq": row["seq"], "run_id": run["run_id"]} for row in raw_event_rows]
    events = [_event(row["event"]) for row in raw_event_rows]
    messages = records("""
        SELECT position,body->>'role' AS role,
            (SELECT i.id::text FROM sw.run_inputs i WHERE i.run_id=:id
                AND i.message_id=sw.messages.id) AS steering_id,
            CASE WHEN body->>'role' IN ('user','assistant') THEN left(body->>'content',32768)
            END AS content, body->>'tool_call_id' AS tool_call_id
        FROM sw.messages WHERE run_id=:id ORDER BY position LIMIT :limit
    """)
    operations = records("""
        SELECT id::text AS operation_id,call_id,tool_name,state,
            intent->>'path' AS path,decision->>'decision' AS decision,
            result - 'content' - 'artifact_ids' AS result,
            (result_event->>'seq')::bigint AS result_seq
        FROM sw.operations WHERE run_id=:id ORDER BY result_seq NULLS LAST,id LIMIT :limit
    """)
    for operation in operations:
        if operation["result"] is not None:
            operation["result"] = _tool_data(operation["result"])
    report = conn.execute(text("SELECT report FROM sw.runs WHERE id=:id"), params).scalar_one()
    delivery = (
        None
        if report is None
        else {
            **_pick(
                report,
                "verification",
                "baseline_comparable",
                "final_sha256",
                "changed_paths",
                "proof",
            ),
            "checks": [
                _pick(
                    check,
                    "operation_id",
                    "tool",
                    "state",
                    "observed",
                    "exit_code",
                    "input_sha256",
                    "output_sha256",
                )
                for check in report.get("checks", [])
            ],
        }
    )
    run_metadata = _pick(
        run,
        "run_id",
        "session_id",
        "workspace_id",
        "status",
        "prompt",
        "provider",
        "mode",
        "created_at",
        "skills",
        "context_window_tokens",
    )
    from stellarweaver.web.answer_resolution import resolve_run_answer

    outcome = run.get("outcome")
    resolved = resolve_run_answer(
        run_id=str(run["run_id"]),
        status=str(run.get("status") or ""),
        outcome=outcome if isinstance(outcome, dict) else None,
        events=raw_events,
        is_review=bool(run.get("is_review")),
        is_undo=bool(run.get("is_undo")),
        fallback_text=run.get("final_text") if isinstance(run.get("final_text"), str) else None,
    )
    projected_outcome: JSONDict | None
    if outcome is None:
        projected_outcome = None
    else:
        projected_outcome = _pick(
            outcome,
            "run_status",
            "verification_status",
            "task_assessment",
            "final_text",
            "error_code",
            "failure_phase",
            "model_calls",
            "tool_calls",
            "duration_ms",
            "unfinished_tools",
            "recorded_results",
            "recovery",
            "answer_selection",
            "system_supplements",
            "local_report",
        )
        projected_outcome["final_text"] = resolved.final_text
        if resolved.answer_selection is not None:
            projected_outcome["answer_selection"] = resolved.answer_selection
        if resolved.system_supplements:
            projected_outcome["system_supplements"] = resolved.system_supplements
    run_metadata["outcome"] = projected_outcome
    answer_section: JSONDict = {
        "final_text": resolved.final_text,
        "answer_selection": resolved.answer_selection,
        "system_supplements": resolved.system_supplements,
    }
    return cast(
        JSONDict,
        redact(
            {
                "schema": "stellarweaver.web.run-export.v1",
                "run": run_metadata,
                "answer": answer_section,
                "messages": messages,
                "operations": operations,
                "events": events,
                "delivery": delivery,
                "acceptance": next(
                    (
                        event["payload"]
                        for event in reversed(events)
                        if event["type"] == "acceptance.finalized"
                    ),
                    None,
                ),
                "receipt": next(
                    (
                        event["payload"]
                        for event in reversed(events)
                        if event["type"] == "run.receipt"
                    ),
                    None,
                ),
            }
        ),
    )


def render(bundle: JSONDict, format: str) -> str:
    def serialized(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)

    if format == "json":
        output = serialized(bundle)
    elif format == "markdown":
        answer = bundle.get("answer") or {}
        outcome = (bundle.get("run") or {}).get("outcome") or {}
        final_text = str(answer.get("final_text") or outcome.get("final_text") or "")
        supplements = answer.get("system_supplements") or []
        parts = [f"# StellarWeaver 运行导出\n\n{final_text}".rstrip()]
        if outcome.get("local_report"):
            # Indent filenames as literal text in Markdown.
            lines = str(outcome["local_report"]).splitlines()
            parts.append("\n## 工作台执行摘要（任务未完成）\n\n" + "\n".join("    " + x for x in lines))
        if supplements:
            parts.append("\n\n## 系统验收补充\n")
            for idx, item in enumerate(supplements, 1):
                label = str(item.get("kind") or "supplement")
                parts.append(f"### 补充 {idx} ({label})\n\n{item.get('content', '')}\n")
        output = "\n".join(parts) + "\n"
    else:
        sections = []
        for key, title in (
            ("run", "运行概览"),
            ("answer", "主回答与补充"),
            ("receipt", "运行收据"),
            ("acceptance", "任务验收"),
            ("messages", "对话"),
            ("operations", "工具操作"),
            ("events", "按序事件"),
            ("delivery", "验证与交付"),
        ):
            sections.append(
                f"<details{' open' if key == 'run' else ''}><summary>{title}</summary>"
                f"<pre>{escape(serialized(bundle.get(key)))}</pre></details>"
            )
        output = (
            "<!doctype html><html lang=zh-CN><meta charset=utf-8>"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            "<title>StellarWeaver 运行记录</title>"
            "<style>body{max-width:70rem;margin:3rem auto;padding:0 1rem;font:16px system-ui}"
            "details{margin:1rem 0}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>"
            "<h1>StellarWeaver 运行记录</h1>" + "".join(sections) + "</html>"
        )
    if len(output.encode()) > MAX_EXPORT_BYTES:
        raise ExportLimitExceeded()
    return output
