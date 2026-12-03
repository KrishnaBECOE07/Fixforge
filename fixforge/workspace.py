"""Manage only workspaces owned by the durable repair worker."""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from .intelligence import safe_path


LIVE_WORKSPACES = "workspaces/live"
ATTEMPT_DIRECTORY = re.compile(r"([0-9a-f]{12})-([1-9][0-9]*)")
ORPHAN_GRACE_SECONDS = 3600


def workspace_path(data_dir: Path, run_id: str, attempt: int) -> Path:
    name = f"{run_id}-{attempt}"
    if not ATTEMPT_DIRECTORY.fullmatch(name):
        raise ValueError("Invalid disposable workspace identity")
    return safe_path(data_dir.resolve(), f"{LIVE_WORKSPACES}/{name}")


def discard_workspace(data_dir: Path, run_id: str, attempt: int) -> None:
    if not attempt:
        return
    root = workspace_path(data_dir, run_id, attempt)
    if root.exists():
        shutil.rmtree(root)


def orphan_expired(path: Path) -> bool:
    return time.time() - path.stat(follow_symlinks=False).st_mtime >= ORPHAN_GRACE_SECONDS


def discard_candidate(workspace: Path, name: str) -> None:
    root = safe_path(workspace, name)
    if root.is_dir():
        shutil.rmtree(root)
