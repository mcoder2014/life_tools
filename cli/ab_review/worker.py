"""Resumable, low-volume shadow worker. This module has no downloader access."""

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

from .identify import VERSION, catalog, predict
from .transport import PAUSE, UNKNOWN, Metered
from .validation import loads

REVIEW = {
    "model_unsure",
    "model_disagreement",
    "no_consensus",
    "empty_catalog",
    "episode_uncertain",
    "season_conflict",
    "private_or_invalid_input",
    "season_outside_candidate",
    "unknown_candidate",
}
TERMINAL = {"done", "review", "failed", "unknown"}


def disposition(report):
    error = report.get("error")
    if not error:
        return "done" if report.get("selected") else "failed"
    if error in REVIEW:
        return "review"
    if error in UNKNOWN:
        return "unknown"
    return "failed"


@contextmanager
def exclusive(path):
    # Keep the lock for the whole live command, including all inbox scans.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("unsafe lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another worker holds this state") from None
        yield
    finally:
        os.close(fd)


def fingerprint(obj):
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def keys(snapshot, level):
    version = fingerprint([VERSION, level, snapshot["rules"]])
    return [
        fingerprint([version, item["release"], item["title"]])
        for item in snapshot["sample"]
    ]


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    mode = path.lstat()
    if (
        not stat.S_ISREG(mode.st_mode)
        or mode.st_uid != os.getuid()
        or mode.st_mode & 0o077
    ):
        raise ValueError("use a private job database")
    db = sqlite3.connect(str(path), timeout=10)
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if tables - {"jobs", "attempts", "calls"}:
        db.close()
        raise ValueError("unrelated database")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            tag TEXT PRIMARY KEY, state TEXT NOT NULL, due INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0, report TEXT, streak INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS attempts (
            tag TEXT NOT NULL, attempt INTEGER NOT NULL, ts INTEGER NOT NULL,
            report TEXT NOT NULL, PRIMARY KEY(tag,attempt)
        );
        CREATE TABLE IF NOT EXISTS calls(
            id INTEGER PRIMARY KEY, tag TEXT NOT NULL, attempt INTEGER NOT NULL, ts INTEGER NOT NULL,
            kind TEXT NOT NULL,status TEXT NOT NULL,reserved INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS calls_time ON calls(ts);
        CREATE INDEX IF NOT EXISTS calls_job ON calls(tag,attempt);
    """)
    if "streak" not in {col[1] for col in db.execute("PRAGMA table_info(jobs)")}:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ALTER TABLE jobs ADD COLUMN streak INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE jobs SET streak=attempt")
            for tag, state, body in db.execute(
                "SELECT tag,state,report FROM jobs"
            ).fetchall():
                if state == "done":
                    db.execute(
                        "UPDATE jobs SET state=? WHERE tag=?",
                        (disposition(loads(body)), tag),
                    )
                if state == "running":
                    db.execute(
                        "UPDATE jobs SET state='unknown',report=? WHERE tag=?",
                        (json.dumps({"error": "call_interrupted"}), tag),
                    )
    return db


def claim(db, tag, now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO jobs(tag,state) VALUES (?,'queued')", (tag,))
        state, due, number, streak = db.execute(
            "SELECT state,due,attempt,streak FROM jobs WHERE tag=?", (tag,)
        ).fetchone()
        if state in TERMINAL or due > now:
            return None
        if state == "running":
            # A killed process may already have incurred a charge. Never resubmit blindly.
            charged = db.execute(
                "SELECT 1 FROM calls WHERE tag=? AND attempt=? LIMIT 1", (tag, number)
            ).fetchone()
            report = json.dumps(
                {"error": "call_interrupted" if charged else "abandoned"}
            )
            db.execute(
                "INSERT OR IGNORE INTO attempts VALUES(?,?,?,?)",
                (tag, number, now, report),
            )
            if charged or streak >= 3:
                if not charged:
                    report = json.dumps({"error": "abandoned_repeatedly"})
                db.execute(
                    "UPDATE jobs SET state=?,due=0,report=? WHERE tag=?",
                    ("unknown" if charged else "failed", report, tag),
                )
                return None
        db.execute(
            """UPDATE jobs SET state='running',due=?,attempt=attempt+1,streak=streak+1,
                      report=NULL WHERE tag=?""",
            (now + 300, tag),
        )
        return number + 1


def requeue(db, tag):
    """Only explicit retries reset the retry count, never the fencing token."""
    with db:
        changed = db.execute(
            """UPDATE jobs SET state='queued',streak=0,due=0,report=NULL
                              WHERE tag=? AND state IN ('failed','unknown','paused')""",
            (tag,),
        )
        if not changed.rowcount:
            raise ValueError("record not eligible for retry")


def transient(error):
    return error in (
        "http_408",
        "empty_or_truncated",
        "invalid_JSONDecodeError",
        "invalid_IndexError",
    ) or error.startswith(("network_", "http_5"))


def finish(db, tag, attempt, report, now):
    error = report.get("error", "")
    data = json.dumps(report, ensure_ascii=False)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT streak FROM jobs WHERE tag=? AND attempt=? AND state='running'",
            (tag, attempt),
        ).fetchone()
        if not row:
            return 0
        streak = row[0]
        state = disposition(report)
        due = 0
        if error in ("daily_limit", "budget_exhausted"):
            state = "paused"
            due = now - now % 86400 + 86400
        elif streak < 3 and (error in PAUSE or transient(error)):
            state = "paused" if error in PAUSE else "retry"
            due = now + (60 if streak == 1 else 300)
        db.execute(
            "UPDATE jobs SET state=?,due=?,report=? WHERE tag=?",
            (state, due, data, tag),
        )
        db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (tag, attempt, now, data))
        return 1


class FailureGuard:
    """Keep the stop signal across all snapshots in one listener session."""

    def __init__(self):
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.consecutive = 0

    def observe(self, result):
        with self.lock:
            if disposition(result) in ("failed", "unknown"):
                self.consecutive += 1
            else:
                self.consecutive = 0
            if result.get("error") in PAUSE or self.consecutive >= 3:
                self.stop.set()


def run(
    snapshot,
    path,
    level,
    concurrency,
    evaluate=None,
    *,
    only=None,
    guard=None,
    **limits,
):
    works = catalog(snapshot["rules"])
    jobs = {
        tag: row
        for tag, row in zip(keys(snapshot, level), snapshot["sample"])
        if only is None or tag == only
    }
    connect(path).close()
    guard = guard or FailureGuard()
    stop = guard.stop

    def process(job):
        if stop.is_set():
            return "paused"
        tag, row = job
        with closing(connect(path)) as db:
            attempt = claim(db, tag, int(time.time()))
            if not attempt:
                return "cached_or_not_due"
            start = time.monotonic()
            if evaluate is None:
                io = Metered(db, tag, attempt, stop, **limits)
                result = predict(row["title"], works, level, io=io)
            else:
                result = evaluate(row["title"], works, level)
            result = {**result, "seconds": round(time.monotonic() - start, 3)}
            error = result.get("error", "")
            guard.observe(result)
            if not finish(db, tag, attempt, result, int(time.time())):
                return "lease_expired"
            return error or "predicted"

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        try:
            for pos, status in enumerate(pool.map(process, jobs.items()), 1):
                if pos % 10 == 0 or status not in (
                    "predicted",
                    "cached_or_not_due",
                    "paused",
                ):
                    print(pos, status, flush=True)
        except BaseException:
            stop.set()
            raise
    return not stop.is_set()


def states(snapshot, path, level):
    with closing(connect(path)) as db:
        for tag in keys(snapshot, level):
            item = db.execute("SELECT state FROM jobs WHERE tag=?", (tag,)).fetchone()
            yield item[0] if item else "pending"


def complete(snapshot, path, level):
    return all(state in TERMINAL for state in states(snapshot, path, level))
