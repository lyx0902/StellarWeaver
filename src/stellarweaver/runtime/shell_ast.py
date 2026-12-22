"""Shared shell splitting and pipe/heredoc analysis primitives.

Provides a single leaf module so Critic receipt classifiers and requirement gates
can share quote-aware splitting without circular imports.
"""

from __future__ import annotations

import re

PIPEFAIL_RE = re.compile(r"\bset\s+(?:-[a-zA-Z]*o\s+pipefail|-o\s+pipefail)\b")


def has_explicit_pipefail(command: str) -> bool:
    """Return True when a shell command explicitly enables `set -o pipefail`."""
    return bool(PIPEFAIL_RE.search(command))
