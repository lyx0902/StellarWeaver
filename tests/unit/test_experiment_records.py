import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from stellarweaver.evals import terminal_bench
from stellarweaver.web.experiment_records import PublishedExperiments
from stellarweaver.web.terminal_experiments import build_publication


def saved_report(resolved: bool) -> dict:
    sha = "a" * 64
    attempt = {
        "attempt_id": "agent-run",
        "run_status": "completed",
        "candidate_status": "valid_patch",
        "patch_sha256": sha,
        "usage_source": "reported",
        "evidence": [],
        "provider": "fake",
        "model_id": "fixture",
        "thinking": "enabled",
        "reasoning_effort": "high",
        "config_sha256": sha,
        "policy_sha256": sha,
        "tools_schema_sha256": sha,
        "prompt_sha256": sha,
        "sandbox_profile": "sandbox-workspace",
        "agent_image": sha,
        "fixture_sha256": sha,
    }
    key = "fixture__app-1"
    return {
        "manifest": {
            "experiment_id": "fixture",
            "suite": "swebench_lite",
            "suite_revision": "fixture-revision",
            "revision_verified": True,
            "dataset_sha256": sha,
            "split": "dev",
            "instance_ids": [key],
            "harness_commit": sha,
            "source_sha256": {"source": sha},
            "grader_version": "fixture-grader",
            "limits": {},
            "frozen_config_sha256": sha,
            "hints": False,
            "web_search": False,
            "completion_gate": False,
            "evidence": [],
        },
        "tasks": [
            {
                "instance_id": key,
                "git_commit": sha,
                "latest_attempt_id": "agent-run",
                "latest_score_id": "grade-fixture",
                "attempts": [attempt],
                "scores": [
                    {
                        "evaluation_run_id": "grade-fixture",
                        "attempt_id": "agent-run",
                        "evaluation_status": "resolved" if resolved else "unresolved",
                        "resolved": resolved,
                        "patch_sha256": sha,
                        "grader_version": "fixture-grader",
                        "grader_image": sha,
                        "scorer_sha256": sha,
                        "evidence": [],
                    }
                ],
                "evidence": [],
            }
        ],
        "aggregate": {"graded": 999},
    }


def test_published_pairing_keeps_frozen_controls_and_recomputes_totals(tmp_path: Path) -> None:
    folder = tmp_path / "reports"
    folder.mkdir()
    left, right = saved_report(False), saved_report(True)

    def write() -> None:
        for key, report in {"before": left, "after": right}.items():
            (folder / f"{key}.json").write_text(json.dumps(report), encoding="utf-8")

    write()
    library = PublishedExperiments(tmp_path / "report.json")
    assert library.detail("before")["report"]["aggregate"]["graded"] == 1
    comparison = library.comparison("before", "after", frozenset())
    assert comparison["paired_graded"] == comparison["pairs"]["right_only_resolved"] == 1
    right["manifest"]["limits"] = {"max_tool_calls": 1}
    write()
    difference = library.comparison("before", "after", frozenset())
    assert difference["paired_graded"] == 0
    assert difference["control_differences"] == ["limits"]
    with pytest.raises(ValueError, match="Choose two batch reports"):
        library.comparison("before", "legacy", frozenset())


def test_catalog_sorts_by_run_then_file_time_before_applying_limit(tmp_path: Path) -> None:
    folder = tmp_path / "reports"
    folder.mkdir()
    origin = datetime(2026, 11, 1, tzinfo=UTC)

    def write(path: Path, payload: dict, modified: datetime) -> None:
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.utime(path, (modified.timestamp(), modified.timestamp()))

    for index in range(25):
        write(folder / f"report-{index:02}.json", saved_report(True), origin + timedelta(days=index))
    write(tmp_path / "report.json", {
        "schema_version": 1, "instance_id": "fixture", "session": {"created_at": "2026-11-25T20:30:00+08:00"},
    }, origin)

    reports = PublishedExperiments(tmp_path / "report.json").list()["reports"]
    assert len(reports) == 24
    assert [entry["id"] for entry in reports] == ["legacy", *(f"report-{i:02}" for i in range(24, 1, -1))]
    assert reports[0]["timestamp"] == "2026-11-25T12:30:00+00:00"
    assert reports[0]["timestamp_source"] == "run"
    assert reports[1]["timestamp"] == "2026-11-25T00:00:00+00:00"
    assert reports[1]["timestamp_source"] == "file"


@pytest.fixture
def full_dev_archive(tmp_path: Path) -> Path:
    folder = tmp_path / "reports"
    folder.mkdir()
    origin = datetime(2026, 11, 25, tzinfo=UTC)
    for index, (repo, count, resolved, errors) in enumerate([
        ("marshmallow", 2, 2, 0), ("pydicom", 5, 2, 0), ("astroid", 5, 3, 0),
        ("pvlib", 5, 0, 3), ("sqlfluff", 5, 2, 0), ("pyvista", 1, 0, 1),
    ]):
        batch = saved_report(True)
        batch["manifest"]["frozen_config_sha256"] = str(index) * 64
        tasks = []
        for number in range(count):
            task = saved_report(number < resolved)["tasks"][0]
            task["instance_id"] = f"fixture__{repo}-{number + 1}"
            if number >= count - errors:
                task["scores"][0].update(evaluation_status="evaluation_error", resolved=None)
            tasks.append(task)
        batch["tasks"] = tasks
        batch["manifest"]["instance_ids"] = [task["instance_id"] for task in tasks]
        path = folder / f"dev-full-{repo}.json"
        path.write_text(json.dumps(batch), encoding="utf-8")
        timestamp = (origin + timedelta(minutes=index)).timestamp()
        os.utime(path, (timestamp, timestamp))
    unrelated = folder / "dev-full-new-campaign.json"
    unrelated.write_text(json.dumps(saved_report(True)), encoding="utf-8")
    later = (origin + timedelta(days=1)).timestamp()
    os.utime(unrelated, (later, later))
    return folder


def test_full_dev_archive_is_one_record_with_original_batch_evidence(full_dev_archive: Path) -> None:
    library = PublishedExperiments(full_dev_archive.parent / "report.json")
    group_id = "swebench-dev-full"
    catalog = library.list()
    assert [entry["id"] for entry in catalog["reports"]] == ["dev-full-new-campaign", group_id]
    assert catalog["unavailable"] == []
    detail = library.detail(group_id)
    assert catalog["reports"][1] == {
        "id": group_id, "kind": "swebench_group", "title": "SWE Bench Lite全量试验",
        "sha256": detail["sha256"], "split": "dev", "planned": 23,
        "timestamp": "2026-11-25T00:05:00+00:00", "timestamp_source": "file",
    }
    report = detail["report"]
    assert report["aggregate"]["by_evaluation_status"] == {"resolved": 9, "unresolved": 10, "evaluation_error": 4}
    assert report["aggregate"]["by_candidate_status"] == {"valid_patch": 23}
    assert report["aggregate"]["resolved_rate"] == pytest.approx(9 / 23)
    assert len(report["batches"]) == 6
    original = library.detail("dev-full-pydicom")
    batch = next(batch for batch in report["batches"] if batch["id"] == original["id"])
    assert batch["sha256"] == original["sha256"]
    assert batch["report"] == original["report"]
    with pytest.raises(ValueError, match="Choose two batch reports"):
        library.comparison("dev-full-pydicom", group_id, frozenset())


def test_full_dev_archive_leaves_batches_visible_if_instances_overlap(full_dev_archive: Path) -> None:
    library = PublishedExperiments(full_dev_archive.parent / "report.json")
    path = full_dev_archive / "dev-full-pyvista.json"
    batch = json.loads(path.read_text(encoding="utf-8"))
    batch["tasks"][0]["instance_id"] = batch["manifest"]["instance_ids"][0] = "fixture__astroid-1"
    path.write_text(json.dumps(batch), encoding="utf-8")
    assert len(library.list()["reports"]) == 7
    with pytest.raises(ValueError, match="23 distinct cases"):
        library.detail("swebench-dev-full")


def test_terminal_publication_projects_existing_receipts_and_pairs_verified_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = "a" * 64
    case = "terminal-bench/fixture"
    missing = "terminal-bench/missing"
    rows = [
        {
            "task_name": case, "task_digest": f"sha256:{sha}", "task_checksum": sha,
            "planned_index": 0, "planned": True, "lock_status": "valid", "receipt_status": "present",
            "harbor_result_present": True, "agent_report_present": True, "verdict": "failed",
            "reward": 0.0, "reward_valid": True, "harbor_version": "0.25.0", "code_sha": sha[:40],
            "planned_agent": "StellarWeaver", "planned_model": "fixture/model", "tools_sha256": sha,
            "config_sha256": sha, "reported_input_tokens": 25, "estimated_input_tokens": 8,
            "usage_accounting_version": 2, "usage_accounting_source": "events",
            "outcome": {"run_status": "completed", "duration_ms": 500, "state_path": "private-path"},
            "tools_invoked": [{"stdout": "private-log", "reasoning_content": "private-reasoning"}],
        },
        {
            "task_name": missing, "task_digest": f"sha256:{sha}", "planned_index": 1,
            "planned": True, "lock_status": "valid", "receipt_status": "missing_receipt",
            "harbor_result_present": False, "agent_report_present": False, "verdict": "unscored",
            "reward_valid": False,
        },
    ]
    lock = {"created_at": "2026-11-28T05:01:00Z", "trials": [
        {"task": {"name": task}, "agent": {"name": "StellarWeaver", "api_key": "private-token"},
         "environment": {"type": "docker"}, "verifier": {"disable": False}}
        for task in (case, missing)
    ]}
    (tmp_path / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _path: rows)
    folder = tmp_path / "reports"
    folder.mkdir()

    def publish(name: str) -> None:
        item = build_publication(tmp_path)
        serialized = item.model_dump_json()
        assert "private-" not in serialized
        (folder / f"{name}.json").write_text(serialized, encoding="utf-8")

    publish("before")
    rows[0].update(verdict="passed", reward=1.0, config_sha256="b" * 64)
    publish("after")
    library = PublishedExperiments(tmp_path / "report.json")
    entries = library.list()["reports"]
    assert {entry["planned"] for entry in entries} == {2}
    assert {entry["timestamp"] for entry in entries} == {"2026-11-28T05:01:00+00:00"}
    assert {entry["timestamp_source"] for entry in entries} == {"run"}
    summary = library.detail("after")["report"]["summary"]
    assert summary["resolved_rate"] == 0.5
    assert summary["batch_complete"] is False
    assert summary["missing_receipt"] == 1

    strict = library.comparison("before", "after", frozenset())
    assert strict["control_differences"] == ["config_sha256"]
    assert strict["paired_graded"] == 0
    varied = library.comparison("before", "after", frozenset({"config_sha256"}))
    assert varied["paired_graded"] == varied["pairs"]["right_only_resolved"] == 1
    assert varied["excluded"] == {missing: "missing_or_unusable_official_receipt"}

    lock["trials"][0]["verifier"]["disable"] = True
    (tmp_path / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
    publish("verifier-changed")
    assert library.comparison("after", "verifier-changed", frozenset())["control_differences"] == ["execution_sha256"]
    with pytest.raises(ValueError, match="Unsupported Terminal-Bench comparison"):
        library.comparison("after", "verifier-changed", frozenset({"execution_sha256"}))

    invalid = json.loads((folder / "after.json").read_bytes())
    invalid["summary"]["tasks"] = 999
    (folder / "invalid.json").write_text(json.dumps(invalid), encoding="utf-8")
    assert library.list()["unavailable"] == ["invalid"]


def test_terminal_publication_projects_critic_handoff_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = "c" * 64
    rows = [
        {
            "task_name": "fin-saccr-rwa",
            "task_digest": f"sha256:{sha}",
            "task_checksum": sha,
            "planned_index": 0,
            "planned": True,
            "lock_status": "valid",
            "receipt_status": "present",
            "harbor_result_present": True,
            "agent_report_present": True,
            "verdict": "passed",
            "reward": 1.0,
            "reward_valid": True,
            "harbor_version": "0.25.0",
            "code_sha": sha[:40],
            "planned_agent": "StellarWeaver",
            "planned_model": "fixture/model",
            "tools_sha256": sha,
            "config_sha256": sha,
            "reported_input_tokens": 1000,
            "reported_output_tokens": 200,
            "reported_cached_input_tokens": 800,
            "reported_estimated_cost_usd": 0.5925,
            "usage_accounting_version": 2,
            "usage_accounting_source": "events",
            "outcome": {"run_status": "completed", "duration_ms": 3932400},
            "critic_enabled": True,
            "critic_expected": True,
            "critic_mode": "active",
            "critic_budget_mode": "shared",
            "critic_handoff_policy": "verified_warnings",
            "critic_run_state": "completed",
            "critic_verdicts": ["fail"],
            "critic_comparison_valid": True,
            "critic_audited_cleanly": True,
            "critic_blocking_findings": 1,
            "critic_warning_findings": 1,
            "critic_verified_warning_findings": 1,
            "critic_handoff_triggered": True,
            "critic_workspace_audit_status": "unchanged",
            "critic_model_calls": 17,
            "critic_tool_calls": 24,
            "critic_wall_seconds": 321.5,
            "critic_estimated_cost_usd": 0.1059,
            "post_critic_parent_model_calls": 34,
            "post_critic_parent_tool_calls": 33,
            "post_critic_parent_wall_seconds": 950.0,
        }
    ]
    lock = {
        "created_at": "2026-12-06T18:24:49Z",
        "trials": [
            {
                "task": {"name": "fin-saccr-rwa"},
                "agent": {"name": "StellarWeaver"},
                "environment": {"type": "docker"},
                "verifier": {"disable": False},
            }
        ],
    }
    (tmp_path / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _path: rows)
    report = build_publication(tmp_path)
    assert report.summary.critic_handoff_trials == 1
    assert report.summary.critic_blocking_findings == 1
    assert report.summary.critic_warning_findings == 1
    assert report.summary.critic_verified_warning_findings == 1
    assert report.summary.critic_total_wall_seconds == 321.5
    assert report.summary.post_critic_parent_wall_seconds == 950.0
    assert report.summary.critic_total_estimated_cost_usd == 0.1059
    assert report.summary.total_reported_estimated_cost_usd == 0.5925
    trial = report.trials[0]
    assert trial.critic_handoff_policy == "verified_warnings"
    assert trial.critic_handoff_triggered is True
    assert trial.post_critic_parent_model_calls == 34
    assert trial.post_critic_parent_tool_calls == 33
    assert trial.critic_workspace_audit_status == "unchanged"


def test_p123_publication_and_read_projection_cover_missing_zero_partial_no_critic_missing_lock_and_legacy_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backend end-to-end JSON generation & read projection for P1.2-3."""
    sha = "d" * 64

    def _base_row(name: str, idx: int, *, lock_status: str = "valid", planned: bool | None = True) -> dict:
        return {
            "task_name": name,
            "task_digest": f"sha256:{sha}",
            "task_checksum": sha,
            "planned_index": idx if planned is True else None,
            "planned": planned,
            "lock_status": lock_status,
            "receipt_status": "present" if lock_status == "valid" else "lock_absent",
            "harbor_result_present": True,
            "agent_report_present": True,
            "verdict": "passed",
            "reward": 1.0,
            "reward_valid": True,
            "harbor_version": "0.25.0",
            "code_sha": sha[:40],
            "planned_agent": "StellarWeaver" if planned is True else None,
            "planned_model": "fixture/model" if planned is True else None,
            "tools_sha256": sha,
            "config_sha256": sha,
            "reported_input_tokens": 100,
            "reported_output_tokens": 20,
            "usage_accounting_version": 2,
            "usage_accounting_source": "events",
            "outcome": {"run_status": "completed", "duration_ms": 1000},
        }

    def _write_lock(job_dir: Path, names: list[str]) -> None:
        lock = {
            "created_at": "2026-12-17T08:00:00Z",
            "trials": [
                {
                    "task": {"name": n},
                    "agent": {"name": "StellarWeaver"},
                    "environment": {"type": "docker"},
                    "verifier": {"disable": False},
                }
                for n in names
            ],
        }
        (job_dir / "lock.json").write_text(json.dumps(lock), encoding="utf-8")

    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()

    # 1) All missing Critic telemetry -> None (never 0), coverage 0/2
    d1 = tmp_path / "job_missing"
    d1.mkdir()
    _write_lock(d1, ["t1", "t2"])
    rows_missing = [
        {**_base_row("t1", 0), "critic_mode": "active", "critic_run_state": "completed"},
        {**_base_row("t2", 1), "critic_mode": "active", "critic_run_state": "completed"},
    ]
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _p: rows_missing)
    pub_missing = build_publication(d1)
    assert pub_missing.summary.critic_blocking_findings is None
    assert pub_missing.summary.critic_warning_findings is None
    assert pub_missing.summary.critic_handoff_trials is None
    assert pub_missing.summary.critic_total_estimated_cost_usd is None
    assert pub_missing.summary.critic_telemetry_coverage is not None
    assert pub_missing.summary.critic_telemetry_coverage["warning_findings"] == {"observed": 0, "total": 2}
    (reports_dir / "tb-missing.json").write_text(pub_missing.model_dump_json(), encoding="utf-8")

    # 2) All true zero -> 0, coverage 2/2
    d2 = tmp_path / "job_zero"
    d2.mkdir()
    _write_lock(d2, ["t1", "t2"])
    rows_zero = [
        {
            **_base_row("t1", 0),
            "critic_mode": "active",
            "critic_run_state": "completed",
            "critic_handoff_triggered": False,
            "critic_blocking_findings": 0,
            "critic_warning_findings": 0,
            "critic_verified_warning_findings": 0,
            "critic_wall_seconds": 0.0,
            "critic_estimated_cost_usd": 0.0,
        },
        {
            **_base_row("t2", 1),
            "critic_mode": "active",
            "critic_run_state": "completed",
            "critic_handoff_triggered": False,
            "critic_blocking_findings": 0,
            "critic_warning_findings": 0,
            "critic_verified_warning_findings": 0,
            "critic_wall_seconds": 0.0,
            "critic_estimated_cost_usd": 0.0,
        },
    ]
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _p: rows_zero)
    pub_zero = build_publication(d2)
    assert pub_zero.summary.critic_blocking_findings == 0
    assert pub_zero.summary.critic_warning_findings == 0
    assert pub_zero.summary.critic_handoff_trials == 0
    assert pub_zero.summary.critic_total_estimated_cost_usd == 0.0
    assert pub_zero.summary.critic_telemetry_coverage is not None
    assert pub_zero.summary.critic_telemetry_coverage["warning_findings"] == {"observed": 2, "total": 2}

    # 3) Partial (0, missing, 2) -> subtotal 2, coverage 2/3
    d3 = tmp_path / "job_partial"
    d3.mkdir()
    _write_lock(d3, ["t1", "t2", "t3"])
    rows_partial = [
        {**_base_row("t1", 0), "critic_mode": "active", "critic_warning_findings": 0, "critic_estimated_cost_usd": 0.05},
        {**_base_row("t2", 1), "critic_mode": "active"},
        {**_base_row("t3", 2), "critic_mode": "active", "critic_warning_findings": 2, "critic_estimated_cost_usd": 0.10},
    ]
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _p: rows_partial)
    pub_partial = build_publication(d3)
    assert pub_partial.summary.critic_warning_findings == 2
    assert pub_partial.summary.critic_total_estimated_cost_usd == 0.15
    assert pub_partial.summary.critic_telemetry_coverage is not None
    assert pub_partial.summary.critic_telemetry_coverage["warning_findings"] == {"observed": 2, "total": 3}

    # 4) No Critic ordinary batch -> all Critic fields remain None & coverage omitted
    d4 = tmp_path / "job_no_critic"
    d4.mkdir()
    _write_lock(d4, ["t1"])
    rows_plain = [_base_row("t1", 0)]
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _p: rows_plain)
    pub_plain = build_publication(d4)
    assert pub_plain.summary.critic_telemetry_coverage is None
    assert pub_plain.summary.critic_warning_findings is None

    # 5) Missing lock -> planned_denominator_verifiable=False, lock_status='absent'
    d5 = tmp_path / "job_nolock"
    d5.mkdir()
    rows_nolock = [
        {**_base_row("t1", 0, lock_status="absent", planned=None), "critic_mode": "active", "critic_warning_findings": 1},
    ]
    monkeypatch.setattr(terminal_bench, "collect_harbor_job_reports", lambda _p: rows_nolock)
    pub_nolock = build_publication(d5)
    assert pub_nolock.summary.lock_status == "absent"
    assert pub_nolock.summary.planned_denominator_verifiable is False
    assert pub_nolock.summary.critic_warning_findings == 1
    assert pub_nolock.summary.critic_telemetry_coverage is not None
    assert pub_nolock.summary.critic_telemetry_coverage["warning_findings"] == {"observed": 1, "total": 1}

    # 6) Legacy archived JSON where old publisher coerced missing -> 0 & omitted coverage:
    # read projection MUST preserve file untouched on disk, recover verifiable per-trial metrics,
    # and leave unrecoverable coerced metrics without coverage (so UI marks '历史覆盖未知').
    legacy_payload = pub_partial.model_dump(mode="json")
    legacy_payload["summary"]["critic_telemetry_coverage"] = None
    legacy_payload["summary"]["critic_blocking_findings"] = 0  # coerced by legacy publisher
    for tr in legacy_payload["trials"]:
        tr["critic_blocking_findings"] = None
    legacy_path = reports_dir / "tb-legacy.json"
    raw_before = json.dumps(legacy_payload)
    legacy_path.write_text(raw_before, encoding="utf-8")

    library = PublishedExperiments(tmp_path / "report.json")
    detail = library.detail("tb-legacy")["report"]
    # Disk file never mutated by read projection
    assert legacy_path.read_text(encoding="utf-8") == raw_before
    # Verifiable warning_findings recovered from per-trial rows
    assert detail["summary"]["critic_warning_findings"] == 2
    assert detail["summary"]["critic_telemetry_coverage"]["warning_findings"] == {"observed": 2, "total": 3}
    # Legacy coerced blocking_findings=0 has 0 per-trial evidence -> coverage omitted ('历史覆盖未知')
    assert detail["summary"]["critic_blocking_findings"] == 0
    assert "blocking_findings" not in detail["summary"]["critic_telemetry_coverage"]


def test_p13_parent_review_wall_seconds_projection_mixed_zero_null_unreconciled_and_no_leaks(
    tmp_path: Path,
) -> None:
    """P1.3: Separate disjoint parent review wall seconds, legacy window, and admission duration;
    distinguish 0.0 vs None; never mix windows or leak raw commands/paths/report prose."""
    job = tmp_path / "p13-mixed-job"
    job.mkdir()
    tasks = [
        ("synth/v2-two-round", "t0"),
        ("synth/v2-zero-review", "t1"),
        ("synth/legacy-no-ledger", "t2"),
        ("synth/unreconciled", "t3"),
        ("synth/declined-r2-l4", "t4"),
    ]
    (job / "lock.json").write_text(
        json.dumps(
            {
                "created_at": "2026-12-20T10:00:00Z",
                "trials": [{"task": {"name": name}} for name, _ in tasks],
            }
        ),
        encoding="utf-8",
    )

    def _write_trial(
        folder: str,
        task_name: str,
        agent_report: dict[str, object],
    ) -> None:
        tdir = job / folder
        (tdir / "agent").mkdir(parents=True)
        (tdir / "result.json").write_text(
            json.dumps(
                {
                    "id": folder,
                    "task_name": task_name,
                    "verifier_result": {"rewards": {"reward": 1.0}},
                }
            ),
            encoding="utf-8",
        )
        base_report = {
            "session_id": f"sess_{folder}",
            "config_sha256": "a" * 64,
            "model": "deepseek-chat",
            "critic_enabled": True,
            "critic_mode": "active",
            "critic_budget_mode": "shared",
            "critic_run_state": "completed",
            "critic_verdicts": ["pass"],
            "critic_comparison_valid": True,
            "critic_wall_seconds": 50.0,
            "critic_estimated_cost_usd": 0.05,
            "outcome": {"run_status": "completed", "stop_reason": "model_finished", "duration_ms": 100000},
            **agent_report,
        }
        (tdir / "agent" / "trial-report.json").write_text(
            json.dumps(base_report), encoding="utf-8"
        )

    # 1) 2-round reconciled v2 trial: parent review = 12.5 + 7.5 = 20.0 (legacy window 140.0), admission = 0.6
    _write_trial(
        "t0",
        "synth/v2-two-round",
        {
            "critic_handoff_policy": "always_report",
            "critic_report_protocol_version": "always_report_v2",
            "critic_r2_attempted": True,
            "critic_r2_started": True,
            "critic_final_candidate_reviewed": True,
            "critic_final_candidate_change_classification": {
                "category": "identical",
                "changed_deliverable_paths": ["/secret/path/should_not_leak.py"],
            },
            "post_critic_parent_wall_seconds": 140.0,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "r1_admission_wall_seconds": 0.1,
                "r2_admission_wall_seconds": 0.5,
                "rounds": [
                    {"round": 1, "post_handoff_parent": {"wall_seconds": 12.5}},
                    {"round": 2, "post_handoff_parent": {"wall_seconds": 7.5}},
                ],
            },
        },
    )
    # 2) Valid zero parent review duration (0.0s, distinct from None!)
    _write_trial(
        "t1",
        "synth/v2-zero-review",
        {
            "critic_handoff_policy": "always_report",
            "critic_report_protocol_version": "always_report_v2",
            "post_critic_parent_wall_seconds": 0.0,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 0.0}}],
            },
        },
    )
    # 3) Legacy trial without round ledgers -> legacy_first_handoff_to_end (MUST NOT merge into disjoint sum!)
    _write_trial(
        "t2",
        "synth/legacy-no-ledger",
        {
            "critic_handoff_policy": "verified_warnings",
            "post_critic_parent_wall_seconds": 250.0,
        },
    )
    # 4) Unreconciled ledger -> review_wall_seconds MUST be None (excluded from disjoint sum!)
    _write_trial(
        "t3",
        "synth/unreconciled",
        {
            "critic_handoff_policy": "always_report",
            "post_critic_parent_wall_seconds": 90.0,
            "critic_round_ledgers": {
                "reconciliation_ok": False,
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 33.0}}],
            },
        },
    )
    # 5) L4 declined R2 with explicit declined_admissions boundary -> disjoint 15.0s, admission 4.0s!
    _write_trial(
        "t4",
        "synth/declined-r2-l4",
        {
            "critic_handoff_policy": "always_report",
            "critic_report_protocol_version": "always_report_v2",
            "critic_r2_attempted": True,
            "critic_r2_started": False,
            "post_critic_parent_wall_seconds": 19.0,
            "critic_round_ledgers": {
                "reconciliation_ok": True,
                "wall_seconds_reconciliation_ok": True,
                "r2_admission_wall_seconds": 4.0,
                "declined_admissions": [{"round": 2, "admission_wall_seconds": 4.0}],
                "rounds": [{"round": 1, "post_handoff_parent": {"wall_seconds": 15.0}}],
            },
        },
    )

    pub = build_publication(job)
    dumped = pub.model_dump(mode="json")
    raw_json = json.dumps(dumped, ensure_ascii=False)
    # Must NEVER leak raw paths or report prose into Web publication!
    assert "should_not_leak.py" not in raw_json

    summ = dumped["summary"]
    # Disjoint sum = 20.0 + 0.0 + 15.0 = 35.0 (covers 3/5; excludes legacy 250.0 & unreconciled 33.0!)
    assert summ["post_critic_parent_review_wall_seconds"] == 35.0
    assert summ["post_critic_parent_review_wall_seconds_basis"] == "mixed"
    assert summ["critic_telemetry_coverage"]["post_parent_review_wall_seconds"] == {
        "observed": 3,
        "total": 5,
    }
    # Legacy full window preserved untouched (140 + 0 + 250 + 90 + 19 = 499.0)!
    assert summ["post_critic_parent_wall_seconds"] == 499.0
    # Admission sum = 0.6 + 4.0 = 4.6!
    assert summ["critic_admission_wall_seconds"] == 4.6

    by_task = {t["task_name"]: t for t in dumped["trials"]}
    assert by_task["synth/v2-zero-review"]["post_critic_parent_review_wall_seconds"] == 0.0
    assert by_task["synth/legacy-no-ledger"]["post_critic_parent_review_wall_seconds"] is None
    assert by_task["synth/legacy-no-ledger"]["post_critic_parent_review_wall_seconds_basis"] == "legacy_first_handoff_to_end"
    assert by_task["synth/unreconciled"]["post_critic_parent_review_wall_seconds"] is None
    assert by_task["synth/unreconciled"]["post_critic_parent_review_wall_seconds_basis"] == "unreconciled"
    assert by_task["synth/v2-two-round"]["critic_final_candidate_change_category"] == "identical"
