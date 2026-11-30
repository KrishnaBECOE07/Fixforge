"""Local SQLite worker with a process lock around each leased execution."""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from .config import Settings
from .sandbox import cleanup_interrupted_tests
from .store import LEASE_SECONDS, JobStopped, Store, lease_context

log = logging.getLogger(__name__)


@contextmanager
def execution_lock(path: Path) -> Iterator[bool]:
    # Keep the lock file after release so concurrent open handles share one lock.
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class Worker:
    def __init__(self, settings: Settings, store: Store, execute: Callable[[str], str | None]):
        self.settings, self.store, self.execute = settings, store, execute
        self.lock_dir = settings.data_dir / "job-locks"
        self.lock_dir.mkdir(exist_ok=True)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self._stop.clear()
        self._threads = [threading.Thread(target=self._loop, name=f"fixforge-worker-{i}")
                         for i in range(self.settings.max_concurrent_jobs)]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join()
        self._threads.clear()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.work_once():
                    continue
            except (sqlite3.Error, OSError):
                log.exception("FixForge worker could not access the queue")
            self._stop.wait(0.25)

    def work_once(self, run_id: str | None = None) -> bool:
        for candidate in self.store.dispatchable(run_id):
            if self._stop.is_set():
                break
            with execution_lock(self.lock_dir / candidate) as acquired:
                if not acquired or self._stop.is_set():
                    continue
                run = self.store.get(candidate)
                if run["status"] in {"running", "cancelling"} and run["provider"] != "demo":
                    cleanup_interrupted_tests(candidate, run.get("job_attempt", 0))
                if self._stop.is_set():
                    break
                token = self.store.claim(candidate, self.settings.max_concurrent_jobs)
                if token is not None:
                    self._run(candidate, token)
                    return True
        return False

    def _run(self, run_id: str, token: str) -> None:
        finished = threading.Event()

        def renew():
            while not finished.wait(LEASE_SECONDS / 4):
                try:
                    if not self.store.heartbeat(run_id, token):
                        return
                except sqlite3.Error:
                    log.exception("FixForge worker could not renew a lease")

        heartbeat = threading.Thread(target=renew, name=f"fixforge-heartbeat-{run_id}")
        heartbeat.start()
        scope = lease_context.set((run_id, token))
        retry_reason = None
        try:
            retry_reason = self.execute(run_id)
        except JobStopped:
            pass
        finally:
            lease_context.reset(scope)
            finished.set()
            heartbeat.join()
            self.store.release(run_id, token, retry_reason)
