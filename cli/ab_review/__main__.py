"""Review a snapshot, or watch a private inbox of immutable snapshot files."""

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

from .evidence import load, save
from .identify import LEVELS
from .report import reconcile
from .sources import Fault, key
from .worker import complete, fingerprint, run


def process(path, args):
    data = load(path)
    count = len(data["sample"])
    if data.get("version") != 1 or not 1 <= count <= 1000 or not data["rules"]:
        raise Fault(
            "expected a v1 snapshot of 1 to 1000 releases with a nonempty catalog"
        )
    if not args.live:
        print("Sample size:", count, "Level:", args.level)
        print("Dry run. No paid requests. Use --live to process outstanding rows.")
        return True
    if not complete(data, args.state, args.level):
        if not run(data, args.state, args.level, args.workers):
            raise Fault(
                "Paused. Check credentials, quota or rate limits before resuming."
            )
        if not complete(data, args.state, args.level):
            return False
    if args.outbox:
        summary, details = reconcile(
            data,
            args.state,
            args.level,
            load(args.pages) if args.pages else {},
            load(args.bindings) if args.bindings else {},
            {},
        )
        # Immutable reports: reprocessing the same task after a restart is a no-op.
        private(args.outbox)
        output = args.outbox / (fingerprint([data, details]) + ".json")
        if not output.exists():
            save(output, {"summary": summary, "details": details})
    return True


def private(path):
    attrs = path.lstat()
    if path.is_symlink() or attrs.st_uid != os.getuid() or attrs.st_mode & 0o077:
        raise Fault("unsafe_inbox_permissions")


def scan(args, finished):
    private(args.snapshot)
    for path in sorted(args.snapshot.glob("*.json")):
        private(path)
        attrs = path.stat()
        stamp = (attrs.st_ino, attrs.st_mtime_ns, attrs.st_size)
        if not path.is_file() or finished.get(path) == stamp:
            continue
        if process(path, args):
            finished[path] = stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "snapshot", type=Path, help="snapshot JSON or private directory with --watch"
    )
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument(
        "--outbox", type=Path, help="private directory for per-batch review reports"
    )
    parser.add_argument("--pages", type=Path, help="local source cache for --outbox")
    parser.add_argument(
        "--bindings", type=Path, help="approved series mappings for --outbox"
    )
    parser.add_argument("--level", choices=LEVELS, default="balanced")
    parser.add_argument("--workers", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--live", action="store_true", help="allow paid DeepSeek requests"
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="process new *.json in a dedicated inbox until interrupted",
    )
    args = parser.parse_args()
    if (args.pages or args.bindings) and not args.outbox:
        parser.error("--pages and --bindings only apply to --outbox")
    if args.outbox:
        if not args.outbox.is_dir() or args.snapshot.resolve() == args.outbox.resolve():
            parser.error("--outbox requires a separate private directory")
        private(args.outbox)
    if args.live:
        key()
    if args.watch:
        if not args.live or not args.snapshot.is_dir():
            parser.error("--watch requires a private inbox and --live")
        finished = {}
        while True:
            scan(args, finished)
            time.sleep(15)
    elif not process(args.snapshot, args):
        sys.exit("Some jobs are pending. Re-run after their retry delay.")


if __name__ == "__main__":
    try:
        main()
    except Fault as exc:
        sys.exit(str(exc))
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
    ) as exc:
        sys.exit("Review failed: " + type(exc).__name__)
    except KeyboardInterrupt:
        sys.exit(130)
