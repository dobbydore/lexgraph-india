"""Persistent SQLite/asyncio background worker for private LexGraph automation.

Jobs are claimed atomically with expiring leases, restored after crashes,
deduplicated by content-addressed job keys, and processed with adaptive
concurrency. Processing states are deliberately separate from legal review and
publication states; completing a job never creates a human attestation.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import inspect
import json
import queue
import secrets
import signal
import sys
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .quota import QuotaManager
from .pilot_guard import single_case

STATES = (
    "PENDING",
    "PREPROCESSING",
    "WRITING",
    "VALIDATING",
    "AUDITING",
    "REPAIRING",
    "RETRY_WAIT",
    "COMPLETED",
    "FLAGGED",
    "FAILED",
)
ACTIVE_STATES = ("PREPROCESSING", "WRITING", "VALIDATING", "AUDITING", "REPAIRING")
TERMINAL_STATES = ("COMPLETED", "FLAGGED", "FAILED")
PROGRESS_STATES = ACTIVE_STATES
PILOT_ORDER = (
    "CASE_1951_SC_MACPHERSON_APPANNA",
    "CASE_1989_SC_ITC_GEORGE_JOSEPH",
)
PRIORITY_POLICY = {
    "P0": ("Interrupted audits with validated drafts", 600),
    "P1": ("Short judgments with complete evidence", 500),
    "P2": ("High-authority landmark judgments", 400),
    "P3": ("Long and complex judgments", 300),
    "P4": ("OCR and historical documents", 200),
    "P5": ("Missing sources and identity conflicts", 100),
}
PRIORITY_LEVELS = {
    "repair": 600,
    "P0": 600,
    "P1": 500,
    "P2": 400,
    "P3": 300,
    "P4": 200,
    "P5": 100,
    "pilot_first": 420,
    "pilot_second": 410,
    "source_verified": 350,
    "large_document": 300,
    "deferred": 50,
}
DEFAULT_AGING_PER_HOUR = 50
AGING_CAP = 1000


class RetryLater(Exception):
    def __init__(self, reason: str, delay_seconds: float = 60.0):
        self.reason = reason
        self.delay_seconds = float(delay_seconds)
        super().__init__(reason)


class FlagJob(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class SQLitePool:
    """Small bounded pool of WAL-enabled SQLite connections."""

    def __init__(self, path: Path, size: int = 4):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._pool = queue.LifoQueue(maxsize=size)
        self._connections = []
        for _ in range(size):
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._pool.put(conn)
            self._connections.append(conn)

    @contextmanager
    def acquire(self):
        conn = self._pool.get(timeout=30)
        try:
            yield conn
        finally:
            self._pool.put(conn)

    def close(self):
        for conn in self._connections:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def priority_category(reasons=None, *, has_validated_draft=False, pages=None,
                      landmark=False, short=None, task="review"):
    """Map deterministic case metadata onto the P0-P5 priority policy."""
    reasons = set(reasons or [])
    if task in ("repair", "re-audit") or has_validated_draft or "UNRESOLVED_DISPUTE" in reasons:
        return "P0"
    if reasons & {"PENDING_PRIMARY_SOURCE", "PENDING_IDENTITY_CONFLICT",
                  "REPORTED_DATE_CONFLICT", "MISSING_PRIMARY_SOURCE"}:
        return "P5"
    if reasons & {"ACQUIRED_SCAN_AWAITING_REVIEW", "HISTORICAL_SCAN", "OCR_REQUIRED"}:
        return "P4"
    if reasons & {"CONTEXT_TOO_LONG"} or (pages is not None and pages > 50):
        return "P3"
    if landmark:
        return "P2"
    if short is True or (pages is not None and pages <= 15):
        return "P1"
    return "P2"


def default_priority(case_id: str, task: str = "review", *,
                     category=None, reasons=None, pages=None,
                     landmark=False, short=None, has_validated_draft=False) -> int:
    if category is None:
        if task in ("repair", "re-audit") or has_validated_draft:
            category = "P0"
        elif case_id == PILOT_ORDER[0] and not reasons:
            return PRIORITY_LEVELS["pilot_first"]
        elif case_id == PILOT_ORDER[1] and not reasons:
            return PRIORITY_LEVELS["pilot_second"]
        else:
            category = priority_category(
                reasons, has_validated_draft=has_validated_draft, pages=pages,
                landmark=landmark, short=short, task=task,
            )
    if category in PRIORITY_POLICY:
        return PRIORITY_POLICY[category][1]
    if category in PRIORITY_LEVELS:
        return PRIORITY_LEVELS[category]
    if case_id == PILOT_ORDER[0]:
        return PRIORITY_LEVELS["pilot_first"]
    if case_id == PILOT_ORDER[1]:
        return PRIORITY_LEVELS["pilot_second"]
    return PRIORITY_LEVELS["source_verified"]


def _timestamp(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).isoformat(timespec="milliseconds")


def _parse(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, tz=dt.UTC)
    stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    return stamp.astimezone(dt.UTC)


class JobStore:
    def __init__(self, folder: Path, pool_size: int = 4):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.folder / "jobs.sqlite"
        self.pool = SQLitePool(self.path, size=pool_size)
        self._initialize()

    def _initialize(self):
        with self.pool.acquire() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_key TEXT UNIQUE NOT NULL,
                    case_id TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    task TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 50,
                    state TEXT NOT NULL CHECK(state IN (
                        'PENDING','PREPROCESSING','WRITING','VALIDATING','AUDITING',
                        'REPAIRING','RETRY_WAIT','COMPLETED','FLAGGED','FAILED')),
                    lane TEXT NOT NULL DEFAULT 'deterministic',
                    started_at TEXT,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    next_attempt_at TEXT,
                    lease_owner TEXT,
                    lease_expires TEXT,
                    depends_on TEXT,
                    checkpoint TEXT,
                    result TEXT,
                    error TEXT,
                    review_state TEXT NOT NULL DEFAULT 'UNREVIEWED',
                    publish_state TEXT NOT NULL DEFAULT 'LOCAL_ONLY',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_claim "
                "ON jobs(state, priority DESC, id ASC)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_lease ON jobs(lease_expires)"
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            if "lane" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN lane TEXT NOT NULL DEFAULT 'deterministic'")
            if "started_at" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN started_at TEXT")
            db.commit()

    @staticmethod
    def job_key(case_id: str, revision: str, task: str) -> str:
        return hashlib.sha256(
            f"{case_id}|{revision}|{task}".encode("utf-8")
        ).hexdigest()

    def _row(self, row):
        if row is None:
            return None
        data = dict(row)
        for field in ("checkpoint", "result"):
            if data.get(field):
                try:
                    data[field] = json.loads(data[field])
                except ValueError:
                    pass
        return data

    def enqueue(self, case_id, revision, task="review", priority=None,
                max_attempts=3, depends_on=None, now=None, key=None,
                lane="deterministic", category=None, reasons=None, pages=None,
                landmark=False, short=None, has_validated_draft=False):
        now = now or dt.datetime.now(dt.UTC)
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("INVALID_ATTEMPT_LIMIT")
        job_key = key or self.job_key(case_id, revision, task)
        if lane not in ("deterministic", "inference"):
            raise ValueError("INVALID_JOB_LANE")
        priority = (
            default_priority(case_id, task, category=category, reasons=reasons,
                             pages=pages, landmark=landmark, short=short,
                             has_validated_draft=has_validated_draft)
            if priority is None else int(priority)
        )
        with self.pool.acquire() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT id,case_id,revision,task,lane FROM jobs WHERE job_key=?", (job_key,)
                ).fetchone()
                if existing:
                    if (existing["case_id"], existing["revision"], existing["task"], existing["lane"]) != (
                            case_id, revision, task, lane):
                        raise ValueError("JOB_KEY_IDENTITY_CONFLICT")
                    db.commit()
                    return existing["id"], False
                cursor = db.execute(
                    """
                    INSERT INTO jobs(job_key, case_id, revision, task, priority, state,
                        lane, max_attempts, depends_on, created_at, updated_at)
                    VALUES (?,?,?,?,?, 'PENDING', ?, ?, ?, ?, ?)
                    """,
                    (job_key, case_id, revision, task, priority, lane, max_attempts,
                     depends_on, _timestamp(now), _timestamp(now)),
                )
                db.commit()
                return cursor.lastrowid, True
            except Exception:
                db.rollback()
                raise

    def get(self, job_id):
        with self.pool.acquire() as db:
            return self._row(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def get_by_key(self, job_key):
        with self.pool.acquire() as db:
            return self._row(
                db.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
            )

    def list_jobs(self):
        with self.pool.acquire() as db:
            rows = db.execute("SELECT * FROM jobs ORDER BY priority DESC, id ASC").fetchall()
            return [self._row(row) for row in rows]

    def counts(self):
        with self.pool.acquire() as db:
            return {
                row["state"]: row["n"]
                for row in db.execute(
                    "SELECT state, count(*) AS n FROM jobs GROUP BY state"
                )
            }

    def recover_expired(self, now=None):
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                cursor = db.execute(
                    """
                    UPDATE jobs SET state=CASE WHEN attempt >= max_attempts THEN 'FAILED'
                                               ELSE 'PENDING' END, lease_owner=NULL, lease_expires=NULL,
                        next_attempt_at=NULL, error='LEASE_EXPIRED', updated_at=?
                    WHERE state IN ('PREPROCESSING','WRITING','VALIDATING','AUDITING','REPAIRING')
                      AND lease_expires IS NOT NULL AND lease_expires <= ?
                    """,
                    (_timestamp(now), _timestamp(now)),
                )
                db.commit()
                return cursor.rowcount
            except Exception:
                db.rollback()
                raise

    def claim(self, worker_id, lease_seconds=120, now=None, lane=None,
              aging_per_hour=DEFAULT_AGING_PER_HOUR, aging_cap=AGING_CAP, case_id=None):
        now = now or dt.datetime.now(dt.UTC)
        if not worker_id or lease_seconds <= 0:
            raise ValueError("INVALID_LEASE")
        now_text = _timestamp(now)
        expires = _timestamp(now + dt.timedelta(seconds=lease_seconds))
        with self.pool.acquire() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                rows = db.execute(
                    """
                    SELECT j.* FROM jobs j
                    WHERE j.state IN ('PENDING','RETRY_WAIT') AND j.attempt < j.max_attempts
                      AND (j.next_attempt_at IS NULL OR j.next_attempt_at <= ?)
                      AND (? IS NULL OR j.lane = ?)
                      AND (? IS NULL OR j.case_id = ?)
                      AND (j.depends_on IS NULL OR EXISTS (
                           SELECT 1 FROM jobs d WHERE d.job_key = j.depends_on
                             AND d.state = 'COMPLETED'))
                    """,
                    (now_text, lane, lane, case_id, case_id),
                ).fetchall()
                if not rows:
                    db.commit()
                    return None

                def score(item):
                    created = _parse(item["created_at"])
                    age_hours = max(0.0, (now - created).total_seconds() / 3600.0) if created else 0.0
                    aging = min(float(aging_cap), age_hours * float(aging_per_hour))
                    return (float(item["priority"]) + aging, -int(item["id"]))

                row = max(rows, key=score)
                db.execute(
                    """
                    UPDATE jobs SET state='PREPROCESSING', lease_owner=?,
                        lease_expires=?, attempt=attempt+1, started_at=?, updated_at=?
                    WHERE id=?
                    """,
                    (worker_id, expires, now_text, now_text, row["id"]),
                )
                db.commit()
                return self._row(
                    db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
                )
            except Exception:
                db.rollback()
                raise

    def heartbeat(self, job_id, worker_id, lease_seconds=120, now=None):
        now = now or dt.datetime.now(dt.UTC)
        expires = _timestamp(now + dt.timedelta(seconds=lease_seconds))
        with self.pool.acquire() as db:
            cur = db.execute(
                "UPDATE jobs SET lease_expires=?, updated_at=? WHERE id=? AND lease_owner=? AND lease_expires > ?",
                (expires, _timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def set_state(self, job_id, worker_id, state, checkpoint=None, now=None,
                  lease_seconds=120):
        if state not in ACTIVE_STATES:
            raise ValueError("INVALID_JOB_STATE")
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            fields = ["state=?", "updated_at=?"]
            params = [state, _timestamp(now)]
            if checkpoint is not None:
                fields.append("checkpoint=?")
                params.append(json.dumps(checkpoint, ensure_ascii=False))
            fields += ["lease_expires=?"]
            params.append(_timestamp(now + dt.timedelta(seconds=lease_seconds)))
            params += [job_id, worker_id, _timestamp(now)]
            cur = db.execute(
                f"UPDATE jobs SET {', '.join(fields)} WHERE id=? AND lease_owner=? AND lease_expires > ?",
                params,
            )
            db.commit()
            return cur.rowcount == 1

    def checkpoint(self, job_id, worker_id, payload, now=None):
        job = self.get(job_id)
        if not job or job.get("lease_owner") != worker_id:
            return False
        return self.set_state(job_id, worker_id, job["state"], checkpoint=payload, now=now)

    def complete(self, job_id, worker_id, result, now=None):
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            cur = db.execute(
                """
                UPDATE jobs SET state='COMPLETED', result=?, error=NULL, lease_owner=NULL,
                    lease_expires=NULL, updated_at=?
                WHERE id=? AND lease_owner=? AND lease_expires > ?
                """,
                (json.dumps(result, ensure_ascii=False), _timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def flag(self, job_id, worker_id, reason, now=None):
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            cur = db.execute(
                """
                UPDATE jobs SET state='FLAGGED', error=?, lease_owner=NULL,
                    lease_expires=NULL, updated_at=?
                WHERE id=? AND lease_owner=? AND lease_expires > ?
                """,
                (str(reason)[:500], _timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def fail(self, job_id, worker_id, reason, now=None):
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            cur = db.execute(
                """
                UPDATE jobs SET state='FAILED', error=?, lease_owner=NULL,
                    lease_expires=NULL, updated_at=?
                WHERE id=? AND lease_owner=? AND lease_expires > ?
                """,
                (str(reason)[:500], _timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def retry_later(self, job_id, worker_id, reason, delay_seconds, now=None):
        now = now or dt.datetime.now(dt.UTC)
        job = self.get(job_id)
        if not job or job.get("lease_owner") != worker_id:
            return False
        if int(job["attempt"]) >= int(job["max_attempts"]):
            return self.fail(job_id, worker_id, reason, now=now)
        next_at = _timestamp(now + dt.timedelta(seconds=max(0.0, float(delay_seconds))))
        with self.pool.acquire() as db:
            cur = db.execute(
                """
                UPDATE jobs SET state='RETRY_WAIT', error=?, next_attempt_at=?,
                    lease_owner=NULL, lease_expires=NULL, updated_at=?
                WHERE id=? AND lease_owner=? AND lease_expires > ?
                """,
                (str(reason)[:500], next_at, _timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def requeue(self, job_id, worker_id, now=None):
        now = now or dt.datetime.now(dt.UTC)
        with self.pool.acquire() as db:
            cur = db.execute(
                """
                UPDATE jobs SET state='PENDING', attempt=MAX(0, attempt-1), lease_owner=NULL, lease_expires=NULL,
                    updated_at=? WHERE id=? AND lease_owner=? AND lease_expires > ?
                """,
                (_timestamp(now), job_id, worker_id, _timestamp(now)),
            )
            db.commit()
            return cur.rowcount == 1

    def close(self):
        self.pool.close()


class AdaptiveConcurrency:
    def __init__(self, start=2, maximum=4, adaptive=True):
        self.start = max(1, int(start))
        self.maximum = max(self.start, int(maximum))
        self.adaptive = bool(adaptive)
        self.current = self.start
        self.success_streak = 0

    def on_success(self):
        self.success_streak += 1
        if self.adaptive and self.current < self.maximum and self.success_streak >= 5:
            self.current += 1
            self.success_streak = 0

    def on_overload(self):
        self.success_streak = 0
        self.current = max(1, self.current - 1)


class Worker:
    def __init__(self, folder, handler, *, worker_id=None, workers=None,
                 max_workers=None, lease_seconds=120, now_fn=None, adaptive=True,
                 lane=None, aging_per_hour=DEFAULT_AGING_PER_HOUR, case_id=None):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.handler = handler
        self.worker_id = worker_id or f"worker-{hashlib.sha256(str(self.folder).encode()).hexdigest()[:8]}"
        config = QuotaManager(self.folder, create=False).config
        concurrency = config.get("concurrency", {})
        start = int(workers if workers is not None else concurrency.get("start", 2))
        maximum = int(max_workers if max_workers is not None else concurrency.get("max", 4))
        if lane == "inference":
            maximum = min(maximum, int(concurrency.get("max", 4)))
            if maximum < 1 or start < 1:
                raise ValueError("INVALID_WORKER_CONCURRENCY")
            start = min(start, maximum)
        self.limiter = AdaptiveConcurrency(start, maximum, adaptive)
        if lease_seconds <= 0:
            raise ValueError("INVALID_LEASE")
        self.lease_seconds = lease_seconds
        # Generic batch workers must never drain legal inference jobs implicitly.
        self.lane = lane or "deterministic"
        self.case_id = case_id
        self.last_outcome = None
        if getattr(handler, "legal_pilot", False) is True and (
                self.lane != "inference" or not case_id):
            raise ValueError("LEGAL_WORKER_REQUIRES_ONE_CASE")
        self.aging_per_hour = aging_per_hour
        self.now = now_fn or (lambda: dt.datetime.now(dt.UTC))
        self.store = JobStore(self.folder)

    def close(self):
        self.store.close()

    def _stop_requested(self):
        return (self.folder / "STOP").exists()

    def recover(self):
        return self.store.recover_expired(self.now())

    async def _execute(self, job):
        job_id, owner = job["id"], job["lease_owner"]

        def progress(state, checkpoint=None):
            if state not in PROGRESS_STATES:
                raise ValueError("INVALID_PROGRESS_STATE")
            if not self.store.set_state(job_id, owner, state, checkpoint=checkpoint,
                                        now=self.now(), lease_seconds=self.lease_seconds):
                raise ValueError("LEASE_LOST")

        async def renew():
            while True:
                await asyncio.sleep(self.lease_seconds / 3)
                if not self.store.heartbeat(job_id, owner, self.lease_seconds, now=self.now()):
                    return

        pulse = asyncio.create_task(renew())
        try:
            if inspect.iscoroutinefunction(self.handler):
                result = await self.handler(job, progress)
            else:
                result = await asyncio.to_thread(self.handler, job, progress)
            if self.lane == "inference":
                if not isinstance(result, dict) or not result or any(
                    result[key] != "AUTO_VERIFIED" for key in ("state", "status") if key in result
                ):
                    raise FlagJob("PILOT_AMBIGUOUS_RESULT")
                if getattr(self.handler, "legal_pilot", False) is True and (
                    result.get("case_id") != job["case_id"] or result.get("replay") != "HASH_BOUND"
                    or not result.get("draft_sha256") or not result.get("audit_sha256")
                ):
                    raise FlagJob("PILOT_MISSING_RECEIPT")
            payload = result if isinstance(result, dict) else {"value": result}
            return "OK" if self.store.complete(job_id, owner, payload, now=self.now()) else "LEASE_LOST"
        except RetryLater as retry:
            if not self.store.retry_later(job_id, owner, retry.reason, retry.delay_seconds, now=self.now()):
                return "LEASE_LOST"
            return "OVERLOAD" if str(retry.reason).lower().startswith(("rate", "overload", "quota")) else "RETRY"
        except FlagJob as flag:
            return "FLAG" if self.store.flag(job_id, owner, flag.reason, now=self.now()) else "LEASE_LOST"
        except Exception as error:
            reason = f"{type(error).__name__}:{error}"
            return "FAIL" if self.store.fail(job_id, owner, reason, now=self.now()) else "LEASE_LOST"
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)

    async def _one_inference(self, stop_event):
        def stopped():
            return self._stop_requested() or (stop_event is not None and stop_event.is_set())

        self.last_outcome = None
        if stopped():
            return 0
        candidates = [j for j in self.store.list_jobs()
                      if j["lane"] == "inference" and j["state"] in ("PENDING", "RETRY_WAIT")
                      and (self.case_id is None or j["case_id"] == self.case_id)]
        if not candidates:
            return 0
        if len(candidates) != 1:
            raise ValueError("PILOT_AMBIGUOUS_QUEUE")
        cid = candidates[0]["case_id"]
        with single_case(self.folder, cid, "worker"):
            if stopped():
                return 0
            job = self.store.claim(
                f"{self.worker_id}-{secrets.token_hex(16)}", self.lease_seconds, now=self.now(),
                lane="inference", case_id=cid, aging_per_hour=self.aging_per_hour,
            )
            if job is None:
                return 0
            if stopped() or job["id"] != candidates[0]["id"]:
                self.store.requeue(job["id"], job["lease_owner"], now=self.now())
                return 0
            outcome = await self._execute(job)
            self.last_outcome = outcome
            if outcome != "OK" or stopped():
                raise ValueError("PILOT_WORKER_NOT_ACCEPTED")
            return 1

    async def run_until_idle(self, *, stop_event=None, max_jobs=None, poll_interval=0.0):
        if self.lane == "inference":
            if max_jobs is not None and max_jobs <= 0:
                return 0
            return await self._one_inference(stop_event)
        self.recover()
        processed = 0
        active = {}
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if self._stop_requested():
                break
            while (
                len(active) < self.limiter.current
                and (max_jobs is None or processed + len(active) < max_jobs)
            ):
                job = self.store.claim(
                    f"{self.worker_id}-{secrets.token_hex(16)}", self.lease_seconds, now=self.now(),
                    lane=self.lane, aging_per_hour=self.aging_per_hour,
                )
                if not job:
                    break
                if self._stop_requested():
                    self.store.requeue(job["id"], job["lease_owner"], now=self.now())
                    break
                active[asyncio.create_task(self._execute(job))] = job["id"]
            if not active:
                break
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                active.pop(task, None)
                outcome = task.result()
                processed += 1
                if outcome == "OVERLOAD":
                    self.limiter.on_overload()
                elif outcome == "OK":
                    self.limiter.on_success()
            if poll_interval:
                await asyncio.sleep(poll_interval)
        if active:
            await asyncio.gather(*active)
        return processed


def make_legal_handler(folder, evidence_dir, ledger, models=None, client=None):
    """Build a sync worker handler that runs the existing Stages 3-5 pipeline.

    The handler loads private evidence only inside the worker process. Hermes
    coordinates job rows and summaries rather than carrying judgment text.
    """
    from . import agents, evidence as evidence_mod, gemini, indexed, privacy

    ledger_path = Path(ledger)
    rows, jobs = evidence_mod.sources(Path(evidence_dir), [ledger_path])
    states = {row["id"]: row for row in rows}
    model_list = list(models or ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"])
    output_folder = Path(folder)

    def handler(job, progress):
        case_id = job["case_id"]
        if case_id not in jobs:
            raise FlagJob("NO_PRIVATE_EVIDENCE")
        if states.get(case_id, {}).get("state") != "SOURCE_VERIFIED":
            raise FlagJob("SOURCE_NOT_VERIFIED")
        plan, spec, cache = jobs[case_id]
        try:
            screen = privacy.screen_packet(evidence_mod.packet(jobs[case_id]))
            # process_indexed checks the actual screened view before dispatch.
        except privacy.ScreenBlocked as exc:
            raise FlagJob(exc.code)
        except ValueError as exc:
            raise FlagJob(str(exc)[:200]) from exc
        limit = QuotaManager(output_folder, create=False).shared_limit("requests_per_day")
        if limit < 1:
            raise RetryLater("DAILY_LIMIT", 3600)
        tasks = agents.Tasks(
            output_folder, model_list, limit,
            client=client or gemini.Gemini(output_folder),
        )
        try:
            _draft, metrics, _stats = indexed.process_indexed(
                jobs[case_id], tasks, screen, output_folder, case_id,
                router=model_router_for(output_folder), progress=progress,
            )
            # A model result alone cannot complete a legal job.
            from .run import require_machine_result
            from pipelines.cases import review
            if (review.digest(_draft) != metrics["draft_sha256"]
                    or not metrics.get("audit_sha256")):
                raise FlagJob("PILOT_DRAFT_OR_AUDIT_MISMATCH")
            row = dict(metrics, id=case_id, state="AUTO_VERIFIED")
            require_machine_result([row], jobs, output_folder, case_id)
            return {
                "case_id": case_id,
                "replay": "HASH_BOUND",
                "audit_sha256": metrics["audit_sha256"],
                "claims_checked": metrics.get("claims_checked"),
                "attempts": metrics.get("attempts"),
                "auditor_model": metrics.get("auditor_model"),
                "writer_model": metrics.get("writer_model"),
                "draft_sha256": metrics.get("draft_sha256"),
            }
        except agents.Pending as exc:
            code = str(exc)
            if code == "CHECK_PREVIOUS_ATTEMPT":
                raise FlagJob("RESERVATION_RECONCILIATION_REQUIRED") from exc
            if code in ("DAILY_LIMIT", "MODEL_DAILY_LIMIT", "PROJECT_DAILY_LIMIT"):
                raise RetryLater(code, 3600)
            if code in ("RATE_LIMIT_RPM", "MODEL_RATE_LIMIT_RPM", "INPUT_TOKEN_LIMIT",
                        "MODEL_INPUT_TOKEN_LIMIT", "QUOTA_EXHAUSTED"):
                raise RetryLater(code, 60)
            if code == "STOPPED":
                raise RetryLater("STOPPED", 60)
            if code in ("BUDGET_RESERVED_FOR_AUDITOR",):
                raise RetryLater(code, 1800)
            raise RetryLater(code, 300)
        except (ValueError, KeyError, TypeError) as error:
            raise FlagJob(str(error)[:300])

    handler.legal_pilot = True
    return handler


def model_router_for(folder):
    from . import model_router
    return model_router.ModelRouter(folder)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--max-workers", type=int, default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--evidence-dir", type=Path, default=None)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--models", nargs="+", default=None)
    parser.add_argument("--lane", choices=["deterministic", "inference"], default=None)
    args = parser.parse_args(argv)

    if len(args.case) != 1:
        print("Worker requires one explicit --case.", file=sys.stderr)
        return 2
    if (args.lane == "deterministic" or not args.evidence_dir or not args.ledger
            or not args.evidence_dir.is_dir() or not args.ledger.is_file()):
        print("Worker requires an inference handler, evidence directory and ledger.", file=sys.stderr)
        return 2
    output = args.folder.resolve()
    source = args.evidence_dir.resolve()
    if (output.is_relative_to(Path(__file__).resolve().parents[2]) or output.is_relative_to(source)
            or source.is_relative_to(output)):
        print("Choose a separate private worker output directory.", file=sys.stderr)
        return 2
    from .preflight import assert_safe_to_run
    try:
        assert_safe_to_run()
    except ValueError as exc:
        print("Worker blocked:", str(exc)[:200], file=sys.stderr)
        return 2

    stop_event = asyncio.Event()
    loop = asyncio.new_event_loop()
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass
        QuotaManager(args.folder)  # ensure default quota-config.json exists
        handler = make_legal_handler(args.folder, args.evidence_dir, args.ledger, models=args.models)
        worker = Worker(
            args.folder,
            handler=handler,
            workers=args.workers,
            max_workers=args.max_workers,
            lane="inference", case_id=args.case[0],
        )
        try:
            processed = loop.run_until_complete(
                worker.run_until_idle(stop_event=stop_event, max_jobs=1)
            )
            if processed != 1 or worker.last_outcome != "OK" or stop_event.is_set():
                print("Worker blocked: no accepted result.", file=sys.stderr)
                return 2
        except (ValueError, OSError, KeyError, TypeError):
            print("Worker blocked: private review required.", file=sys.stderr)
            return 2
        finally:
            worker.close()
    finally:
        loop.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())