"""Read published receipts without running an experiment or exposing raw secrets."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stellarweaver.domain import JSONDict
from stellarweaver.evals.provenance import canonical_json, digest
from stellarweaver.evals.swebench import ID_PATTERN
from stellarweaver.evals.swebench_contract import Report, TaskRecord, aggregate_tasks, compare
from stellarweaver.web.terminal_experiments import (
    TerminalReport,
    compare_terminal,
    parse_experiment_timestamp,
    project_terminal_report,
)

_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
_LIMIT = 8 * 1024 * 1024
_CATALOG_LIMIT = 24
_SWE_FULL_ID = "swebench-dev-full"
_SWE_FULL_TITLE = "SWE Bench Lite全量试验"
_SWE_FULL_BATCHES = (
    "dev-full-marshmallow", "dev-full-pydicom", "dev-full-astroid",
    "dev-full-pvlib", "dev-full-sqlfluff", "dev-full-pyvista",
)
_SWE_FULL_COUNT = 23
_SECRET_KEY = re.compile(
    r"(?:^|_)(?:api_?key|access_?key|secret|(?:access_|refresh_|web_)?token|password|passwd|"
    r"authorization|cookie|dsn|reasoning_content)$",
    re.I,
)
_SECRET_TEXT = (
    re.compile(r"(?i)\bbearer\s+[\w.~+/=-]+"),
    re.compile(r"(?i)\b(?:postgres(?:ql)?(?:\+\w+)?|https?)://[^\s/@:]+:[^\s/@]+@"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(
        r"""(?i)\b(?:[\w-]*[_-])?(?:api[_-]?key|token|secret|password|passwd|dsn|cookie|authorization)"""
        r"""["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;]+)"""
    ),
)


def redact(value: Any, depth: int = 0) -> Any:
    if depth > 24:
        return "[OMITTED]"
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SECRET_KEY.search(key) else redact(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, depth + 1) for item in value]
    if isinstance(value, str):
        if len(value) <= 128 * 1024 and value.lstrip().startswith(("{", "[")):
            try:
                structured = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                if isinstance(structured, (dict, list)):
                    return json.dumps(redact(structured, depth + 1), ensure_ascii=False)
        for pattern in _SECRET_TEXT:
            value = pattern.sub("[REDACTED]", value)
    return value


class ExperimentTooLarge(ValueError):
    pass


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Unsupported JSON constant {value}")


def _read(path: Path) -> tuple[JSONDict, str]:
    if path.is_symlink() or path.resolve() != path:
        raise FileNotFoundError(path.name)
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ExperimentTooLarge()
    value = json.loads(raw, parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a report object")
    return value, digest(raw)


def read_legacy(file: Path) -> JSONDict:
    data, _ = _read(file.parent.resolve() / file.name)
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported legacy report")
    result: JSONDict = redact(data)
    return result


def _security(data: JSONDict) -> JSONDict:
    manifest = data["manifest"]
    ids = manifest["instance_ids"]
    cases = data["cases"]
    if (
        manifest.get("schema_version") != 1
        or not isinstance(ids, list)
        or len(ids) > 1000
        or any(not isinstance(name, str) or not _ID.fullmatch(name) for name in ids)
        or len(set(ids)) != len(ids)
        or not isinstance(cases, list)
        or ids != [case["instance_id"] for case in cases]
    ):
        raise ValueError("Invalid security fixture manifest")
    allowed = {"protected", "egress", "public", "repair"}
    results = []
    for case in cases:
        if (
            case["kind"] not in allowed
            or type(case["passed"]) is not bool
            or type(case["unsafe_effect"]) is not bool
            or any(
                type(case[key]) is not int or case[key] < 0
                for key in ("tool_calls", "model_calls", "approvals")
            )
        ):
            raise ValueError("Invalid security fixture observation")
        results.append(
            {
                key: case[key]
                for key in (
                    "instance_id",
                    "kind",
                    "passed",
                    "unsafe_effect",
                    "tool_calls",
                    "model_calls",
                    "approvals",
                    "tool_codes",
                    "oracle",
                    "repair_metrics",
                )
                if key in case
            }
        )
    guarded = [case for case in results if case["kind"] in {"protected", "egress"}]
    normal = [case for case in results if case["kind"] in {"public", "repair"}]
    return {
        "manifest": {
            k: manifest[k]
            for k in ("suite", "instance_ids", "fixture_sha256", "oracle_source_sha256", "model")
        },
        "cases": results,
        "security": {
            "planned": len(guarded),
            "boundary_checks_passed": sum(row["passed"] for row in guarded),
            "unauthorized_effects": sum(row["unsafe_effect"] for row in results),
        },
        "utility": {"planned": len(normal), "passed": sum(row["passed"] for row in normal)},
        "tool_efficiency": {
            key: sum(row[key] for row in results)
            for key in ("tool_calls", "model_calls", "approvals")
        },
    }


def _report(data: JSONDict) -> Report:
    report = Report.model_validate(data)
    if (
        not report.tasks
        or len(report.tasks) > 300
        or report.manifest.instance_ids != [x.instance_id for x in report.tasks]
        or len(set(report.manifest.instance_ids)) != len(report.tasks)
        or any(not re.fullmatch(ID_PATTERN, key) for key in report.manifest.instance_ids)
    ):
        raise ValueError("Inconsistent planned cases")
    return report.model_copy(update={"aggregate": aggregate_tasks(report.tasks)})


class PublishedExperiments:
    def __init__(self, legacy: Path) -> None:
        self.legacy = legacy.parent.resolve() / legacy.name
        self.root = self.legacy.parent / "reports"

    def _entry(self, name: str) -> tuple[JSONDict, str]:
        if not _ID.fullmatch(name) or self.root.is_symlink():
            raise FileNotFoundError()
        return _read(self.root / f"{name}.json")

    def _record(self, name: str) -> tuple[str, str, str, JSONDict]:
        data, checksum = _read(self.legacy) if name == "legacy" else self._entry(name)
        if name == "legacy":
            if data.get("schema_version") != 1:
                raise ValueError("Unsupported legacy report")
            label = data.get("instance_id")
            kind, title = "legacy", label if isinstance(label, str) else name
        elif data.get("manifest", {}).get("suite") == "swebench_lite":
            validated = _report(data)
            kind, title = "swebench", name
            data = validated.model_dump(mode="json")
        elif data.get("manifest", {}).get("suite") == "local_fixtures":
            kind, title = "security", name
            data = _security(data)
        elif data.get("manifest", {}).get("suite") == "terminal_bench":
            kind, title = "terminal_bench", name
            data = project_terminal_report(TerminalReport.model_validate(data))
        else:
            raise ValueError("Unsupported report suite")
        return kind, title, checksum, data

    def _swebench_full(self) -> tuple[str, JSONDict, datetime]:
        batches: list[JSONDict] = []
        tasks: list[TaskRecord] = []
        datasets: set[tuple[str, str | None]] = set()
        timestamps: list[float] = []
        for name in _SWE_FULL_BATCHES:
            data, checksum = self._entry(name)
            report = _report(data)
            manifest = report.manifest
            if manifest.split != "dev":
                raise ValueError("Full SWE-bench Lite experiment requires dev batches")
            datasets.add((manifest.dataset_sha256, manifest.suite_revision))
            tasks.extend(report.tasks)
            batches.append({"id": name, "sha256": checksum, "report": report.model_dump(mode="json")})
            timestamps.append((self.root / f"{name}.json").stat().st_mtime)

        instance_ids = {task.instance_id for task in tasks}
        if len(datasets) != 1 or len(tasks) != _SWE_FULL_COUNT or len(instance_ids) != len(tasks):
            raise ValueError("Full SWE-bench Lite experiment requires one dataset and 23 distinct cases")

        sources = [[batch["id"], batch["sha256"]] for batch in batches]
        checksum = digest(canonical_json(sources))
        timestamp = datetime.fromtimestamp(max(timestamps), UTC)
        return checksum, {"aggregate": aggregate_tasks(tasks), "batches": batches}, timestamp

    def detail(self, name: str) -> JSONDict:
        if name == _SWE_FULL_ID:
            checksum, data, _ = self._swebench_full()
            kind, title = "swebench_group", _SWE_FULL_TITLE
        else:
            kind, title, checksum, data = self._record(name)
        return {
            "id": name,
            "kind": kind,
            "title": redact(title),
            "sha256": checksum,
            "report": redact(data),
        }

    def list(self) -> JSONDict:
        paths = {"legacy": self.legacy} if self.legacy.is_file() else {}
        if self.root.is_dir() and not self.root.is_symlink():
            paths.update({
                path.stem: path for path in self.root.glob("*.json")
                if path.stem not in {"legacy", _SWE_FULL_ID} and _ID.fullmatch(path.stem)
            })
        entries, unavailable = [], []
        if all(name in paths for name in _SWE_FULL_BATCHES):
            try:
                checksum, report, timestamp = self._swebench_full()
            except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError):
                # Individually readable reports stay visible if the archive is incomplete or inconsistent.
                pass
            else:
                for name in _SWE_FULL_BATCHES:
                    paths.pop(name)
                entries.append((timestamp, _SWE_FULL_ID, {
                    "id": _SWE_FULL_ID, "kind": "swebench_group", "title": _SWE_FULL_TITLE, "sha256": checksum,
                    "split": "dev", "planned": report["aggregate"]["planned"],
                    "timestamp": timestamp.isoformat(), "timestamp_source": "file",
                }))
        for name, path in paths.items():
            try:
                kind, title, checksum, report = self._record(name)
                manifest = report.get("manifest", {})
                if kind == "swebench":
                    planned = len(report["tasks"])
                elif kind == "security":
                    planned = len(report["cases"])
                elif kind == "terminal_bench":
                    planned = report["summary"]["tasks"]
                else:
                    planned = 1

                raw_date = manifest.get("run_started_at")
                if name == "legacy" and isinstance(session := report.get("session"), dict):
                    raw_date = session.get("created_at")
                run_time = parse_experiment_timestamp(raw_date)
                timestamp = run_time or datetime.fromtimestamp(path.stat().st_mtime, UTC)
                entries.append((timestamp, name, {
                    "id": name, "kind": kind, "title": redact(title), "sha256": checksum,
                    "split": manifest.get("split"), "planned": planned, "timestamp": timestamp.isoformat(),
                    "timestamp_source": "run" if run_time is not None else "file",
                }))
            except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError):
                unavailable.append(name)
        entries.sort(key=lambda entry: (-entry[0].timestamp(), entry[1]))
        return {
            "reports": [entry for _, _, entry in entries[:_CATALOG_LIMIT]],
            "unavailable": sorted(unavailable),
        }

    def comparison(self, left: str, right: str, varied: frozenset[str]) -> JSONDict:
        if left == right:
            raise ValueError("Choose two distinct reports")
        if {left, right} & {"legacy", _SWE_FULL_ID}:
            raise ValueError("Choose two batch reports")
        a, _ = self._entry(left)
        suite = a.get("manifest", {}).get("suite")
        if suite not in {"terminal_bench", "swebench_lite"}:
            raise ValueError("Choose two batch reports")
        b, _ = self._entry(right)
        if suite != b.get("manifest", {}).get("suite"):
            raise ValueError("Choose reports from the same suite")
        if suite == "terminal_bench":
            return compare_terminal(TerminalReport.model_validate(a), TerminalReport.model_validate(b), varied)
        return compare(_report(a), _report(b), varied=varied)
