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
        "patches": [
            {
                "files": [
                    dict(
                        path=n,
                        before_sha256=baseline.get(n),
                        after_sha256=snapshot_hashes(work).get(n),
                        action=action,
                    )
                    for n, action in zip(
                        ("a", "b", "c"), ("modify", "delete", "create"), strict=True
                    )
                ]
            }
        ],
        "final_sha256": receipt["sha256"],
        "verification": "passed",
        "verification_summary": {"safe_to_continue": True},
        "proof": {"required_checks": 1, "covered_checks": 1},
    }
    args = baseline, report, receipt, {"run_status": "completed"}
    assert (
        wb.request_for("isolated", *args, workspace=work, checkout=wb.info(root), previous=[])
        is None
    )
    job = wb.request_for("auto", *args, workspace=work, checkout=wb.info(root), previous=[])
    assert job["status"] == "queued"
    report["verification"] = "stale"
    assert (
        wb.request_for("auto", *args, workspace=work, checkout=wb.info(root), previous=[])["status"]
        == "ready"
    )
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


def test_ignored_file_never_becomes_delete(delivery, tmp_path):
    root, _, _, _, _ = delivery
    before = snapshot_hashes(root)
    (root / ".gitignore").write_text("ignore\nextra\n")
    snap = capture_workspace(root, tmp_path / "ignored")
    assert snap and (root / "extra").exists() and "extra" not in snapshot_hashes(root)
    report = {
        "changed_paths": [".gitignore", "extra"],
        "baseline_comparable": True,
        "final_sha256": snap["sha256"],
        "patches": [
            {
                "path": ".gitignore",
                "before_sha256": before[".gitignore"],
                "after_sha256": snapshot_hashes(root)[".gitignore"],
            }
        ],
    }
    job = wb.request_for(
        "auto",
        before,
        report,
        snap,
        {"run_status": "completed"},
        workspace=root,
        checkout=wb.info(root),
        previous=[],
    )
    assert job["status"] == "blocked" and (root / "extra").read_text() == "extra"


def test_verified_candidate_drift_requires_review(delivery):
    root, *_ = delivery
    (root / "extra").write_text("IDE")
    assert wb.apply(*delivery)["status"] == "ready"
    assert (root / "b").exists() and (root / "extra").read_text() == "IDE"


def test_cumulative_review_includes_undelivered_dependency(delivery, tmp_path):
    root, _, _, _, _ = delivery
    work = next((tmp_path / "state").glob("g4/*/*/work"))
    before = snapshot_hashes(root)
    baseline = snapshot_hashes(work)
    earlier = {
        "changed_paths": ["a", "b", "c"],
        "patches": [
            {
                "files": [
                    dict(
                        path=n,
                        before_sha256=before.get(n),
                        after_sha256=baseline.get(n),
                        action=action,
                    )
                    for n, action in zip(
                        ("a", "b", "c"), ("modify", "delete", "create"), strict=True
                    )
                ]
            }
        ],
    }
    (work / "dependent").write_bytes(b"depends on c")
    snap = capture_workspace(work, tmp_path / "second")
    report = {
        "changed_paths": ["dependent"],
        "baseline_comparable": True,
        "final_sha256": snap["sha256"],
        "patches": [
            {
                "path": "dependent",
                "before_sha256": None,
                "after_sha256": snapshot_hashes(work)["dependent"],
            }
        ],
        "verification": "passed",
        "verification_summary": {"safe_to_continue": True},
        "proof": {"required_checks": 1, "covered_checks": 1},
    }
    job = wb.request_for(
        "auto",
        baseline,
        report,
        snap,
        {"run_status": "completed"},
        workspace=work,
        checkout=wb.info(root),
        previous=[earlier],
    )
    assert job["status"] == "ready" and job["cumulative"] and job["actions"]["b"] == "delete"
    assert set(job["paths"]) == {"a", "b", "c", "dependent"}
    assert (
        wb.apply(
            root,
            tmp_path / "second" / "history.tar",
            snap,
            {**job, "confirmed": True},
            tmp_path / "recovery",
        )["status"]
        == "applied"
    )
    assert snapshot_hashes(root) == snapshot_hashes(work)


def test_rollback_keeps_new_editor_save_even_with_identical_content(delivery, monkeypatch):
    original = wb._replace

    def race(root, name, *args):
        if name == "c":
            saved = root / "ide"
            saved.write_bytes((root / "a").read_bytes())
            saved.replace(root / "a")
            raise OSError()
        original(root, name, *args)

    monkeypatch.setattr(wb, "_replace", race)
    result = wb.apply(*delivery)
    assert result["status"] == "interrupted" and result["conflicts"] == ["a"]
    assert result["detail"]["write_state"] == "unknown"
    assert (delivery[0] / "a").read_bytes() == b"updated\n"
    assert (delivery[0] / "b").read_bytes() == b"delete\n"
    assert (delivery[-1] / "0").read_bytes() == b"local\n"


def test_archive_omission_does_not_substitute_for_delete_receipt(delivery):
    root, _, _, job, backup = delivery
    job["actions"]["b"] = "modify"
    with pytest.raises(ValueError, match="Unconfirmed archive deletion"):
        wb.apply(*delivery)
    assert (root / "b").exists() and not backup.exists()


def test_never_rollback_across_branch_change(delivery, monkeypatch):
    root, *_ = delivery
    original = wb._replace

    def race(root, name, *args):
        original(root, name, *args)
        if name == "b":
            git(root, "checkout", "-qb", "another")

    monkeypatch.setattr(wb, "_replace", race)
    result = wb.apply(*delivery)
    assert result["status"] == "interrupted"
    assert set(result["conflicts"]) == {"a", "b"}
    assert not (root / "b").exists() and not (root / "c").exists()
    assert (root / "a").read_bytes() == b"updated\n"


def test_cleanup_after_publish_is_not_reported_as_rolled_back(delivery, monkeypatch):
    root, *_ = delivery
    original = wb.Path.unlink

    def fail(self, *args, **kwargs):
        if self.parent == root and self.name.startswith("tmp") and (root / "c").exists():
            raise OSError("cleanup")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(wb.Path, "unlink", fail)
    result = wb.apply(*delivery)
    assert result["status"] == "interrupted" and "c" in result["conflicts"]
    assert (root / "c").exists()
    assert result["detail"]["files"][2]["state"] == "unknown"


def test_identity_after_publication_is_bound_to_staged_file(delivery, monkeypatch):
    root, *_ = delivery
    original = wb.os.replace

    def save(src, dest):
        original(src, dest)
        if dest == root / "a":
            temp = root / "new-version"
            temp.write_bytes(dest.read_bytes())
            original(temp, dest)

    monkeypatch.setattr(wb.os, "replace", save)
    assert wb.apply(*delivery)["status"] == "interrupted"
    assert (root / "a").read_bytes() == b"updated\n"


@pytest.mark.skipif(wb.os.name == "nt", reason="Windows ignores POSIX mode bits")
def test_executable_change_stops_auto_delivery(delivery):
    root, *_ = delivery
    (root / "extra").chmod(0o755)
    assert wb.apply(*delivery)["status"] == "ready"
    assert not (root / "c").exists()
