"""Send only newly downloaded records from a local --audit stream to a private inbox."""

import argparse
import os
import re
import sys
from pathlib import Path

from . import validation
from .evidence import load, save
from .worker import exclusive, fingerprint


def enqueue(snapshot, cursor, inbox, *, init=False):
    validation.snapshot(snapshot)
    if not snapshot.get("audit") or len(snapshot["sample"]) != snapshot["population"]:
        raise ValueError("full audit stream required")
    if cursor.resolve().parent == inbox.resolve():
        raise ValueError("cursor must be outside the inbox")
    for folder in [cursor.parent, inbox]:
        if (
            folder.is_symlink()
            or not folder.is_dir()
            or folder.stat().st_uid != os.getuid()
            or folder.stat().st_mode & 0o077
        ):
            raise ValueError("private directory required")
    rows = {fingerprint([r["record"], r["release"]]): r for r in snapshot["sample"]}
    with exclusive(cursor):
        if init:
            save(cursor, {"version": 1, "seen": sorted(rows)})
            return 0
        if cursor.is_symlink() or not cursor.is_file():
            raise ValueError("initialize once before running")
        state = load(cursor)
        seen = state["seen"]
        if (
            state["version"] != 1
            or not isinstance(seen, list)
            or not seen
            or any(
                not isinstance(k, str) or not re.fullmatch("[0-9a-f]{64}", k)
                for k in seen
            )
        ):
            raise ValueError("invalid baseline")
        known = set(seen)
        pending = sorted(rows.keys() - known)
        # Reuse one stable name per chunk. A crash after publishing but before
        # advancing the cursor cannot publish an extra copy of the same batch.
        for pos in range(0, len(pending), 100):
            keys = pending[pos : pos + 100]
            batch = fingerprint(keys)
            out = inbox / f"delta-{batch}.json"
            task = dict(
                snapshot,
                audit=False,
                seed=int(batch[:12], 16),
                sample=[rows[k] for k in keys],
            )
            if out.exists() or out.is_symlink():
                if (
                    out.is_symlink()
                    or not out.is_file()
                    or load(out)["sample"] != task["sample"]
                ):
                    raise ValueError("conflicting batch")
            else:
                save(out, task)
            known.update(keys)
            save(cursor, {"version": 1, "seen": sorted(known)}, replace=True)
        return len(pending)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cursor", type=Path, required=True)
    p.add_argument("--inbox", type=Path, required=True)
    p.add_argument(
        "--init",
        action="store_true",
        help="create baseline only, never enqueue existing history",
    )
    args = p.parse_args()
    snapshot = validation.loads(sys.stdin.buffer.read())
    count = enqueue(snapshot, args.cursor, args.inbox, init=args.init)
    print("Baseline ready" if args.init else "New records", count)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, LookupError, RecursionError) as exc:
        sys.exit("Export failed: " + type(exc).__name__)
