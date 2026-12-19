"""Explicit manual baseline refresh tool for offline evaluation behavior regression.

Normal `pytest` runs are strictly read-only and NEVER call this script.
This tool checks (or, ONLY when `--update-baselines --reason ...` is passed, updates):
  1. 5 effective behavior configuration baselines (`tests/fixtures/eval_regression/*.json`)
  2. 5 normalized DeepSeek outbound HTTP wire baselines (`tests/fixtures/eval_regression/wire/*.json`)
  3. 1 exact context-compaction baseline (`tests/fixtures/eval_regression/context_compaction.json`)

Usage:
    uv run python tests/fixtures/eval_regression/refresh_baselines.py
    uv run python tests/fixtures/eval_regression/refresh_baselines.py \
        --update-baselines --reason "Describe why eval behavior intentionally changed"
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import importlib.util
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TESTS_DIR = Path(__file__).resolve().parents[2]
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _eval_regression import support as reg  # noqa: E402

EVAL_SENSITIVE_PATHS: tuple[str, ...] = (
    "src/stellarweaver/__init__.py",
    "src/stellarweaver/config.py",
    "src/stellarweaver/domain",
    "src/stellarweaver/changes",
    "src/stellarweaver/context",
    "src/stellarweaver/evals",
    "src/stellarweaver/extensions",
    "src/stellarweaver/instructions",
    "src/stellarweaver/policy",
    "src/stellarweaver/providers",
    "src/stellarweaver/runtime",
    "src/stellarweaver/session",
    "src/stellarweaver/tools",
    "deploy/harbor-tb41-fast19.yaml",
    "deploy/harbor-tb41-critic-shared-shadow.yaml",
    "deploy/harbor-tb41-critic-shared-active.yaml",
)

WEB_OR_UI_PATHS: tuple[str, ...] = (
    "src/stellarweaver/web",
    "src/stellarweaver/ui",
    "src/stellarweaver/cli.py",
)


def _find_git() -> str | None:
    found = shutil.which("git")
    if found:
        return found
    windows_fallback = Path(r"D:\Git\cmd\git.exe")
    if windows_fallback.is_file():
        return str(windows_fallback)
    return None


def _current_commit_full() -> str:
    git_bin = _find_git()
    if git_bin:
        try:
            out = subprocess.check_output(
                [git_bin, "rev-parse", "HEAD"],
                cwd=reg.REPO_ROOT,
                stderr=subprocess.DEVNULL,
            )
            return out.decode("ascii").strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        head = (reg.REPO_ROOT / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref_path = reg.REPO_ROOT / ".git" / head[5:].strip()
            if ref_path.is_file():
                return ref_path.read_text(encoding="utf-8").strip()
        if len(head) >= 7:
            return head
    except OSError:
        pass
    return "unknown"


def _paths_dirty(paths: tuple[str, ...]) -> bool | None:
    git_bin = _find_git()
    if not git_bin:
        return None
    try:
        out = subprocess.check_output(
            [git_bin, "status", "--porcelain", "--", *paths],
            cwd=reg.REPO_ROOT,
            stderr=subprocess.DEVNULL,
        )
        return bool(out.decode("utf-8", errors="replace").strip())
    except (OSError, subprocess.SubprocessError):
        return None


def _eval_source_dirty() -> bool | None:
    return _paths_dirty(EVAL_SENSITIVE_PATHS)


def _web_or_ui_source_dirty() -> bool | None:
    return _paths_dirty(WEB_OR_UI_PATHS)


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _environment_versions() -> dict[str, str | None]:
    return {
        "python": platform.python_version(),
        "pydantic": _pkg_version("pydantic"),
        "openai": _pkg_version("openai"),
        "httpx": _pkg_version("httpx"),
        "harbor": _pkg_version("harbor"),
        "pyyaml": _pkg_version("PyYAML") if importlib.util.find_spec("yaml") else None,
    }


async def _collect_wire_snapshots(
    selected: tuple[str, ...], tmp_path: Path
) -> dict[str, dict[str, Any]]:
    wire_snapshots: dict[str, dict[str, Any]] = {}
    for scenario_id in selected:
        wire_snapshots[scenario_id] = await reg.capture_canonical_wire_snapshot(
            scenario_id, tmp_path
        )
    return wire_snapshots


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or explicitly refresh frozen evaluation behavior baselines."
    )
    parser.add_argument(
        "--update-baselines",
        action="store_true",
        help="Write updated baseline JSON files (disabled by default; dry-run diff otherwise).",
    )
    parser.add_argument(
        "--reason",
        default="",
        help="Required audit reason when --update-baselines is specified.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        choices=reg.SCENARIO_IDS,
        help="Optional subset of scenarios to check or refresh (default: all 5).",
    )
    parser.add_argument(
        "--kind",
        choices=("all", "config", "wire", "context"),
        default="all",
        help="Which baseline layer(s) to check or refresh (default: all).",
    )
    args = parser.parse_args(argv)

    if args.update_baselines and not args.reason.strip():
        parser.error("--update-baselines requires a non-empty --reason for auditability")
    if args.kind == "context" and args.scenario:
        parser.error(
            "--kind context cannot be combined with --scenario "
            "(run --kind context alone, or use --kind config/wire with --scenario)"
        )

    selected = tuple(args.scenario) if args.scenario else reg.SCENARIO_IDS
    include_config = args.kind in {"all", "config"}
    include_wire = args.kind in {"all", "wire"}
    include_context = args.kind in {"all", "context"} and not args.scenario

    results: list[tuple[str, list[tuple[str, object, object]]]] = []
    config_snapshots: dict[str, dict[str, Any]] = {}
    wire_snapshots: dict[str, dict[str, Any]] = {}
    context_snapshot: dict[str, Any] | None = None

    with reg.offline_litellm_env(), tempfile.TemporaryDirectory(prefix="sw-eval-baseline-") as tmp:
        tmp_path = Path(tmp)
        if include_config:
            for scenario_id in selected:
                actual = reg.build_scenario_snapshot(scenario_id, tmp_path)
                config_snapshots[scenario_id] = actual
                baseline_path = reg.FIXTURES_DIR / f"{scenario_id}.json"
                if baseline_path.exists():
                    expected = reg.load_baseline(scenario_id)
                    diffs = reg.diff_snapshots(expected, actual)
                else:
                    diffs = [("<file>", "<missing>", "new baseline")]
                results.append((f"config:{scenario_id}", diffs))

        if include_wire:
            wire_snapshots = asyncio.run(_collect_wire_snapshots(selected, tmp_path))
            for scenario_id in selected:
                actual = wire_snapshots[scenario_id]
                wire_path = reg.WIRE_FIXTURES_DIR / f"{scenario_id}.json"
                if wire_path.exists():
                    expected = reg.load_wire_baseline(scenario_id)
                    diffs = reg.diff_snapshots(expected, actual)
                else:
                    diffs = [("<file>", "<missing>", "new wire baseline")]
                results.append((f"wire:{scenario_id}", diffs))

        if include_context:
            context_snapshot = reg.build_context_compaction_snapshot(tmp_path)
            if reg.CONTEXT_COMPACTION_BASELINE_PATH.exists():
                expected_ctx = reg.load_context_compaction_baseline()
                diffs = reg.diff_snapshots(expected_ctx, context_snapshot)
            else:
                diffs = [("<file>", "<missing>", "new context baseline")]
            results.append(("context:compaction", diffs))

    if not results:
        parser.error("No regression checks selected")

    print(reg.format_regression_report(results))

    if not args.update_baselines:
        has_drift = any(diffs for _, diffs in results)
        return 1 if has_drift else 0

    commit = _current_commit_full()
    dirty = _eval_source_dirty()
    web_dirty = _web_or_ui_source_dirty()
    env_versions = _environment_versions()
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta: dict[str, Any] = {
        "source_commit": commit,
        "source_commit_short": commit[:7] if len(commit) >= 7 else commit,
        "eval_source_dirty": dirty,
        "web_or_ui_source_dirty": web_dirty,
        "environment_versions": env_versions,
        "updated_at_utc": timestamp,
        "reason": args.reason.strip(),
    }

    updated_files: list[str] = []
    if include_config:
        for scenario_id in selected:
            payload = {"baseline_meta": meta, **config_snapshots[scenario_id]}
            path = reg.FIXTURES_DIR / f"{scenario_id}.json"
            path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            updated_files.append(str(path.relative_to(reg.REPO_ROOT)))

    if include_wire:
        reg.WIRE_FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
        for scenario_id in selected:
            payload = {"baseline_meta": meta, **wire_snapshots[scenario_id]}
            path = reg.WIRE_FIXTURES_DIR / f"{scenario_id}.json"
            path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            updated_files.append(str(path.relative_to(reg.REPO_ROOT)))

    if include_context and context_snapshot is not None:
        payload = {"baseline_meta": meta, **context_snapshot}
        reg.CONTEXT_COMPACTION_BASELINE_PATH.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        updated_files.append(str(reg.CONTEXT_COMPACTION_BASELINE_PATH.relative_to(reg.REPO_ROOT)))

    print(
        f"\nRefreshed {len(updated_files)} baseline file(s) "
        f"[commit={meta['source_commit_short']}, eval_source_dirty={dirty}]:"
    )
    for rel in updated_files:
        print(f"  - {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
