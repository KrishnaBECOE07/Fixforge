import difflib
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from fixforge import sandbox
from fixforge.config import Settings
from fixforge.intelligence import safe_path
from fixforge.jobs import Worker
from fixforge.policy import validate_production_edits
from fixforge.proposals import EditMatchError, materialize_diff, parse_proposal
from fixforge.store import ACTIVE_STATUSES, JobStopped, Store, lease_context, verify_record
from fixforge.workspace import workspace_path


def make_dispatchable(store, run_id):
    with store.connect() as db:
        db.execute("UPDATE runs SET available_at=0, lease_until=0 WHERE id=?", (run_id,))


def test_worker_process_crash_recovers_and_fences_previous_lease(tmp_path):
    store = Store(tmp_path)
    run_id = store.create(provider="demo")["id"]
    code = """
import os
import sys
from pathlib import Path
from fixforge.config import Settings
from fixforge.jobs import Worker
from fixforge.store import Store
from fixforge.workspace import workspace_path

root, run_id = Path(sys.argv[1]), sys.argv[2]
def crash(run_id):
    workspace_path(root, run_id, 1).mkdir(parents=True)
    os._exit(23)
Worker(Settings(data_dir=root), Store(root), crash).work_once(run_id)
"""
    crashed = subprocess.run([sys.executable, "-c", code, str(tmp_path), run_id], timeout=20,
                             capture_output=True, check=False)
    assert crashed.returncode == 23, crashed.stderr
    assert store.get(run_id)["status"] == "running"
    assert workspace_path(tmp_path, run_id, 1).exists()
    with store.connect() as db:
        stale_token = db.execute("SELECT lease FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    make_dispatchable(store, run_id)

    def successful_execution(current):
        assert current == run_id
        assert not workspace_path(tmp_path, current, 1).exists()
        assert not store.heartbeat(current, stale_token)
        scope = lease_context.set((current, stale_token))
        try:
            with pytest.raises(JobStopped):
                store.update(current, error="stale state")
        finally:
            lease_context.reset(scope)
        store.event(current, "review", "Verified", "", status="review")

    worker = Worker(Settings(data_dir=tmp_path), store, successful_execution)
    assert not worker.work_once(run_id)
    assert store.get(run_id)["status"] == "queued"
    make_dispatchable(store, run_id)
    assert worker.work_once(run_id)
    run = store.get(run_id)
    assert run["job_attempt"] == 2 and run["status"] == "review" and run["error"] is None
    assert verify_record(run)


def test_atomic_claim_when_workers_start_together(tmp_path):
    store = Store(tmp_path)
    run_id = store.create(provider="demo")["id"]
    start = Barrier(2)

    def claim(_):
        start.wait(timeout=5)
        return store.claim(run_id, 2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(claim, range(2)))
    assert sum(token is not None for token in tokens) == 1
    assert store.get(run_id)["job_attempt"] == 1


def test_failed_claim_transaction_rolls_back_and_worker_recovers(tmp_path, monkeypatch):
    store = Store(tmp_path)
    run_id = store.create(provider="demo")["id"]
    real_event = Store._event
    injected = Event()
    finished = Event()

    def intermittent(db, run, stage, *args, **kwargs):
        if stage == "starting" and not injected.is_set():
            injected.set()
            raise sqlite3.OperationalError("temporary fixture database outage")
        return real_event(db, run, stage, *args, **kwargs)

    def execute(current):
        assert store.get(current)["job_attempt"] == 1
        store.event(current, "review", "Verified", "", status="review")
        finished.set()

    monkeypatch.setattr(Store, "_event", staticmethod(intermittent))
    worker = Worker(Settings(data_dir=tmp_path), store, execute)
    worker.start()
    try:
        assert injected.wait(5)
        assert finished.wait(5)
    finally:
        worker.stop()
    run = store.get(run_id)
    assert run["status"] == "review" and run["job_attempt"] == 1 and verify_record(run)


@given(st.lists(st.sampled_from(["claim", "cancel", "crash", "finish"]), max_size=14))
@settings(max_examples=24, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_job_transitions_are_monotone_after_settlement(tmp_path, commands):
    store = Store(tmp_path / uuid.uuid4().hex[:12])
    run_id = store.create(provider="demo")["id"]
    token = None
    allowed = {"queued": {"queued", "running", "cancelled"}, "running": {"running", "queued", "failed", "cancelling", "review"},
               "cancelling": {"cancelling", "cancelled"}}
    for command in commands:
        before = store.get(run_id)["status"]
        if before == "queued" and command == "claim":
            make_dispatchable(store, run_id)
            token = store.claim(run_id, 1)
        elif before in ACTIVE_STATUSES and command == "cancel":
            store.cancel(run_id)
        elif before in {"running", "cancelling"} and command == "crash":
            make_dispatchable(store, run_id)
            assert store.claim(run_id, 1) is None
        elif before == "running" and command == "finish":
            scope = lease_context.set((run_id, token))
            try:
                store.event(run_id, "review", "Complete", "", status="review")
            finally:
                lease_context.reset(scope)
            store.release(run_id, token, None)
        row = store.get(run_id)
        assert row["status"] in allowed.get(before, {before}) and verify_record(row)


@given(st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=12)
       .filter(lambda name: name not in {"con", "aux", "nul", "prn"}),
       st.sampled_from(["../{}", "pkg/../{}", "/{}", "C:/{}", "pkg\\{}", "pkg//{}", "./{}"]))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_paths_stay_inside_registered_root(tmp_path, name, malformed):
    assert safe_path(tmp_path, f"module/{name}.py") == tmp_path / "module" / f"{name}.py"
    with pytest.raises(ValueError):
        safe_path(tmp_path, malformed.format(f"{name}.py"))


@given(st.integers(-10000, 10000), st.integers(1, 10000))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_patch_is_exact_and_cannot_change_protected_tests(tmp_path, original, increment):
    path = "checks.py"
    before, after = f"value = {original}\n", f"value = {original + increment}\n"
    diff = "".join(difflib.unified_diff([before], [after], fromfile=f"a/{path}", tofile=f"b/{path}"))
    edits = materialize_diff(diff, {path: before})
    assert edits == [{"path": path, "content": after}]
    with pytest.raises(EditMatchError):
        materialize_diff(diff, {path: f"value = {original - 1}\n"})
    with pytest.raises(ValueError, match="Existing tests cannot be modified"):
        validate_production_edits(tmp_path, {path: before}, edits, protected_tests=frozenset({path}))


@given(st.one_of(st.none(), st.integers(), st.lists(st.integers(), max_size=5),
                 st.dictionaries(st.sampled_from(["plan", "edits", "regression"]), st.integers())))
def test_malformed_model_responses_are_rejected(candidate):
    with pytest.raises(ValueError):
        parse_proposal(candidate)


@pytest.mark.skipif(os.getenv("FIXFORGE_TEST_DOCKER") != "1", reason="requires Linux Docker")
def test_cancel_removes_the_container_with_its_child_process(tmp_path):
    image, _ = sandbox.resolve_docker_image("python:3.11-slim")
    root = tmp_path / "workload"
    tests = root / "tests"
    tests.mkdir(parents=True)
    (tests / "test_cancel.py").write_text("""
import subprocess
import sys
import unittest

class CancellationTest(unittest.TestCase):
    def test_child_runs_until_cancelled(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"]) as child:
            print("FIXTURE_CHILD_RUNNING", flush=True)
            child.wait(timeout=25)
""", encoding="utf-8")
    name = f"fixforge-cancel-{uuid.uuid4().hex[:12]}"
    env = sandbox.runner_env()
    sandbox.pin_local_daemon(env)
    deadline = time.monotonic() + 20

    def checkpoint():
        logs = subprocess.run(["docker", "logs", name], env=env, capture_output=True,
                              timeout=3, check=False)
        if b"FIXTURE_CHILD_RUNNING" in logs.stdout:
            raise JobStopped()
        assert time.monotonic() < deadline

    scope = sandbox.test_control.set((name, checkpoint))
    try:
        with pytest.raises(JobStopped):
            sandbox.run_tests(root, False, image, "Cancellation fixture")
    finally:
        sandbox.test_control.reset(scope)
    inspected = subprocess.run(["docker", "container", "inspect", name], env=env, capture_output=True,
                               timeout=5, check=False)
    assert inspected.returncode and b"no such" in inspected.stderr.lower()
