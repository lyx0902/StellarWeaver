"""PostgreSQL integration tests for Web multi-model catalog, Gemini 4 runs, and follow-up inheritance."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import AssistantReply  # noqa: E402
from stellarweaver.providers.fake import FakeModel  # noqa: E402
from stellarweaver.web import db, execution  # noqa: E402
from stellarweaver.web.app import Principal, create_app  # noqa: E402
from stellarweaver.web.approval import VERIFY_ARGV  # noqa: E402
from stellarweaver.web.isolation import Isolation  # noqa: E402
from stellarweaver.web.models import GEMINI_OPENAI_BASE_URL  # noqa: E402
from stellarweaver.web.worker import _execute_claimed  # noqa: E402

pytestmark = pytest.mark.postgres


def _git(repo: Path, *args: str) -> None:
    git_bin = r"D:\Git\cmd\git.exe" if Path(r"D:\Git\cmd\git.exe").exists() else "git"
    subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)


def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")


@pytest.fixture
def multi_model_site(tmp_path: Path):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    engine = db.engine_for(dsn)
    root = (tmp_path / "project").resolve()
    _init_repo(root)
    token = uuid4().hex
    actor = Principal(uuid4(), (root,))
    workspace = next(iter(actor.workspace_map()))
    state = (tmp_path / "state").resolve()
    try:
        app = create_app(
            engine,
            {token: actor},
            state,
            provider="deepseek",
            enabled_providers={"deepseek", "gemini"},
            queued=True,
            enable_repair=True,
            isolated=True,
        )
        with TestClient(
            app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}
        ) as api:
            yield engine, str(actor.tenant), api, workspace, root, state
    finally:
        engine.dispose()


def test_fake_workbench_rejects_online_model_even_with_inline_keys(tmp_path: Path) -> None:
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    root = (tmp_path / "project").resolve()
    _init_repo(root)
    actor = Principal(uuid4(), (root,))
    token = uuid4().hex
    engine = db.engine_for(dsn)
    try:
        app = create_app(
            engine, {token: actor}, (tmp_path / "state").resolve(),
            provider="fake", api_keys={"gemini": "fixture", "deepseek": "fixture"}, queued=False,
        )
        with TestClient(
            app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}
        ) as api:
            catalog = api.get("/api/v1/workspaces").json()
            assert [item["id"] for item in catalog["models"]] == ["fake"]
            for provider, model in (("gemini", "gemini-4-neon"), ("deepseek", "deepseek-flash")):
                response = api.post(
                    "/api/v1/runs",
                    json={
                        "workspace_id": next(iter(actor.workspace_map())),
                        "prompt": "offline only",
                        "mode": "read-only",
                        "provider": provider,
                        "model": model,
                        "request_id": str(uuid4()),
                    },
                )
                assert response.status_code == 422
    finally:
        engine.dispose()


def test_web_model_catalog_submission_worker_execution_and_followup_inheritance(
    multi_model_site: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, tenant, api, workspace, root, state = multi_model_site
    monkeypatch.delenv("SW_WEB_CONTEXT_WINDOW_TOKENS", raising=False)

    # 1) /workspaces exposes DeepSeek Flash, Gemini 4 Neon, Gemini Helium with thinking tiers.
    ws_data = api.get("/api/v1/workspaces").json()
    assert ws_data["default_model"] == "deepseek-flash"
    by_id = {m["id"]: m for m in ws_data["models"]}
    assert set(by_id) == {"deepseek-flash", "gemini-4-neon", "gemini-helium"}
    assert all(m["available"] is True for m in ws_data["models"])
    assert [o["id"] for o in by_id["gemini-4-neon"]["thinking_options"]] == [
        "low",
        "medium",
        "high",
        "xhigh",
    ]
    assert [o["id"] for o in by_id["gemini-helium"]["thinking_options"]] == [
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
    ]

    # 2) Reject removed model & invalid thinking levels.
    bad_retired = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "test",
            "mode": "read-only",
            "provider": "gemini",
            "model": "gemini-4-hydrogen",
            "reasoning_effort": "high",
            "request_id": str(uuid4()),
        },
    )
    assert bad_retired.status_code == 422
    bad1 = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "test",
            "mode": "read-only",
            "provider": "gemini",
            "model": "gemini-4-neon",
            "reasoning_effort": "minimal",
            "request_id": str(uuid4()),
        },
    )
    assert bad1.status_code == 422
    bad2 = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "test",
            "mode": "read-only",
            "provider": "deepseek",
            "model": "deepseek-flash",
            "reasoning_effort": "minimal",
            "request_id": str(uuid4()),
        },
    )
    assert bad2.status_code == 422

    # 3) Capture exact ModelConfig & api_key constructed by Worker for Gemini 4 Neon & DeepSeek Flash!
    observed: list[tuple[Any, str]] = []

    def _fake_provider_ctor(cfg: Any, key: str) -> FakeModel:
        observed.append((cfg, key))
        m = FakeModel([AssistantReply(f"reply from {cfg.model} ({cfg.thinking}/{cfg.reasoning_effort})")])
        m.context_window_tokens = cfg.context_window_tokens
        return m

    monkeypatch.setattr(execution, "OpenAICompatibleChatProvider", _fake_provider_ctor)

    # Submit Turn 1 with Gemini Helium (minimal)
    req_id = str(uuid4())
    r1 = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "analyze app.py",
            "mode": "read-only",
            "provider": "gemini",
            "model": "gemini-helium",
            "reasoning_effort": "minimal",
            "request_id": req_id,
        },
    )
    assert r1.status_code == 202, r1.text
    ids1 = r1.json()
    run1_id = ids1["run_id"]
    sess_id = ids1["session_id"]

    # Same request_id with different model MUST conflict (409)
    conflict = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "analyze app.py",
            "mode": "read-only",
            "provider": "gemini",
            "model": "gemini-4-neon",
            "reasoning_effort": "high",
            "request_id": req_id,
        },
    )
    assert conflict.status_code == 409

    # Enqueue a follow-up BEFORE worker executes Turn 1 -> must inherit gemini-helium + minimal!
    fu = api.post(
        f"/api/v1/runs/{run1_id}/inputs",
        json={"kind": "follow_up", "content": "follow up on helium", "client_message_id": str(uuid4())},
    )
    assert fu.status_code == 202, fu.text

    iso = Isolation("unused", (tuple(VERIFY_ARGV),), "model-selection-fixture")
    keys = {"deepseek": "ds-secret-key", "gemini": "gm-secret-key"}

    def _run_next_job() -> dict[str, Any]:
        owner = str(uuid4())
        job = db.claim(engine, tenant, owner)
        assert job is not None
        _execute_claimed(
            engine,
            tenant,
            {workspace: root},
            state,
            "deepseek",
            keys["deepseek"],
            True,
            Event(),
            iso,
            owner,
            job,
            api_keys=keys,
        )
        return job

    _run_next_job()
    snap1 = api.get(f"/api/v1/runs/{run1_id}").json()
    assert snap1["status"] == "completed"
    assert snap1["provider"] == "gemini"
    assert snap1["model"] == "gemini-helium"
    assert snap1["reasoning_effort"] == "minimal"
    assert observed[0][0].provider == "gemini"
    assert observed[0][0].model == "gemini-helium"
    assert observed[0][0].base_url == GEMINI_OPENAI_BASE_URL
    assert observed[0][0].reasoning_effort == "minimal"
    assert observed[0][0].context_window_tokens == 200_000
    assert observed[0][1] == "gm-secret-key"

    # Follow-up child job should have inherited gemini / gemini-helium / minimal
    job_fu = _run_next_job()
    assert job_fu["provider"] == "gemini"
    assert job_fu["model"] == "gemini-helium"
    assert job_fu["reasoning_effort"] == "minimal"

    # Now switch SAME thread to DeepSeek Flash with thinking='off' (disabled)!
    r3 = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "session_id": sess_id,
            "continuation": "history",
            "prompt": "summarize with deepseek off",
            "mode": "read-only",
            "provider": "deepseek",
            "model": "deepseek-flash",
            "reasoning_effort": "off",
            "request_id": str(uuid4()),
        },
    )
    assert r3.status_code == 202, r3.text
    run3_id = r3.json()["run_id"]
    _run_next_job()
    snap3 = api.get(f"/api/v1/runs/{run3_id}").json()
    assert snap3["status"] == "completed"
    assert snap3["provider"] == "deepseek"
    assert snap3["model"] == "deepseek-flash"
    assert snap3["reasoning_effort"] == "off"
    assert observed[-1][0].provider == "deepseek"
    assert observed[-1][0].model == "deepseek-flash"
    assert observed[-1][0].thinking == "disabled"
    assert observed[-1][1] == "ds-secret-key"

    # Verify run.settings receipt recorded accurate model & disabled thinking
    with db.scoped(engine, tenant) as conn:
        events3 = [
            row["event"]
            for row in conn.execute(
                text("SELECT event FROM sw.events WHERE run_id=:run ORDER BY seq"), {"run": run3_id}
            ).mappings()
        ]
    settings_ev = next(e for e in events3 if e["type"] == "run.settings")
    assert settings_ev["payload"]["model"]["provider"] == "deepseek"
    assert settings_ev["payload"]["model"]["model"] == "deepseek-flash"
    assert settings_ev["payload"]["model"]["thinking"] == "disabled"
    assert settings_ev["payload"]["model"]["reasoning_effort"] is None

    # A retired job must fail without executing the provider or dispatching the follow-up.
    retired_ids, created = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "legacy hydrogen job",
        "gemini",
        "read-only",
        enqueue=True,
        isolated=True,
        model="gemini-4-hydrogen",
        reasoning_effort="high",
    )
    assert created is True
    run_id = retired_ids["run_id"]
    queued = api.post(
        f"/api/v1/runs/{run_id}/inputs",
        json={"kind": "follow_up", "content": "hold", "client_message_id": str(uuid4())},
    )
    assert queued.status_code == 202, queued.text
    count = len(observed)
    _run_next_job()
    assert len(observed) == count
    with db.scoped(engine, tenant) as conn:
        assert conn.execute(
            text("SELECT state FROM sw.run_inputs WHERE run_id=:id"), {"id": run_id}
        ).scalar_one() == "paused"
    retired_snap = api.get(f"/api/v1/runs/{retired_ids['run_id']}").json()
    assert retired_snap["status"] == "failed"
    assert retired_snap["model"] == "gemini-4-hydrogen"
    with db.scoped(engine, tenant) as conn:
        retired_events = [
            row["event"]
            for row in conn.execute(
                text("SELECT event FROM sw.events WHERE run_id=:run ORDER BY seq"),
                {"run": retired_ids["run_id"]},
            ).mappings()
        ]
    failed_ev = next(e for e in retired_events if e["type"] == "run.failed")
    assert failed_ev["payload"]["error_code"] == "MODEL_RETIRED"


@pytest.mark.parametrize("entry", ["fork", "continue", "feedback"])
def test_retired_source_requires_explicit_replacement(multi_model_site: Any, entry: str) -> None:
    engine, tenant, api, workspace, _, _ = multi_model_site
    ids, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "source", "gemini", "auto",
        enqueue=True, isolated=True, model="gemini-4-hydrogen", reasoning_effort="medium",
    )
    run = ids["run_id"]
    hunk = "a" * 64
    review = {"base": "fixture", "files": [
        {"path": "app.py", "hunks": [{"id": hunk, "diff": "@@ -1 +1 @@"}]}
    ]}
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("""
            UPDATE sw.runs SET status='completed',workspace_snapshot='{}'::jsonb,
                report=CAST(:report AS jsonb) WHERE id=:id
        """), {"id": run, "report": json.dumps({"review": review})})
        conn.execute(text("UPDATE sw.run_jobs SET state='done' WHERE run_id=:id"), {"id": run})
    url = "/api/v1/runs"
    body: dict[str, Any] = {"request_id": str(uuid4())}
    if entry == "feedback":
        url += f"/{run}/review/feedback"
        body.update(path="app.py", hunk=hunk, text="fix the selected hunk")
    else:
        body.update(workspace_id=workspace, prompt="try again")
        if entry == "fork":
            body.update(fork_from_run_id=run)
        else:
            body.update(session_id=ids["session_id"])
    for invalid in ({}, {"provider": "deepseek"}, {"model": "gemini-4-hydrogen"},
                    {"model": "gemini-4-neon", "reasoning_effort": "minimal"}):
        response = api.post(url, json={**body, **invalid})
        assert response.status_code == 422, response.text
    body.update(provider="gemini", model="gemini-helium", reasoning_effort="minimal")
    response = api.post(url, json=body)
    assert response.status_code == 202, response.text
    child = response.json()["run_id"]
    assert api.post(url, json=body).json()["run_id"] == child
    snap = api.get(f"/api/v1/runs/{child}").json()
    assert (snap["model"], snap["reasoning_effort"]) == ("gemini-helium", "minimal")
    assert (snap["session_id"] == ids["session_id"]) == (entry != "fork")
    if entry == "feedback":
        assert hunk in snap["prompt"] and "fix the selected hunk" in snap["prompt"]
    assert api.get(f"/api/v1/runs/{run}").json()["model"] == "gemini-4-hydrogen"
