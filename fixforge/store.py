from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ACTIVE_STATUSES = {"queued", "running", "cancelling"}
LEASE_SECONDS = 30
MAX_JOB_ATTEMPTS = 3
lease_context: ContextVar[tuple[str, str] | None] = ContextVar("job_lease", default=None)


class JobStopped(Exception):
    """The worker is no longer authorized to continue this run."""


class QueueFull(ValueError):
    pass


class DuplicateDelivery(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def issue_payload(run: dict) -> dict:
    payload = {key: run.get(key) for key in ("id", "title", "body", "repo", "number", "provider", "fixture_id", "repository_id")}
    if "supplied_regression" in run:
        payload["supplied_regression"] = run["supplied_regression"]
    return payload


class Store:
    """Durable run records; individual writes and state transitions are atomic."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "fixforge.sqlite3"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    status TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cloud_reservations (
                    id TEXT PRIMARY KEY, cost_microusd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS github_deliveries (
                    delivery_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL UNIQUE,
                    event TEXT NOT NULL, installation_id INTEGER, repo TEXT, action TEXT,
                    received_at TEXT NOT NULL, processed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS github_pending_deliveries
                    ON github_deliveries(received_at) WHERE processed_at IS NULL;
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(runs)")}
            for name, kind in (("idempotency_key", "TEXT"), ("request_sha256", "TEXT"),
                               ("available_at", "REAL NOT NULL DEFAULT 0"), ("lease", "TEXT"),
                               ("heartbeat_at", "REAL"), ("lease_until", "REAL"),
                               ("job_attempts", "INTEGER NOT NULL DEFAULT 0")):
                if name not in columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {name} {kind}")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS runs_idempotency ON runs(idempotency_key)")
            db.execute("CREATE INDEX IF NOT EXISTS runs_dispatch ON runs(status, available_at, created_at)")

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def existing_submission(self, key: str | None, request_sha256: str) -> dict | None:
        with self.connect() as db:
            return self._existing(db, key, request_sha256)

    @staticmethod
    def _existing(db: sqlite3.Connection, key: str | None, request_sha256: str | None) -> dict | None:
        if key is None:
            return None
        row = db.execute("SELECT data, request_sha256 FROM runs WHERE idempotency_key=?", (key,)).fetchone()
        if row is None:
            return None
        if row["request_sha256"] != request_sha256:
            raise ValueError("Idempotency-Key was already used for a different repair")
        return json.loads(row["data"])

    def create(self, *, idempotency_key: str | None = None, request_sha256: str | None = None,
               capacity: int | None = None, **data: Any) -> dict:
        stamp = now()
        run = dict(id=uuid.uuid4().hex[:12], created_at=stamp, updated_at=stamp,
                   status="queued", stage="queued", events=[], checks=[], files=[],
                   index=[], evidence=None, decision=None, error=None, **data)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self._existing(db, idempotency_key, request_sha256)
            if existing is not None:
                return existing
            if capacity is not None and db.execute(
                "SELECT count(*) FROM runs WHERE status IN ('queued','running','cancelling')"
            ).fetchone()[0] >= capacity:
                raise QueueFull("The local queue is full. Wait for a run to finish.")
            db.execute("""INSERT INTO runs (id, created_at, updated_at, status, data, idempotency_key, request_sha256)
                          VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (run["id"], stamp, stamp, run["status"], canonical(run), idempotency_key, request_sha256))
        return run

    def get(self, run_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return json.loads(row["data"])

    def list(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT data FROM runs ORDER BY created_at DESC").fetchall()
        return [json.loads(row["data"]) for row in rows]

    def enqueue_github_delivery(self, delivery: dict) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM github_deliveries WHERE delivery_id=? OR payload_sha256=?",
                          (delivery["delivery_id"], delivery["payload_sha256"])).fetchone():
                raise DuplicateDelivery("GitHub webhook delivery has already been received.")
            if db.execute("SELECT count(*) FROM github_deliveries WHERE processed_at IS NULL").fetchone()[0] >= 500:
                raise QueueFull("GitHub webhook queue is temporarily full.")
            db.execute("""INSERT INTO github_deliveries
                          (delivery_id, payload_sha256, event, installation_id, repo, action, received_at)
                          VALUES (:delivery_id, :payload_sha256, :event, :installation_id, :repo, :action, :received_at)""",
                       {**delivery, "received_at": now()})

    def process_github_delivery(self, invalidate: Callable[[int], None]) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT delivery_id, event, installation_id FROM github_deliveries
                                WHERE processed_at IS NULL ORDER BY received_at LIMIT 1""").fetchone()
            if row is None:
                return False
            if row["event"] in {"installation", "installation_repositories"}:
                invalidate(row["installation_id"])
            db.execute("UPDATE github_deliveries SET processed_at=? WHERE delivery_id=?", (now(), row["delivery_id"]))
            return True

    def github_deliveries(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("""SELECT delivery_id, event, repo, action, received_at, processed_at
                                 FROM github_deliveries ORDER BY received_at DESC LIMIT 100""").fetchall()
            return [dict(row) for row in rows]

    def record_publication(self, run_id: str, result: dict | None) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = json.loads(self._row(db, run_id)["data"])
            changes = {"publication_attempts": run.get("publication_attempts", 0) + 1}
            if result is None:
                changes["publication_failures"] = run.get("publication_failures", 0) + 1
            else:
                changes["publication"] = result
            self._write(db, run, **changes)

    def record_docker_check(self, run_id: str, duration_ms: int) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, run_id)
            self._owned(row)
            run = json.loads(row["data"])
            self._write(db, run, docker_duration_ms=run.get("docker_duration_ms", 0) + duration_ms,
                        docker_checks=run.get("docker_checks", 0) + 1)

    @staticmethod
    def _row(db: sqlite3.Connection, run_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return row

    @staticmethod
    def _write(db: sqlite3.Connection, run: dict, **changes: Any) -> dict:
        run.update(changes, updated_at=now())
        db.execute("UPDATE runs SET updated_at=?, status=?, data=? WHERE id=?",
                   (run["updated_at"], run["status"], canonical(run), run["id"]))
        return run

    @staticmethod
    def _event(db: sqlite3.Connection, run: dict, stage: str, title: str, detail: str, **changes: Any) -> dict:
        events = run["events"]
        event = dict(seq=len(events) + 1, at=now(), stage=stage, title=title,
                     detail=detail, previous=events[-1]["hash"] if events else "0" * 64)
        event["hash"] = digest(event)
        return Store._write(db, run, events=[*events, event], stage=stage, **changes)

    @staticmethod
    def _owned(row: sqlite3.Row, *, allow_cancelling: bool = False) -> None:
        lease = lease_context.get()
        if lease is not None and (lease != (row["id"], row["lease"])
                                  or row["lease_until"] is None or row["lease_until"] <= time.time()
                                  or row["status"] not in ({"running", "cancelling"} if allow_cancelling else {"running"})):
            raise JobStopped()

    def checkpoint(self, run_id: str) -> None:
        with self.connect() as db:
            self._owned(self._row(db, run_id))

    def update(self, run_id: str, *, allow_cancelling: bool = False, **changes: Any) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, run_id)
            self._owned(row, allow_cancelling=allow_cancelling)
            return self._write(db, json.loads(row["data"]), **changes)

    def event(self, run_id: str, stage: str, title: str, detail: str, **changes: Any) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, run_id)
            self._owned(row)
            return self._event(db, json.loads(row["data"]), stage, title, detail, **changes)

    def dispatchable(self, run_id: str | None = None) -> list[str]:
        stamp = time.time()
        with self.connect() as db:
            rows = db.execute("""
                SELECT id FROM runs WHERE (? IS NULL OR id=?) AND
                    ((status='queued' AND available_at<=?) OR
                     (status IN ('running','cancelling') AND coalesce(lease_until, 0)<=?))
                ORDER BY status='queued', created_at, id
            """, (run_id, run_id, stamp, stamp)).fetchall()
        return [row["id"] for row in rows]

    def claim(self, run_id: str, max_concurrent: int) -> str | None:
        """The caller holds the local execution lock for this run."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, run_id)
            run, stamp = json.loads(row["data"]), time.time()
            if row["status"] in {"running", "cancelling"} and (row["lease_until"] or 0) <= stamp:
                self._release(db, row["id"])
                if row["status"] == "cancelling":
                    self._mark_cancelled(db, run)
                else:
                    self._requeue(db, row, run, "The worker lease expired before the repair finished.", interrupted=True)
                return None
            if row["status"] != "queued" or row["available_at"] > stamp:
                return None
            if db.execute("SELECT count(*) FROM runs WHERE status IN ('running','cancelling')").fetchone()[0] >= max_concurrent:
                return None
            token, attempt = uuid.uuid4().hex, row["job_attempts"] + 1
            db.execute("""UPDATE runs SET lease=?, heartbeat_at=?, lease_until=?, job_attempts=? WHERE id=?""",
                       (token, stamp, stamp + LEASE_SECONDS, attempt, run_id))
            self._event(db, run, "starting", "Worker claimed repair", f"Execution attempt {attempt}.",
                        status="running", job_attempt=attempt, first_started_at=run.get("first_started_at") or now(),
                        retry_at=None, error=None, evidence=None,
                        files=[], checks=[], provider_record=None, provider_timed_out=False, failure_kind=None)
            return token

    def heartbeat(self, run_id: str, token: str) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            stamp = time.time()
            return db.execute("""UPDATE runs SET heartbeat_at=?, lease_until=? WHERE id=? AND lease=?
                                 AND lease_until>? AND status IN ('running','cancelling')""",
                              (stamp, stamp + LEASE_SECONDS, run_id, token, stamp)).rowcount == 1

    @staticmethod
    def _release(db: sqlite3.Connection, run_id: str) -> None:
        db.execute("UPDATE runs SET lease=NULL, heartbeat_at=NULL, lease_until=NULL WHERE id=?", (run_id,))

    @staticmethod
    def _settle_attempts(run: dict, outcome: str) -> list[dict]:
        attempts = run.get("repair_attempts", [])
        for attempt in attempts:
            if attempt["verification"] != "in_progress":
                continue
            attempt.update(verification=outcome, finished_at=now())
            if (provider := attempt.get("provider")) is not None:
                provider["verification"] = outcome
                if provider.get("stop_reason") == "in_progress":
                    provider["stop_reason"] = outcome
        return attempts

    def _requeue(self, db: sqlite3.Connection, row: sqlite3.Row, run: dict, reason: str, *, interrupted: bool) -> None:
        attempts = self._settle_attempts(run, "interrupted")
        failure = {"at": now(), "execution": row["job_attempts"], "detail": reason,
                   "classification": "infrastructure_failure" if interrupted else run.get("failure_kind")}
        failures = [*run.get("job_failures", []), failure]
        if row["job_attempts"] >= MAX_JOB_ATTEMPTS:
            self._event(db, run, "interrupted" if interrupted else "failed", "Retry limit reached", reason,
                        status="failed", error=reason, repair_attempts=attempts, retry_at=None, job_failures=failures)
            return
        available = time.time() + 2 ** max(0, row["job_attempts"] - 1)
        db.execute("UPDATE runs SET available_at=? WHERE id=?", (available, run["id"]))
        self._event(db, run, "queued", "Repair scheduled for retry", reason,
                    status="queued", retry_at=datetime.fromtimestamp(available, timezone.utc).isoformat(),
                    repair_attempts=attempts, job_failures=failures)

    def _mark_cancelled(self, db: sqlite3.Connection, run: dict) -> dict:
        return self._event(db, run, "cancelled", "Repair cancelled", "The run has stopped.",
                           status="cancelled", retry_at=None, error=None,
                           repair_attempts=self._settle_attempts(run, "cancelled"))

    def cancel(self, run_id: str) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = json.loads(self._row(db, run_id)["data"])
            if run["status"] == "queued":
                return self._mark_cancelled(db, run)
            if run["status"] == "running":
                return self._event(db, run, "cancelling", "Cancellation requested",
                                   "Waiting for the active operation to stop.", status="cancelling")
            if run["status"] in {"cancelling", "cancelled"}:
                return run
            raise ValueError("Only an active repair can be cancelled")

    def release(self, run_id: str, token: str, retry_reason: str | None) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, run_id)
            if row["lease"] != token:
                return
            self._release(db, run_id)
            run = json.loads(row["data"])
            if row["status"] == "cancelling":
                self._mark_cancelled(db, run)
            elif row["status"] == "running":
                self._requeue(db, row, run, retry_reason or "The worker stopped before the repair finished.",
                              interrupted=retry_reason is None)

    def reserve_cloud(self, request_id: str, cost: int, limit: int) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (lease := lease_context.get()) is not None:
                self._owned(self._row(db, lease[0]))
            spent = db.execute("SELECT coalesce(sum(cost_microusd), 0) FROM cloud_reservations").fetchone()[0]
            if cost <= 0 or spent + cost > limit:
                raise ValueError("OpenAI workspace spending limit reached. Increase the configured budget or select Ollama.")
            db.execute("INSERT INTO cloud_reservations VALUES (?, ?)", (request_id, cost))

    def decide(self, run_id: str, decision: str, patch_digest: str, note: str,
               *, source_check: Callable[[dict], None] | None = None,
               publication_target: Callable[[dict], dict | None] | None = None) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            run = json.loads(row["data"])
            if run["status"] != "review":
                raise ValueError("Only a verified run awaiting review can be decided")
            if not run["evidence"] or run["evidence"]["patch_sha256"] != patch_digest:
                raise ValueError("Patch digest does not match the verified patch")
            if not verify_record(run):
                raise ValueError("Evidence integrity check failed")
            if decision not in {"approve", "reject"}:
                raise ValueError("Unknown review decision")
            if decision == "approve" and run.get("provider") != "demo":
                if run["evidence"].get("version", 1) < 2 or source_check is None:
                    raise ValueError("Current source revision must be revalidated before approval; start a new repair")
                source_check(run)
            run.update(status="approved" if decision == "approve" else "rejected", updated_at=now(),
                       decision=dict(action=decision, patch_sha256=patch_digest, note=note, at=now(),
                                     source_identity_sha256=(run.get("source_revision") or {}).get("identity_sha256"),
                                     evidence_manifest_sha256=run["evidence"]["manifest_sha256"]))
            if decision == "approve" and publication_target is not None:
                run["decision"]["publication_target"] = publication_target(run)
            db.execute("UPDATE runs SET updated_at=?, status=?, data=? WHERE id=?",
                       (run["updated_at"], run["status"], canonical(run), run_id))
        return run


def verify_record(run: dict) -> bool:
    try:
        return _verify_record(run)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _verify_record(run: dict) -> bool:
    previous = "0" * 64
    for seq, original in enumerate(run["events"], 1):
        event = dict(original)
        claimed = event.pop("hash", None)
        if event.get("seq") != seq or event.get("previous") != previous or digest(event) != claimed:
            return False
        previous = claimed
    evidence = run.get("evidence")
    if evidence:
        payload = {k: v for k, v in evidence.items() if k != "manifest_sha256"}
        if digest(payload) != evidence.get("manifest_sha256"):
            return False
        if digest(run["files"]) != evidence.get("patch_sha256"):
            return False
        if digest(run["checks"]) != evidence.get("checks_sha256"):
            return False
        if evidence.get("event_head") not in [e["hash"] for e in run["events"]]:
            return False
        if evidence.get("version", 1) >= 2:
            if (digest(run.get("source_revision")) != evidence.get("source_revision_sha256")
                    or digest(run.get("provider_record")) != evidence.get("provider_record_sha256")
                    or digest(issue_payload(run)) != evidence.get("issue_sha256")
                    or digest({"rationale": run.get("rationale"), "plan": run.get("plan")}) != evidence.get("explanation_sha256")):
                return False
            if ((run.get("source_revision") or {}).get("snapshot_sha256") != evidence.get("source_sha256")
                    or run.get("source_sha256") != evidence.get("source_sha256")
                    or not run["events"] or run["events"][-1].get("stage") != "review"
                    or run["events"][-1].get("previous") != evidence.get("event_head")):
                return False
        if evidence.get("version", 1) >= 3:
            execution = run.get("execution_record")
            if not isinstance(execution, dict) or digest(execution) != evidence.get("execution_record_sha256"):
                return False
        if evidence.get("version", 1) >= 4 and digest(run.get("repair_attempts")) != evidence.get("repair_attempts_sha256"):
            return False
        if evidence.get("version", 1) >= 5 and digest({
            "rows": run.get("index"), "receipt": run.get("index_receipt")
        }) != evidence.get("repository_index_sha256"):
            return False
    return True
