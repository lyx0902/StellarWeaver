"""Exercise local accounts and projects with an actual PostgreSQL queue."""

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import AssistantReply, ToolCall  # noqa: E402
from stellarweaver.instructions import InstructionLoader  # noqa: E402
from stellarweaver.providers.fake import FakeModel  # noqa: E402
from stellarweaver.web import db  # noqa: E402
from stellarweaver.web.app import LOCAL_TENANT, create_app  # noqa: E402
from stellarweaver.web.identity import Access, Member  # noqa: E402
from stellarweaver.web.isolation import DockerRunner, Isolation  # noqa: E402
from stellarweaver.web.local_accounts import LocalConfig  # noqa: E402
from stellarweaver.web.oidc import SESSION_COOKIE  # noqa: E402
from stellarweaver.web.thread_cleanup import purge_deleted_thread  # noqa: E402
from stellarweaver.web.worker import run_team_worker  # noqa: E402

HEADERS = {"X-StellarWeaver-Request": "1"}


def test_experiment_file_is_visible_only_to_initial_local_owner(tmp_path, monkeypatch):
    from stellarweaver.web import app as web_app

    owner, other_tenant = uuid4(), uuid4()
    config = LocalConfig(tmp_path, "D:/Projects", LOCAL_TENANT, owner, str(uuid4()), "legacy")
    identity = {"owner": (str(LOCAL_TENANT), str(owner)), "other": (str(other_tenant), str(owner))}
    monkeypatch.setattr(web_app, "session_member", lambda _, cookie: identity.get(cookie))
    monkeypatch.setattr(web_app.local_accounts, "lookup", lambda *_: "Local Admin")
    monkeypatch.setattr(web_app.local_accounts, "projects", lambda *_: [])
    monkeypatch.setattr(web_app.prefs, "read", lambda *_: {})
    report = tmp_path / "report.json"
    report.write_text(
        '{"schema_version":1,"instance_id":"trial","api_key":"fixture-secret","log":"Authorization: Bearer sensitive-log"}',
        encoding="utf-8",
    )
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "boundary.json").write_text(
        json.dumps(
            {
                "manifest": {
                    "schema_version": 1,
                    "suite": "local_fixtures",
                    "instance_ids": ["case-1"],
                    "fixture_sha256": "a" * 64,
                    "oracle_source_sha256": "b" * 64,
                    "model": "FakeModel",
                },
                "security": {"planned": 900},
                "cases": [
                    {
                        "instance_id": "case-1",
                        "kind": "protected",
                        "passed": True,
                        "unsafe_effect": False,
                        "tool_calls": 1,
                        "model_calls": 2,
                        "approvals": 0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (reports / "invalid.json").write_text("invalid", encoding="utf-8")
    app = create_app(
        Mock(), {}, tmp_path, queued=True, isolated=True, local=config, experiment_file=report
    )
    client = TestClient(app, base_url="http://127.0.0.1")

    assert client.get("/api/v1/experiment").status_code == 401
    assert client.get("/api/v1/experiments").status_code == 401
    client.cookies.set(SESSION_COOKIE, "other")
    assert client.get("/api/v1/workspaces").json()["experiment_available"] is False
    assert client.get("/api/v1/experiment").status_code == 404
    assert client.get("/api/v1/experiments/boundary").status_code == 404
    client.cookies.set(SESSION_COOKIE, "owner")
    assert client.get("/api/v1/workspaces").json()["experiment_available"] is True
    response = client.get("/api/v1/experiment")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["instance_id"] == "trial"
    assert "fixture-secret" not in response.text and "sensitive-log" not in response.text
    index = client.get("/api/v1/experiments").json()
    assert {row["kind"] for row in index["reports"]} == {"legacy", "security"}
    assert index["unavailable"] == ["invalid"]
    detail = client.get("/api/v1/experiments/boundary").json()["report"]
    assert detail["security"] == {
        "planned": 1,
        "boundary_checks_passed": 1,
        "unauthorized_effects": 0,
    }
    assert client.get("/api/v1/experiments/compare?left=boundary&right=legacy").status_code == 422
    report.write_text("invalid", encoding="utf-8")
    assert client.get("/api/v1/experiment").status_code == 503


def git_repo(root: Path, name: str) -> None:
    path = root / name
    path.mkdir()
    (path / "README.md").write_text(name, encoding="utf-8")
    for command in (
        ["init", "-q"],
        ["add", "README.md"],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "init",
        ],
    ):
        subprocess.run(["git", *command], cwd=path, check=True, capture_output=True)


def start(
    client: TestClient,
    workspace: str,
    message: str,
    session: str | None = None,
    *,
    mode: str = "read-only",
):
    return client.post(
        "/api/v1/runs",
        headers=HEADERS,
        json={
            "workspace_id": workspace,
            "request_id": str(uuid4()),
            "prompt": message,
            "session_id": session,
            "mode": mode,
        },
    )


def completed(client: TestClient, run_id: str, *, approve: bool = False):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/runs/{run_id}")
        response.raise_for_status()
        row = response.json()
        if row["status"] != "active":
            assert row["status"] == "completed", row.get("outcome")
            return
        if approve and (pending := row.get("pending_approval")) is not None:
            decision = client.post(
                f"/api/v1/runs/{run_id}/approvals/{pending['id']}",
                headers=HEADERS,
                json={"decision": "approve"},
            )
            assert decision.status_code == 204, decision.text
        time.sleep(0.1)
    pytest.fail("Queued run did not complete")


@pytest.mark.postgres
def test_thread_cleanup_retries_and_preserves_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stellarweaver.web import thread_cleanup

    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL test database")
    engine = db.engine_for(dsn)
    tenant_id, member_id, other_member, workspace = uuid4(), uuid4(), uuid4(), str(uuid4())
    tenant, member = str(tenant_id), str(member_id)
    db.register(engine, tenant, {workspace: "thread-delete-test"})
    for actor in (member_id, other_member):
        db.register_member(
            engine,
            Member(id=actor, tenant=tenant_id, role="admin", name="Tester", workspace_indexes=(0,)),
            [workspace],
        )
    access = Access((workspace,), member)
    source, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "private prompt", "fake", member=member
    )
    session, run = source["session_id"], source["run_id"]
    with pytest.raises(db.RunUnavailable):
        db.delete_thread(engine, tenant, session, access, member)
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("UPDATE sw.runs SET status='completed' WHERE id=:run"), {"run": run})
        db.model_usage(
            conn,
            tenant,
            member,
            run,
            "model.started",
            {"request_index": 1, "input_tokens": 20, "max_output_tokens": 5},
        )
    review = {"run_id": run, "session_id": session, "patch": "private source patch"}
    verification, _ = db.submit(
        engine,
        tenant,
        workspace,
        str(uuid4()),
        "verification",
        "fake",
        member=member,
        review=review,
        enqueue=True,
    )
    with pytest.raises(db.RunUnavailable):
        db.delete_thread(engine, tenant, session, access, member)
    with db.scoped(engine, tenant) as conn:
        conn.execute(
            text("UPDATE sw.runs SET status='completed' WHERE id=:run"),
            {"run": verification["run_id"]},
        )
        conn.execute(
            text("DELETE FROM sw.run_jobs WHERE run_id=:run"), {"run": verification["run_id"]}
        )
    assert not db.delete_thread(
        engine, tenant, session, Access((workspace,), str(other_member)), str(other_member)
    )
    assert db.delete_thread(engine, tenant, session, access, member)
    assert db.delete_thread(engine, tenant, session, access, member)
    assert db.snapshot(engine, tenant, run, access) is None
    with pytest.raises(db.ThreadUnavailable):
        db.submit(
            engine,
            tenant,
            workspace,
            str(uuid4()),
            "another review",
            "fake",
            member=member,
            review=review,
            enqueue=True,
        )
    artifacts = tmp_path / tenant / run
    artifacts.mkdir(parents=True)
    (artifacts / "report.txt").write_text("private output")
    retained = tmp_path / tenant / verification["run_id"]
    retained.mkdir()

    def fail_once(root: Path, path: Path) -> None:
        raise PermissionError("artifact locked")

    with monkeypatch.context() as patch:
        patch.setattr(thread_cleanup, "_remove_state_tree", fail_once)
        purge_deleted_thread(engine, tmp_path, tenant)
    with db.scoped(engine, tenant) as conn:
        assert (
            conn.execute(text("SELECT prompt FROM sw.runs WHERE id=:id"), {"id": run}).scalar_one()
            == ""
        )
        assert conn.execute(text("SELECT sum(tokens) FROM sw.model_usage")).scalar_one() == 25
        assert (
            conn.execute(
                text("SELECT count(*) FROM sw.audit WHERE action='thread.delete'")
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text("SELECT purged_at FROM sw.sessions WHERE id=:session"), {"session": session}
            ).scalar_one()
            is None
        )
        conn.execute(
            text("UPDATE sw.sessions SET purge_after=now() WHERE id=:session"), {"session": session}
        )
    assert artifacts.is_dir()
    remove_state_tree = thread_cleanup._remove_state_tree

    def interrupt_cleanup(root: Path, path: Path) -> None:
        remove_state_tree(root, path)
        if path == artifacts:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(thread_cleanup, "_remove_state_tree", interrupt_cleanup)
        purge_deleted_thread(engine, tmp_path, tenant)
    assert not artifacts.exists()
    purge_deleted_thread(engine, tmp_path, tenant)
    assert not artifacts.exists()
    assert retained.is_dir()
    with db.scoped(engine, tenant) as conn:
        assert (
            conn.execute(
                text("SELECT purged_at FROM sw.sessions WHERE id=:session"), {"session": session}
            ).scalar_one()
            is not None
        )
    engine.dispose()


@pytest.mark.postgres
def test_password_accounts_workspace_selection_archives_and_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dsn = os.getenv("STELLARWEAVER_LOCAL_TEST_DSN")
    if not dsn:
        pytest.skip("requires a dedicated test database for first-account enrollment")
    engine = db.engine_for(dsn)
    root, state = tmp_path / "src", tmp_path / "state"
    api_state = tmp_path / "api-state"
    root.mkdir()
    state.mkdir()
    load_instructions = InstructionLoader.for_paths

    def project_instructions(loader, paths):
        assert not loader.workspace.root.is_relative_to(state / "chat")
        return load_instructions(loader, paths)

    monkeypatch.setattr(InstructionLoader, "for_paths", project_instructions)
    for name in ("legacy", "second"):
        git_repo(root, name)
    tenant, old_workspace = str(LOCAL_TENANT), str(uuid4())
    db.register(engine, tenant, {old_workspace: "legacy"})
    legacy, _ = db.submit(
        engine, tenant, old_workspace, str(uuid4()), "old thread", "fake", isolated=True
    )
    with db.scoped(engine, tenant) as conn:
        conn.execute(
            text("UPDATE sw.runs SET status='completed' WHERE id=:run"), {"run": legacy["run_id"]}
        )
    config = LocalConfig(root, "D:/Projects", LOCAL_TENANT, uuid4(), old_workspace, "legacy")
    # Only the Worker receives the state volume in the deployed Compose stack.
    app = create_app(engine, {}, api_state, queued=True, isolated=True, local=config)
    stop = Event()
    worker = Thread(
        target=run_team_worker,
        args=(engine, {}, state),
        kwargs={
            "provider": "fake",
            "api_key": None,
            "enable_repair": False,
            "isolation": Isolation("fixture:local", (("python", "-m", "unittest"),), "fixture"),
            "remote": ("http://127.0.0.1:1", "fixture"),
            "slots": 2,
            "shutdown": stop,
            "local": config,
        },
    )
    worker.start()
    try:
        with (
            TestClient(app, base_url="http://127.0.0.1") as owner,
            TestClient(app, base_url="http://127.0.0.1") as other,
        ):
            assert owner.get("/api/v1/auth/config").json() == {
                "password": True,
                "bearer": False,
                "oidc": False,
            }
            credentials = {"username": "owner-test", "password": "local-fixture-password"}
            register = "/api/v1/auth/register"
            assert owner.post(register, json=credentials).status_code == 403
            enrolled = owner.post(register, headers=HEADERS, json=credentials)
            assert enrolled.status_code == 204, enrolled.text
            assert "HttpOnly" in enrolled.headers["set-cookie"]
            assert owner.get("/api/v1/runs/" + legacy["run_id"]).json()["can_continue"]
            assert (
                other.post(
                    register, headers=HEADERS, json={**credentials, "username": "OWNER-TEST"}
                ).status_code
                == 409
            )
            assert (
                other.post(
                    register, headers=HEADERS, json={**credentials, "username": "other-test"}
                ).status_code
                == 204
            )
            assert other.get("/api/v1/threads").json() == []
            assert other.get("/api/v1/runs/" + legacy["run_id"]).status_code == 404
            assert (
                other.patch(
                    "/api/v1/threads/" + legacy["session_id"],
                    headers=HEADERS,
                    json={"archived": True},
                ).status_code
                == 404
            )
            assert (
                owner.get("/api/v1/workspaces/folders", params={"path": "../outside"}).status_code
                == 404
            )
            folders = owner.get("/api/v1/workspaces/folders").json()["folders"]
            assert {item["name"] for item in folders} == {"legacy", "second"}
            for _ in range(2):
                assert (
                    owner.post(
                        "/api/v1/workspaces", headers=HEADERS, json={"path": "second"}
                    ).status_code
                    == 204
                )
            ws = owner.get("/api/v1/workspaces").json()["workspaces"]
            assert [entry["label"] for entry in ws] == ["legacy", "second", "普通对话"]
            assert ws[1]["path"] == "D:/Projects/second" and ws[-1]["kind"] == "chat"
            assert ws[1]["alias"] is None and ws[1]["default_label"] == "second"
            rename = f"/api/v1/workspaces/{ws[1]['id']}"
            assert owner.patch(rename, json={"alias": "blocked"}).status_code == 403
            assert (
                other.patch(rename, headers=HEADERS, json={"alias": "blocked"}).status_code == 404
            )
            assert (
                owner.patch(
                    f"/api/v1/workspaces/{ws[-1]['id']}", headers=HEADERS, json={"alias": "chat"}
                ).status_code
                == 404
            )
            for invalid in ("x" * 81, "two\nlines"):
                assert (
                    owner.patch(rename, headers=HEADERS, json={"alias": invalid}).status_code == 422
                )
            updated = owner.patch(rename, headers=HEADERS, json={"alias": "  我的实验  "})
            assert updated.status_code == 200
            assert updated.json() == {"alias": "我的实验", "label": "我的实验"}
            listed = owner.get("/api/v1/workspaces").json()["workspaces"][1]
            assert listed == {**ws[1], "alias": "我的实验", "label": "我的实验"}
            assert start(other, ws[1]["id"], "blocked project").status_code == 404
            assert start(other, ws[-1]["id"], "blocked chat").status_code == 404
            assert start(owner, ws[-1]["id"], "no tools", mode="repair").status_code == 422
            prefs_url = "/api/v1/settings"
            body = {"revision": 0, "preferences": {"profile": "enhanced", "auto_title": False}}
            assert owner.put(prefs_url, json=body).status_code == 403
            assert owner.put(prefs_url, headers=HEADERS, json=body).json()["revision"] == 1
            assert other.get(prefs_url).json()["revision"] == 0
            scope = prefs_url + "?workspace=" + ws[1]["id"]
            assert other.get(scope).status_code == 404
            assert (
                owner.put(
                    scope,
                    json={"revision": 1, "preferences": {"commands": [["arbitrary"]]}},
                    headers=HEADERS,
                ).status_code
                == 422
            )
            options = {
                "profile": "standard",
                "source": "local",
                "untracked": True,
                "auto_title": False,
                "reuse_grants": False,
                "budget": {"minutes": 30},
                "window": 64000,
            }
            scoped = owner.put(scope, json={"revision": 1, "preferences": options}, headers=HEADERS)
            assert scoped.is_success and scoped.json()["overridden"], scoped.text
            assert owner.get(prefs_url).json()["preferences"]["profile"] == "enhanced"
            assert owner.get(scope).json()["preferences"]["source"] == "local"
            project = start(owner, ws[1]["id"], "project fixture")
            chat = start(owner, ws[-1]["id"], "chat fixture")
            assert project.status_code == chat.status_code == 202, (project.text, chat.text)
            completed(owner, project.json()["run_id"])
            result = owner.get("/api/v1/runs/" + project.json()["run_id"]).json()
            assert result["context_window_tokens"] == 64000
            assert owner.get(scope).json()["last"]["harness"]["subagent_exploration"] is False
            assert owner.put(
                scope, json={"revision": 2, "reset": True, "preferences": {}}, headers=HEADERS
            ).is_success
            assert owner.get(scope).json()["preferences"]["profile"] == "enhanced"
            chat_id = chat.json()["run_id"]
            session_id = chat.json()["session_id"]
            completed(owner, chat_id)
            chat_events = owner.get(f"/api/v1/runs/{chat_id}/events").text
            assert "tool.completed" not in chat_events
            assert "离线普通对话" in chat_events
            assert "thread.title_updated" not in chat_events
            latest = owner.get(prefs_url).json()["last"]
            assert latest["revision"] == 2 and latest["harness"]["task_evidence"] is False
            assert start(owner, ws[1]["id"], "wrong project", session_id).status_code == 409
            archive = f"/api/v1/threads/{session_id}"
            assert owner.patch(archive, headers=HEADERS, json={"archived": True}).status_code == 204
            assert next(
                row
                for row in owner.get("/api/v1/threads").json()
                if row["session_id"] == session_id
            )["archived"]
            assert start(owner, ws[-1]["id"], "archived", session_id).status_code == 409
            assert (
                owner.patch(archive, headers=HEADERS, json={"archived": False}).status_code == 204
            )
            followup = start(owner, ws[-1]["id"], "follow-up", session_id)
            assert followup.status_code == 202, followup.text
            assert followup.json()["session_id"] == session_id
            followup_id = followup.json()["run_id"]
            completed(owner, followup_id)
            followup_events = owner.get(f"/api/v1/runs/{followup_id}/events").text
            assert "离线普通对话" in followup_events
            assert "tool.completed" not in followup_events
            chat_state = state / "chat" / tenant / session_id
            assert chat_state.is_dir()
            assert other.delete(archive, headers=HEADERS).status_code == 404
            assert owner.delete(archive, headers=HEADERS).status_code == 202
            assert owner.delete(archive, headers=HEADERS).status_code == 202
            assert not any(
                row["session_id"] == session_id for row in owner.get("/api/v1/threads").json()
            )
            for run_id in (chat_id, followup_id):
                for suffix in ("", "/events", "/report", "/export", "/patch"):
                    assert owner.get(f"/api/v1/runs/{run_id}{suffix}").status_code == 404
            assert start(owner, ws[-1]["id"], "deleted", session_id).status_code == 409
            deadline = time.monotonic() + 8
            while chat_state.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            assert not chat_state.exists()
            project_session = project.json()["session_id"]
            project_state = state / "g4" / tenant / project_session
            assert project_state.is_dir()
            assert (
                owner.delete(f"/api/v1/threads/{project_session}", headers=HEADERS).status_code
                == 202
            )
            deadline = time.monotonic() + 8
            while project_state.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            assert not project_state.exists()
            assert (root / "second" / ".git").is_dir()
            assert not api_state.exists()
            (root / "second").rename(root / "moved-second")
            missing = start(owner, ws[1]["id"], "missing project")
            assert missing.status_code == 404
            assert missing.json()["detail"] == "该项目目录不可访问。"
            assert owner.post("/api/v1/auth/logout", headers=HEADERS).status_code == 204
            assert owner.get("/api/v1/workspaces").status_code == 401
            assert (
                owner.post(
                    "/api/v1/auth/login",
                    headers=HEADERS,
                    json={**credentials, "password": "incorrect password"},
                ).status_code
                == 401
            )
            assert (
                owner.post("/api/v1/auth/login", headers=HEADERS, json=credentials).status_code
                == 204
            )
            assert owner.get("/api/v1/workspaces").json()["account"]["name"] == "owner-test"
            persisted = owner.get("/api/v1/workspaces").json()["workspaces"][1]
            assert persisted["alias"] == "我的实验" and persisted["id"] == ws[1]["id"]
            assert owner.patch(rename, headers=HEADERS, json={"alias": " "}).json() == {
                "alias": None,
                "label": "second",
            }
            with engine.connect() as db_conn:
                value = db_conn.execute(
                    text("SELECT password_hash FROM sw.local_accounts WHERE username='owner-test'")
                ).scalar_one()
                assert credentials["password"] not in value and ":" in value
    finally:
        stop.set()
        worker.join(15)
        engine.dispose()
        assert not worker.is_alive()


@pytest.mark.postgres
@pytest.mark.parametrize("mode", ["repair", "auto"])
def test_local_account_feedback_reverification_and_ide_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    image = os.getenv("STELLARWEAVER_G4_TEST_IMAGE")
    if not dsn or not image:
        pytest.skip("requires PostgreSQL and the Docker verification image")
    source_root = tmp_path / "src"
    source_root.mkdir()
    for name in ("legacy", "review-project"):
        git_repo(source_root, name)
    source = source_root / "review-project"
    state = tmp_path / "state"
    engine = db.engine_for(dsn)
    config = LocalConfig(source_root, "D:/Projects", uuid4(), uuid4(), str(uuid4()), "legacy")
    isolation = Isolation(
        image,
        (("python", "-c", "assert open('review.txt').read().strip() == 'revised'"),),
        f"test-{uuid4().hex}",
    )

    def model(_commands):
        def respond(request):
            prompt = next(msg.content for msg in reversed(request.messages) if msg.role == "user")
            last = request.messages[-1]
            revising = "Revise the note" in prompt
            if revising:
                assert '"path": "review.txt"' in prompt and '"hunk":' in prompt
            if last.role == "user":
                name = "read_file" if revising else "create_file"
                args = {"path": "review.txt"}
                if not revising:
                    args["content"] = "initial\n"
                return AssistantReply(tool_calls=(ToolCall("step-1", name, json.dumps(args)),))
            if revising and last.role == "tool" and last.tool_call_id == "step-1":
                args = {
                    "path": "review.txt",
                    "old_text": "initial",
                    "new_text": "revised",
                    "expected_sha256": json.loads(last.content)["data"]["sha256"],
                }
                return AssistantReply(
                    tool_calls=(ToolCall("step-2", "edit_file", json.dumps(args)),)
                )
            if revising and last.role == "tool" and last.tool_call_id == "step-2":
                return AssistantReply(
                    tool_calls=(
                        ToolCall("check", "run_command", json.dumps({"argv": _commands[0]})),
                    )
                )
            return AssistantReply("Review fixture finished")

        return FakeModel(respond)

    monkeypatch.setattr("stellarweaver.web.execution.offline_repair_model", model)
    monkeypatch.setattr(
        "stellarweaver.web.worker.RemoteRunner",
        lambda root, isolation, *_: DockerRunner(root, isolation),
    )
    app = create_app(
        engine,
        {},
        tmp_path / "api-state",
        queued=True,
        isolated=True,
        enable_repair=True,
        local=config,
    )
    stop = Event()
    worker = Thread(
        target=run_team_worker,
        args=(engine, {}, state),
        kwargs=dict(
            provider="fake",
            api_key=None,
            enable_repair=True,
            isolation=isolation,
            remote=("http://127.0.0.1:1", "fixture"),
            slots=1,
            shutdown=stop,
            local=config,
        ),
    )
    worker.start()
    try:
        with (
            TestClient(app, base_url="http://127.0.0.1") as owner,
            TestClient(app, base_url="http://127.0.0.1") as other,
        ):
            for client in (owner, other):
                registered = client.post(
                    "/api/v1/auth/register",
                    headers=HEADERS,
                    json={
                        "username": f"review-{uuid4().hex[:12]}",
                        "password": "local-fixture-password",
                    },
                )
                assert registered.status_code == 204, registered.text
            assert (
                owner.post(
                    "/api/v1/workspaces",
                    headers=HEADERS,
                    json={
                        "path": source.name,
                    },
                ).status_code
                == 204
            )
            workspace = next(
                w["id"]
                for w in owner.get("/api/v1/workspaces").json()["workspaces"]
                if w["label"] == source.name
            )

            def post(run_id, action, **body):
                return owner.post(
                    f"/api/v1/runs/{run_id}/review{action}", headers=HEADERS, json=body
                )

            def report(run_id):
                response = owner.get(f"/api/v1/runs/{run_id}/report")
                assert response.is_success, response.text
                return response.json()

            first = start(owner, workspace, "Create review note", mode=mode)
            assert first.status_code == 202, first.text
            original = first.json()
            original_id = original["run_id"]
            completed(owner, original_id, approve=mode == "repair")
            assert owner.get(f"/api/v1/runs/{original_id}").json()["mode"] == mode
            original_hunk = report(original_id)["review"]["files"][0]["hunks"][0]["id"]
            body = {
                "request_id": str(uuid4()),
                "path": "review.txt",
                "hunk": original_hunk,
                "text": "Revise the note",
            }
            for action, payload in (
                ("/feedback", body),
                ("/preflight", {"hunks": [original_hunk]}),
                ("", {"request_id": str(uuid4()), "hunks": [original_hunk]}),
            ):
                denied = other.post(
                    f"/api/v1/runs/{original_id}/review{action}", headers=HEADERS, json=payload
                )
                assert denied.status_code == 404
            assert post(original_id, "/feedback", **{**body, "hunk": "0" * 64}).status_code == 422
            feedback = post(original_id, "/feedback", **body)
            assert feedback.status_code == 202, feedback.text
            revised = feedback.json()
            assert revised["session_id"] == original["session_id"]
            completed(owner, revised["run_id"], approve=mode == "repair")
            assert owner.get(f"/api/v1/runs/{revised['run_id']}").json()["mode"] == mode
            assert post(original_id, "/feedback", **body).json() == revised
            assert (
                post(original_id, "/feedback", **{**body, "request_id": str(uuid4())}).status_code
                == 409
            )
            revised_patch = report(revised["run_id"])["review"]
            assert report(revised["run_id"])["verification"] == "passed"
            assert "+revised" in revised_patch["files"][0]["hunks"][0]["diff"]
            selected = [revised_patch["files"][0]["hunks"][0]["id"]]
            before = post(revised["run_id"], "/preflight", hunks=selected)
            assert before.status_code == 200, before.text
            assert before.json()["status"] == "ready" and not before.json()["handoff_ready"]
            review = post(revised["run_id"], "", request_id=str(uuid4()), hunks=selected)
            assert review.status_code == 202, review.text
            verified_id = review.json()["run_id"]
            assert review.json()["session_id"] != original["session_id"]
            completed(owner, verified_id)
            verified = report(verified_id)
            assert verified["verification"] == "passed", verified
            hunks = [verified["review"]["files"][0]["hunks"][0]["id"]]
            (source / "README.md").write_text("unrelated local edit", encoding="utf-8")
            result = post(verified_id, "/preflight", hunks=hunks).json()
            assert result["handoff_ready"], result
            assert result["branch"] and result["target_head"] == result["source_base"]
            patch = owner.get(f"/api/v1/runs/{verified_id}/patch").content
            assert hashlib.sha256(patch).hexdigest() == result["patch_sha256"]
            assert not (source / "review.txt").exists()
            assert (source / "README.md").read_text() == "unrelated local edit"

            (source / "review.txt").write_text("local change", encoding="utf-8")
            blocked = post(verified_id, "/preflight", hunks=hunks).json()
            assert blocked["status"] == "local_changes" and blocked["local_changes"] == [
                "review.txt"
            ]
            assert not blocked["handoff_ready"]
            subprocess.run(["git", "add", "review.txt"], cwd=source, check=True)
            (source / "review.txt").unlink()
            staged = post(verified_id, "/preflight", hunks=hunks).json()
            assert staged["local_changes"] == ["review.txt"] and not staged["handoff_ready"]
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "diverging target",
                ],
                cwd=source,
                check=True,
            )
            (source / "review.txt").write_text("local change", encoding="utf-8")
            conflict = post(verified_id, "/preflight", hunks=hunks).json()
            assert conflict["status"] == "conflict" and conflict["conflict_paths"] == [
                "review.txt"
            ], conflict
            assert (
                conflict["changed_since_base"] == ["review.txt"] and not conflict["handoff_ready"]
            )
    finally:
        stop.set()
        worker.join(15)
        engine.dispose()
        assert not worker.is_alive()


def test_local_owner_writeback(tmp_path, monkeypatch):
    from stellarweaver.web import direct, writeback

    dsn = os.getenv("STELLARWEAVER_WRITEBACK_TEST_DSN")
    image = os.getenv("STELLARWEAVER_G4_TEST_IMAGE")
    if not dsn or not image:
        pytest.skip("requires fresh database and local Docker test image")
    monkeypatch.setenv("SW_WEB_WRITEBACK", "1")
    engine = db.engine_for(dsn)
    roots = tmp_path / "repos"
    roots.mkdir()
    git_repo(roots, "test")
    config = LocalConfig(roots, "D:/Repos", LOCAL_TENANT, uuid4(), str(uuid4()), "test")
    state = tmp_path / "state"
    stop = Event()
    check = ("python", "-c", "assert open('created.txt').read()")
    isolation = Isolation(image, (check,), f"test-{uuid4().hex}")
    monkeypatch.setattr(
        "stellarweaver.web.worker.RemoteRunner", lambda root, iso, *_: DockerRunner(root, iso)
    )

    def fake(commands):
        return FakeModel(
            [
                AssistantReply(
                    tool_calls=(
                        ToolCall(
                            "create",
                            "create_file",
                            json.dumps({"path": "created.txt", "content": "created"}),
                        ),
                    )
                ),
                AssistantReply(
                    tool_calls=(ToolCall("test", "run_command", json.dumps({"argv": commands[0]})),)
                ),
                AssistantReply("done"),
            ]
        )

    monkeypatch.setattr("stellarweaver.web.execution.offline_repair_model", fake)
    app = create_app(
        engine, {}, state, queued=True, isolated=True, enable_repair=True, local=config
    )
    worker = Thread(
        target=run_team_worker,
        args=(engine, {}, state),
        kwargs=dict(
            provider="fake",
            api_key=None,
            enable_repair=True,
            isolation=isolation,
            remote=("http://127.0.0.1:1", "fixture"),
            slots=1,
            shutdown=stop,
            local=config,
        ),
    )
    worker.start()
    try:
        with TestClient(app, base_url="http://127.0.0.1") as api:
            assert api.post(
                "/api/v1/auth/register",
                headers=HEADERS,
                json={"username": "owner-test", "password": "local-fixture-password"},
            ).is_success
            url = "/api/v1/settings?workspace=" + config.legacy_workspace
            for i, policy in enumerate(("manual", "auto")):
                saved = api.put(
                    url, headers=HEADERS, json={"revision": i, "preferences": {"delivery": policy}}
                )
                assert saved.is_success, saved.text
                response = start(api, config.legacy_workspace, "make note", mode="auto")
                rid = response.json()["run_id"]
                completed(api, rid)
                path = "/api/v1/runs/" + rid
                task = api.get(path).json()
                assert task["writeback"]["verified"], api.get(path + "/report").text
                target = roots / "test" / "created.txt"
                assert not target.exists()
                if policy == "manual":
                    assert task["writeback"]["status"] == "ready"
                    preview = api.get(path + "/history-delivery")
                    assert preview.is_success, preview.text
                    item = preview.json()["files"][0]
                    assert item["path"] == "created.txt" and not item["reason"]
                    assert api.post(path + "/writeback", headers=HEADERS).is_success
                else:
                    assert task["writeback"]["status"] == "queued"
                assert (
                    api.delete("/api/v1/threads/" + task["session_id"], headers=HEADERS).status_code
                    == 409
                )
                assert writeback.process_one(
                    engine,
                    str(LOCAL_TENANT),
                    str(config.legacy_member),
                    roots,
                    state,
                    tmp_path / "backups",
                )
                assert api.get(path).json()["writeback"]["status"] == "applied"
                assert target.read_text() == "created"
                assert api.post(path + "/writeback", headers=HEADERS).status_code == 409
                target.unlink()
            # An older, pre-writeback task followed by a blocked request. No extra model calls.
            with db.scoped(engine, str(LOCAL_TENANT)) as conn:
                conn.execute(text("UPDATE sw.runs SET writeback=NULL WHERE id=:id"), {"id": rid})
            monkeypatch.setattr("stellarweaver.web.execution.offline_repair_model",
                lambda commands: FakeModel([
                    AssistantReply(tool_calls=(ToolCall("branch", "run_command", '{"argv":["git","branch","-a"]}'),)),
                    AssistantReply(tool_calls=(ToolCall("bad", "run_command", '{"argv":["git","merge","other"]}'),)),
                    AssistantReply(tool_calls=(ToolCall("retry", "run_command", '{"argv":["git","merge","other"]}'),)),
                ]))
            follow = api.post("/api/v1/runs", headers=HEADERS, json={
                "request_id":str(uuid4()),"workspace_id":config.legacy_workspace,
                "session_id":task["session_id"],"prompt":"deliver note","mode":"auto",
            })
            assert follow.is_success, follow.text
            last = "/api/v1/runs/" + follow.json()["run_id"]
            deadline = time.monotonic()+25
            while (blocked := api.get(last).json())["status"] == "active":
                assert time.monotonic() < deadline
                time.sleep(0.1)
            assert blocked["status"] == "blocked" and blocked["outcome"].get("error_code") == "COMMAND_NOT_CONFIGURED", blocked
            assert blocked["can_deliver_history"]
            with db.scoped(engine,str(LOCAL_TENANT)) as conn:
                assert conn.execute(text("SELECT count(*) FROM sw.approvals WHERE run_id=:id"),
                    {"id":blocked["run_id"]}).scalar()==0
                assert conn.execute(text("SELECT state FROM sw.operations WHERE run_id=:id AND call_id='branch'"),
                    {"id":blocked["run_id"]}).scalar()=="ok"
            history = last + "/history-delivery"
            view = api.get(history).json()
            assert view["source"] == rid and not view["files"][0]["reason"], view
            assert api.get(history, params={"file":"created.txt"}).json()["content"] == "Y3JlYXRlZA=="
            selection = {"version":view["version"],"paths":["created.txt"]}
            target.write_text("other")
            assert api.post(history,headers=HEADERS,json=selection).status_code == 409
            target.unlink()
            assert api.post(history,headers=HEADERS,json=selection).status_code == 202
            assert api.post(history,headers=HEADERS,json=selection).status_code == 409
            assert writeback.process_one(engine,str(LOCAL_TENANT),str(config.legacy_member),
                roots,state,tmp_path / "backups")
            assert target.read_text() == "created"
            assert api.get(last).json()["writeback"]["status"] == "applied"
            assert api.get(last).json()["status"] == "blocked"
            assert api.get(history).json()["files"] == []
            assert api.post(history,headers=HEADERS,json=selection).status_code == 409
            target.unlink()
            monkeypatch.setattr("stellarweaver.web.execution.offline_repair_model",fake)
            payload = {"revision": 2, "preferences": {"delivery": "direct"}}
            assert api.put(url, headers=HEADERS, json=payload).status_code == 403
            monkeypatch.setenv("SW_WEB_DIRECT_EDIT", "1")
            assert api.get(url).json()["direct"]
            assert api.put(url, headers=HEADERS, json=payload).status_code == 403
            payload["confirm_direct"] = True
            assert api.put("/api/v1/settings", headers=HEADERS, json=payload).status_code == 403
            updated = api.put(url, headers=HEADERS, json=payload)
            assert updated.is_success, updated.text
            assert updated.json()["history"][0]["before"]["delivery"] == "auto"
            assert api.put(url, headers=HEADERS, json=payload).status_code == 409
            assert start(api, config.legacy_workspace, "missing", mode="auto").status_code == 409

            def submit_direct(**kwargs):
                return api.post(
                    "/api/v1/runs",
                    headers=HEADERS,
                    json={
                        "request_id": str(uuid4()),
                        "workspace_id": config.legacy_workspace,
                        "prompt": "make note",
                        "mode": "auto",
                        "direct_edit": True,
                        **kwargs,
                    },
                )

            assert submit_direct(session_id=task["session_id"]).status_code == 409
            response = submit_direct()
            assert response.is_success, response.text
            rid = response.json()["run_id"]
            assert submit_direct().status_code == 409
            deadline = time.monotonic() + 15
            while not direct.process_one(
                engine, str(LOCAL_TENANT), str(config.legacy_member), roots, tmp_path / "backups"
            ):
                assert time.monotonic() < deadline, api.get("/api/v1/runs/" + rid).text
                time.sleep(0.1)
            completed(api, rid)
            task = api.get("/api/v1/runs/" + rid).json()
            assert target.exists(), task
            assert task["direct_edit"] and not task["can_fork"] and not task["writeback"]
            assert target.read_text() == "created"
            assert list((tmp_path / "backups" / "direct" / rid).glob("*/manifest.json"))
            assert not (state / "g4" / str(LOCAL_TENANT) / task["session_id"]).exists()
            sys = api.get("/api/v1/settings/system")
            assert sys.is_success and sys.json()["direct"], sys.text
            lsp = api.get(url).json()["last"]["direct_lsp"]
            assert lsp["unsupported"] == 1 and lsp["completed"] == 0
            activity = api.get("/api/v1/settings/system/activity").json()
            assert activity["pending"] == 0 and "tasks" in activity and "storage" not in activity
            assert "storage" not in api.get("/api/v1/settings/system/storage").json()
            assert "storage" in api.get("/api/v1/settings/system/storage?scan=true").json()
            assert (
                api.delete(
                    "/api/v1/threads/" + task["session_id"] + "?archived_only=true", headers=HEADERS
                ).status_code
                == 409
            )
            tenant = str(LOCAL_TENANT)
            with monkeypatch.context() as env:
                env.setenv("SW_WEB_PROJECTS_ROOT", str(roots))
                env.setenv("SW_WEB_LOCAL_OWNER_ID", str(config.legacy_member))
                with db.scoped(engine, tenant) as conn:
                    assert direct.recovery_root(conn, rid) == roots / "test"
                    op = conn.execute(
                        text(
                            "SELECT id,direct_request FROM sw.operations WHERE run_id=:rid AND direct_request->>'status'='done'"
                        ),
                        dict(rid=rid),
                    ).one()
            params = dict(run=rid, op=op.id)

            def restore_request(req):
                with db.scoped(engine, tenant) as conn:
                    conn.execute(
                        text(
                            "UPDATE sw.operations SET direct_request=CAST(:req AS jsonb) WHERE run_id=:run AND id=:op"
                        ),
                        dict(**params, req=json.dumps(req)),
                    )

            restore_request({"status": "applying"})
            assert not direct.expire(engine, tenant, params)
            with db.scoped(engine, tenant) as conn:
                direct.recover_writer(conn, str(config.legacy_member), tmp_path / "backups")
                recovered = conn.execute(
                    text("SELECT direct_request FROM sw.operations WHERE run_id=:run AND id=:op"),
                    params,
                ).scalar_one()
                assert recovered["status"] == "DIRECT_RECHECK_REQUIRED"
                assert recovered["recovery_marker"] == "verified"
            restore_request({"status": "claimed"})
            assert direct.expire(engine, tenant, params)
            restore_request(op.direct_request)
            target.unlink()
            response = submit_direct(session_id=task["session_id"])
            assert response.is_success, response.text
            rid = response.json()["run_id"]
            deadline = time.monotonic() + 15
            while True:
                with db.scoped(engine, str(LOCAL_TENANT)) as conn:
                    if conn.execute(
                        text(
                            "SELECT 1 FROM sw.operations WHERE run_id=:rid AND direct_request->>'status'='pending'"
                        ),
                        dict(rid=rid),
                    ).scalar():
                        break
                assert time.monotonic() < deadline, api.get("/api/v1/runs/" + rid).text
                time.sleep(0.1)
            activity_url = "/api/v1/settings/system/activity"
            active = api.get(activity_url).json()
            assert any(t["id"] == rid and t["phase"] == "writer" for t in active["tasks"])
            with db.scoped(engine, tenant) as conn:
                conn.execute(
                    text("""
                    INSERT INTO sw.approvals(tenant_id,run_id,id,state,expires_at,preview,fingerprint)
                    SELECT tenant_id,run_id,id,'pending',clock_timestamp()-interval '1 minute','{}'::jsonb,'expired'
                    FROM sw.operations WHERE run_id=:rid AND direct_request->>'status'='pending'
                    ON CONFLICT(tenant_id,run_id,id) DO UPDATE SET state='pending',expires_at=excluded.expires_at
                """),
                    dict(rid=rid),
                )
            assert api.get(activity_url).json()["pending"] == 0
            revoke = "/api/v1/settings/projects/" + config.legacy_workspace + "/revoke-direct"
            with db.scoped(engine, str(LOCAL_TENANT)) as conn:
                conn.execute(
                    text(
                        "UPDATE sw.memberships SET web_preferences=CAST(:prefs AS jsonb) WHERE id=:member"
                    ),
                    dict(
                        prefs=json.dumps(
                            {"model": "retired-model", "efforts": {"retired-model": "high"}}
                        ),
                        member=str(config.legacy_member),
                    ),
                )
            assert api.get(url).json()["invalid_models"] == ["retired-model"]
            assert api.get("/api/v1/workspaces").is_success
            assert api.post(revoke, headers=HEADERS).status_code == 204
            assert api.get(url).json()["preferences"]["delivery"] == "isolated"
            assert api.post(revoke, headers=HEADERS).status_code == 204
            assert api.get(url).json()["revision"] == 4
            assert (
                api.put(
                    url,
                    headers=HEADERS,
                    json={"revision": 4, "preferences": {"model": "retired-model"}},
                ).status_code
                == 422
            )
            assert api.put(url, headers=HEADERS, json={**payload, "revision": 4}).is_success
            assert direct.process_one(
                engine, str(LOCAL_TENANT), str(config.legacy_member), roots, tmp_path / "backups"
            )
            assert not target.exists()
            deadline = time.monotonic() + 25
            while (failed := api.get("/api/v1/runs/" + rid).json())["status"] == "active":
                assert time.monotonic() < deadline
                time.sleep(0.1)
            assert failed["status"] == "failed"
            assert failed["outcome"]["error_code"] == "DIRECT_CONFLICT"
            issue = failed["write_issues"][0]
            assert issue["reason"] == "GRANT_CHANGED" and issue["write_state"] == "not_written"
            assert issue["files"][0]["path"] == "created.txt"
            assert not target.exists()
    finally:
        stop.set()
        worker.join(12)
        engine.dispose()
