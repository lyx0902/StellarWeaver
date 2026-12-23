import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")

from stellarweaver.config import AppConfig, HarnessConfig, ModelConfig  # noqa: E402
from stellarweaver.domain import ToolResult  # noqa: E402
from stellarweaver.web.delivery import Delivery, attach_candidate_proof  # noqa: E402
from stellarweaver.web.isolation import Isolation  # noqa: E402
from stellarweaver.web.remote_runner import RemoteRunner  # noqa: E402
from stellarweaver.web.run_export import _event  # noqa: E402
from stellarweaver.web.run_receipt import build_run_receipt, run_settings  # noqa: E402


def test_workbench_settings_fingerprint_excludes_private_transport(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SW_WEB_BUILD_REVISION", "123456abcdef")
    runner = RemoteRunner(
        root=tmp_path,
        isolation=Isolation("my-private-registry/image@sha256:" + "a" * 64, (("pytest",),), "web"),
        endpoint="http://private-executor.local",
        token="private-broker-token",
    )
    config = AppConfig(
        model=ModelConfig(provider="deepseek", base_url="https://id:credential@example.invalid"),
        harness=HarnessConfig(budget_guidance=True, protect_fresh_tool_output=True),
    )
    arguments = {
        "purpose": "agent",
        "continuation": "history",
        "approval_ttl": 30.0,
        "metered": True,
    }
    settings = run_settings(config, runner, **arguments)
    assert settings == run_settings(config, runner, **arguments)
    assert settings["config_sha256"] != run_settings(config, None, **arguments)["config_sha256"]
    assert settings["revision"] == "123456abcdef"
    assert settings["config_provenance"]["sources"] == ["service_environment", "database_run_settings"]
    assert settings["config_provenance"]["workspace_toml_loaded"] is False
    assert settings["budget"]["member_token_quota"] == "weekly"
    assert settings["budget"]["cumulative_run_limits"] is False
    assert settings["budget"]["guidance"] == "inactive_without_run_limits"
    assert settings["harness"]["protect_fresh_tool_output"] is True
    assert settings["verification"]["image_sha256"] == "a" * 64
    changed_commands = replace(
        runner, isolation=replace(runner.isolation, commands=(("pytest", "-x"),))
    )
    assert (
        settings["config_sha256"]
        != run_settings(config, changed_commands, **arguments)["config_sha256"]
    )
    body = json.dumps(settings)
    for private in (
        "private-executor",
        "private-broker-token",
        "-registry",
        "credential",
        str(tmp_path),
    ):
        assert private not in body


def test_receipt_and_export_share_projected_evidence():
    pytest.importorskip("fastapi")
    from stellarweaver.web.app import public_event

    events = [
        {"type": "run.settings", "payload": {"schema": "settings", "config_sha256": "sha"}},
        {"type": "model.started", "payload": {"request_index": 1, "input_tokens": 999}},
        {
            "type": "model.completed",
            "payload": {
                "request_index": 1,
                "input_tokens": 35,
                "input_estimated": False,
                "output_tokens": 6,
                "output_estimated": True,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 35,
                "usage": {"hidden": "never emitted"},
            },
        },
        {"type": "model.started", "payload": {"request_index": 2}},
        {
            "type": "model.failed",
            "payload": {
                "request_index": 2,
                "input_tokens": 41,
                "input_estimated": True,
                "output_tokens": 2,
                "output_estimated": True,
                "message": "provider details",
            },
        },
        {"type": "model.retry_scheduled", "payload": {"after_request_index": 2}},
        {"type": "model.started", "payload": {"request_index": 3}},
        {"type": "context.compacted", "payload": {}},
        {
            "type": "cache.prefix_diverged",
            "payload": {"first_diff_offset_chars": 42, "prev_sha256": "private"},
        },
    ]
    outcome = {"run_status": "cancelled", "final_text": "do not include in receipt"}
    receipt = build_run_receipt(events, outcome)
    assert receipt is not None and receipt["result"] == {"run_status": "cancelled"}
    assert receipt["activity"] == {
        "model_requests": 3,
        "model_failures": 1,
        "retries_scheduled": 1,
        "output_continuations": 0,
        "context_compactions": 1,
        "context_retries": 0,
        "cache_prefix_divergences": 1,
        "cache_tail_refreshes": 0,
        "cache_unexpected_divergences": 1,
    }
    assert receipt["usage"]["input"] == {
        "reported_tokens": 35,
        "reported_requests": 1,
        "estimated_tokens": 41,
        "estimated_requests": 1,
        "unknown_requests": 1,
    }
    assert receipt["usage"]["output"]["estimated_tokens"] == 8
    assert receipt["usage"]["cache_hit"]["reported_requests"] == 1
    assert receipt["usage"]["cache_hit"]["reported_tokens"] == 0
    receipt_event = {"type": "run.receipt", "payload": receipt}
    assert _event(receipt_event)["payload"] == public_event(receipt_event)["payload"] == receipt
    assert _event(events[2])["payload"]["prompt_cache_miss_tokens"] == 35
    assert "usage" not in _event(events[2])["payload"]
    assert "message" not in _event(events[4])["payload"]
    assert _event(events[-1])["payload"] == {"first_diff_offset_chars": 42}

    verification = {
        "type": "verification.completed",
        "payload": {
            "operation_id": "opaque-operation",
            "output_archive": {"stderr": "retained-output"},
        },
    }
    assert public_event(verification)["payload"] == {
        "operation_id": "opaque-operation",
        "archive_streams": ["stderr"],
    }


def test_delivery_candidate_proof_tracks_complete_failed_and_stale_checks(tmp_path: Path):
    path = tmp_path / "calc.py"
    path.write_text("x = 1\n", encoding="utf-8")
    delivery = Delivery(tmp_path, tmp_path / "state")
    delivery.begin()
    outcome = {"run_status": "completed"}

    def report():
        return delivery.report("id", outcome)

    def check(identifier: str, exit_code: int):
        delivery.started({"tool": "run_command", "operation_id": identifier, "argv": ["pytest"]})
        delivery.result(
            ToolResult(
                identifier,
                identifier,
                "run_command",
                "ok" if exit_code == 0 else "error",
                "",
                {
                    "exit_code": exit_code,
                    "stderr": "Ran 1 test in 0.1s\n",
                    "argv": ["pytest"],
                },
            )
        )

    assert report()["proof"]["reason"] == "no_check_run"
    delivery.started({"tool": "run_command", "operation_id": "pending", "argv": ["pytest"]})
    assert report()["proof"]["state"] == "unconfirmed"
    check("pending", 1)
    assert report()["proof"]["reason"] == "candidate_failed_check"
    check("confirmed", 0)
    assert report()["proof"]["reason"] == "candidate_verified"

    proof_report = report()
    proof_report["review"] = {
        "base": "1",
        "files": [
            {"header": "header A\n", "hunks": [{"diff": "a\n"}]},
            {"header": "header B\n", "hunks": [{"diff": "b\n"}]},
        ],
    }
    attach_candidate_proof(proof_report, delivery)
    assert (
        proof_report["proof"]["patch_sha256"]
        == hashlib.sha256(b"header A\na\nheader B\nb\n").hexdigest()
    )

    path.write_text("x = 2\n", encoding="utf-8")
    attach_candidate_proof(proof_report, delivery)
    assert proof_report["verification"] == "stale"
    assert proof_report["proof"]["snapshot_sha256"] is None
    assert report()["proof"]["reason"] == "candidate_snapshot_changed"
