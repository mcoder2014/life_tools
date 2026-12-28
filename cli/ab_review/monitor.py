"""One unattended scan of a local, read-only AB database. Run from a timer."""

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

from . import __main__ as cli
from . import feed, sample, worker
from .evidence import load, save
from .sources import EPISODE_SITES, Fault, key

BACKOFF = 1800


def heartbeat(args, state):
    path = cli.notice_file(args.notice_dir, "health.json", args.notice_gid)
    if path.exists() and set(load(path)) != {"version", "time", "state"}:
        raise ValueError("unrelated status file")
    save(
        path,
        {"version": 1, "time": int(time.time()), "state": state},
        replace=path.exists(),
        notice_gid=args.notice_gid,
    )


def prepare(args):
    root = args.runtime
    if args.init:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cli.private(root)
    for name in ("inbox", "outbox", "archive"):
        path = root / name
        if args.init:
            path.mkdir(mode=0o700, exist_ok=True)
        cli.private(path)
        if not path.is_dir():
            raise ValueError("expected directory")
    if (
        args.notice_dir.resolve() == root.resolve()
        or root.resolve() in args.notice_dir.resolve().parents
        or args.notice_dir.resolve() in root.resolve().parents
    ):
        raise ValueError("use separate notice and state trees")
    cli.notice_file(args.notice_dir, "health.json", args.notice_gid)
    args.pages = root / "pages.json"
    args.state = root / "reviews.sqlite"
    args.outbox = root / "outbox"
    args.auto = True
    args.live = not args.init
    args.workers = 1
    args.level = "balanced"
    args.guard = worker.FailureGuard()
    args.timeout = 120


def archive(path, folder):
    # Never drop an unreported task. If interrupted between link and unlink,
    # a later scan can finish the same operation without a second paid vote.
    target = folder / path.name
    try:
        os.link(path, target)
    except FileExistsError:
        if target.is_symlink() or not path.samefile(target):
            raise ValueError("unrelated archive")
    path.unlink()


def tick(args):
    inbox = args.runtime / "inbox"
    cursor = args.runtime / "seen.json"
    if args.init:
        if cursor.exists() or args.state.exists() or any(inbox.iterdir()):
            raise ValueError("refusing to reinitialize existing jobs")
        if not args.pages.exists():
            save(args.pages, {})
    cli.private(args.pages)
    # Read the catalog, torrent rows and native offset signals in one transaction.
    snapshot = sample.snapshot(args.database, 0, 0, audit=True)
    count = feed.enqueue(snapshot, cursor, inbox, init=args.init)
    if args.init:
        print("Baseline ready. No records submitted.")
        return
    print("New records", count, flush=True)
    cooldown = args.runtime / "pause.json"
    if cooldown.exists() and load(cooldown)["until"] > time.time():
        heartbeat(args, "paused")
        return
    key()
    status = "ok"
    for path in sorted(inbox.glob("delta-*.json")):
        try:
            cli.private(path)
            args.notice_ok = True
            if cli.process(path, args):
                if args.notice_ok:
                    archive(path, args.runtime / "archive")
                else:
                    status = "error"
            elif args.result_code == 3:
                status = "paused"
        except (ValueError, LookupError, TypeError, OSError, RecursionError) as exc:
            # Leave this input for the next run; don't block other snapshots.
            print("Batch error", type(exc).__name__, file=sys.stderr)
            status = "error"
    heartbeat(args, status)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--database", type=Path, required=True)
    p.add_argument("--notice-dir", type=Path, required=True)
    p.add_argument(
        "--notice-gid",
        type=int,
        help="only for a dedicated group-readable directory owned by the worker",
    )
    p.add_argument("--fetch-site", choices=EPISODE_SITES, required=True)
    p.add_argument("--daily-limit", type=int, default=120)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--init", action="store_true", help="baseline only; does not bill or notify"
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="process new entries, can incur DeepSeek charges",
    )
    args = p.parse_args()
    if args.daily_limit < 1:
        p.error("--daily-limit must be positive")
    prepare(args)
    with worker.exclusive(args.state):
        try:
            tick(args)
        except Fault:
            save(
                args.runtime / "pause.json",
                {"until": int(time.time()) + BACKOFF},
                replace=True,
            )
            heartbeat(args, "paused")
            print("Model requests paused. Next check in 30 minutes.", file=sys.stderr)
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            TypeError,
            LookupError,
            RecursionError,
        ):
            if not args.init:
                heartbeat(args, "error")
            raise


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        LookupError,
        RecursionError,
    ) as exc:
        sys.exit("Monitor failed: " + type(exc).__name__)
