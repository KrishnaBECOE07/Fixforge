"""Capture source identity without importing or executing repository Python code."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from .intelligence import read_sources, snapshot
from .git_transport import git_environment
from .python_project import repository_metadata
from .store import digest, now


def git_state(root: Path, *, include_branch: bool = False) -> dict:
    if not shutil.which("git"):
        return dict(kind="directory", commit=None, dirty=None, git_status_sha256=None)

    env = git_environment()
    # Keep Git's checkout normalization settings, including Windows autocrlf.
    # Hook, monitor, filter, and network execution are disabled separately.
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop("GIT_CONFIG_NOSYSTEM", None)

    def git(*args: str, overrides: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                               "-c", f"core.hooksPath={os.devnull}", *overrides,
                               "-C", str(root.resolve()), *args], capture_output=True, env=env, timeout=8, check=False)

    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != b"true":
            return dict(kind="directory", commit=None, dirty=None, git_status_sha256=None)
        head = git("rev-parse", "--verify", "HEAD")
        filters = git("config", "--null", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process|smudge|required)$")
        if filters.returncode not in {0, 1}:
            raise ValueError("Could not inspect Git checkout filter configuration")
        overrides = []
        names = {key.rsplit(b".", 1)[0].decode("utf-8") for key in filters.stdout.split(b"\0") if key}
        for name in sorted(names):
            for option in ("clean=", "process=", "smudge=", "required=false"):
                overrides.extend(("-c", f"{name}.{option}"))
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignore-submodules=all",
                     "--", ".", overrides=tuple(overrides))
        if status.returncode:
            raise ValueError("Could not capture Git checkout state")
        state = dict(kind="git", commit=head.stdout.decode().strip() if head.returncode == 0 else None,
                     dirty=bool(status.stdout), git_status_sha256=hashlib.sha256(status.stdout).hexdigest())
        if include_branch:
            branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
            state["branch"] = branch.stdout.decode("utf-8", errors="replace").strip() if not branch.returncode else None
        return state
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Git source identity could not be checked before the deadline") from None


def source_revision(files: dict[str, str], state: dict) -> dict:
    identity = dict(**state, snapshot_sha256=digest(files), file_count=len(files),
                    file_hashes={path: hashlib.sha256(source.encode()).hexdigest() for path, source in files.items()})
    return dict(**identity, identity_sha256=digest(identity), captured_at=now())


def capture_source(root: Path, destination: Path | None = None) -> tuple[dict[str, str], dict]:
    before = git_state(root)
    metadata = repository_metadata(root)
    files = read_sources(root) if destination is None else snapshot(root, destination)
    if (before != git_state(root) or digest(files) != digest(read_sources(root))
            or metadata != repository_metadata(root)):
        raise ValueError("Repository changed while taking the snapshot; start a new repair")
    if metadata:
        before["python_metadata_sha256"] = digest(metadata)
    return files, source_revision(files, before)


def assert_source_current(root: Path | None, expected: dict | None) -> None:
    if root is None or not expected:
        raise ValueError("Source revision is missing or its repository is no longer registered")
    before = git_state(root)
    files = read_sources(root)
    metadata = repository_metadata(root)
    if before != git_state(root):
        raise ValueError("Repository changed during the freshness check; start a new repair")
    if metadata:
        before["python_metadata_sha256"] = digest(metadata)
    actual = source_revision(files, before)
    if actual["identity_sha256"] != expected.get("identity_sha256"):
        raise ValueError("Repository changed since verification; approval is blocked. Start a new repair.")
