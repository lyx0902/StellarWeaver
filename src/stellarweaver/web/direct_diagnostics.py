"""Best-effort diagnostics on the Worker's read-only project after a verified direct edit."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING

from stellarweaver.domain import JSONDict
from stellarweaver.tools.lsp_diagnostics import language_for_path, lsp_hint
from stellarweaver.web import writeback

if TYPE_CHECKING:
    from stellarweaver.tools.registry import ToolContext

Changes = dict[str, tuple[str | None, str | None]]
STATS = (
    "completed",
    "disabled",
    "unsupported",
    "stale",
    "timeout",
    "skipped_budget",
    "unavailable",
    "new_errors",
    "new_warnings",
    "unclassified",
    "elapsed_ms",
)
MAX_FILE = 1024 * 1024


def _version(root: Path, name: str, digest: str) -> bytes:
    path = root / name
    if path.lstat().st_size > MAX_FILE:
        raise OverflowError
    data = writeback._read(root, name)
    if data is None or writeback._digest(data) != digest:
        raise ValueError
    data.decode("utf8")
    return data


def capture(ctx: ToolContext, changes: Changes) -> dict[str, bytes]:
    originals: dict[str, bytes] = {}
    if ctx.lsp_diagnostics is not None:
        for name, (old, new) in changes.items():
            if old and new and language_for_path(Path(name)) and len(originals) < 5:
                try:
                    originals[name] = _version(ctx.workspace.root, name, old)
                except (OSError, RuntimeError, ValueError, OverflowError):
                    continue
    return originals


async def report(
    ctx: ToolContext, changes: Changes, originals: dict[str, bytes], result: JSONDict
) -> JSONDict:
    started = time.monotonic()
    manager = ctx.lsp_diagnostics
    root = ctx.workspace.root
    stats = dict.fromkeys(STATS, 0)
    items: list[JSONDict] = []
    hints = []
    attempted = 0
    for name, (old, new) in changes.items():
        status = "unavailable"
        try:
            remaining = 8 - (time.monotonic() - started)
            if manager is None:
                status = "disabled"
            elif not new or not language_for_path(Path(name)):
                status = "unsupported"
            elif attempted >= 5 or len(items) >= 20 or remaining <= 0.01:
                status = "skipped_budget"
            elif old and name not in originals:
                status = "unavailable"
            else:
                attempted += 1
                limit = min(3.0, remaining)
                async with asyncio.timeout(limit):
                    path = root / name
                    if not await asyncio.to_thread(manager.supports_path, path):
                        stats["unavailable"] += 1
                        continue
                    data = await asyncio.to_thread(_version, root, name, new)
                    reply = await manager.diagnose_edit(
                        path,
                        name,
                        before_bytes=originals.get(name),
                        after_bytes=data,
                        after_sha256=new,
                        budget_seconds=limit,
                        max_items=min(8, 20 - len(items)),
                    )
                    await asyncio.to_thread(_version, root, name, new)
                meta = reply.get("lsp_meta", {})
                status = meta.get("status", "completed")
                if status == "budget_exhausted":
                    status = "skipped_budget"
                if status == "completed":
                    baseline = meta.get("baseline_status", "unavailable")
                    for issue in reply.get("lsp_diagnostics", [])[: min(8, 20 - len(items))]:
                        hints.append(lsp_hint(issue, baseline_status=baseline))
                        items.append({**issue, "baseline_status": baseline})
                        if baseline != "available":
                            stats["unclassified"] += 1
                        else:
                            stats[
                                "new_errors" if issue.get("severity") == "error" else "new_warnings"
                            ] += 1
        except TimeoutError:
            status = "timeout"
        except (OverflowError, UnicodeError):
            status = "unsupported"
        except (FileNotFoundError, ValueError):
            status = "stale"
        except Exception:
            # A diagnostic service error never changes an acknowledged write.
            status = "unavailable"
        stats[status if status in STATS[:7] else "unavailable"] += 1
    stats["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    result["data"]["direct_lsp"] = stats
    if items:
        result["data"]["lsp_diagnostics"] = items
        result["content"] += "".join(hints)
    return result
