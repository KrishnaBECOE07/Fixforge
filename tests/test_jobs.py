import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient

from fixforge.api import create_app
from fixforge.config import Settings
from fixforge.jobs import Worker, execution_lock
from fixforge.store import Store, canonical, verify_record
from fixforge.workspace import workspace_path


def test_legacy_sqlite_runs_migrate_and_a_live_execution_lock_blocks_stale_recovery(tmp_path):
    run_id = "0123456789ab"
    data = dict(id=run_id, status="running", stage="plan", provider="demo", events=[], evidence=None)
    with sqlite3.connect(tmp_path / "fixforge.sqlite3") as db:
        db.execute("""CREATE TABLE runs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                                         status TEXT NOT NULL, data TEXT NOT NULL)""")
        db.execute("INSERT INTO runs VALUES (?, '', '', 'running', ?)", (run_id, canonical(data)))

    store = Store(tmp_path)
    worker = Worker(Settings(data_dir=tmp_path), store, lambda _: None)
    with execution_lock(worker.lock_dir / run_id) as acquired:
        assert acquired
        assert not worker.work_once(run_id)
        assert store.get(run_id)["status"] == "running"

    assert not worker.work_once(run_id)
    run = store.get(run_id)
    assert run["status"] == "queued" and verify_record(run)
    assert run_id not in store.dispatchable()


def test_atomic_submission_cancellation_and_idempotency(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, queue_capacity=1))
    client = TestClient(app)  # Keep the worker offline to test queued requests across restarts.

    def submit(_):
        return client.post("/api/runs", json={}, headers={"Idempotency-Key": "retryable-submit"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(submit, range(8)))
    assert all(response.status_code == 202 for response in responses)
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == 1
    run_id = ids.pop()
    changed = client.post("/api/runs", json={"fixture_id": "pagination-empty"},
                          headers={"Idempotency-Key": "retryable-submit"})
    assert changed.status_code == 409
    assert client.post("/api/runs", json={}).status_code == 429
    reopened = TestClient(create_app(Settings(data_dir=tmp_path, queue_capacity=1)))
    assert reopened.get(f"/api/runs/{run_id}").json()["status"] == "queued"
    cancelled = reopened.post(f"/api/runs/{run_id}/cancel", json={})
    assert cancelled.json()["status"] == "cancelled"
    assert reopened.post(f"/api/runs/{run_id}/cancel", json={}).json() == cancelled.json()
    assert verify_record(cancelled.json())
    assert reopened.post("/api/runs", json={}).status_code == 202


def test_running_cancellation_and_global_concurrency_cap(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(tmp_path)
    first, second = (store.create(provider="demo")["id"] for _ in range(2))
    started, resume = Event(), Event()

    def run(run_id):
        assert run_id == first
        started.set()
        assert resume.wait(5)
        store.event(run_id, "review", "Candidate ready", "Verification complete", status="review")

    worker = Worker(settings, store, run)
    contender = Worker(settings, Store(tmp_path), run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        claim = pool.submit(worker.work_once, first)
        try:
            assert started.wait(5)
            assert contender.work_once(first) is False
            assert contender.work_once(second) is False
            assert store.cancel(first)["status"] == "cancelling"
            assert contender.work_once(second) is False
        finally:
            resume.set()
        assert claim.result(timeout=5)
    assert store.get(first)["status"] == "cancelled"
    assert store.get(second)["status"] == "queued"


def test_transient_backoff_is_persisted_and_stops_at_the_attempt_limit(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(tmp_path)
    run_id = store.create(provider="demo")["id"]
    for number in range(1, 4):
        restarted = Store(tmp_path)
        worker = Worker(settings, restarted, lambda _: "Temporary provider outage")
        assert worker.work_once(run_id)
        run = restarted.get(run_id)
        assert run["job_attempt"] == number
        if number < 3:
            assert run["status"] == "queued" and run["retry_at"] is not None
            assert worker.work_once(run_id) is False
            with restarted.connect() as db:
                db.execute("UPDATE runs SET available_at=0 WHERE id=?", (run_id,))
        else:
            assert run["status"] == "failed" and run["retry_at"] is None
            assert run["error"] == "Temporary provider outage"
        assert verify_record(run)


def test_startup_cleans_finished_workspace_and_preserves_an_active_execution(tmp_path):
    settings = Settings(data_dir=tmp_path)
    store = Store(tmp_path)
    finished = store.create(provider="demo")["id"]
    active = store.create(provider="demo")["id"]
    store.update(finished, status="review")
    store.update(active, status="running")
    finished_path = workspace_path(tmp_path, finished, 1)
    active_path = workspace_path(tmp_path, active, 1)
    for path in (finished_path, active_path):
        path.mkdir(parents=True)
        (path / "snapshot.py").write_text("value = 7\n")
    legacy = tmp_path / "workspaces" / "legacy"
    legacy.mkdir()
    worker = Worker(settings, store, lambda _: None)
    with execution_lock(worker.lock_dir / active) as acquired:
        assert acquired
        worker.start()
        worker.stop()
    assert not finished_path.exists()
    assert active_path.is_dir() and legacy.is_dir()
