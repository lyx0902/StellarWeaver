"""Checkpoint recovery and historical grant validation on local fixtures."""

import hashlib
import os
import stat
from pathlib import Path

import pytest

from stellarweaver.domain import JSONDict, Message, ToolCall
from stellarweaver.policy import PolicyEngine
from stellarweaver.session.store import SessionStore
from stellarweaver.tools.development import DevelopmentArgs, development_argv


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _approved(store: SessionStore, tool: str, *, session_grant: bool = False) -> JSONDict:
    assistant = store.record_assistant(Message("assistant", tool_calls=(ToolCall("call", tool, "{}"),)))
    fields = {
        "operation_id": store.operation_id_for(assistant, "call"),
        "call_id": "call",
        "tool": tool,
    }
    store.record_approved(
        assistant, {**fields, "decision": "allow", "session_test_grant": session_grant}
    )
    return {"assistant": assistant, **fields}


def _edit(store: SessionStore, path: Path, *, start: bool = True) -> None:
    approval = _approved(store, "edit_file")
    assistant = approval.pop("assistant")
    if start:
        store.record_intent(
            assistant,
            {
                **approval,
                "path": path.name,
                "before_sha256": _digest(b"before\n"),
                "after_sha256": _digest(b"after\n"),
                "mode": stat.S_IMODE(path.stat().st_mode),
            },
        )


@pytest.mark.parametrize(
    "stage,observed,classification,status",
    [
        ("approved", b"before\n", "not_entered_execution", "cancelled"),
        ("started", b"before\n", "matches_precondition", "blocked"),
        ("started", b"after\n", "matches_expected_result", "ok"),
        ("started", b"external edit\n", "conflict", "unknown"),
    ],
)
def test_sqlite_classifies_checkpoint_without_repeating_effects(
    tmp_path: Path, stage: str, observed: bytes, classification: str, status: str
) -> None:
    value = tmp_path / "value.txt"
    value.write_bytes(b"before\n")
    with SessionStore(tmp_path, tmp_path / "journal") as journal:
        _edit(journal, value, start=stage == "started")
        database = journal.path
    value.write_bytes(observed)
    changed = value.stat().st_mtime_ns
    with SessionStore.open(database) as journal:
        result = journal.reconcile()["operations"][0]
        assert result["data"]["recovery_classification"] == classification
        assert result["status"] == status
        assert journal.load_results()[0].data["recovery_classification"] == classification
        assert journal.reconcile()["operations"] == []
    assert value.read_bytes() == observed
    assert value.stat().st_mtime_ns == changed


@pytest.mark.parametrize("change", ["symlink", "mode", "missing"])
def test_sqlite_file_type_and_permission_evidence(tmp_path: Path, change: str) -> None:
    value, alternate = tmp_path / "value.txt", tmp_path / "alternate.txt"
    value.write_bytes(b"before\n")
    original_mode = stat.S_IMODE(value.stat().st_mode)
    with SessionStore(tmp_path, tmp_path / "journal") as journal:
        _edit(journal, value)
        if change == "symlink":
            alternate.write_bytes(b"after\n")
            value.unlink()
            try:
                value.symlink_to(alternate)
            except OSError:
                pytest.skip("host does not permit fixture symlinks")
        elif change == "mode":
            value.write_bytes(b"after\n")
            os.chmod(value, original_mode & ~0o222)
            if stat.S_IMODE(value.stat().st_mode) == original_mode:
                pytest.skip("host did not record changed file permissions")
        else:
            value.unlink()
        operation = journal.reconcile()["operations"][0]
        assert operation["status"] == "unknown" and operation["requires_attention"]
        assert operation["data"]["recovery_classification"] == (
            "unknown" if change == "missing" else "conflict"
        )
    if change == "symlink":
        assert value.is_symlink() and alternate.read_bytes() == b"after\n"
    elif change == "mode":
        assert stat.S_IMODE(value.stat().st_mode) != original_mode
        os.chmod(value, original_mode)
    else:
        assert not value.exists()


def test_unfinished_command_and_mixed_edit_are_never_replayed(tmp_path: Path) -> None:
    before, after = b"before\n", b"after\n"
    untouched, changed = tmp_path / "first.txt", tmp_path / "second.txt"
    untouched.write_bytes(before)
    changed.write_bytes(after)
    with SessionStore(tmp_path, tmp_path / "journal") as journal:
        command = _approved(journal, "run_command")
        journal.record_intent(
            command.pop("assistant"),
            {**command, "argv": ["offline-fixture"]},
        )
        patch = _approved(journal, "apply_patch")
        entries = [
            {
                "path": path.name,
                "action": "modify",
                "before_sha256": _digest(before),
                "after_sha256": _digest(after),
                "mode": stat.S_IMODE(path.stat().st_mode),
                "before_artifact_id": str(journal.artifacts_dir / path.name),
            }
            for path in (untouched, changed)
        ]
        journal.record_intent(patch.pop("assistant"), {**patch, "files": entries})
        operations = journal.reconcile()["operations"]
    assert {
        row["tool_name"]: row["data"]["recovery_classification"] for row in operations
    } == {"run_command": "unknown", "apply_patch": "conflict"}
    assert untouched.read_bytes() == before and changed.read_bytes() == after


def test_unused_authorization_is_not_in_historical_grants(tmp_path: Path) -> None:
    with SessionStore(tmp_path, tmp_path / "journal") as journal:
        _approved(journal, "run_tests", session_grant=True)
        assert journal.prior_test_grants() == []
        result = journal.reconcile()["operations"][0]
        assert result["data"]["code"] == "RECOVERED_NOT_EXECUTED"
        assert result["data"]["recovery_classification"] == "not_entered_execution"
        assert journal.prior_test_grants() == []


async def test_stale_grants_drop_on_current_boundaries_and_preset(tmp_path: Path) -> None:
    engine = PolicyEngine("ask", workspace=tmp_path, scoped_test_grants=True)
    invocation = {
        "tool": "run_command",
        "registered_tool": "run_tests",
        "authorization_tool": "run_command",
        "argv": development_argv(
            "run_tests", DevelopmentArgs(target="tests", framework="pytest")
        ),
        "workspace": str(tmp_path),
        "executor": "sandbox",
        "development_action": "run_tests",
        "cwd": ".",
        "path": "tests",
        "framework": "pytest",
        "timeout_seconds": 30,
        "command_boundary": "old-boundary",
        "hooks_binding": "old-hooks",
        "policy_binding": engine.binding(),
    }
    saved = {**invocation, "session_test_grant": True, "decision": "allow"}
    dropped = engine.restore_test_grants(
        [saved, {**saved, "command_boundary": None}, {**saved, "policy_binding": "old-policy"}],
        command_boundary="old-boundary",
        hooks_binding="old-hooks",
    )
    assert dropped == 2
    assert (await engine.decide(invocation))["decision"] == "allow"
    for changes in ({"command_boundary": "new-boundary"}, {"hooks_binding": "new-hooks"}):
        current = PolicyEngine("ask", workspace=tmp_path, scoped_test_grants=True)
        boundary = {**invocation, **changes}
        assert current.restore_test_grants(
            [saved], command_boundary=boundary["command_boundary"], hooks_binding=boundary["hooks_binding"]
        ) == 1
        assert (await current.decide(boundary))["decision"] != "allow"
    for current in (
        PolicyEngine("read-only", workspace=tmp_path, scoped_test_grants=True),
        PolicyEngine("ask", workspace=tmp_path, scoped_test_grants=False),
    ):
        assert current.restore_test_grants([saved], command_boundary="old-boundary") == 1
        assert (await current.decide(invocation))["decision"] != "allow"
