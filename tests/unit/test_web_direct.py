"""Exercise direct writes against real disposable Git files, without a model."""

import hashlib
import json
import os
from uuid import uuid4

import pytest

from stellarweaver.tools.workspace import ToolError
from stellarweaver.web.direct import checkout, observe, replay, validate
from stellarweaver.web.isolation import git


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "target").write_bytes(b"before")
    (root / "second").write_bytes(b"before")
    (root / ".gitignore").write_text("ignored*\n")
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=fixture@example.com",
        "commit",
        "-qm",
        "base",
    )
    return root


def digest(content):
    return hashlib.sha256(content).hexdigest()


def intent():
    return {
        "tool": "edit_file",
        "operation_id": str(uuid4()),
        "path": "target",
        "before_sha256": digest(b"before"),
        "after_sha256": digest(b"after"),
        "arguments_json": json.dumps(
            {
                "path": "target",
                "old_text": "before",
                "new_text": "after",
                "expected_sha256": digest(b"before"),
            }
        ),
    }


@pytest.mark.asyncio
async def test_durable_copy_and_replay_fence(repo, tmp_path):
    directory = tmp_path / "backup"
    op = intent()
    req = {"checkout": checkout(repo), "syntax": False}
    result = await replay(repo, directory, op, req)
    assert result["data"]["direct_edit"]
    assert (repo / "target").read_bytes() == b"after"
    assert (directory / (op["operation_id"] + ".before")).read_bytes() == b"before"
    (repo / "target").write_bytes(b"before")
    with pytest.raises(FileExistsError):
        await replay(repo, directory, op, req)
    assert (repo / "target").read_bytes() == b"before"


@pytest.mark.parametrize("scenario", ["ide", "index", "branch", "merge", "intent", "hardlink"])
@pytest.mark.asyncio
async def test_writer_rechecks_at_execution(repo, tmp_path, scenario):
    req = {"checkout": checkout(repo), "syntax": False}
    op = intent()
    target = repo / "target"
    if scenario == "ide":
        target.write_bytes(b"editor")
    elif scenario == "index":
        target.write_bytes(b"staged")
        git(repo, "add", "target")
        target.write_bytes(b"before")
    elif scenario == "branch":
        git(repo, "checkout", "-qb", "different")
    elif scenario == "merge":
        (repo / ".git" / "MERGE_HEAD").touch()
    elif scenario == "intent":
        op["after_sha256"] = digest(b"not approved")
    else:
        os.link(target, tmp_path / "sibling")
    saved = target.read_bytes()
    with pytest.raises((ValueError, ToolError)):
        await replay(repo, tmp_path / "backup", op, req)
    assert target.read_bytes() == saved


@pytest.mark.parametrize(
    "path",
    ["../new", ".git/config", ".env", "ignored-new", ".github/workflows/new", "stellarweaver.toml"],
)
def test_no_protected_or_ignored_targets(repo, path):
    with pytest.raises((ValueError, ToolError)):
        validate(repo, checkout(repo), {path: (None, digest(b"data"))})


@pytest.mark.asyncio
async def test_patch_checks_entire_set_before_writing(repo, tmp_path):
    req = {"checkout": checkout(repo), "syntax": False}
    changes = [
        {"path": p, "expected_sha256": digest(b"before"), "content": "after"}
        for p in ("target", "second")
    ]
    op = {
        "tool": "apply_patch",
        "operation_id": str(uuid4()),
        "files": [
            {
                "path": p["path"],
                "before_sha256": digest(b"before"),
                "after_sha256": digest(b"after"),
            }
            for p in changes
        ],
        "arguments_json": json.dumps({"changes": changes}),
    }
    (repo / "second").write_bytes(b"IDE")
    with pytest.raises(ValueError):
        await replay(repo, tmp_path / "backup", op, req)
    assert (repo / "target").read_bytes() == b"before"
    assert (repo / "second").read_bytes() == b"IDE"
    (repo / "second").write_bytes(b"before")
    await replay(repo, tmp_path / "backup", op, req)
    assert (repo / "target").read_bytes() == (repo / "second").read_bytes() == b"after"
    assert len(list((tmp_path / "backup").glob("*.before"))) == 2


def test_nested_ignore_and_private_rules(repo):
    (repo / "sub").mkdir()
    (repo / "sub" / ".gitignore").write_text("*.bin")
    for path in ("sub/sample.bin", ".stellarweaverignore"):
        with pytest.raises(ValueError):
            validate(repo, checkout(repo), {path: (None, digest(b"test"))})


def test_publish_races(repo, tmp_path, monkeypatch):
    import asyncio

    from stellarweaver.web import writeback

    request = {"checkout": checkout(repo), "syntax": False}
    original = writeback._replace

    def changed(root, name, *args):
        (root / name).unlink()
        (root / name).write_bytes(b"IDE")
        original(root, name, *args)

    monkeypatch.setattr(writeback, "_replace", changed)
    with pytest.raises(ValueError):
        asyncio.run(replay(repo, tmp_path / "race", intent(), request))
    assert (repo / "target").read_bytes() == b"IDE"


def test_new_patch_file_never_clobbers_ide(repo, tmp_path, monkeypatch):
    import asyncio

    from stellarweaver.web import writeback

    request = {"checkout": checkout(repo), "syntax": False}
    original = writeback.os.link

    def collision(src, dest):
        dest.write_bytes(b"IDE")
        original(src, dest)

    monkeypatch.setattr(writeback.os, "link", collision)
    op = {
        "tool": "apply_patch",
        "operation_id": str(uuid4()),
        "files": [{"path": "new", "before_sha256": None, "after_sha256": digest(b"new")}],
        "arguments_json": json.dumps(
            {"changes": [{"path": "new", "content": "new", "expected_sha256": None}]}
        ),
    }
    with pytest.raises(FileExistsError):
        asyncio.run(replay(repo, tmp_path / "collision", op, request))
    assert (repo / "new").read_bytes() == b"IDE"


def test_post_publish_checkout_check(repo, tmp_path, monkeypatch):
    import asyncio

    from stellarweaver.web import writeback

    request = {"checkout": checkout(repo), "syntax": False}
    original = writeback._replace

    def changed(root, name, *args):
        original(root, name, *args)
        git(repo, "checkout", "-qb", "other")

    monkeypatch.setattr(writeback, "_replace", changed)
    with pytest.raises(ValueError):
        asyncio.run(replay(repo, tmp_path / "post", intent(), request))
    assert (tmp_path / "post" / "published.json").exists()
    assert not (tmp_path / "post" / "verified.json").exists()


def test_interrupted_publication_needs_writer_evidence(repo):
    op = intent()
    req = {"status": "applying", "checkout": checkout(repo)}
    assert observe(None, op, req)["requires_attention"]
    assert observe(repo, op, req)["recovery_classification"] == "unknown"
    assert (
        observe(repo, op, {"status": "claimed"})["recovery_classification"]
        == "not_entered_execution"
    )
    (repo / "target").write_bytes(b"after")
    assert observe(repo, op, req)["requires_attention"]
    req["recovery_marker"] = "verified"
    assert not observe(repo, op, req)["requires_attention"]
    (repo / "target").write_bytes(b"external")
    assert observe(repo, op, req)["recovery_classification"] == "conflict"


@pytest.mark.asyncio
async def test_checkout_changes_while_waiting_for_publish(repo, tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def waited():
        git(repo, "checkout", "-qb", "new-branch")
        yield

    with pytest.raises(ValueError, match="Checkout changed"):
        await replay(
            repo,
            tmp_path / "backup",
            intent(),
            {"checkout": checkout(repo), "syntax": False},
            waited,
        )
    assert (repo / "target").read_bytes() == b"before"
