"""Executed with python -I in a disposable networkless container, never on host projects."""

import hashlib
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from uuid import UUID


def check(condition, category):
    if not condition:
        raise RuntimeError(category)


def verify_file(path, sha, size=None):
    check(path.is_file() and path.resolve() == path, "missing file")
    if size is not None:
        check(path.stat().st_size == int(size), "wrong length")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if sha is not None:
        check(actual == sha, "hash mismatch")


def recovery_manifest(path):
    record = json.loads(path.read_bytes())
    paths = record["paths"]
    folder = path.parent
    check(paths, "empty recovery manifest")
    copies = 0
    if isinstance(paths, dict):
        # The order is the native patch operation's path order, including new files.
        operation = str(UUID(folder.name))
        for index, (before, _) in enumerate(paths.values(), 1):
            if before is not None:
                suffix = f".{index}" if record["tool"] == "apply_patch" else ""
                verify_file(folder / (operation + suffix + ".before"), before)
                copies += 1
    else:
        for index, name in enumerate(paths):
            before = record["before"][name]
            if before is not None:
                verify_file(folder / str(index), before)
                copies += 1
    return copies


def tree(folder):
    work = folder / "work"
    admin = folder / "base.git" / "worktrees" / "work"
    check((folder / "ready").is_file() and (work / ".git").is_file(), "missing saved worktree")
    check(
        (work / ".git").read_text().strip() == f"gitdir: {admin}"
        and (admin / "gitdir").read_text().strip() == str(work / ".git"),
        "worktree pointers",
    )
    result = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(work),
            "fsck",
            "--connectivity-only",
            "--no-dangling",
        ],
        capture_output=True,
        timeout=30,
    )
    check(result.returncode == 0, "Git object connectivity")


def verify(refs, state, recovery):
    trees = set((state / "g4").glob("*/*/ready"))
    for tenant, run, session, sha, size in refs["history"]:
        archive = state / str(UUID(tenant)) / str(UUID(run)) / "history.tar"
        check(sha and size, "history metadata")
        verify_file(archive, sha, size)
        with tarfile.open(archive) as reader:
            for item in reader:
                check(item.isfile(), "unexpected snapshot entry")
        trees.add(state / "g4" / str(UUID(tenant)) / str(UUID(session)) / "ready")
    for tenant, run, name, size, sha in refs["outputs"]:
        check(re.fullmatch(r"[a-f0-9]{32}\.(stdout|stderr)\.txt", name), "output name")
        verify_file(state / str(UUID(tenant)) / str(UUID(run)) / name, sha, size)
    for ready in trees:
        tree(ready.parent)
    manifests = set(recovery.rglob("manifest.json"))
    for run, op in refs["direct"]:
        folder = recovery / "direct" / str(UUID(run)) / str(UUID(op))
        check((folder / "manifest.json") in manifests, "missing direct recovery")
        check((folder / "verified.json").is_file(), "missing direct verification")
    for run in refs["writes"]:
        check(
            recovery / str(UUID(run)) / "manifest.json" in manifests, "missing writeback recovery"
        )
    copies = sum(recovery_manifest(m) for m in manifests)
    return {
        "worktrees": len(trees),
        "history": len(refs["history"]),
        "outputs": len(refs["outputs"]),
        "direct_writes": len(refs["direct"]),
        "applied_writebacks": len(refs["writes"]),
        "recovery_manifests": len(manifests),
        "originals": copies,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(verify(json.load(sys.stdin), Path("/state"), Path("/recovery"))))
    except Exception as exc:
        print(json.dumps({"error": str(exc) if type(exc) is RuntimeError else type(exc).__name__}))
