#!/usr/bin/env python3
"""Export StellarWeaver Terminal-Bench 4.1 Harbor runs into static JSON for benchmark-site.

Reads strictly in read-only mode from `.validation/` directories, deduplicates
redundant tool payloads, redacts local host paths and potential secret tokens,
and emits:
  - benchmark-site/public/data/index.json
  - benchmark-site/public/data/trials/<run_id>/<task_name>.json
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_DIR = REPO_ROOT / "benchmark-site" / "public" / "data"

MAX_TOOL_OUTPUT_CHARS = 28_000
MAX_ARTIFACT_TEXT_CHARS = 48_000
MAX_ARTIFACT_IMAGE_BYTES = 220_000
MAX_TRIAL_LOG_CHARS = 120_000
MAX_VERIFIER_TEXT_CHARS = 80_000

TEXT_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".jsonl", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".md", ".txt", ".csv", ".tsv", ".sql",
    ".sh", ".bash", ".zsh", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".rs",
    ".go", ".java", ".rb", ".pl", ".r", ".html", ".htm", ".css", ".scss",
    ".xml", ".svg", ".diff", ".patch", ".env", ".gitignore", ".dockerfile",
    ".makefile", ".cmake", ".vba", ".bas", ".cls", ".frm", ".log", ".out",
    ".err", ".fa", ".fasta", ".vcf", ".bed", ".gff", ".cif",
}

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

RUN_SPECS = [
    {
        "run_id": "fast19-v2-1214",
        "title": "TB4.1 Fast19 · V2 (1214 + Evidence v2 Critic)",
        "short_label": "V2 · 1214 + Critic",
        "version_tag": "V2",
        "model_label": "DeepSeek V4.1 Flash (1214)",
        "model_id": "deepseek-flash",
        "agent_label": "StellarWeaver V2 (Fullpower + Always-Report Critic)",
        "config_relpath": "deploy/harbor-tb41-fast19-v2.yaml",
        "rel_dir": ".validation/tb41-fast19-v2/2026-12-20__16-16-13",
        "description": (
            "Fullpower Harness + Always-Report Independent Fresh-Context Critic (Evidence v2), "
            "DeepSeek V4.1 Flash 1214 (thinking=enabled, reasoning_effort=max), 19 fixed tasks, 1 attempt/task."
        ),
    },
    {
        "run_id": "fast19-1017",
        "title": "TB4.1 Fast19 · V1 (1017 Baseline)",
        "short_label": "V1 · 1017 Baseline",
        "version_tag": "V1",
        "model_label": "DeepSeek V4.1 Flash (1017)",
        "model_id": "deepseek-flash",
        "agent_label": "StellarWeaver V1 (terminal-minimal)",
        "config_relpath": "deploy/harbor-tb41-fast19.yaml",
        "rel_dir": ".validation/tb41-fast19/2026-11-27__23-05-14",
        "description": (
            "First full Fast19 baseline run with DeepSeek V4.1 Flash 1017, "
            "terminal-minimal single-agent loop without Fresh-Context Critic."
        ),
    },
]

# External benchmark references from docs/TB4.1_EVAL-V2.md & docs/TB4.1_EVAL.md
EXTERNAL_BASELINES: dict[str, Any] = {
    "source_note": (
        "External references recorded in docs/TB4.1_EVAL-V2.md & docs/TB4.1_EVAL.md: "
        "Claude Code 1214 (claude-code@2.1.346, max, 5 attempts/task; Harbor Hub 66-task overall 57.0% ± 3.6%; "
        "DeepSeek official release notes report 61.1% with Claude Code without public per-task breakdown), "
        "Ante 0.3.5 (1017, 1 attempt/task), Claude Code 1017 (5 attempts/task)."
    ),
    "leaderboard_cc_1214_overall": {
        "label": "Claude Code @ 2.1.346 (DeepSeek V4.1 Flash 1214, max)",
        "overall_score": "57.0% ± 3.6%",
        "official_self_reported": "61.1%",
        "overall_tasks": 66,
        "attempts_per_task": 5,
        "fast19_passed": 60,
        "fast19_total": 95,
        "fast19_rate": round(60 / 95, 4),
    },
    "per_task": {
        "atrx-vep-crispr": {"cc_1214": [5, 5], "ante_1017": True, "cc_1017": [4, 5]},
        "cad-model": {"cc_1214": [3, 5], "ante_1017": True, "cc_1017": [1, 5]},
        "cargo-flight-dispatch": {"cc_1214": [0, 5], "ante_1017": False, "cc_1017": [0, 5]},
        "fin-saccr-rwa": {"cc_1214": [4, 5], "ante_1017": True, "cc_1017": [2, 5]},
        "gsea-proteomics": {"cc_1214": [0, 5], "ante_1017": False, "cc_1017": [0, 5]},
        "hof-topology-interpenetration": {"cc_1214": [4, 5], "ante_1017": False, "cc_1017": [1, 5]},
        "html-js-filter": {"cc_1214": [1, 5], "ante_1017": False, "cc_1017": [1, 5]},
        "mvcc-lsm-compaction": {"cc_1214": [3, 5], "ante_1017": False, "cc_1017": [5, 5]},
        "photonic-waveguide-routing": {"cc_1214": [5, 5], "ante_1017": True, "cc_1017": [5, 5]},
        "production-planning": {"cc_1214": [4, 5], "ante_1017": False, "cc_1017": [2, 5]},
        "react-lead-form": {"cc_1214": [5, 5], "ante_1017": True, "cc_1017": [5, 5]},
        "satb-audio-transcription": {"cc_1214": [5, 5], "ante_1017": False, "cc_1017": [0, 5]},
        "session-window-debug": {"cc_1214": [1, 5], "ante_1017": True, "cc_1017": [0, 5]},
        "sound-change-cascade": {"cc_1214": [4, 5], "ante_1017": False, "cc_1017": [3, 5]},
        "telecom-entity-resolution": {"cc_1214": [5, 5], "ante_1017": True, "cc_1017": [5, 5]},
        "vba-userform-port": {"cc_1214": [3, 5], "ante_1017": False, "cc_1017": [1, 5]},
        "vllm-deepseek-streaming": {"cc_1214": [0, 5], "ante_1017": False, "cc_1017": [0, 5]},
        "vpp-loss-divergence": {"cc_1214": [5, 5], "ante_1017": True, "cc_1017": [4, 5]},
        "wal-recovery-ordering": {"cc_1214": [3, 5], "ante_1017": True, "cc_1017": [1, 5]},
    },
}

def _build_path_patterns() -> list[tuple[re.Pattern[str], str]]:
    repo_posix = REPO_ROOT.as_posix()
    repo_win = str(REPO_ROOT)
    home_posix = Path.home().as_posix()
    home_win = str(Path.home())
    patterns: list[tuple[re.Pattern[str], str]] = [
        (re.compile(re.escape(f"file:///{repo_posix}"), re.IGNORECASE), "file://<repo>"),
        (re.compile(re.escape(repo_posix), re.IGNORECASE), "<repo>"),
        (re.compile(re.escape(repo_win).replace(r"\\", r"\\+"), re.IGNORECASE), "<repo>"),
        (re.compile(re.escape(home_posix), re.IGNORECASE), "<home>"),
        (re.compile(re.escape(home_win).replace(r"\\", r"\\+"), re.IGNORECASE), "<home>"),
        (re.compile(r"[A-Za-z]:\\+Users\\+[^\\/\s\"']+", re.IGNORECASE), "<home>"),
        (re.compile(r"[A-Za-z]:/Users/[^\\/\s\"']+", re.IGNORECASE), "<home>"),
    ]
    return patterns


_PATH_PATTERNS = _build_path_patterns()

_SECRET_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{18,}\b"), "<redacted-api-key>"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{24,}\b"), "<redacted-google-key>"),
    (re.compile(r"\btvly-[A-Za-z0-9_-]{18,}\b"), "<redacted-tavily-key>"),
    (re.compile(r"\bgh[po]_[A-Za-z0-9]{24,}\b"), "<redacted-github-token>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{24,}\b"), "<redacted-github-token>"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"), "Bearer <redacted-token>"),
]


def redact_str(text: str) -> str:
    if not text:
        return text
    out = text
    for pat, repl in _PATH_PATTERNS:
        out = pat.sub(repl, out)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_str(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def truncate_text(text: str, limit: int, keep_tail: bool = False) -> tuple[str, bool, int]:
    raw_bytes = len(text.encode("utf-8", errors="ignore"))
    if len(text) <= limit:
        return text, False, raw_bytes
    if keep_tail:
        head_n = int(limit * 0.45)
        tail_n = limit - head_n
        omitted = len(text) - limit
        return (
            f"{text[:head_n]}\n\n... [truncated {omitted:,} chars for static web viewing] ...\n\n{text[-tail_n:]}",
            True,
            raw_bytes,
        )
    omitted = len(text) - limit
    return (
        f"{text[:limit]}\n\n... [truncated {omitted:,} chars; original {raw_bytes:,} bytes] ...",
        True,
        raw_bytes,
    )


def parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def duration_seconds(start_ts: str | None, end_ts: str | None) -> float | None:
    s = parse_iso(start_ts)
    e = parse_iso(end_ts)
    if s is None or e is None:
        return None
    return max(0.0, round((e - s).total_seconds(), 3))


def duration_ms(start_ts: str | None, end_ts: str | None) -> int:
    s = parse_iso(start_ts)
    e = parse_iso(end_ts)
    if s is None or e is None:
        return 0
    return max(0, int(round((e - s).total_seconds() * 1000)))


def read_json(path: Path) -> Any:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def parse_session_db(
    db_path: Path,
    *,
    is_critic: bool = False,
    external_model_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse a StellarWeaver session.sqlite3 into Harbor-style trajectory steps.

    For parent sessions, model.started/model.completed events emitted inside a
    `critic.started`..`critic.completed` window belong to the independent Critic
    round; we extract them into `critic_model_calls_by_round` instead of creating
    empty ghost steps in the parent trajectory.

    For Critic sessions (which log `assistant.completed` + `tool.completed` without
    their own `model.started` events), we start each agent step on `assistant.completed`
    and pair it with the corresponding parent-bus model call metrics.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    msg_rows = cur.execute("SELECT position, body_json FROM messages ORDER BY position").fetchall()
    ev_rows = cur.execute("SELECT seq, event_json FROM events ORDER BY seq").fetchall()
    conn.close()

    system_prompt_chars = 0
    user_prompt = ""
    for _, bj in msg_rows[:4]:
        if not bj:
            continue
        m = json.loads(bj)
        role = m.get("role")
        content = m.get("content") or ""
        if role == "system" and not system_prompt_chars:
            system_prompt_chars = len(content)
        elif role == "user" and not user_prompt:
            user_prompt = redact_str(content)

    events = [json.loads(r[1]) for r in ev_rows if r[1]]
    run_started_ts: str | None = None
    run_completed_ts: str | None = None
    for ev in events:
        et = ev.get("type")
        if et == "run.started":
            run_started_ts = ev.get("timestamp")
            if not user_prompt:
                task_txt = (ev.get("payload") or {}).get("task")
                if isinstance(task_txt, str):
                    user_prompt = redact_str(task_txt)
        elif et == "run.completed":
            run_completed_ts = ev.get("timestamp")

    steps: list[dict[str, Any]] = []
    if user_prompt:
        steps.append({
            "index": 1,
            "kind": "user",
            "started_at": run_started_ts,
            "finished_at": run_started_ts,
            "duration_ms": 0,
            "content": user_prompt,
        })

    current_step: dict[str, Any] | None = None
    pending_markers: list[dict[str, Any]] = []
    step_num = len(steps)
    total_reasoning_tokens = 0
    tool_by_call_id: dict[str, dict[str, Any]] = {}
    prefix_div_pending = 0

    # Parent-only: capture Critic model.started/completed telemetry during critic windows
    active_critic_round: int | None = None
    active_critic_call: dict[str, Any] | None = None
    critic_model_calls_by_round: dict[int, list[dict[str, Any]]] = {}

    # Critic-only: cursor into paired model telemetry from parent bus
    ext_calls = list(external_model_calls or [])
    ext_idx = 0

    def flush_pending_prefix_div(ts: str | None) -> None:
        nonlocal prefix_div_pending
        if prefix_div_pending > 0:
            pending_markers.append({
                "type": "cache.prefix_diverged",
                "label": f"Prefix diverged ×{prefix_div_pending}",
                "detail": f"Detected {prefix_div_pending} unexpected prompt prefix divergence event(s).",
                "timestamp": ts,
            })
            prefix_div_pending = 0

    def finalize_step(step: dict[str, Any]) -> None:
        if not step.get("finished_at"):
            step["finished_at"] = step.get("model_finished_at") or step.get("started_at")
        step["duration_ms"] = duration_ms(step.get("started_at"), step.get("finished_at"))
        step.pop("model_finished_at", None)
        steps.append(step)

    for ev in events:
        et = ev.get("type", "")
        ts = ev.get("timestamp")
        pl = ev.get("payload") or {}
        if not isinstance(pl, dict):
            pl = {}

        if et == "cache.prefix_diverged":
            prefix_div_pending += 1
            continue

        if et == "context.compacted":
            before_t = pl.get("before_tokens_estimated")
            after_t = pl.get("after_tokens_estimated")
            strat = pl.get("strategy") or "compaction"
            marker = {
                "type": "context.compacted",
                "label": "Context compacted",
                "detail": f"{strat}: {before_t:,} → {after_t:,} est. tokens" if isinstance(before_t, int) and isinstance(after_t, int) else str(strat),
                "timestamp": ts,
            }
            if current_step is not None:
                current_step["markers"].append(marker)
            else:
                pending_markers.append(marker)
            continue

        if et == "critic.v2_plan_registered":
            marker = {
                "type": et,
                "label": "Independent check plan registered",
                "detail": f"{pl.get('requirement_count') or pl.get('count') or ''} requirements".strip(),
                "timestamp": ts,
            }
            if current_step is not None:
                current_step["markers"].append(marker)
            else:
                pending_markers.append(marker)
            continue

        if et in (
            "completion_evidence.reminded",
            "terminal_verification_gate.evaluated",
            "critic.started",
            "critic.completed",
            "critic.handoff_injected",
            "critic.parent_dispositions_recorded",
            "model.failed",
            "model.retry_scheduled",
        ):
            if not is_critic and et == "critic.started":
                try:
                    active_critic_round = int(pl.get("round") or len(critic_model_calls_by_round) + 1)
                except (TypeError, ValueError):
                    active_critic_round = len(critic_model_calls_by_round) + 1
                critic_model_calls_by_round.setdefault(active_critic_round, [])
                active_critic_call = None
            elif not is_critic and et == "critic.completed":
                active_critic_round = None
                active_critic_call = None

            label_map = {
                "completion_evidence.reminded": "Completion evidence reminder",
                "terminal_verification_gate.evaluated": "Terminal verification gate",
                "critic.started": f"Critic R{pl.get('round', '?')} started",
                "critic.completed": f"Critic R{pl.get('round', '?')} completed ({pl.get('verdict_status') or pl.get('status') or 'done'})",
                "critic.handoff_injected": f"Critic R{pl.get('round', '?')} report handed off",
                "critic.parent_dispositions_recorded": f"Parent dispositions recorded ({pl.get('count') or len(pl.get('dispositions') or [])})",
                "model.failed": f"Model call failed ({pl.get('error_type') or pl.get('code') or 'error'})",
                "model.retry_scheduled": f"Retry scheduled (attempt {pl.get('retry_index', '?')})",
            }
            detail_parts = []
            if et == "terminal_verification_gate.evaluated":
                detail_parts.append(f"action={pl.get('action') or pl.get('decision') or pl.get('reminded')}")
            elif et == "critic.completed":
                if pl.get("blocking_count") is not None or pl.get("warning_count") is not None:
                    detail_parts.append(f"blocking={pl.get('blocking_count', 0)}, warning={pl.get('warning_count', 0)}")
            elif et == "model.failed":
                err = str(pl.get("error") or pl.get("message") or "")[:180]
                if err:
                    detail_parts.append(redact_str(err))
            marker = {
                "type": et,
                "label": label_map.get(et, et),
                "detail": " · ".join(detail_parts),
                "timestamp": ts,
            }
            if active_critic_round is not None and et in ("model.failed", "model.retry_scheduled"):
                # Don't pollute parent step cards with Critic internal retries
                continue
            if current_step is not None:
                current_step["markers"].append(marker)
            else:
                pending_markers.append(marker)
            continue

        if et == "model.started":
            if not is_critic and active_critic_round is not None:
                active_critic_call = {
                    "started_at": ts,
                    "finished_at": None,
                    "request_index": pl.get("request_index"),
                    "model": pl.get("model"),
                    "reasoning_effort": pl.get("reasoning_effort"),
                }
                continue

            flush_pending_prefix_div(ts)
            if current_step is not None:
                finalize_step(current_step)
            step_num += 1
            current_step = {
                "index": step_num,
                "kind": "agent",
                "request_index": pl.get("request_index"),
                "started_at": ts,
                "finished_at": None,
                "model_finished_at": None,
                "duration_ms": 0,
                "model": pl.get("model"),
                "reasoning_effort": pl.get("reasoning_effort"),
                "stop_reason": None,
                "input_tokens": None,
                "cached_input_tokens": None,
                "output_tokens": None,
                "reasoning_tokens": None,
                "assistant_text": "",
                "tool_calls": [],
                "markers": list(pending_markers),
            }
            pending_markers.clear()
            continue

        if et == "model.completed":
            if not is_critic and active_critic_round is not None:
                call_info = active_critic_call or {"started_at": ts}
                call_info.update({
                    "finished_at": ts,
                    "model": pl.get("response_model") or call_info.get("model"),
                    "stop_reason": pl.get("stop_reason"),
                    "input_tokens": pl.get("input_tokens"),
                    "cached_input_tokens": pl.get("prompt_cache_hit_tokens"),
                    "output_tokens": pl.get("output_tokens"),
                    "reasoning_tokens": pl.get("reasoning_tokens"),
                })
                critic_model_calls_by_round.setdefault(active_critic_round, []).append(call_info)
                active_critic_call = None
                continue

            if current_step is not None:
                current_step["model_finished_at"] = ts
                current_step["finished_at"] = ts
                current_step["model"] = pl.get("response_model") or current_step.get("model")
                current_step["stop_reason"] = pl.get("stop_reason")
                current_step["input_tokens"] = pl.get("input_tokens")
                current_step["cached_input_tokens"] = pl.get("prompt_cache_hit_tokens")
                current_step["output_tokens"] = pl.get("output_tokens")
                rt = pl.get("reasoning_tokens")
                current_step["reasoning_tokens"] = rt
                if isinstance(rt, int):
                    total_reasoning_tokens += rt
            continue

        if et == "assistant.completed":
            if is_critic:
                if current_step is not None:
                    finalize_step(current_step)
                step_num += 1
                paired = ext_calls[ext_idx] if ext_idx < len(ext_calls) else None
                ext_idx += 1
                rt = paired.get("reasoning_tokens") if paired else None
                if isinstance(rt, int):
                    total_reasoning_tokens += rt
                current_step = {
                    "index": step_num,
                    "kind": "agent",
                    "request_index": paired.get("request_index") if paired else step_num - 1,
                    "started_at": (paired.get("started_at") if paired else None) or ts,
                    "finished_at": ts,
                    "model_finished_at": (paired.get("finished_at") if paired else None) or ts,
                    "duration_ms": 0,
                    "model": paired.get("model") if paired else "deepseek-flash",
                    "reasoning_effort": paired.get("reasoning_effort") if paired else None,
                    "stop_reason": paired.get("stop_reason") if paired else None,
                    "input_tokens": paired.get("input_tokens") if paired else None,
                    "cached_input_tokens": paired.get("cached_input_tokens") if paired else None,
                    "output_tokens": paired.get("output_tokens") if paired else None,
                    "reasoning_tokens": rt,
                    "assistant_text": "",
                    "tool_calls": [],
                    "markers": list(pending_markers),
                }
                pending_markers.clear()

            if current_step is not None:
                txt = pl.get("content") or ""
                if isinstance(txt, str) and txt.strip():
                    current_step["assistant_text"] = redact_str(txt)
                raw_tcs = pl.get("tool_calls") or []
                if isinstance(raw_tcs, list):
                    for tc in raw_tcs:
                        if not isinstance(tc, dict):
                            continue
                        cid = tc.get("call_id") or tc.get("id") or f"call_{len(current_step['tool_calls'])}"
                        arg_raw = tc.get("arguments_json") or tc.get("arguments") or ""
                        args_parsed: Any = None
                        if isinstance(arg_raw, str) and arg_raw.strip():
                            try:
                                args_parsed = redact_obj(json.loads(arg_raw))
                            except Exception:
                                args_parsed = {"raw": redact_str(arg_raw)}
                        elif isinstance(arg_raw, dict):
                            args_parsed = redact_obj(arg_raw)
                        entry = {
                            "call_id": cid,
                            "tool_name": tc.get("name") or tc.get("tool_name") or "tool",
                            "arguments": args_parsed,
                            "command": redact_str(args_parsed.get("command", "")) if isinstance(args_parsed, dict) and isinstance(args_parsed.get("command"), str) else None,
                            "status": None,
                            "exit_code": None,
                            "timed_out": False,
                            "duration_ms": None,
                            "stdout": "",
                            "stderr": "",
                            "stdout_truncated": False,
                            "stderr_truncated": False,
                            "stdout_total_bytes": 0,
                        }
                        current_step["tool_calls"].append(entry)
                        tool_by_call_id[cid] = entry
            continue

        if et == "tool.started" and current_step is not None:
            cid = pl.get("call_id")
            if cid and cid in tool_by_call_id:
                entry = tool_by_call_id[cid]
                if not entry.get("command") and isinstance(pl.get("command"), str):
                    entry["command"] = redact_str(pl["command"])
                if not entry.get("tool_name") and pl.get("tool"):
                    entry["tool_name"] = pl["tool"]
            elif cid:
                arg_raw = pl.get("arguments_json") or ""
                args_parsed = None
                if isinstance(arg_raw, str) and arg_raw.strip():
                    try:
                        args_parsed = redact_obj(json.loads(arg_raw))
                    except Exception:
                        args_parsed = {"raw": redact_str(arg_raw)}
                entry = {
                    "call_id": cid,
                    "tool_name": pl.get("tool") or pl.get("registered_tool") or "tool",
                    "arguments": args_parsed,
                    "command": redact_str(pl.get("command", "")) if isinstance(pl.get("command"), str) else None,
                    "status": None,
                    "exit_code": None,
                    "timed_out": False,
                    "duration_ms": None,
                    "stdout": "",
                    "stderr": "",
                    "stdout_truncated": False,
                    "stderr_truncated": False,
                    "stdout_total_bytes": 0,
                }
                current_step["tool_calls"].append(entry)
                tool_by_call_id[cid] = entry
            continue

        if et == "tool.completed" and current_step is not None:
            current_step["finished_at"] = ts
            cid = pl.get("call_id")
            entry = tool_by_call_id.get(cid) if cid else None
            if entry is None:
                entry = {
                    "call_id": cid or f"tool_{len(current_step['tool_calls'])}",
                    "tool_name": pl.get("tool_name") or "tool",
                    "arguments": None,
                    "command": None,
                    "status": None,
                    "exit_code": None,
                    "timed_out": False,
                    "duration_ms": None,
                    "stdout": "",
                    "stderr": "",
                    "stdout_truncated": False,
                    "stderr_truncated": False,
                    "stdout_total_bytes": 0,
                }
                current_step["tool_calls"].append(entry)
            entry["status"] = pl.get("status")
            entry["duration_ms"] = pl.get("duration_ms")
            data = pl.get("data") if isinstance(pl.get("data"), dict) else {}
            if data:
                entry["exit_code"] = data.get("exit_code")
                entry["timed_out"] = bool(data.get("timed_out", False))
                if not entry.get("command") and isinstance(data.get("command"), str):
                    entry["command"] = redact_str(data["command"])
                raw_out = data.get("stdout")
                raw_err = data.get("stderr")
                if raw_out is None and raw_err is None:
                    # Non-bash tools (e.g. update_plan, submit_review) store content in pl["content"]
                    raw_out = pl.get("content") or ""
                out_str, out_trunc, out_bytes = truncate_text(redact_str(str(raw_out or "")), MAX_TOOL_OUTPUT_CHARS)
                err_str, err_trunc, _ = truncate_text(redact_str(str(raw_err or "")), MAX_TOOL_OUTPUT_CHARS // 2)
                entry["stdout"] = out_str
                entry["stderr"] = err_str
                entry["stdout_truncated"] = out_trunc or bool(data.get("stdout_truncated", False))
                entry["stderr_truncated"] = err_trunc or bool(data.get("stderr_truncated", False))
                entry["stdout_total_bytes"] = int(data.get("stdout_total_bytes") or out_bytes)
            else:
                out_str, out_trunc, out_bytes = truncate_text(redact_str(str(pl.get("content") or "")), MAX_TOOL_OUTPUT_CHARS)
                entry["stdout"] = out_str
                entry["stdout_truncated"] = out_trunc
                entry["stdout_total_bytes"] = out_bytes
            continue

    flush_pending_prefix_div(run_completed_ts)
    if current_step is not None:
        if pending_markers:
            current_step["markers"].extend(pending_markers)
            pending_markers.clear()
        finalize_step(current_step)

    total_dur_ms = duration_ms(run_started_ts, run_completed_ts)
    if total_dur_ms == 0:
        total_dur_ms = sum(s.get("duration_ms", 0) for s in steps)

    return {
        "system_prompt_chars": system_prompt_chars,
        "user_prompt": user_prompt,
        "total_steps": len(steps),
        "total_duration_ms": total_dur_ms,
        "total_reasoning_tokens": total_reasoning_tokens,
        "steps": steps,
        "_critic_model_calls_by_round": critic_model_calls_by_round,
    }


def export_verifier(trial_dir: Path, result_json: dict[str, Any]) -> dict[str, Any]:
    vdir = trial_dir / "verifier"
    rewards = (result_json.get("verifier_result") or {}).get("rewards") or {}
    reward_details = read_json(vdir / "reward-details.json") if vdir.exists() else None
    ctrf_raw = read_json(vdir / "ctrf.json") if vdir.exists() else None
    ctrf_out = None
    if isinstance(ctrf_raw, dict):
        res = ctrf_raw.get("results") or {}
        summary = res.get("summary") or {}
        tests_in = res.get("tests") or []
        tests_out = []
        for tc in tests_in:
            if not isinstance(tc, dict):
                continue
            msg_str, _, _ = truncate_text(redact_str(str(tc.get("message") or "")), 8000)
            trace_str, _, _ = truncate_text(redact_str(str(tc.get("trace") or "")), 8000)
            tests_out.append({
                "name": tc.get("name") or "",
                "status": tc.get("status") or "other",
                "duration": tc.get("duration") or 0,
                "message": msg_str,
                "trace": trace_str,
            })
        ctrf_out = {
            "tool": (res.get("tool") or {}).get("name"),
            "summary": {
                "tests": summary.get("tests", len(tests_out)),
                "passed": summary.get("passed", sum(1 for x in tests_out if x["status"] == "passed")),
                "failed": summary.get("failed", sum(1 for x in tests_out if x["status"] == "failed")),
                "pending": summary.get("pending", 0),
                "skipped": summary.get("skipped", 0),
                "other": summary.get("other", 0),
                "duration_ms": max(0, int((summary.get("stop", 0) or 0) - (summary.get("start", 0) or 0))),
            },
            "tests": tests_out,
        }

    stdout_txt = ""
    stdout_trunc = False
    stderr_txt = ""
    stderr_trunc = False
    files_list: list[dict[str, Any]] = []

    if vdir.exists():
        for vf in sorted(vdir.iterdir()):
            if not vf.is_file():
                continue
            sz = vf.stat().st_size
            ext = vf.suffix.lower()
            if vf.name == "test-stdout.txt":
                raw = vf.read_text(encoding="utf-8", errors="replace")
                stdout_txt, stdout_trunc, _ = truncate_text(redact_str(raw), MAX_VERIFIER_TEXT_CHARS, keep_tail=True)
            elif vf.name == "test-stderr.txt":
                raw = vf.read_text(encoding="utf-8", errors="replace")
                stderr_txt, stderr_trunc, _ = truncate_text(redact_str(raw), MAX_VERIFIER_TEXT_CHARS, keep_tail=True)

            entry: dict[str, Any] = {
                "name": vf.name,
                "size_bytes": sz,
                "ext": ext,
                "is_binary": False,
                "truncated": False,
                "content": None,
                "data_uri": None,
            }
            if ext in IMAGE_MIME:
                entry["is_binary"] = True
                if sz <= MAX_ARTIFACT_IMAGE_BYTES:
                    b64 = base64.b64encode(vf.read_bytes()).decode("ascii")
                    entry["data_uri"] = f"data:{IMAGE_MIME[ext]};base64,{b64}"
            else:
                try:
                    raw = vf.read_text(encoding="utf-8", errors="replace")
                    txt, trc, _ = truncate_text(redact_str(raw), MAX_ARTIFACT_TEXT_CHARS)
                    entry["content"] = txt
                    entry["truncated"] = trc
                except Exception:
                    entry["is_binary"] = True
            files_list.append(entry)

    return {
        "rewards": rewards,
        "reward_details": redact_obj(reward_details),
        "ctrf": ctrf_out,
        "stdout": stdout_txt,
        "stdout_truncated": stdout_trunc,
        "stderr": stderr_txt,
        "stderr_truncated": stderr_trunc,
        "files": files_list,
    }


def export_artifacts(trial_dir: Path) -> dict[str, Any]:
    adir = trial_dir / "artifacts"
    files: list[dict[str, Any]] = []
    total_bytes = 0
    if not adir.exists():
        return {"total_files": 0, "total_bytes": 0, "files": []}

    for fp in sorted(adir.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(adir).as_posix()
        sz = fp.stat().st_size
        total_bytes += sz
        ext = fp.suffix.lower()
        entry: dict[str, Any] = {
            "path": rel,
            "size_bytes": sz,
            "ext": ext,
            "is_binary": False,
            "truncated": False,
            "content": None,
            "data_uri": None,
        }
        if ext in IMAGE_MIME:
            entry["is_binary"] = True
            if sz <= MAX_ARTIFACT_IMAGE_BYTES:
                b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                entry["data_uri"] = f"data:{IMAGE_MIME[ext]};base64,{b64}"
        else:
            raw_bytes = fp.read_bytes()
            # Heuristic: check for NUL byte in first 4KB to identify binary
            sample = raw_bytes[:4096]
            is_bin = b"\x00" in sample and ext not in TEXT_EXTENSIONS
            if is_bin or ext in {".pyc", ".so", ".dll", ".exe", ".bin", ".xlsx", ".xls", ".zip", ".gz", ".tar", ".pdf", ".wav", ".mp3", ".step", ".stp", ".stl"}:
                entry["is_binary"] = True
            else:
                try:
                    decoded = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    if ext in TEXT_EXTENSIONS:
                        decoded = raw_bytes.decode("utf-8", errors="replace")
                    else:
                        entry["is_binary"] = True
                        decoded = ""
                if not entry["is_binary"]:
                    txt, trc, _ = truncate_text(redact_str(decoded), MAX_ARTIFACT_TEXT_CHARS)
                    entry["content"] = txt
                    entry["truncated"] = trc
        files.append(entry)

    return {
        "total_files": len(files),
        "total_bytes": total_bytes,
        "files": files,
    }


def export_critic(
    trial_dir: Path,
    trial_report: dict[str, Any],
    critic_model_calls_by_round: dict[int, list[dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    cdir = trial_dir / "agent" / "critic"
    if not cdir.exists():
        return None
    idx = read_json(cdir / "index.json") or {}
    if not isinstance(idx, dict):
        return None

    # Map critic_r1 / critic_r2 session DBs
    critic_dbs: dict[int, Path] = {}
    for db in sorted((trial_dir / "agent" / "sw").rglob("session.sqlite3")):
        s = db.as_posix().lower()
        if "critic_r1" in s:
            critic_dbs[1] = db
        elif "critic_r2" in s:
            critic_dbs[2] = db

    rounds_out: list[dict[str, Any]] = []
    report_meta_list = idx.get("reports") or []
    for rmeta in report_meta_list:
        if not isinstance(rmeta, dict):
            continue
        rnum = int(rmeta.get("round") or len(rounds_out) + 1)
        rel = rmeta.get("relpath") or f"critic/r{rnum}.json"
        rpath = trial_dir / "agent" / rel
        if not rpath.exists():
            rpath = cdir / f"r{rnum}.json"
        rdata = read_json(rpath) or {}
        if not isinstance(rdata, dict):
            rdata = {}

        shown_ids = set(rmeta.get("shown_finding_ids") or [])
        findings_out = []
        for f in (rdata.get("findings") or []):
            if not isinstance(f, dict):
                continue
            fid = f.get("internal_finding_id") or f.get("id")
            findings_out.append(redact_obj({
                "id": f.get("id"),
                "internal_finding_id": f.get("internal_finding_id"),
                "severity": f.get("severity") or "warning",
                "title": f.get("title") or f.get("summary") or f.get("id"),
                "location": f.get("location"),
                "expected": f.get("expected"),
                "observed": f.get("observed") or f.get("actual") or f.get("detail") or f.get("description"),
                "minimal_fix_direction": f.get("minimal_fix_direction"),
                "evidence_kind": f.get("evidence_kind"),
                "matched_evidences": f.get("matched_evidences") or [],
                "shown_to_parent": (fid in shown_ids) if shown_ids else True,
            }))

        critic_traj = None
        if rnum in critic_dbs:
            paired_calls = (critic_model_calls_by_round or {}).get(rnum, [])
            critic_traj = parse_session_db(critic_dbs[rnum], is_critic=True, external_model_calls=paired_calls)
            critic_traj.pop("_critic_model_calls_by_round", None)

        rounds_out.append({
            "round": rnum,
            "report_id": rmeta.get("report_id"),
            "critic_id": rmeta.get("critic_id"),
            "status": rmeta.get("status") or (rdata.get("verdict") or {}).get("status"),
            "verdict_source": rmeta.get("verdict_source"),
            "handoff_allowed": rmeta.get("handoff_allowed"),
            "handoff_blocked_reason": rmeta.get("handoff_blocked_reason"),
            "handoff_chars": rmeta.get("handoff_chars"),
            "candidate_scope_status": rmeta.get("candidate_scope_status"),
            "candidate_manifest_complete": rmeta.get("candidate_manifest_complete"),
            "provenance_status": rmeta.get("provenance_status"),
            "omitted_blocking": rmeta.get("omitted_blocking", 0),
            "omitted_warning": rmeta.get("omitted_warning", 0),
            "verdict": redact_obj(rdata.get("verdict") or {}),
            "coverage_summary": redact_obj(rdata.get("coverage_summary") or {}),
            "requirement_coverage": redact_obj(rdata.get("requirement_coverage") or []),
            "findings": findings_out,
            "risks": redact_obj(rdata.get("risks") or []),
            "usage": redact_obj(rdata.get("usage") or {}),
            "trust": redact_obj(rdata.get("trust") or {}),
            "submission_metrics": redact_obj(rdata.get("submission_metrics") or {}),
            "trajectory": critic_traj,
        })

    return {
        "protocol_version": idx.get("protocol_version"),
        "reconciliation_ok": idx.get("reconciliation_ok"),
        "wall_seconds_reconciliation_ok": idx.get("wall_seconds_reconciliation_ok"),
        "dispute_followup_count": idx.get("dispute_followup_count", 0),
        "options": redact_obj(idx.get("options") or {}),
        "candidate_lifecycle": redact_obj(idx.get("candidate_lifecycle") or {}),
        "delivery": redact_obj(idx.get("delivery") or {}),
        "ledgers": redact_obj(trial_report.get("critic_round_ledgers") or {}),
        "parent_dispositions": redact_obj(trial_report.get("critic_parent_dispositions") or []),
        "rounds": rounds_out,
    }


def trim_trial_report(tr: dict[str, Any]) -> dict[str, Any]:
    """Keep all summary/telemetry keys from trial-report.json while dropping huge duplicate arrays."""
    out = {}
    for k, v in tr.items():
        if k in {"outcome", "tools_invoked"}:
            continue
        out[k] = redact_obj(v)
    return out


def export_single_run(spec: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    run_dir = REPO_ROOT / spec["rel_dir"]
    if not run_dir.exists():
        raise FileNotFoundError(f"Run directory not found: {run_dir}")

    run_id = spec["run_id"]
    top_result = read_json(run_dir / "result.json") or {}
    top_config = read_json(run_dir / "config.json") or {}
    top_lock = read_json(run_dir / "lock.json") or {}

    trials_out_dir = out_dir / "trials" / run_id
    trials_out_dir.mkdir(parents=True, exist_ok=True)

    trial_dirs = sorted([p for p in run_dir.iterdir() if p.is_dir()])
    trial_summaries: list[dict[str, Any]] = []

    agg = {
        "passed": 0,
        "failed": 0,
        "exceptions": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "failed_cost_usd": 0.0,
        "completed_model_calls": 0,
        "failed_model_calls": 0,
        "tool_calls": 0,
        "compactions": 0,
        "prefix_divergences": 0,
        "agent_wall_seconds": 0.0,
        "total_trial_seconds": 0.0,
        "critic_r1_count": 0,
        "critic_r2_count": 0,
        "critic_blocking_total": 0,
        "critic_warning_total": 0,
    }
    stage_totals: dict[str, dict[str, Any]] = {
        "pre_critic_parent": {"label": "Pre-Critic Parent", "calls": 0, "failed": 0, "tools": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "wall_s": 0.0},
        "r1_critic": {"label": "R1 Critic", "calls": 0, "failed": 0, "tools": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "wall_s": 0.0},
        "r1_post_parent": {"label": "Post-R1 Parent Fix", "calls": 0, "failed": 0, "tools": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "wall_s": 0.0},
        "r2_critic": {"label": "R2 Critic", "calls": 0, "failed": 0, "tools": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "wall_s": 0.0},
        "r2_post_parent": {"label": "Post-R2 Parent Fix", "calls": 0, "failed": 0, "tools": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "wall_s": 0.0},
    }
    has_ledgers = False

    def add_stage(key: str, block: dict[str, Any] | None) -> None:
        if not isinstance(block, dict):
            return
        st = stage_totals[key]
        st["calls"] += int(block.get("completed_model_calls") or 0)
        st["failed"] += int(block.get("failed_model_calls") or 0)
        st["tools"] += int(block.get("tool_calls") or 0)
        st["input"] += int(block.get("reported_input_tokens") or 0)
        st["cached"] += int(block.get("reported_cached_input_tokens") or 0)
        st["output"] += int(block.get("reported_output_tokens") or 0)
        st["cost_usd"] += float(block.get("reported_estimated_cost_usd") or 0.0)
        st["wall_s"] += float(block.get("wall_seconds") or 0.0)

    for tdir in trial_dirs:
        res = read_json(tdir / "result.json") or {}
        cfg = read_json(tdir / "config.json") or {}
        lck = read_json(tdir / "lock.json") or {}
        tr = read_json(tdir / "agent" / "trial-report.json") or {}
        manifest = read_json(tdir / "agent" / "manifest.json") or {}

        raw_task_name = res.get("task_name") or tdir.name.split("__")[0]
        task_name = raw_task_name.split("/")[-1]
        trial_name = res.get("trial_name") or tdir.name
        trial_id = res.get("id") or trial_name

        rewards = (res.get("verifier_result") or {}).get("rewards") or {}
        reward_val = float(rewards.get("reward", 0.0)) if isinstance(rewards, dict) and "reward" in rewards else 0.0
        passed = reward_val >= 1.0 - 1e-9
        exc = res.get("exception_info")

        env_s = duration_seconds((res.get("environment_setup") or {}).get("started_at"), (res.get("environment_setup") or {}).get("finished_at"))
        aset_s = duration_seconds((res.get("agent_setup") or {}).get("started_at"), (res.get("agent_setup") or {}).get("finished_at"))
        aexec_s = duration_seconds((res.get("agent_execution") or {}).get("started_at"), (res.get("agent_execution") or {}).get("finished_at"))
        ver_s = duration_seconds((res.get("verifier") or {}).get("started_at"), (res.get("verifier") or {}).get("finished_at"))
        tot_s = duration_seconds(res.get("started_at"), res.get("finished_at"))

        parent_dbs = [d for d in sorted((tdir / "agent").rglob("session.sqlite3")) if "critic" not in d.as_posix().lower()]
        parent_traj = parse_session_db(parent_dbs[0]) if parent_dbs else {
            "system_prompt_chars": 0, "user_prompt": "", "total_steps": 0, "total_duration_ms": 0, "total_reasoning_tokens": 0, "steps": []
        }
        critic_model_calls_by_round = parent_traj.pop("_critic_model_calls_by_round", {})

        verifier = export_verifier(tdir, res)
        artifacts = export_artifacts(tdir)
        critic = export_critic(tdir, tr, critic_model_calls_by_round)

        # Trial log
        tl_path = tdir / "trial.log"
        if tl_path.exists():
            raw_tl = tl_path.read_text(encoding="utf-8", errors="replace")
            tl_text, tl_trunc, tl_bytes = truncate_text(redact_str(raw_tl), MAX_TRIAL_LOG_CHARS, keep_tail=True)
        else:
            tl_text, tl_trunc, tl_bytes = "", False, 0

        # Usage numbers (prefer trial-report reported fields, fallback to agent_result)
        ar = res.get("agent_result") or {}
        input_tok = int(tr.get("reported_input_tokens") or ar.get("n_input_tokens") or 0)
        cached_tok = int(tr.get("reported_cached_input_tokens") or ar.get("n_cache_tokens") or 0)
        output_tok = int(tr.get("reported_output_tokens") or ar.get("n_output_tokens") or 0)
        cost_usd = float(tr.get("reported_estimated_cost_usd") if tr.get("reported_estimated_cost_usd") is not None else (ar.get("cost_usd") or 0.0))
        failed_cost_usd = float(tr.get("failed_estimated_cost_usd") or 0.0)
        cache_hit = float(tr.get("cache_hit_ratio")) if tr.get("cache_hit_ratio") is not None else (cached_tok / input_tok if input_tok else 0.0)

        completed_calls = int(tr.get("completed_model_calls") or 0)
        failed_calls = int(tr.get("failed_model_calls") or 0)
        tool_calls_count = int(tr.get("tools_invoked") and len(tr["tools_invoked"]) or sum(len(s.get("tool_calls") or []) for s in parent_traj["steps"]))
        # For V2, ledger has exact total tool calls (parent + critic)
        ledgers = tr.get("critic_round_ledgers")
        if isinstance(ledgers, dict) and ledgers.get("pre_critic_parent"):
            has_ledgers = True
            pcp = ledgers.get("pre_critic_parent")
            add_stage("pre_critic_parent", pcp)
            t_calls = int(pcp.get("tool_calls") or 0)
            c_calls = int(pcp.get("completed_model_calls") or 0)
            f_calls = int(pcp.get("failed_model_calls") or 0)
            for rnd in ledgers.get("rounds") or []:
                rn = int(rnd.get("round") or 0)
                cb = rnd.get("critic")
                pb = rnd.get("post_handoff_parent")
                if rn == 1:
                    add_stage("r1_critic", cb)
                    add_stage("r1_post_parent", pb)
                elif rn == 2:
                    add_stage("r2_critic", cb)
                    add_stage("r2_post_parent", pb)
                if isinstance(cb, dict):
                    t_calls += int(cb.get("tool_calls") or 0)
                    c_calls += int(cb.get("completed_model_calls") or 0)
                    f_calls += int(cb.get("failed_model_calls") or 0)
                if isinstance(pb, dict):
                    t_calls += int(pb.get("tool_calls") or 0)
                    c_calls += int(pb.get("completed_model_calls") or 0)
                    f_calls += int(pb.get("failed_model_calls") or 0)
            tool_calls_count = t_calls
            if c_calls > completed_calls:
                completed_calls = c_calls
            if f_calls > failed_calls:
                failed_calls = f_calls

        compactions = int(tr.get("compactions") or 0)
        prefix_div = int(tr.get("unexpected_prefix_divergences") or 0)
        agent_wall_s = float(tr.get("wall_seconds") or aexec_s or 0.0)
        reasoning_tok = int(parent_traj.get("total_reasoning_tokens") or 0)
        if critic:
            for rnd in critic["rounds"]:
                ct = rnd.get("trajectory")
                if ct:
                    reasoning_tok += int(ct.get("total_reasoning_tokens") or 0)

        critic_summary = None
        if critic:
            r1 = next((r for r in critic["rounds"] if r["round"] == 1), None)
            r2 = next((r for r in critic["rounds"] if r["round"] == 2), None)
            b_cnt = sum(1 for r in critic["rounds"] for f in r["findings"] if f.get("severity") == "blocking")
            w_cnt = sum(1 for r in critic["rounds"] for f in r["findings"] if f.get("severity") == "warning")
            if r1:
                agg["critic_r1_count"] += 1
            if r2:
                agg["critic_r2_count"] += 1
            agg["critic_blocking_total"] += b_cnt
            agg["critic_warning_total"] += w_cnt
            critic_summary = {
                "rounds": len(critic["rounds"]),
                "r1_status": r1["status"] if r1 else None,
                "r2_status": r2["status"] if r2 else None,
                "blocking_count": b_cnt,
                "warning_count": w_cnt,
                "dispositions_count": len(critic.get("parent_dispositions") or []),
            }

        ctrf_sum = (verifier.get("ctrf") or {}).get("summary") or {}
        ctrf_passed = ctrf_sum.get("passed")
        ctrf_total = ctrf_sum.get("tests")

        metrics = {
            "input_tokens": input_tok,
            "cached_input_tokens": cached_tok,
            "cache_hit_ratio": round(cache_hit, 4),
            "output_tokens": output_tok,
            "reasoning_tokens": reasoning_tok,
            "cost_usd": round(cost_usd, 6),
            "failed_cost_usd": round(failed_cost_usd, 6),
            "completed_model_calls": completed_calls,
            "failed_model_calls": failed_calls,
            "tool_calls": tool_calls_count,
            "compactions": compactions,
            "prefix_divergences": prefix_div,
            "repetition_retries": int(tr.get("repetition_retries") or 0),
            "wall_seconds": round(agent_wall_s, 3),
            "response_models": tr.get("response_models") or [],
            "system_fingerprints": tr.get("system_fingerprints") or [],
            "config_sha256": tr.get("config_sha256") or manifest.get("config_sha256"),
            "code_sha": manifest.get("code_sha"),
            "profile": tr.get("profile") or manifest.get("profile"),
            "harbor_version": tr.get("harbor_version") or manifest.get("harbor_version"),
        }

        trial_payload = {
            "run_id": run_id,
            "run_title": spec["title"],
            "task_name": task_name,
            "trial_name": trial_name,
            "trial_id": trial_id,
            "dataset": "terminal-bench/terminal-bench@4.1.0",
            "agent_label": spec["agent_label"],
            "model_label": spec["model_label"],
            "started_at": res.get("started_at"),
            "finished_at": res.get("finished_at"),
            "status": "error" if exc else "completed",
            "reward": reward_val,
            "passed": passed,
            "exception": redact_obj(exc),
            "timing": {
                "environment_setup_s": env_s,
                "agent_setup_s": aset_s,
                "agent_execution_s": aexec_s,
                "verifier_s": ver_s,
                "total_s": tot_s,
            },
            "metrics": metrics,
            "trajectory": parent_traj,
            "critic": critic,
            "verifier": verifier,
            "logs": {
                "trial_log": tl_text,
                "truncated": tl_trunc,
                "original_bytes": tl_bytes,
            },
            "artifacts": artifacts,
            "agent_files": {
                "manifest": redact_obj(manifest),
                "trial_report": trim_trial_report(tr),
            },
            "config": {
                "config_json": redact_obj(cfg),
                "lock_json": redact_obj(lck),
            },
        }

        out_file = trials_out_dir / f"{task_name}.json"
        out_file.write_text(json.dumps(trial_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        agg["passed"] += 1 if passed else 0
        agg["failed"] += 0 if passed else 1
        agg["exceptions"] += 1 if exc else 0
        agg["input_tokens"] += input_tok
        agg["cached_input_tokens"] += cached_tok
        agg["output_tokens"] += output_tok
        agg["reasoning_tokens"] += reasoning_tok
        agg["cost_usd"] += cost_usd
        agg["failed_cost_usd"] += failed_cost_usd
        agg["completed_model_calls"] += completed_calls
        agg["failed_model_calls"] += failed_calls
        agg["tool_calls"] += tool_calls_count
        agg["compactions"] += compactions
        agg["prefix_divergences"] += prefix_div
        agg["agent_wall_seconds"] += agent_wall_s
        agg["total_trial_seconds"] += tot_s or 0.0

        trial_summaries.append({
            "task_name": task_name,
            "trial_name": trial_name,
            "trial_id": trial_id,
            "started_at": res.get("started_at"),
            "finished_at": res.get("finished_at"),
            "status": "error" if exc else "completed",
            "reward": reward_val,
            "passed": passed,
            "ctrf_passed": ctrf_passed,
            "ctrf_total": ctrf_total,
            "duration_s": tot_s,
            "agent_wall_s": round(agent_wall_s, 1),
            "steps": parent_traj["total_steps"],
            "input_tokens": input_tok,
            "cached_input_tokens": cached_tok,
            "cache_hit_ratio": round(cache_hit, 4),
            "output_tokens": output_tok,
            "reasoning_tokens": reasoning_tok,
            "cost_usd": round(cost_usd, 4),
            "failed_cost_usd": round(failed_cost_usd, 4),
            "completed_model_calls": completed_calls,
            "failed_model_calls": failed_calls,
            "tool_calls": tool_calls_count,
            "compactions": compactions,
            "prefix_divergences": prefix_div,
            "artifacts_count": artifacts["total_files"],
            "critic": critic_summary,
            "data_path": f"data/trials/{run_id}/{task_name}.json",
        })

    n_total = len(trial_summaries)
    job_dur_s = duration_seconds(top_result.get("started_at"), top_result.get("finished_at"))
    overall_cache_hit = round(agg["cached_input_tokens"] / agg["input_tokens"], 4) if agg["input_tokens"] else 0.0

    stages_list = None
    if has_ledgers:
        stages_list = []
        for key in ["pre_critic_parent", "r1_critic", "r1_post_parent", "r2_critic", "r2_post_parent"]:
            st = stage_totals[key]
            stages_list.append({
                "key": key,
                "label": st["label"],
                "completed_model_calls": st["calls"],
                "failed_model_calls": st["failed"],
                "tool_calls": st["tools"],
                "input_tokens": st["input"],
                "cached_input_tokens": st["cached"],
                "cache_hit_ratio": round(st["cached"] / st["input"], 4) if st["input"] else 0.0,
                "output_tokens": st["output"],
                "cost_usd": round(st["cost_usd"], 4),
                "wall_seconds": round(st["wall_s"], 1),
            })

    return {
        "run_id": run_id,
        "job_id": top_result.get("id"),
        "title": spec["title"],
        "short_label": spec["short_label"],
        "version_tag": spec["version_tag"],
        "description": spec["description"],
        "dataset": "terminal-bench/terminal-bench@4.1.0",
        "subset": "fast19 (19 fixed tasks)",
        "agent_label": spec["agent_label"],
        "model_label": spec["model_label"],
        "model_id": spec["model_id"],
        "config_relpath": spec["config_relpath"],
        "started_at": top_result.get("started_at"),
        "finished_at": top_result.get("finished_at"),
        "job_duration_s": job_dur_s,
        "summary": {
            "total_trials": n_total,
            "passed": agg["passed"],
            "failed": agg["failed"],
            "exceptions": agg["exceptions"],
            "mean_reward": round(agg["passed"] / n_total, 4) if n_total else 0.0,
            "input_tokens": agg["input_tokens"],
            "cached_input_tokens": agg["cached_input_tokens"],
            "cache_hit_ratio": overall_cache_hit,
            "output_tokens": agg["output_tokens"],
            "reasoning_tokens": agg["reasoning_tokens"],
            "cost_usd": round(agg["cost_usd"], 4),
            "failed_cost_usd": round(agg["failed_cost_usd"], 4),
            "completed_model_calls": agg["completed_model_calls"],
            "failed_model_calls": agg["failed_model_calls"],
            "tool_calls": agg["tool_calls"],
            "compactions": agg["compactions"],
            "prefix_divergences": agg["prefix_divergences"],
            "agent_wall_seconds": round(agg["agent_wall_seconds"], 1),
            "critic_r1_count": agg["critic_r1_count"],
            "critic_r2_count": agg["critic_r2_count"],
            "critic_blocking_total": agg["critic_blocking_total"],
            "critic_warning_total": agg["critic_warning_total"],
        },
        "stages": stages_list,
        "job_config": redact_obj(top_config),
        "lock_summary": {
            "task_count": len((top_lock.get("tasks") or []) if isinstance(top_lock, dict) else []),
        },
        "trials": trial_summaries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Export StellarWeaver TB4.1 runs to static JSON.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    runs = [export_single_run(spec, out_dir) for spec in RUN_SPECS]

    index_payload = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "project": {
            "name": "StellarWeaver",
            "subtitle": "Terminal-Bench 4.1 Fast19 Evaluation Archive",
            "repo_url": "https://github.com/lyx0902/StellarWeaver",
        },
        "baselines": EXTERNAL_BASELINES,
        "runs": runs,
    }

    index_path = out_dir / "index.json"
    index_path.write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Size & redaction report
    all_files = sorted(out_dir.rglob("*.json"))
    total_bytes = sum(f.stat().st_size for f in all_files)
    largest = sorted(((f.stat().st_size, f.relative_to(out_dir).as_posix()) for f in all_files), reverse=True)[:5]
    print(f"Exported {len(runs)} runs ({sum(len(r['trials']) for r in runs)} trials) into {out_dir}")
    print(f"Total JSON files: {len(all_files)} | Total size: {total_bytes / 1e6:.2f} MB")
    print("Largest files:", [(f"{sz / 1e6:.2f} MB", rel) for sz, rel in largest])

    # Verify zero leaked secrets or host paths
    leak_patterns = [pat for pat, _ in _PATH_PATTERNS] + [pat for pat, _ in _SECRET_PATTERNS]
    leak_hits = 0
    for f in all_files:
        txt = f.read_text(encoding="utf-8", errors="ignore")
        if any(pat.search(txt) for pat in leak_patterns):
            leak_hits += 1
            print(f"WARNING: potential leak in {f}")
    print(f"Privacy & host-path redaction check: {'PASS (0 hits)' if leak_hits == 0 else f'FAIL ({leak_hits} files)'}")
    if leak_hits > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
