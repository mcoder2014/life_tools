"""Review snapshots or watch a private inbox. The worker never controls downloads."""

import argparse
import os
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path

from . import automatic, evidence, validation, worker
from .evidence import load, save
from .identify import LEVELS
from .report import exit_code, reconcile
from .sources import EPISODE_SITES, Fault, key
from .worker import complete, fingerprint, run


def private(path):
    attrs = path.lstat()
    if path.is_symlink() or attrs.st_uid != os.getuid() or attrs.st_mode & 0o077:
        raise ValueError("unsafe_inbox_permissions")


class OutputConflict(ValueError):
    """The slot is occupied by a file that this worker must not overwrite."""


def output_info(outbox, path):
    # A stable slot per input path. Never leave an older success as the current report.
    private(outbox)
    slot = fingerprint(str(path.absolute()))
    output = outbox / f"review-{slot}.json"
    previous = None
    if output.exists() or output.is_symlink():
        try:
            private(output)
            if not output.is_file():
                raise ValueError("invalid output")
            old = load(output)
            if (
                not isinstance(old, dict)
                or old.get("slot") != slot
                or not isinstance(old.get("revision"), str)
            ):
                raise ValueError("unrelated output")
            previous = old["revision"]
        except (ValueError, RecursionError, OSError):
            raise OutputConflict from None
    return output, slot, previous


def publish(outbox, path, content):
    output, slot, previous = output_info(outbox, path)
    revision = fingerprint(content)
    if previous == revision:
        return
    save(
        output,
        {
            **content,
            "slot": slot,
            "revision": revision,
            "supersedes": previous,
            "generated_at": int(time.time()),
        },
        replace=previous is not None,
    )


def reference_paths(args):
    return [getattr(args, name, None) for name in ("pages", "bindings", "episodes")]


def notice_file(directory, name, gid=None):
    """Only anonymous notifications may cross to a different service group."""
    meta = directory.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid():
        raise ValueError("unsafe notice directory")
    if gid is None:
        private(directory)
    elif meta.st_gid != gid or stat.S_IMODE(meta.st_mode) not in (0o2750, 0o750):
        raise ValueError("expected a dedicated group-readable directory")
    path = directory / name
    if path.exists() or path.is_symlink():
        existing = path.lstat()
        if (
            not stat.S_ISREG(existing.st_mode)
            or existing.st_uid != os.getuid()
            or existing.st_nlink != 1
            or existing.st_size > 65536
            or stat.S_IMODE(existing.st_mode) != (0o600 if gid is None else 0o640)
            or (gid is not None and existing.st_gid != gid)
        ):
            raise ValueError("unsafe notice file")
    return path


def write_notice(directory, details, gid=None):
    # Alerting is independent of the report and must never change its outcome.
    try:
        name = fingerprint(sorted(d["record"] for d in details))
        path = notice_file(directory, f"skip-{name}.json", gid)
        body = automatic.notice(details)
        if path.exists():
            previous = load(path)
            if previous == body:
                return True
            if (
                not isinstance(previous, dict)
                or previous.get("version") != 1
                or "skipped" not in previous
            ):
                raise ValueError("unrelated file")
            save(path, body, replace=True, notice_gid=gid)
        elif body["skipped"]:
            save(path, body, notice_gid=gid)
        return True
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        print("Notice unavailable", type(exc).__name__, file=sys.stderr, flush=True)
        return False


def process(path, args):
    data = load(path)
    validation.snapshot(data)
    if data.get("audit"):
        raise ValueError("use report --audit-only for full history")
    if getattr(args, "outbox", None):
        output_info(args.outbox, path)
    auto = getattr(args, "auto", False)
    site = getattr(args, "fetch_site", None)
    pages, bindings, episodes = [
        load(ref) if ref else {} for ref in reference_paths(args)
    ]
    validation.references(pages, bindings, episodes)
    if not args.live:
        print("Sample size:", len(data["sample"]), "Level:", args.level)
        print("Dry run. No paid requests. Use --live to process outstanding rows.")
        return True
    if site and not complete(data, args.state, args.level):
        evidence.collect(data, args.pages, site=site)
        pages = load(args.pages)
        validation.references(pages, bindings, episodes)
    target = None
    retry = getattr(args, "retry_record", None)
    if retry is not None:
        matches = [
            tag
            for row, tag in zip(data["sample"], worker.keys(data, args.level))
            if row["record"] == retry
        ]
        if len(matches) != 1 or not args.state.is_file():
            raise ValueError("missing retry record")
        target = matches[0]
        with closing(worker.connect(args.state)) as db:
            worker.requeue(db, target)
    paused = False
    if not complete(data, args.state, args.level):
        limits = {
            k: getattr(args, k)
            for k in (
                "timeout",
                "daily_limit",
                "daily_budget_fen",
                "reserve_fen",
                "guard",
            )
            if hasattr(args, k)
        }
        paused = not run(
            data, args.state, args.level, args.workers, only=target, **limits
        )
    if args.outbox:
        summary, details = reconcile(
            data, args.state, args.level, pages, bindings, episodes, auto=auto
        )
        publish(args.outbox, path, {"summary": summary, "details": details})
        if auto:
            counts = summary["counts"]
            print(
                "Suggested:",
                counts["suggested"],
                "Skipped:",
                counts["skipped"],
                flush=True,
            )
            if getattr(args, "notice_dir", None):
                args.notice_ok = write_notice(
                    args.notice_dir, details, getattr(args, "notice_gid", None)
                )
        args.result_code = exit_code(summary)
    else:
        states = set(worker.states(data, args.state, args.level))
        args.result_code = (
            3
            if states & {"failed", "paused", "unknown"}
            else (0 if states <= worker.TERMINAL else 2)
        )
    if paused:
        raise Fault("Paused. Check credentials, budget, rate limits and failed jobs.")
    if args.result_code == 3:
        print(
            (
                "AI check unavailable for some entries. Skipped without changing AutoBangumi."
                if auto
                else "System failures or uncertain charges. Inspect the report before retrying."
            ),
            file=sys.stderr,
        )
    return complete(data, args.state, args.level)


def stamp(path):
    if path is None:
        return None
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def scan(args, finished):
    private(args.snapshot)
    if not hasattr(args, "guard"):
        args.guard = worker.FailureGuard()
    for path in sorted(args.snapshot.glob("*.json")):
        try:
            private(path)
            if not path.is_file():
                continue
            signature = tuple(
                stamp(p) for p in [path, *reference_paths(args), args.state]
            )
            if finished.get(path) == signature:
                continue
            if process(path, args):
                finished[path] = (*signature[:-1], stamp(args.state))
        except (
            ValueError,
            TypeError,
            LookupError,
            AttributeError,
            RecursionError,
            OSError,
        ) as exc:
            # Leave the input intact. A replacement is picked up on the next scan.
            finished.pop(path, None)
            slot = fingerprint(str(path.absolute()))
            print(
                "Input held", slot[:12], type(exc).__name__, file=sys.stderr, flush=True
            )
            if getattr(args, "outbox", None) and not isinstance(exc, OutputConflict):
                try:
                    publish(
                        args.outbox, path, {"error": "invalid_input", "details": []}
                    )
                except OutputConflict:
                    print("Output held", slot[:12], file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "snapshot", type=Path, help="snapshot JSON or private directory with --watch"
    )
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument(
        "--outbox", type=Path, help="private directory for per-batch reports"
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="suggest or skip, no manual labels or downloader changes",
    )
    parser.add_argument(
        "--fetch-site",
        choices=EPISODE_SITES,
        help="collect missing public episode pages before new paid jobs",
    )
    parser.add_argument(
        "--notice-dir",
        type=Path,
        help="dedicated directory for optional AutoBangumi plugin digests",
    )
    parser.add_argument("--pages", type=Path)
    parser.add_argument("--bindings", type=Path)
    parser.add_argument("--episodes", type=Path)
    parser.add_argument("--level", choices=LEVELS, default="balanced")
    parser.add_argument("--workers", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--live", action="store_true", help="allow paid DeepSeek requests"
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="process *.json in a dedicated inbox until interrupted",
    )
    parser.add_argument(
        "--retry-record",
        type=int,
        help="explicitly retry one failed, paused or unknown record",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="total external call deadline per attempt, seconds (1..240)",
    )
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=300,
        help="maximum requests per UTC day in this state",
    )
    parser.add_argument(
        "--daily-budget-fen",
        type=int,
        help="reserved daily budget in fen, requires --reserve-fen",
    )
    parser.add_argument(
        "--reserve-fen",
        type=int,
        default=0,
        help="conservative maximum per request in fen",
    )
    args = parser.parse_args()
    if args.auto and (not args.pages or args.bindings or args.episodes):
        parser.error("--auto requires --pages and no manual labels")
    if (args.notice_dir or args.fetch_site) and not args.auto:
        parser.error("--notice-dir and --fetch-site require --auto")
    if args.notice_dir and args.notice_dir.resolve() in {
        item.resolve()
        for item in (args.snapshot, args.outbox, args.state.parent, args.pages.parent)
        if item
    }:
        parser.error("use a separate --notice-dir")
    if any(reference_paths(args)) and not args.outbox:
        parser.error("--pages, --bindings and --episodes require --outbox")
    if not 1 <= args.timeout <= 240 or args.daily_limit < 1:
        parser.error("timeout must be 1..240, daily limit must be positive")
    if (
        args.daily_budget_fen is not None
        and not 0 < args.reserve_fen <= args.daily_budget_fen
    ):
        parser.error("set a positive reserve per call within the daily budget")
    if args.reserve_fen and args.daily_budget_fen is None:
        parser.error("--reserve-fen requires --daily-budget-fen")
    if args.retry_record is not None and (not args.live or args.watch):
        parser.error("--retry-record requires --live and a single snapshot")
    if args.outbox:
        if not args.outbox.is_dir() or args.snapshot.resolve() == args.outbox.resolve():
            parser.error("--outbox requires a separate private directory")
        private(args.outbox)
    if args.watch and (not args.live or not args.snapshot.is_dir()):
        parser.error("--watch requires a private inbox and --live")
    if not args.live:
        process(args.snapshot, args)
        return
    key()
    with worker.exclusive(args.state):
        if args.watch:
            finished = {}
            while True:
                scan(args, finished)
                time.sleep(15)
        process(args.snapshot, args)
        sys.exit(args.result_code)


if __name__ == "__main__":
    try:
        main()
    except Fault as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(3)
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        sys.exit("Review failed: " + type(exc).__name__)
    except KeyboardInterrupt:
        sys.exit(130)
