"""Focused regressions for archived Web state and command output."""

import shutil
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("sqlalchemy")

from stellarweaver.tools.workspace import ToolError  # noqa: E402
from stellarweaver.web import history  # noqa: E402
from stellarweaver.web.isolation import git  # noqa: E402
from stellarweaver.web.output_archive import (  # noqa: E402
    archive_streams,
    export_executor_output,
    output_page,
    store_executor_output,
)


def test_historical_workspace_forks_exact_candidate_and_keeps_original_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, parent_session, run, child_session = (str(uuid4()) for _ in range(4))
    parent = tmp_path / "g4" / tenant / parent_session
    work = parent / "work"
    work.mkdir(parents=True)
    (parent / "ready").touch()
    git(work, "init", "--template=")
    (work / "change.txt").write_text("base", encoding="utf-8")
    (work / "delete.txt").write_text("delete me", encoding="utf-8")
    (work / "shape").write_text("a file", encoding="utf-8")
    (work / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    git(work, "add", "--", ".")
    git(work, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-m", "Base")
    base = git(work, "rev-parse", "HEAD").decode().strip()
    (work / "change.txt").write_text("old round", encoding="utf-8")
    (work / "new.bin").write_bytes(b"\0old\xff")
    (work / "delete.txt").unlink()
    (work / "shape").unlink()
    (work / "shape").mkdir()
    (work / "shape" / "child.txt").write_text("a directory", encoding="utf-8")
    (work / "ignored.txt").write_text("private untracked data", encoding="utf-8")
    (work / ".env").write_text("private environment data", encoding="utf-8")
    artifacts = tmp_path / tenant / run
    snapshot = history.capture_workspace(work, artifacts)
    assert snapshot is not None
    assert snapshot["base_commit"] == base and snapshot["file_count"] == 4
    assert history.capture_workspace(work, artifacts) is None
    assert history.capture_workspace(work, artifacts, expected_sha256="0" * 64) is None
    (work / "change.txt").write_text("later round", encoding="utf-8")

    def copy_private_base(state, tenant_id, session, source, *, revision, initialize):
        assert revision == base and source == work
        fork = state / "g4" / tenant_id / session / "work"
        fork.mkdir(parents=True)
        # Bypass git-upload-pack, which requires an MSYS helper in Windows sandboxes.
        shutil.copytree(source / ".git", fork / ".git")
        git(fork, "reset", "--hard", "HEAD")
        initialize(fork)
        return fork

    monkeypatch.setattr(history, "task_worktree", copy_private_base)
    with pytest.raises(ToolError, match="saved workspace snapshot"):
        history.restore_workspace(
            tmp_path, tenant, str(uuid4()), parent_session, run,
            {**snapshot, "archive_sha256": "0" * 64},
        )
    fork = history.restore_workspace(tmp_path, tenant, child_session, parent_session, run, snapshot)
    parent.rename(tmp_path / "removed-parent")
    assert git(fork, "rev-parse", "HEAD").decode().strip() == base
    assert (fork / "change.txt").read_text(encoding="utf-8") == "old round"
    assert (fork / "new.bin").read_bytes() == b"\0old\xff"
    assert (fork / "shape" / "child.txt").read_text(encoding="utf-8") == "a directory"
    assert not (fork / "delete.txt").exists()
    assert not (fork / "ignored.txt").exists()
    assert not (fork / ".env").exists()
    assert " M change.txt" in git(fork, "status", "--short").decode()


def test_worker_archive_transport_removes_private_paths_and_redacts_before_paging(
    tmp_path: Path,
) -> None:
    output = b"start\napi_key=fictional-fixture-secret\nend\n"
    private = tmp_path / "executor"
    private.mkdir()
    name = uuid4().hex + ".stdout.txt"
    (private / name).write_bytes(output)
    result = {
        "data": {
            "stdout": "preview",
            "stderr": "",
            "stdout_truncated": True,
            "stdout_total_bytes": len(output),
            "artifacts": [
                {
                    "artifact_id": name,
                    "path": str(private / name),
                    "total_bytes": len(output),
                    "saved_bytes": len(output),
                }
            ],
        },
        "artifact_ids": [name],
    }
    export_executor_output(result, private)
    assert "artifacts" not in result["data"]
    worker = tmp_path / "worker"
    store_executor_output(result, worker)
    assert "workbench_output_archive" not in result
    assert "path" not in result["data"]["artifacts"][0]
    assert archive_streams(result["data"]) == ["stdout"]
    page = output_page(result["data"], worker, "stdout", 1, 6)
    assert page is not None
    assert page["source"] == "retained" and page["complete"] is True and page["next_offset"] == 7
    revealed = output_page(result["data"], worker, "stdout", 0, 1024)
    assert revealed and revealed["text"] == "start\n[REDACTED]\nend\n"

    (worker / name).write_bytes(b"x" * len(output))
    preview = output_page(result["data"], worker, "stdout", 0, 1024)
    assert preview and preview["source"] == "preview" and preview["complete"] is False
