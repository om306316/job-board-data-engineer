import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .digest import dated, local_date, render
from .eligibility import confirmed, evaluate
from .models import Coverage, Job, now


class StateError(RuntimeError):
    pass


@contextmanager
def run_lock(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / "tracker.lock").open("a+b")
    handle.seek(0, os.SEEK_END)
    if not handle.tell():
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    acquired = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as exc:
            raise StateError("Another tracker operation holds the state lock") from exc
        yield
    finally:
        if acquired:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.directory / "tracker.sqlite3"), timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, started TEXT NOT NULL, finished TEXT, status TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS coverage (
                run_id TEXT REFERENCES runs(id), company TEXT, status TEXT NOT NULL,
                source TEXT NOT NULL, seen INTEGER NOT NULL, eligible INTEGER NOT NULL,
                errors TEXT NOT NULL, failure_kind TEXT, PRIMARY KEY(run_id, company));
            CREATE TABLE IF NOT EXISTS jobs (
                company TEXT, job_id TEXT, url TEXT NOT NULL, data TEXT NOT NULL,
                first_discovered TEXT NOT NULL, last_checked TEXT NOT NULL,
                last_verified TEXT, active INTEGER NOT NULL, eligible INTEGER NOT NULL,
                notification_status TEXT NOT NULL DEFAULT 'unnotified',
                PRIMARY KEY(company, job_id));
            CREATE INDEX IF NOT EXISTS job_url ON jobs(company, url);
            CREATE TABLE IF NOT EXISTS urls (
                company TEXT, job_id TEXT, url TEXT,
                PRIMARY KEY(company, job_id, url),
                FOREIGN KEY(company,job_id) REFERENCES jobs(company,job_id));
            CREATE TABLE IF NOT EXISTS outbox (
                id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT NOT NULL, receipt TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS outbox_jobs (
                digest_id TEXT REFERENCES outbox(id), company TEXT, job_id TEXT,
                PRIMARY KEY(digest_id,company,job_id),
                FOREIGN KEY(company,job_id) REFERENCES jobs(company,job_id));
        """)
        if "failure_kind" not in {row["name"] for row in self.db.execute("PRAGMA table_info(coverage)")}:
            self.db.execute("ALTER TABLE coverage ADD COLUMN failure_kind TEXT")
            self.db.commit()
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(coverage)")}
        for name, definition in (("needs_review", "INTEGER NOT NULL DEFAULT 0"),
                                 ("scope", "TEXT NOT NULL DEFAULT 'full_inventory'"),
                                 ("attempted_at", "TEXT"), ("inventory_count", "INTEGER")):
            if name not in columns:
                self.db.execute("ALTER TABLE coverage ADD COLUMN " + name + " " + definition)
        if "notified_at" not in {row["name"] for row in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN notified_at TEXT")
        if "baseline" not in {row["name"] for row in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN baseline INTEGER NOT NULL DEFAULT 0")
        self.db.commit()

    def close(self):
        self.db.close()

    def recover(self):
        # The caller owns the process lock, so these cannot belong to a live operation.
        with self.db:
            self.db.execute("UPDATE runs SET status='interrupted',finished=? WHERE status='running'", (now(),))
            ids = self.db.execute("SELECT id FROM outbox WHERE status='sending'").fetchall()
            for row in ids:
                self._set_state(row["id"], "uncertain", error="Process ended before acceptance was recorded")

    def start_run(self):
        identifier = str(uuid.uuid4())
        with self.db:
            self.db.execute("INSERT INTO runs VALUES (?,?,NULL,'running')", (identifier, now()))
        return identifier

    def save_run(self, identifier, coverages, _reclassification=False, prepare_digest=True):
        timestamp = now()
        if _reclassification:
            row = self.db.execute("SELECT finished FROM runs WHERE id=?", (identifier,)).fetchone()
            if not row or not row["finished"]:
                raise StateError("Only a finished source snapshot can be reclassified")
            timestamp = row["finished"]
        current = []
        with self.db:
            first_scan = not _reclassification and not self.db.execute(
                "SELECT 1 FROM runs WHERE status IN ('complete','incomplete') LIMIT 1").fetchone()
            for coverage in coverages:
                if _reclassification:
                    self.db.execute("""UPDATE coverage SET eligible=?,needs_review=?
                                       WHERE run_id=? AND company=?""",
                                    (coverage.eligible, coverage.needs_review, identifier, coverage.company))
                else:
                    self.db.execute("""INSERT INTO coverage
                                (run_id,company,status,source,seen,eligible,errors,failure_kind,needs_review,scope,
                                 attempted_at,inventory_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (identifier, coverage.company, coverage.status, coverage.source,
                                 coverage.seen, coverage.eligible, json.dumps(coverage.errors), coverage.failure_kind,
                                 coverage.needs_review, coverage.scope, coverage.attempted_at, coverage.inventory_count))
                seen = set()
                for job in coverage.jobs:
                    seen.add(job.job_id)
                    eligible = confirmed(job)
                    if not job.verified and coverage.status != "complete" and not _reclassification:
                        retained = self.db.execute("""UPDATE jobs SET last_checked=?
                            WHERE company=? AND job_id=? AND active=1 AND eligible=1""",
                                                   (timestamp, job.company, job.job_id))
                        if retained.rowcount:
                            continue
                    data = json.dumps(job.data(), ensure_ascii=False)
                    self.db.execute("""
                        INSERT INTO jobs(company,job_id,url,data,first_discovered,last_checked,
                                         last_verified,active,eligible,baseline)
                        VALUES (?,?,?,?,?,?,?,1,?,?)
                        ON CONFLICT(company,job_id) DO UPDATE SET
                            url=excluded.url,data=excluded.data,last_checked=excluded.last_checked,
                            last_verified=COALESCE(excluded.last_verified,jobs.last_verified),
                            active=1,eligible=excluded.eligible
                    """, (job.company, job.job_id, job.url, data, timestamp, timestamp,
                          timestamp if job.verified else None, int(eligible), int(first_scan and eligible)))
                    self.db.execute("INSERT OR IGNORE INTO urls VALUES (?,?,?)",
                                    (job.company, job.job_id, job.url))
                    if eligible:
                        current.append(job)
                if not _reclassification and coverage.status == "complete" and coverage.scope == "full_inventory":
                    for row in self.db.execute("SELECT job_id FROM jobs WHERE company=?",
                                               (coverage.company,)).fetchall():
                        if row["job_id"] not in seen:
                            self.db.execute(
                                "UPDATE jobs SET active=0,eligible=0,last_checked=? WHERE company=? AND job_id=?",
                                (timestamp, coverage.company, row["job_id"]))
            self.db.execute("UPDATE runs SET status=?,finished=? WHERE id=?",
                            ("complete" if all(c.status == "complete" for c in coverages)
                             else "incomplete", timestamp, identifier))
            if not prepare_digest:
                return None
            # Pending/definitely-rejected digests can be rebuilt. Accepted/uncertain
            # membership is never silently made eligible for resend.
            reusable = self.db.execute(
                "SELECT id FROM outbox WHERE status='pending'" if _reclassification else
                "SELECT id FROM outbox WHERE status IN ('pending','failed')").fetchall()
            for row in reusable:
                self._set_state(row["id"], "superseded")
            available = []
            for job in current:
                state = self.db.execute("SELECT notification_status FROM jobs WHERE company=? AND job_id=?",
                                        (job.company, job.job_id)).fetchone()[0]
                if state == "unnotified":
                    available.append(job)
            payload = render(available, discoveries=self.discoveries(available))
            if payload:
                digest_id = str(uuid.uuid4())
                payload["digest_id"] = digest_id
                payload["idempotency_key"] = digest_id
                payload["run_id"] = identifier
                payload["coverage"] = [
                    {"company": c.company, "status": c.status, "seen": c.seen,
                     "eligible": c.eligible, "errors": c.errors,
                     "failure_kind": c.failure_kind, "needs_review": c.needs_review,
                     "scope": c.scope} for c in coverages]
                self.db.execute("INSERT INTO outbox VALUES (?,?, 'pending',?,NULL,NULL)",
                                (digest_id, now() if _reclassification else timestamp,
                                 json.dumps(payload, ensure_ascii=False)))
                for job in available:
                    self.db.execute("INSERT INTO outbox_jobs VALUES (?,?,?)",
                                    (digest_id, job.company, job.job_id))
                    self.db.execute("UPDATE jobs SET notification_status='pending' WHERE company=? AND job_id=?",
                                    (job.company, job.job_id))
                return digest_id
        return None

    def reclassify_latest(self):
        run = self.db.execute("SELECT id,finished FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        if not run or not run["finished"]:
            raise StateError("A finished source snapshot is required")
        coverages = []
        for row in self.db.execute("SELECT * FROM coverage WHERE run_id=?", (run["id"],)):
            jobs = [Job(**json.loads(item["data"])) for item in self.db.execute(
                "SELECT data FROM jobs WHERE company=? AND last_checked=? AND active=1",
                (row["company"], run["finished"]))]
            confirmed, review = 0, 0
            for job in jobs:
                if evaluate(job):
                    confirmed += 1
                elif job.verified and job.tier == "needs_review":
                    review += 1
            coverages.append(Coverage(row["company"], row["status"], row["source"], row["seen"],
                                      confirmed, json.loads(row["errors"]), jobs, row["failure_kind"],
                                      review, row["scope"]))
        return self.save_run(run["id"], coverages, _reclassification=True)

    def _set_state(self, identifier, state, receipt=None, error=None):
        self.db.execute("UPDATE outbox SET status=?,receipt=?,error=? WHERE id=?",
                        (state, receipt, error, identifier))
        notification = {"accepted": "accepted", "sending": "sending", "uncertain": "uncertain",
                        "failed": "failed", "superseded": "unnotified"}[state]
        self.db.execute("""
            UPDATE jobs SET notification_status=? WHERE (company,job_id) IN
                (SELECT company,job_id FROM outbox_jobs WHERE digest_id=?)
        """, (notification, identifier))
        if state == "accepted":
            self.db.execute("""UPDATE jobs SET notified_at=COALESCE(notified_at,?)
                            WHERE (company,job_id) IN
                            (SELECT company,job_id FROM outbox_jobs WHERE digest_id=?)""",
                            (now(), identifier))

    def pending(self):
        row = self.db.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY created DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def discoveries(self, jobs):
        return {(j.company, j.job_id): self.db.execute(
            "SELECT first_discovered FROM jobs WHERE company=? AND job_id=?", (j.company, j.job_id)
        ).fetchone()[0] for j in jobs}

    def pending_members(self, identifier, payload):
        run = self.db.execute("SELECT id,finished FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        if not run or not run["finished"] or run["id"] != payload.get("run_id") or not (
                dated(run["finished"]) and dated(run["finished"]).date().isoformat() == local_date()):
            raise StateError("Pending digest is stale; refresh before delivery")
        rows = self.db.execute("""SELECT j.data,j.company,j.job_id FROM jobs j JOIN outbox_jobs o
                                 ON j.company=o.company AND j.job_id=o.job_id WHERE o.digest_id=?
                                 AND j.active=1 AND j.eligible=1 AND j.notification_status='pending'
                                 AND j.last_verified=?""", (identifier, run["finished"])).fetchall()
        jobs = [Job(**json.loads(row["data"])) for row in rows]
        if not jobs or len(jobs) != payload.get("job_count") or not all(
                (job.company, job.job_id) == (row["company"], row["job_id"]) and confirmed(job)
                for job, row in zip(jobs, rows)):
            raise StateError("Pending digest is no longer verified and eligible; refresh before delivery")
        return jobs

    def needs_review(self):
        latest = self.db.execute("SELECT id FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        if not latest:
            return []
        rows = self.db.execute("""SELECT j.data FROM jobs j JOIN runs r ON j.last_checked=r.finished
                                  WHERE r.id=? AND j.active=1""", (latest["id"],))
        return [data for data in (json.loads(row["data"]) for row in rows)
                if data.get("verified") and data.get("tier") == "needs_review"]

    def claim(self, identifier):
        with self.db:
            row = self.db.execute("SELECT * FROM outbox WHERE id=?", (identifier,)).fetchone()
            if not row or row["status"] != "pending":
                raise StateError("Only a pending digest can be claimed")
            payload = json.loads(row["payload"])
            jobs = self.pending_members(identifier, payload)
            payload.update(render(jobs, discoveries=self.discoveries(jobs)))
            self._set_state(identifier, "sending")
            return payload

    def resolve(self, identifier, outcome, receipt=None):
        if outcome not in ("accepted", "not-accepted", "uncertain"):
            raise StateError("Unknown delivery outcome")
        with self.db:
            row = self.db.execute("SELECT status FROM outbox WHERE id=?", (identifier,)).fetchone()
            if not row or row["status"] not in ("sending", "uncertain"):
                raise StateError("Only sending/uncertain digests can be resolved")
            if outcome == "accepted" and not receipt:
                raise StateError("Acceptance requires a provider receipt/reference")
            state = "failed" if outcome == "not-accepted" else outcome
            self._set_state(identifier, state, receipt=receipt,
                            error="Definite rejection; retry only after next verified run"
                            if state == "failed" else
                            "Delivery unverified; reconcile before retry" if state == "uncertain" else None)

    def status(self):
        latest = self.db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT 1").fetchone()
        coverage = []
        if latest:
            for row in self.db.execute("SELECT * FROM coverage WHERE run_id=? ORDER BY company", (latest["id"],)):
                item = dict(row)
                item["errors"] = json.loads(item["errors"])
                coverage.append(item)
        return {"latest_run": dict(latest) if latest else None, "coverage": coverage,
                "outbox": [dict(row) for row in self.db.execute(
                    "SELECT id,created,status FROM outbox ORDER BY created")]}
