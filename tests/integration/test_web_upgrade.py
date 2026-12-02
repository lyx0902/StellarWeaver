"""Web-only queue, history boundary and branch access regression tests."""

import os
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("fastapi")

from stellarweaver.domain import Message, ToolCall  # noqa: E402
from stellarweaver.web import db  # noqa: E402
from stellarweaver.web.app import public_event  # noqa: E402
from stellarweaver.web.identity import Access, Member  # noqa: E402
from stellarweaver.web.isolation import Isolation, git, saved_worktree, task_worktree  # noqa: E402
from stellarweaver.web.journal import PgJournal  # noqa: E402
from stellarweaver.web.output_archive import operation_output  # noqa: E402
from stellarweaver.web.thread_cleanup import purge_deleted_thread  # noqa: E402
from stellarweaver.web.worker import _execute_claimed  # noqa: E402

pytestmark = pytest.mark.postgres


@pytest.fixture
def workbench():
    dsn = os.getenv("STELLARWEAVER_TEST_DATABASE_DSN")
    if not dsn:
        pytest.skip("requires a migrated PostgreSQL acceptance database")
    engine = db.engine_for(dsn)
    tenant_id, owner_id = uuid4(), uuid4()
    tenant, owner, workspace = str(tenant_id), str(owner_id), str(uuid4())
    db.register(engine, tenant, {workspace: "Fixture project"})
    db.register_member(
        engine,
        Member(id=owner_id, tenant=tenant_id, name="Owner", role="member", workspace_indexes=(0,)),
        [workspace],
    )
    try:
        yield engine, tenant, owner, workspace
    finally:
        engine.dispose()


def test_persistent_reset_boundaries_survive_an_unsuccessful_turn(workbench, tmp_path: Path) -> None:
    engine, tenant, owner, workspace = workbench
    original, _ = db.submit(engine, tenant, workspace, str(uuid4()), "old prompt", "fake", member=owner)
    session = original["session_id"]

    def journal(run_id: str) -> PgJournal:
        return PgJournal(engine, tenant, session, run_id, tmp_path, tmp_path / "state")

    def next_run(prompt: str, continuation: str) -> PgJournal:
        ids, _ = db.submit(
            engine, tenant, workspace, str(uuid4()), prompt, "fake", member=owner,
            session_id=session, continuation=continuation,
        )
        return journal(ids["run_id"])

    before = journal(original["run_id"])
    before.append_message(Message("assistant", "old answer"))
    before.finish_run({"run_status": "completed"}, "run.completed")
    fresh = next_run("one turn only", "fresh")
    fresh.append_message(Message("assistant", "fresh answer"))
    fresh.finish_run({"run_status": "completed"}, "run.completed")
    historical = next_run("later", "history")
    assert [message.content for message in historical.prior_turns()] == [
        "old prompt", "old answer", "one turn only", "fresh answer",
    ]
    historical.finish_run({"run_status": "completed"}, "run.completed")
    reset = next_run("durable reset", "reset")
    reset.finish_run({"run_status": "failed"}, "run.failed")
    after = next_run("new direction", "history")
    assert after.prior_turns() == ()
    after.append_message(Message("assistant", "new answer"))
    after.finish_run({"run_status": "completed"}, "run.completed")
    later = next_run("follow up", "history")
    assert [message.content for message in later.prior_turns()] == ["new direction", "new answer"]


def test_branch_has_independent_session_and_holds_source_until_settled(workbench, tmp_path: Path) -> None:
    engine, tenant, owner, workspace = workbench
    source, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "source", "fake", member=owner, enqueue=True, isolated=True,
    )
    key = str(uuid4())

    def branch(member: str = owner):
        return db.submit(
            engine, tenant, workspace, key, "new branch", "fake", member=member, enqueue=True, isolated=True,
            fork_from_run_id=source["run_id"],
        )

    with pytest.raises(db.ForkUnavailable):
        branch()
    snapshot = {"schema_version": 1, "base_commit": "1" * 40, "sha256": "2" * 64,
                "archive_sha256": "3" * 64, "file_count": 1, "archive_bytes": 10240}
    parent_journal = PgJournal(engine, tenant, source["session_id"], source["run_id"], tmp_path, tmp_path)
    with parent_journal.execution_scope() as conn:
        parent_journal.finish_in_transaction(
            conn, {"run_status": "completed"}, "run.completed", workspace_snapshot=snapshot,
        )
    stranger = Member(id=uuid4(), tenant=UUID(tenant), name="Other", role="member", workspace_indexes=(0,))
    db.register_member(engine, stranger, [workspace])
    with pytest.raises(db.ForkUnavailable):
        branch(str(stranger.id))
    child, created = branch()
    assert created and child["session_id"] != source["session_id"]
    assert branch() == (child, False)
    access = Access((workspace,), owner, owner)
    with pytest.raises(db.RunUnavailable):
        db.delete_thread(engine, tenant, source["session_id"], access, owner)
    job = db.claim(engine, tenant, str(uuid4()))
    assert job is not None and job["run_id"] == child["run_id"]
    assert job["fork"] == {"session_id": source["session_id"], "run_id": source["run_id"]}
    assert job["fork_snapshot"] == snapshot
    child_journal = PgJournal(engine, tenant, child["session_id"], child["run_id"], tmp_path, tmp_path)
    child_journal.finish_run({"run_status": "completed"}, "run.completed")
    assert db.delete_thread(engine, tenant, source["session_id"], access, owner)
    child_view = db.snapshot(engine, tenant, child["run_id"], access)
    assert child_view is not None and child_view["fork_from_run_id"] == source["run_id"]


def test_worker_restores_the_selected_round_after_parent_changes(workbench, tmp_path: Path) -> None:
    engine, tenant, owner, workspace = workbench
    source = tmp_path / "repo"
    source.mkdir()
    git(source, "init", "--template=")
    (source / "note.txt").write_text("base\n", encoding="utf-8")
    git(source, "add", "note.txt")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "base")
    base = git(source, "rev-parse", "HEAD")
    state = tmp_path / "state"
    isolation = Isolation("offline-fixture", (("python", "-V"),), "web-fixture")
    worker = str(uuid4())

    def execute_next(ids) -> None:
        job = db.claim(engine, tenant, worker)
        assert job is not None and job["run_id"] == ids["run_id"]
        _execute_claimed(engine, tenant, {workspace: source}, state, "fake", None, False, Event(), isolation, worker, job)
        finished = db.snapshot(engine, tenant, ids["run_id"])
        assert finished is not None and finished["status"] == "completed", finished
        assert finished["has_workspace_snapshot"]

    parent, _ = db.submit(engine, tenant, workspace, str(uuid4()), "parent", "fake", member=owner, enqueue=True, isolated=True)
    parent_worktree = task_worktree(state, tenant, parent["session_id"], source)
    (parent_worktree / "note.txt").write_text("historic candidate\n", encoding="utf-8")
    execute_next(parent)
    (parent_worktree / "note.txt").write_text("newer parent candidate\n", encoding="utf-8")

    child, _ = db.submit(
        engine, tenant, workspace, str(uuid4()), "fork", "fake", member=owner, enqueue=True, isolated=True,
        fork_from_run_id=parent["run_id"],
    )
    execute_next(child)
    child_worktree = saved_worktree(state, tenant, child["session_id"])
    assert child_worktree != parent_worktree and git(child_worktree, "rev-parse", "HEAD") == base
    assert (child_worktree / "note.txt").read_text(encoding="utf-8") == "historic candidate\n"
    assert db.delete_thread(engine, tenant, parent["session_id"], Access((workspace,), owner, owner), owner)
    purge_deleted_thread(engine, state, tenant)
    assert not parent_worktree.exists()
    assert (child_worktree / "note.txt").read_text(encoding="utf-8") == "historic candidate\n"


def test_reverify_output_resolves_only_within_its_run(workbench, tmp_path: Path) -> None:
    engine, tenant, owner, workspace = workbench
    first, _ = db.submit(engine, tenant, workspace, str(uuid4()), "verify", "fake", member=owner)
    second, _ = db.submit(engine, tenant, workspace, str(uuid4()), "another run", "fake", member=owner)
    journal = PgJournal(engine, tenant, first["session_id"], first["run_id"], tmp_path, tmp_path)
    operation_id = str(uuid4())
    payload = {"operation_id": operation_id, "status": "ok", "exit_code": 0,
               "output_archive": {"stdout": "abcdef", "stdout_total_bytes": 6}}
    journal.append_event("verification.completed", payload)

    projected = public_event({"type": "verification.completed", "payload": payload})["payload"]
    assert projected == {"operation_id": operation_id, "status": "ok", "exit_code": 0,
                         "archive_streams": ["stdout"]}
    page = operation_output(engine, tmp_path, tenant, first["run_id"], operation_id, "stdout", 1, 2)
    assert page is not None and page["text"] == "bc" and page["next_offset"] == 3
    assert operation_output(engine, tmp_path, tenant, second["run_id"], operation_id, "stdout", 0, 2) is None
    assert operation_output(engine, tmp_path, str(uuid4()), first["run_id"], operation_id, "stdout", 0, 2) is None


def test_completed_web_turn_persists_short_title_until_next_substantive_turn(workbench, tmp_path: Path) -> None:
    from sqlalchemy import text

    engine, tenant, owner, workspace = workbench

    def new_run(prompt, **options):
        ids, _ = db.submit(engine, tenant, workspace, str(uuid4()), prompt, "fake", member=owner, **options)
        return PgJournal(engine, tenant, ids["session_id"], ids["run_id"], tmp_path, tmp_path)

    def finish(journal, status="completed", **details):
        journal.finish_run({"run_status": status, **details}, "run." + status)
        return db.event_page(engine, tenant, journal.run_id, 0)

    def assert_title(journal, title):
        row = db.snapshot(engine, tenant, journal.run_id)
        assert row is not None and row["thread_title"] == title

    first = new_run("请帮我修复用户登录失败后重试的逻辑")
    session = first.session_id
    assert_title(first, None)
    assert db.recent_threads(engine, tenant)[0]["title"] == "请帮我修复用户登录失败后重试的逻辑"
    initial_events = finish(first)
    expected = "修复用户登录失败重试"
    assert_title(first, expected)
    assert [event["type"] for event in initial_events] == ["thread.title_updated", "run.completed"]
    assert public_event(initial_events[0])["payload"] == {"title": expected}

    generic = new_run("麻烦你继续吧", session_id=session)
    assert all(event["type"] != "thread.title_updated" for event in finish(generic))
    assert_title(generic, expected)

    failed = new_run("调整实验看板布局", session_id=session)
    finish(failed, "failed")
    assert_title(failed, expected)

    cancelled = new_run("优化工作台回复布局", session_id=session)
    with db.scoped(engine, tenant) as conn:
        conn.execute(text("UPDATE sw.runs SET cancel_requested=true WHERE id=:run"), {"run": cancelled.run_id})
    assert finish(cancelled)[-1]["type"] == "run.cancelled"
    assert_title(cancelled, expected)

    review = new_run("复验独立补丁", review={"session_id": session, "run_id": first.run_id})
    finish(review)
    assert_title(review, None)

    undo = new_run("撤销这次修改", session_id=session, undo={"operation_id": str(uuid4())})
    finish(undo)
    assert_title(undo, expected)

    updated = new_run("核对 PG 连接池超时", session_id=session)
    finish(updated)
    final = "核对 PG 连接池超时"
    assert_title(updated, final)
    assert_title(first, final)
    assert next(row for row in db.recent_threads(engine, tenant) if row["session_id"] == session)["title"] == final

    incomplete = new_run("继续调整工作台布局", session_id=session)
    incomplete.record_assistant(Message("assistant", "", (ToolCall("unclosed", "unused", "{}"),)))
    finish(incomplete)
    assert_title(incomplete, final)

    assert db.delete_thread(engine, tenant, session, Access((workspace,), owner, owner), owner)
    with db.scoped(engine, tenant) as conn:
        assert conn.execute(text("SELECT title FROM sw.sessions WHERE id=:id"), {"id": session}).scalar_one() is None
