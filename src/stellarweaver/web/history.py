"""Capture and fork proved workspace states for isolated Web threads."""

import hashlib
import logging
import os
import re
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from stellarweaver.domain import JSONDict
from stellarweaver.tools.workspace import ToolError, Workspace
from stellarweaver.web.delivery import manifest_sha
from stellarweaver.web.isolation import (
    _archive,
    _archive_digest,
    git,
    saved_worktree,
    snapshot_hashes,
    snapshot_paths,
    task_worktree,
)
from stellarweaver.web.snapshots import ARCHIVE_LIMIT, MAX_BYTES, MAX_FILES, _safe_path

_ARCHIVE = "history.tar"
_GIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_LOG = logging.getLogger(__name__)


def _archive_manifest(
    stream: BinaryIO,
    workspace: Workspace,
    *,
    restore: bool = False,
) -> dict[str, str]:
    stream.seek(0)
    manifest = {}
    seen = set()
    total = 0
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for item in archive:
            key = os.path.normcase(item.name)
            if (
                not _safe_path(item.name)
                or not item.isfile()
                or item.sparse
                or item.size < 0
                or key in seen
            ):
                raise ValueError("Invalid workspace snapshot entry")
            seen.add(key)
            total += item.size
            if total > MAX_BYTES or len(seen) > MAX_FILES:
                raise ValueError("Workspace snapshot exceeds its limits")
            target = workspace.resolve(item.name, must_exist=False)
            if target != workspace.root / item.name:
                raise ValueError("Workspace snapshot path changed")
            content = archive.extractfile(item)
            if content is None:
                raise ValueError("Workspace snapshot entry has no content")
            with content:
                data = content.read()
            if len(data) != item.size:
                raise ValueError("Workspace snapshot entry is incomplete")
            manifest[item.name] = hashlib.sha256(data).hexdigest()
            if restore:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(data)
                target.chmod(0o755 if item.mode & stat.S_IXUSR else 0o644)
    return manifest


def _publish_file(source: Path, destination: Path) -> None:
    # Neither operation replaces the archive of a previous successful capture.
    if os.name == "nt":
        source.rename(destination)
    else:
        os.link(source, destination)


def publish_staged_workspace(staging: Path, artifacts_dir: Path) -> bool:
    """Only publish a verified archive while the caller holds the final job fence."""
    try:
        if artifacts_dir.resolve() != artifacts_dir:
            return False
        artifacts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _publish_file(staging / _ARCHIVE, artifacts_dir / _ARCHIVE)
        return True
    except OSError:
        _LOG.info("Workspace history publication unavailable")
        return False


def capture_workspace(
    workspace: Path, artifacts_dir: Path, *, expected_sha256: str | None = None
) -> JSONDict | None:
    """Verify the archive bytes against a fresh observation before recording its identity."""
    temporary = None
    try:
        base = git(workspace, "rev-parse", "HEAD").decode().strip()
        if _GIT_ID.fullmatch(base) is None or artifacts_dir.resolve() != artifacts_dir:
            return None
        artifacts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, name = tempfile.mkstemp(dir=artifacts_dir)
        temporary = Path(name)
        with os.fdopen(descriptor, "w+b") as stream:
            _archive(workspace, stream, include_directory_replacements=True)
            size = stream.seek(0, os.SEEK_END)
            if size > ARCHIVE_LIMIT:
                return None
            digest = _archive_digest(stream)
            files = _archive_manifest(stream, Workspace(workspace))
            snapshot_sha = manifest_sha(files)
            if (
                snapshot_sha is None
                or (expected_sha256 is not None and snapshot_sha != expected_sha256)
                or snapshot_hashes(workspace, include_directory_replacements=True) != files
                or git(workspace, "rev-parse", "HEAD").decode().strip() != base
            ):
                return None
        # Never replace an existing artifact of the same run after a successful capture.
        _publish_file(temporary, artifacts_dir / _ARCHIVE)
        return {
            "schema_version": 1,
            "base_commit": base,
            "sha256": snapshot_sha,
            "archive_sha256": digest,
            "file_count": len(files),
            "archive_bytes": size,
        }
    except (OSError, ToolError, ValueError, tarfile.TarError):
        _LOG.info("Workspace snapshot unavailable for a completed Web run")
        return None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _clear_base(worktree: Path) -> None:
    parents: set[Path] = set()
    for _, path in snapshot_paths(worktree):
        path.unlink()
        parents.update(
            parent for parent in path.parents if worktree in parent.parents
        )
    for directory in sorted(parents, key=lambda item: len(item.parts), reverse=True):
        directory.rmdir()


def restore_workspace(
    state_dir: Path,
    tenant: str,
    session: str,
    source_session: str,
    source_run: str,
    snapshot: JSONDict,
) -> Path:
    """Build an independent destination with the archived bytes and original Git base."""
    try:
        base, snapshot_sha, archive_sha, size = (
            snapshot["base_commit"],
            snapshot["sha256"],
            snapshot["archive_sha256"],
            snapshot["archive_bytes"],
        )
        if (
            snapshot.get("schema_version") != 1
            or not isinstance(base, str)
            or _GIT_ID.fullmatch(base) is None
            or not isinstance(snapshot_sha, str)
            or _DIGEST.fullmatch(snapshot_sha) is None
            or not isinstance(archive_sha, str)
            or _DIGEST.fullmatch(archive_sha) is None
            or type(size) is not int
            or not 0 < size <= ARCHIVE_LIMIT
        ):
            raise ValueError("Invalid workspace snapshot")
        state = state_dir.resolve()
        archived = state / str(UUID(tenant)) / str(UUID(source_run)) / _ARCHIVE
        if archived.resolve(strict=True) != archived:
            raise ValueError("Workspace snapshot path changed")
        source = saved_worktree(state, tenant, source_session)
        original = archived.lstat()
        if not stat.S_ISREG(original.st_mode) or original.st_size != size:
            raise ValueError("Workspace snapshot is missing or incomplete")
        with archived.open("rb") as stream:
            if (
                not os.path.samestat(original, os.fstat(stream.fileno()))
                or _archive_digest(stream) != archive_sha
            ):
                raise ValueError("Workspace snapshot bytes changed")

            def initialize(work: Path) -> None:
                # Clear only the new checkout; the archived candidate may change a file into a directory.
                _clear_base(work)
                files = _archive_manifest(stream, Workspace(work), restore=True)
                if (
                    manifest_sha(files) != snapshot_sha
                    or snapshot_hashes(work, include_directory_replacements=True) != files
                    or git(work, "rev-parse", "HEAD").decode().strip() != base
                ):
                    raise ValueError("Workspace snapshot could not be restored exactly")

            return task_worktree(
                state, tenant, session, source, revision=base, initialize=initialize
            )
    except (KeyError, OSError, ToolError, ValueError, tarfile.TarError) as exc:
        raise ToolError(
            "HISTORICAL_SNAPSHOT_UNAVAILABLE",
            "The saved workspace snapshot could not be restored.",
        ) from exc
