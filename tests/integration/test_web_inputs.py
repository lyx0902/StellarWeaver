"""Web-only control through HTTP, actual Postgres locks and deterministic model requests."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from stellarweaver.domain import AssistantReply, Message, ToolCall  # noqa: E402
from stellarweaver.providers.fake import FakeModel  # noqa: E402
from stellarweaver.tools.workspace import ToolError  # noqa: E402
from stellarweaver.web import db, execution, inputs  # noqa: E402
from stellarweaver.web.app import Principal, create_app  # noqa: E402
from stellarweaver.web.approval import request_cancel  # noqa: E402
from stellarweaver.web.journal import PgJournal  # noqa: E402
from stellarweaver.web.worker import _execute_claimed  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def site(tmp_path):
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    engine = db.engine_for(dsn)
    root = tmp_path / "project"
    root.mkdir()
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    token = uuid4().hex
    actor = Principal(uuid4(), (root,))
    workspace = next(iter(actor.workspace_map()))
    state = tmp_path / "state"
    try:
        app = create_app(engine, {token: actor}, state, queued=True, enable_repair=True)
        with TestClient(
            app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}
        ) as api:
            yield engine, str(actor.tenant), api, workspace, root, state
    finally:
        engine.dispose()


def start(site, mode="read-only"):
    engine, tenant, api, workspace, root, state = site
    response = api.post(
        "/api/v1/runs",
        json={
            "workspace_id": workspace,
            "prompt": "check calc",
            "mode": mode,
            "request_id": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    ids = response.json()
    return PgJournal(engine, tenant, ids["session_id"], ids["run_id"], root, state)


def execute_one(site):
    engine, tenant, _, workspace, root, state = site
    owner = str(uuid4())
    job = db.claim(engine, tenant, owner)
    assert job
    _execute_claimed(
        engine, tenant, {workspace: root}, state, "fake", None, True, Event(), None, owner, job
    )
    return job


def body(content, kind="steer"):
    return {"content": content, "kind": kind, "client_message_id": str(uuid4())}


def test_budget_revision_and_final_acceptance(site, monkeypatch):
    engine, tenant, api, workspace, root, state = site
    data = {
        "workspace_id": workspace,
        "request_id": str(uuid4()),
        "prompt": "Check calc.py without edits",
        "mode": "read-only",
        "soft_budget": {"minutes": 30},
    }
    response = api.post("/api/v1/runs", json=data)
    assert response.status_code == 202, response.text
    ids = response.json()
    run = ids["run_id"]
    path = f"/api/v1/runs/{run}"
    update = {"revision": 1, "targets": {"input_tokens": 1}}
    assert api.put(path + "/budget", json=update).json()["revision"] == 2
    assert api.put(path + "/budget", json=update).status_code == 409
    assert (
        api.put(path + "/budget", json={"revision": 2, "targets": {"minutes": 0}}).status_code
        == 422
    )
    assert api.post("/api/v1/runs", json=data).json()["run_id"] == run
    assert api.post("/api/v1/runs", json={**data, "soft_budget": {}}).status_code == 409
    monkeypatch.setattr(
        execution, "offline_repository_model", lambda: FakeModel([AssistantReply("Done.")])
    )
    execute_one(site)
    assert api.put(path + "/budget", json={**update, "revision": 2}).status_code == 409
    journal = PgJournal(engine, tenant, ids["session_id"], run, root, state)
    events = [e for e in journal.load_events() if e.run_id == run]
    assert sum(e.type == "acceptance.finalized" for e in events) == 1, [
        (e.type, e.payload.get("error_code")) for e in events
    ]
    assert not any(e.type == "input.injected" for e in events)
    receipt = next(e.payload for e in events if e.type == "run.receipt")
    assert receipt["budget"]["revision"] == 2
    assert receipt["acceptance"]["run_id"] == run
    assert receipt["activity"]["model_requests"] == 1
    from stellarweaver.web import run_receipt

    monkeypatch.setattr(run_receipt, "_MAX_EVENTS", 1)
    with db.scoped(engine, tenant) as conn:
        short = run_receipt.read_run_receipt(conn, run, {"run_status": "completed"})
    assert short["events_truncated"]
    assert short["acceptance"] == receipt["acceptance"]
    assert short["budget"] == receipt["budget"]


@pytest.mark.parametrize("personal", [False, True])
def test_chain_no_duplicate_or_mutating_in_flight_inputs(site, monkeypatch, personal):
    from sqlalchemy import text

    from stellarweaver.web import preferences

    engine, tenant, api, *_ = site
    journal = start(site)
    if personal:
        snapshot = preferences.snapshot({
            "web_revision": 42, "web_preferences": {"auto_title": False, "profile": "standard"},
            "web_secrets": {},
        })
        with db.scoped(engine, tenant) as conn:
            conn.execute(text("UPDATE sw.runs SET web_snapshot=CAST(:prefs AS jsonb) WHERE id=:id"),
                         {"prefs": json.dumps(snapshot), "id": journal.run_id})
    path = f"/api/v1/runs/{journal.run_id}"
    url = path + "/inputs"
    payload = body("limit to calc")
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(lambda _: api.post(url, json=payload).json()["id"], range(2)))
    assert len(set(ids)) == 1
    assert api.post(url, json={**payload, "content": "different"}).status_code == 409
    assert api.post(url, json={**body("inject"), "mode": "auto"}).status_code == 422
    assert api.post(url, json=body("second constraint")).status_code == 202
    for value in ("review", "notes", "discard"):
        assert api.post(url, json=body(value, "follow_up")).status_code == 202
    rows = api.get(url).json()
    assert len(rows) == 5
    edit = url + "/" + rows[2]["id"]
    assert api.patch(edit, json={"content": "review tests", "version": 1}).status_code == 204
    assert api.delete(edit + "?version=1").status_code == 409
    assert api.delete(url + "/" + rows[-1]["id"] + "?version=1").status_code == 204
    model = FakeModel([AssistantReply("ok"), AssistantReply("reviewed"), AssistantReply("notes")])
    monkeypatch.setattr(execution, "offline_repository_model", lambda: model)
    execute_one(site)
    parent = api.get(path).json()
    assert parent["status"] == "completed", parent
    assert [i["state"] for i in parent["inputs"]] == ["requested", "requested", "scheduled"]
    assert api.post(url, json=payload).json()["id"] == ids[0]
    assert api.post(url, json=body("stale")).status_code == 409
    assert api.delete(url + "/" + ids[0] + "?version=1").status_code == 409
    second = execute_one(site)
    assert second["run_id"] == parent["inputs"][-1]["next_run_id"]
    assert second["prompt"] == "review tests"
    third = execute_one(site)
    assert third["prompt"] == "notes"
    if personal:
        assert third["web_snapshot"] == second["web_snapshot"] == {**snapshot, "source": "session"}
        events = db.event_page(engine, tenant, journal.run_id, 0)
        assert not any(e["type"] == "thread.title_updated" for e in events)
        receipt = next(e["payload"] for e in events if e["type"] == "run.settings")
        assert receipt["preferences"]["revision"] == 42
        assert receipt["harness"]["subagent_exploration"] is False
        assert "key_versions" not in str(receipt)
    assert third["session_id"] == second["session_id"] == journal.session_id
    assert db.claim(engine, tenant, str(uuid4())) is None
    assert len(model.requests) == 3
    for request in model.requests:
        users = [m.content for m in request.messages if m.role == "user"]
        assert users[:3] == ["check calc", "limit to calc", "second constraint"]
    exported = api.get(path + "/export?format=json").json()
    assert [m["content"] for m in exported["messages"] if m["steering_id"]] == [
        "limit to calc",
        "second constraint",
    ]
    assert exported["receipt"]["inputs"]["requested"] == 2
    assert exported["receipt"]["inputs"]["scheduled"] == 1
    assert "discard" not in json.dumps(exported)


def test_pending_approval_invalidates_and_closes_old_group(site, monkeypatch):
    _, _, api, _, root, _ = site
    journal = start(site, "repair")
    path = f"/api/v1/runs/{journal.run_id}"
    calls = (
        ToolCall(
            "edit",
            "edit_file",
            json.dumps(
                {
                    "path": "calc.py",
                    "expected_sha256": sha256((root / "calc.py").read_bytes()).hexdigest(),
                    "old_text": "return a - b",
                    "new_text": "return a + b",
                }
            ),
        ),
        ToolCall("later", "list_files", '{"path":"."}'),
    )
    model = FakeModel(
        [
            AssistantReply(
                tool_calls=(ToolCall("read", "read_file", '{"path":"calc.py"}'),),
                stop_reason="tool_calls",
            ),
            AssistantReply(tool_calls=calls, stop_reason="tool_calls"),
            AssistantReply("analysis only"),
        ]
    )
    monkeypatch.setattr(execution, "offline_repair_model", lambda commands: model)
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(execute_one, site)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            row = api.get(path).json()
            if approval := row.get("pending_approval"):
                break
            assert not worker.done(), (row, worker.exception() if worker.done() else None)
            time.sleep(0.05)
        else:
            request_cancel(journal)
            pytest.fail("approval never appeared")
        assert api.post(path + "/inputs", json=body("no edits")).status_code == 202
        assert (
            api.post(
                path + "/approvals/" + approval["id"], json={"decision": "approve"}
            ).status_code
            == 409
        )
        worker.result(timeout=15)
    assert "return a - b" in (root / "calc.py").read_text()
    assert api.get(path).json()["status"] == "completed"
    messages = model.requests[-1].messages
    pos = next(i for i, m in enumerate(messages) if m.content == "no edits")
    assert [m.tool_call_id for m in messages[pos - 2 : pos]] == ["edit", "later"]
    assert all("SUPERSEDED_BY_USER_INPUT" in m.content for m in messages[pos - 2 : pos])


def test_queued_cancellation_and_close_are_terminal(site):
    engine, tenant, api, *_ = site
    journal = start(site)
    path = f"/api/v1/runs/{journal.run_id}"
    for kind in ("steer", "follow_up"):
        assert api.post(path + "/inputs", json=body("retain", kind)).status_code == 202
    assert api.post(path + "/cancel").status_code == 204
    assert [i["state"] for i in api.get(path + "/inputs").json()] == ["expired", "paused"]
    assert db.claim(engine, tenant, str(uuid4())) is None
    journal = start(site)
    inbox = inputs.WebInbox(journal)
    assert not inbox.drain(closing=True)
    with pytest.raises(inputs.InputConflict):
        inputs.submit(journal, str(uuid4()), "steer", "late")
    request_cancel(journal)


def test_approved_but_not_started_is_fenced(site):
    journal = start(site)
    assistant = journal.record_assistant(
        Message("assistant", "", (ToolCall("one", "edit_file", "{}"),))
    )
    payload = {
        "operation_id": journal.operation_id_for(assistant, "one"),
        "call_id": "one",
        "tool": "edit_file",
        "decision": "allow",
    }
    journal.record_approved(assistant, payload)
    inputs.submit(journal, str(uuid4()), "steer", "change plan")
    with pytest.raises(ToolError, match="Replan"):
        journal.record_intent(assistant, payload)
    with journal.execution_scope() as conn:
        assert conn.execute(text("SELECT state FROM sw.operations")).scalar_one() == "approved"
    request_cancel(journal)


@pytest.mark.parametrize("late_tools", [True, False])
def test_correction_during_sampling_reopens_the_same_run(site, monkeypatch, late_tools):
    engine, tenant, api, _, _, _ = site
    journal = start(site)
    url = f"/api/v1/runs/{journal.run_id}/inputs"
    started, release = Event(), Event()

    def sample(request):
        if started.is_set():
            return AssistantReply("updated answer")
        started.set()
        assert release.wait(10)
        if not late_tools:
            return AssistantReply("now obsolete")
        return AssistantReply(
            tool_calls=(ToolCall("skip", "list_files", '{"path":"."}'),), stop_reason="tool_calls"
        )

    model = FakeModel(callback=sample)
    monkeypatch.setattr(execution, "offline_repository_model", lambda: model)
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(execute_one, site)
        try:
            assert started.wait(12)
            assert api.post(url, json=body("only analyze")).status_code == 202
        finally:
            release.set()
        worker.result(timeout=15)
    assert len(model.requests) == 2
    assert [m.content for m in model.requests[-1].messages if m.role == "user"] == [
        "check calc",
        "only analyze",
    ]
    row = db.snapshot(engine, tenant, journal.run_id)
    assert row["status"] == "completed" and row["final_text"] == "updated answer"
    assert row["outcome"]["tool_calls"] == 0
    assert api.get(url).json()[0]["state"] == "requested"


def test_interrupt_and_tenant_fence(site):
    engine, tenant, api, *_ = site
    journal = start(site)
    route = f"/api/v1/runs/{journal.run_id}/inputs"
    for kind in ("steer", "follow_up"):
        assert api.post(route, json=body("private", kind)).status_code == 202
    with db.scoped(engine, str(uuid4())) as conn:
        assert not inputs.listing(conn, journal.run_id, owner=True)
    with db.scoped(engine, tenant) as conn:
        assert not inputs.listing(conn, journal.run_id, owner=False)
        journal.interrupt(conn, "WORKER_INTERRUPTED")
    assert [i["state"] for i in api.get(route).json()] == ["expired", "paused"]
    assert not db.claim(engine, tenant, str(uuid4()))


def test_unfinished_operation_prevents_automatic_promotion(site):
    journal = start(site)
    inputs.submit(journal, str(uuid4()), "follow_up", "needs prior state")
    assistant = journal.record_assistant(
        Message("assistant", "", (ToolCall("one", "edit_file", "{}"),))
    )
    payload = {
        "operation_id": journal.operation_id_for(assistant, "one"),
        "call_id": "one",
        "tool": "edit_file",
        "decision": "allow",
    }
    journal.record_approved(assistant, payload)
    journal.record_intent(assistant, payload)
    journal.finish_run({"run_status": "completed"}, "run.completed")
    with journal.execution_scope() as conn:
        item = inputs.listing(conn, journal.run_id, owner=True)[0]
        assert item["state"] == "paused" and item["reason"] == "unconfirmed_operation"


def test_follow_up_checks_member_grants_again(site):
    from stellarweaver.web.identity import Member

    engine, _, _, _, root, state = site
    actor = Member(id=uuid4(), tenant=uuid4(), name="owner", role="member", workspace_indexes=(0,))
    tenant, member, workspace = str(actor.tenant), str(actor.id), str(uuid4())
    db.register(engine, tenant, {workspace: "sample"})
    db.register_member(engine, actor, [workspace])
    ids, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "original", "fake", member=member, enqueue=True
    )
    journal = PgJournal(
        engine, tenant, ids["session_id"], ids["run_id"], root, state, member_id=member
    )
    inputs.submit(journal, str(uuid4()), "follow_up", "later")
    with journal.execution_scope() as conn:
        conn.execute(
            text("DELETE FROM sw.workspace_grants WHERE member_id=:actor"), {"actor": member}
        )
    journal.finish_run({"run_status": "completed"}, "run.completed")
    with journal.execution_scope() as conn:
        item = inputs.listing(conn, journal.run_id, owner=True)[0]
        assert item["state"] == "paused" and item["reason"] == "ThreadUnavailable"
    assert not db.claim(engine, tenant, str(uuid4()))


def test_supplemental_verification_failure_pauses_follow_up_and_rerun_pass_allows_it(site):
    from stellarweaver.domain import ToolResult
    from stellarweaver.web.delivery import Delivery

    engine, tenant, _, workspace, root, state = site

    # 1) Failing supplemental run_tests -> formal verification is 'unconfirmed',
    #    yet follow-up MUST be paused because verification_summary.safe_to_continue is False.
    j1 = start(site, mode="repair")
    j1.delivery = Delivery(root, state, isolated=False, required_commands=(("pytest",),))
    j1.delivery.begin()
    j1.delivery.started({"operation_id": "chk-fail", "tool": "run_tests", "argv": ["pytest"]})
    j1.delivery.result(
        ToolResult(
            "c1",
            "chk-fail",
            "run_tests",
            "error",
            "failed",
            {"exit_code": 1, "diagnostic": {"target": "tests"}},
        )
    )
    inputs.submit(j1, str(uuid4()), "follow_up", "should pause after supplemental failure")
    j1.finish_run({"run_status": "completed"}, "run.completed")
    with j1.execution_scope() as conn:
        item1 = inputs.listing(conn, j1.run_id, owner=True)[0]
        assert item1["state"] == "paused"
    assert not db.claim(engine, tenant, str(uuid4()))

    # 2) Same run_tests reruns and passes -> clears unresolved failure, follow-up auto-schedules.
    j2 = start(site, mode="repair")
    j2.delivery = Delivery(root, state, isolated=False, required_commands=(("pytest",),))
    j2.delivery.begin()
    j2.delivery.started({"operation_id": "chk-f", "tool": "run_tests", "argv": ["pytest"]})
    j2.delivery.result(
        ToolResult(
            "c2",
            "chk-f",
            "run_tests",
            "error",
            "failed",
            {"exit_code": 1, "diagnostic": {"target": "tests"}},
        )
    )
    j2.delivery.started({"operation_id": "chk-p", "tool": "run_tests", "argv": ["pytest"]})
    j2.delivery.result(
        ToolResult(
            "c3",
            "chk-p",
            "run_tests",
            "ok",
            "passed",
            {"exit_code": 0, "stderr": "Ran 2 tests in 0.01s\n", "diagnostic": {"target": "tests"}},
        )
    )
    inputs.submit(j2, str(uuid4()), "follow_up", "should schedule after rerun pass")
    j2.finish_run({"run_status": "completed"}, "run.completed")
    with j2.execution_scope() as conn:
        item2 = inputs.listing(conn, j2.run_id, owner=True)[0]
        assert item2["state"] == "scheduled"
        assert item2["next_run_id"] is not None
    del workspace
