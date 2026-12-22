"""Shared pytest fixtures and cross-platform helpers for StellarWeaver test suites."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def resolve_git_executable() -> str:
    """Locate git across Linux, macOS, and Windows checkouts without hardcoded host paths."""
    found = shutil.which("git")
    if found:
        return found
    for candidate in (
        Path(r"C:\Program Files\Git\cmd\git.exe"),
        Path(r"D:\Git\cmd\git.exe"),
        Path("/usr/bin/git"),
        Path("/usr/local/bin/git"),
    ):
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError("git executable not found on PATH or standard install locations")


@pytest.fixture(scope="session")
def git_exe() -> str:
    return resolve_git_executable()


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        [resolve_git_executable(), *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
