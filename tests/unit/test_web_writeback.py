from functools import partial
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from stellarweaver.web import writeback as wb  # noqa: E402
from stellarweaver.web.history import capture_workspace  # noqa: E402
from stellarweaver.web.isolation import git, snapshot_hashes, task_worktree  # noqa: E402


@pytest.fixture
def delivery(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init")
    (root / "a").write_bytes(b"HEAD\n")
    (root / "b").write_bytes(b"delete\n")
    (root / ".gitignore").write_bytes(b"ignore\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "base")
    (root / "a").write_bytes(b"local\n")
    (root / "ignore").write_text("ignored")
    (root / "extra").write_text("extra")
    (root / ".env").write_text("private")
    state = tmp_path / "state"
    work = task_worktree(
        state, str(uuid4()), str(uuid4()), root, initialize=partial(wb.seed, root, untracked=True)
    )
    assert (
        (work / "extra").exists()
        and not (work / ".env").exists()
        and not (work / "ignore").exists()
    )
    assert (work / "a").read_bytes() == b"local\n"
    baseline = snapshot_hashes(work)
    (work / "a").write_bytes(b"updated\n")
    (work / "b").unlink()
    (work / "c").write_bytes(b"new\n")
    receipt = capture_workspace(work, tmp_path / "output")
    assert receipt
    report = {
        "changed_paths": ["a", "b", "c"],
        "baseline_comparable": True,
        "final_sha256": receipt["sha256"],
        "verification": "passed",
        "verification_summary": {"safe_to_continue": True},
        "proof": {"required_checks": 1, "covered_checks": 1},
    }
    args = baseline, report, receipt, {"run_status": "completed"}
    assert wb.request_for("isolated", *args) is None
    job = wb.request_for("auto", *args)
    assert job["status"] == "queued"
    report["verification"] = "stale"
    assert wb.request_for("auto", *args)["status"] == "ready"
    return root, tmp_path / "output" / "history.tar", receipt, job, tmp_path / "backup"


def test_applies_only_this_turn(delivery):
    root, *_ = delivery
    assert wb.apply(*delivery)["status"] == "applied"
    assert (root / "a").read_bytes() == b"updated\n" and not (root / "b").exists()
    assert (root / "c").read_bytes() == b"new\n" and (root / "extra").read_text() == "extra"
    assert (delivery[-1] / "0").read_bytes() == b"local\n"
    assert git(root, "diff", "--cached") == b""


@pytest.mark.parametrize("kind", ["stage", "local", "collision", "tamper"])
def test_batch_conflict_does_not_touch_any_path(delivery, kind):
    root, archive, *_ = delivery
    if kind == "stage":
        git(root, "add", "a")
    if kind == "local":
        (root / "b").write_bytes(b"local edit")
    if kind == "collision":
        (root / "c").write_bytes(b"other")
    if kind == "tamper":
        archive.write_bytes(b"broken")
        with pytest.raises(ValueError):
            wb.apply(*delivery)
    else:
        assert wb.apply(*delivery)["status"] == "conflict"
    assert (root / "a").read_bytes() == b"local\n" and (root / "b").exists()
    assert not delivery[-1].exists()


def test_write_error_restores_files(delivery, monkeypatch):
    real = wb._replace

    def reject(root, name, *args):
        if name == "c":
            raise OSError()
        real(root, name, *args)

    monkeypatch.setattr(wb, "_replace", reject)
    assert wb.apply(*delivery)["status"] == "rolled_back"
    assert (delivery[0] / "a").read_bytes() == b"local\n"
    assert (delivery[0] / "b").read_bytes() == b"delete\n"
