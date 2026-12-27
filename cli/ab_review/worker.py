"""Resumable, low-volume shadow worker. This module has no downloader access."""

import hashlib
import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .identify import VERSION, catalog, predict

PAUSE = {
    "http_401",
    "http_402",
    "http_403",
    "http_429",
    "missing_key",
    "unsafe_key_permissions",
}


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
    if path.is_symlink() or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise ValueError("use a private job database")
    db = sqlite3.connect(str(path), timeout=10)
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if tables - {"jobs", "attempts"}:
        db.close()
        raise ValueError("unrelated database")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            tag TEXT PRIMARY KEY, state TEXT NOT NULL, due INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0, report TEXT
        );
        CREATE TABLE IF NOT EXISTS attempts (
            tag TEXT NOT NULL, attempt INTEGER NOT NULL, ts INTEGER NOT NULL,
            report TEXT NOT NULL, PRIMARY KEY(tag,attempt)
        );
    """)
    return db


def claim(db, tag, now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO jobs(tag,state) VALUES (?,'queued')", (tag,))
        updated = db.execute(
            """UPDATE jobs SET state='running', due=?, attempt=attempt+1
                              WHERE tag=? AND state!='done' AND due<=?""",
            (now + 300, tag, now),
        )
        if updated.rowcount:
            return db.execute(
                "SELECT attempt FROM jobs WHERE tag=?", (tag,)
            ).fetchone()[0]


def transient(error):
    return (
        error in PAUSE
        or error in ("http_408", "empty_or_truncated")
        or error.startswith(("network_", "http_5"))
    )


def finish(db, tag, attempt, report, now):
    retry = transient(report.get("error", "")) and attempt < 3
    state = "retry" if retry else "done"
    due = now + (60 if attempt == 1 else 300) if retry else 0
    data = json.dumps(report, ensure_ascii=False)
    with db:
        updated = db.execute(
            """UPDATE jobs SET state=?,due=?,report=?
                              WHERE tag=? AND attempt=? AND state='running'""",
            (state, due, data, tag, attempt),
        )
        if updated.rowcount:
            db.execute(
                "INSERT INTO attempts VALUES (?,?,?,?)", (tag, attempt, now, data)
            )
        return updated.rowcount


def run(snapshot, path, level, concurrency, evaluate=predict):
    works = catalog(snapshot["rules"])
    jobs = list(zip(keys(snapshot, level), snapshot["sample"]))
    connect(path).close()
    stop = threading.Event()

    def process(job):
        if stop.is_set():
            return "paused"
        tag, row = job
        db = connect(path)
        try:
            attempt = claim(db, tag, int(time.time()))
            if not attempt:
                return "cached_or_not_due"
            start = time.monotonic()
            if attempt > 3:
                report = {"error": "abandoned_repeatedly"}
            else:
                report = evaluate(row["title"], works, level)
            report["seconds"] = round(time.monotonic() - start, 3)
            error = report.get("error", "")
            if error in PAUSE:
                stop.set()
            if not finish(db, tag, attempt, report, int(time.time())):
                return "lease_expired"
            return error or "predicted"
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for pos, status in enumerate(pool.map(process, jobs), 1):
            if pos % 10 == 0 or status not in (
                "predicted",
                "cached_or_not_due",
                "paused",
            ):
                print(pos, status, flush=True)
    return not stop.is_set()


def complete(snapshot, path, level):
    db = connect(path)
    try:
        return all(
            db.execute(
                "SELECT 1 FROM jobs WHERE tag=? AND state='done'", (tag,)
            ).fetchone()
            for tag in keys(snapshot, level)
        )
    finally:
        db.close()
