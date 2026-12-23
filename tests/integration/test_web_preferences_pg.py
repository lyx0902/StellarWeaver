"""Member-scoped Web settings and submit/claim boundary, using an isolated test database."""

import base64
import os
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402

from stellarweaver.web import db  # noqa: E402
from stellarweaver.web import preferences as prefs
from stellarweaver.web.app import Principal, create_app  # noqa: E402
from stellarweaver.web.identity import Member  # noqa: E402


def test_member_preferences_and_job_versions(tmp_path, monkeypatch):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated test database")
    monkeypatch.setenv("SW_WEB_PREFERENCES_KEY", base64.b64encode(os.urandom(32)).decode())
    engine = db.engine_for(dsn)
    tenant = uuid4()
    project = tmp_path / "project"
    project.mkdir()
    actors = {
        uuid4().hex: Principal(
            tenant,
            (project,),
            member=Member(
                id=uuid4(), tenant=tenant, role=role, name="Tester", workspace_indexes=(0,)
            ),
        )
        for role in ("admin", "member", "viewer")
    }
    token, other, viewer = actors
    member = actors[token].member_id
    app = create_app(
        engine,
        actors,
        tmp_path / "state",
        provider="deepseek",
        enabled_providers={"deepseek"},
        queued=True,
        isolated=True,
        enable_repair=True,
    )
    url = "/api/v1/settings"
    keys = url + "/keys/gemini"
    secret = "fixture-secret-abcdefgh"

    def auth(t):
        return {"Authorization": "Bearer " + t}

    with TestClient(app, base_url="http://127.0.0.1", headers=auth(token)) as api:
        assert api.get(url, headers=auth(viewer)).status_code == 403
        assert api.get(url).json()["revision"] == 0
        body = {"revision": 0, "action": "replace", "secret": secret}
        invalid = api.post(keys, json={**body, "bogus": secret})
        assert invalid.status_code == 422 and secret not in invalid.text
        saved = api.post(keys, json=body)
        assert saved.status_code == 200 and secret not in saved.text
        assert saved.json()["keys"]["gemini"]["suffix"] == "efgh"
        assert api.get(url, headers=auth(other)).json()["revision"] == 0
        assert not api.get(url, headers=auth(other)).json()["keys"]["gemini"]["personal"]
        assert api.post(keys, json=body).status_code == 409
        assert (
            api.post(keys, json={"revision": 1, "action": "test"}).json()["probe"]["status"]
            == "pending"
        )
        monkeypatch.setattr(
            prefs, "probe_status", lambda s, k: "ok" if k == secret and s == "gemini" else "auth"
        )
        prefs.process_probes(engine, (str(tenant),), {})
        assert api.get(url).json()["probe"]["status"] == "ok"
        data = {
            "revision": 1,
            "preferences": {
                "profile": "enhanced",
                "model": "gemini-helium",
                "efforts": {"gemini-helium": "minimal"},
                "auto_title": False,
            },
        }
        assert api.put(url, json=data).json()["revision"] == 2
        assert api.get("/api/v1/workspaces").json()["default_model"] == "gemini-helium"
        run = api.post(
            "/api/v1/runs",
            json={
                "prompt": "inspect",
                "request_id": str(uuid4()),
                "mode": "read-only",
                "workspace_id": next(iter(actors[token].workspace_map())),
            },
        )
        assert run.is_success, run.text
        assert api.put(url, json={"revision": 2, "preferences": {"profile": "standard"}}).is_success
        job = db.claim(engine, str(tenant), str(uuid4()))
        snap = job["web_snapshot"]
        assert job["model"] == "gemini-helium" and job["reasoning_effort"] == "minimal"
        assert (
            snap["revision"] == 2
            and snap["profile"] == "enhanced"
            and snap["harness"]["task_evidence"]
        )
        assert secret not in str(snap) and not snap["auto_title"]
        row = prefs.read(engine, str(tenant), member)
        assert secret not in str(row)
        args = (snap["key_versions"], str(tenant), member, "gemini", "shared")
        assert prefs.credential(row["web_secrets"], *args) == secret
        assert api.post(keys, json={"revision": 3, "action": "remove"}).is_success
        with pytest.raises(ValueError):
            prefs.credential(prefs.read(engine, str(tenant), member)["web_secrets"], *args)
        assert api.get(url + "/system/activity", headers=auth(other)).status_code == 403
        workspace = next(iter(actors[token].workspace_map()))
        scope = url + "?workspace=" + str(workspace)
        assert api.put(scope, json={"revision": 4, "preferences": {"mode": "repair"}}).is_success
        assert api.put(scope, json={"revision": 5, "preferences": {"mode": "auto"}}).is_success
        assert api.put(
            url, json={"revision": 6, "preferences": {"profile": "enhanced", "mode": "repair"}}
        ).is_success
        record = api.get(scope).json()["history"][0]
        assert record["schema_version"] == 2 and record["before_overrides"]["mode"] == "repair"
        assert "_direct_revision" not in str(record)
        restore = record["previews"]["inherit"]
        saved = api.put(
            scope,
            json={"revision": 7, "preferences": restore["preferences"], "pins": restore["pins"]},
        )
        assert saved.is_success and "mode" in saved.json()["project_fields"], saved.text
        assert api.put(url, json={"revision": 8, "preferences": {"mode": "read-only"}}).is_success
        assert api.get(scope).json()["preferences"]["mode"] == "repair"
    engine.dispose()
