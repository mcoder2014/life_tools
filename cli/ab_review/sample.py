"""Build a minimal, reproducible snapshot. Also runs on stdin in the AB container."""

import argparse
import json
import random
import re
import secrets
import sqlite3
import sys
from pathlib import Path


def snapshot(database, count, seed, record=None, *, audit=False):
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        rows = db.execute(
            """
            SELECT id, name, homepage, bangumi_id FROM torrent
            WHERE downloaded = 1 AND (? IS NULL OR id = ?) ORDER BY id
        """,
            (record, record),
        )
        pool = {}
        downloaded = 0
        unsupported = 0
        for row in rows:
            downloaded += 1
            link = re.fullmatch(
                r"https://(?:mikanani\.me|mikanime\.tv)/home/episode/([a-f0-9]{40})/?",
                row["homepage"] or "",
                re.IGNORECASE,
            )
            title = (row["name"] or "").strip()
            if not link or not title:
                unsupported += 1
                continue
            # Keep the first row for an exact duplicate, including rows without an AB rule.
            pool.setdefault(
                row["id"] if audit else title,
                {
                    "record": row["id"],
                    "title": title,
                    "release": link[1].lower(),
                    "historical_rule": row["bangumi_id"],
                },
            )
        if audit:
            count = len(pool)
        elif record is not None:
            count = 1
        if not 1 <= count <= min(100000 if audit else 1000, len(pool)):
            raise ValueError("sample size must be within the available distinct titles")
        sample = (
            list(pool.values())
            if audit
            else random.Random(seed).sample(list(pool.values()), count)
        )
        rules = []
        for item in db.execute("""
            SELECT id, official_title, title_raw, title_aliases, season, season_offset, episode_offset,
                   episode_type FROM bangumi WHERE deleted = 0 ORDER BY id
        """):
            aliases = json.loads(item["title_aliases"] or "[]") or []
            if not isinstance(aliases, list):
                raise TypeError("unexpected alias format")
            names = [item["title_raw"], *aliases]
            rules.append(
                {
                    "id": item["id"],
                    "title": item["official_title"],
                    "aliases": list(
                        dict.fromkeys(
                            x.strip() for x in names if isinstance(x, str) and x.strip()
                        )
                    ),
                    "season": item["season"],
                    "offset": item["episode_offset"] or 0,
                    "kind": item["episode_type"],
                }
            )
            if item["season_offset"]:
                rules[-1]["season_offset"] = item["season_offset"]
        # This is evidence, not a candidate feature. Keep it out of the model
        # cache key and never clear AutoBangumi's own flags.
        signals = {}
        columns = {x[1] for x in db.execute("PRAGMA table_info(bangumi)")}
        if {
            "needs_review",
            "suggested_season_offset",
            "suggested_episode_offset",
        } <= columns:
            for row in db.execute("""
                SELECT id,suggested_season_offset,suggested_episode_offset
                FROM bangumi WHERE deleted=0 AND needs_review=1 ORDER BY id
            """):
                signals[str(row[0])] = "offset" if row[1] or row[2] else "metadata"
        return {
            "version": 1,
            "ab_signals": signals,
            "audit": audit,
            "seed": seed,
            "downloaded": downloaded,
            "unsupported": unsupported,
            "population": len(pool),
            "sample": sample,
            "rules": rules,
        }
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--audit",
        action="store_true",
        help="Keep every eligible record, including duplicate titles",
    )
    group.add_argument("--count", type=int, default=100)
    group.add_argument(
        "--record", type=int, help="Review a specific downloaded torrent ID"
    )
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()
    seed = args.seed if args.seed is not None else secrets.randbits(53)
    try:
        json.dump(
            snapshot(args.database, args.count, seed, args.record, audit=args.audit),
            sys.stdout,
            ensure_ascii=False,
        )
    except (ValueError, TypeError, sqlite3.Error, OSError) as exc:
        sys.exit("Snapshot failed: " + type(exc).__name__)
