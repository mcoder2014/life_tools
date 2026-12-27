"""Offline reconciliation. Bindings and independent episode annotations never enter the prompt."""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from .evidence import load, save
from .identify import LEVELS, check, norm
from .worker import keys


def score(records, snapshot, pages, bindings, episodes):
    counts, outcomes, tokens = Counter(), Counter(), Counter()
    rules = {r["id"]: r for r in snapshot["rules"]}
    details = []
    groups = set()
    for row, record in zip(snapshot["sample"], records):
        counts["sample"] += 1
        page = pages.get(row["release"])
        approved = None
        if page:
            groups.add(page["id"])
            counts["source_pages"] += 1
            ref = bindings.get(str(page["id"]))
            if ref and norm(page["title"]) == norm(ref["source_title"]):
                approved = ref
        gold = episodes.get(row["release"])
        if gold is not None:
            counts["episode_labels"] += 1
        if approved is not None:
            counts["bound" if approved["rules"] else "known_missing"] += 1
        if not record or record["state"] != "done":
            outcomes["pending"] += 1
            details.append({"record": row["record"], "reason": "pending"})
            continue
        result = record["report"]
        counts["completed"] += 1
        choice = result.get("selected")
        status = check(result, row["historical_rule"], page, bindings, rules)
        if (
            gold is not None
            and choice
            and choice["episode"] != gold
            and status == "identity_match"
        ):
            status = "episode_conflict"
        if choice:
            counts["selected"] += 1
            if gold == choice["episode"]:
                counts["raw_episode_correct"] += 1
            if approved and approved["rules"]:
                correct = (
                    choice["season"] == approved["season"]
                    and choice["title"] == approved["title"]
                    and bool(set(approved["rules"]).intersection(choice["rules"]))
                )
                if correct:
                    counts["correct_work_season"] += 1
                    if gold == choice["episode"]:
                        counts["correct_work_season_episode"] += 1
            elif approved is not None:
                counts["selected_without_valid_candidate"] += 1
        outcomes[status] += 1
        item = {
            "record": row["record"],
            "historical_rule": row["historical_rule"],
            "source": page,
            "reason": status,
            "release_title": row["title"],
            "prediction": result,
        }
        if status == "identity_match":
            rule = rules[row["historical_rule"]]
            episode = choice["episode"] + rule["offset"]
            item["proposed_episode"] = f"S{choice['season']:02d}E{episode:02d}"
        details.append(item)
        for attempt in record["attempts"]:
            counts["search_attempts"] += int(bool(attempt.get("search_attempted")))
            for call in attempt.get("calls", []):
                counts[call["model"]] += 1
                for key in (
                    "prompt_tokens",
                    "completion_tokens",
                    "prompt_cache_hit_tokens",
                ):
                    tokens[key] += call.get(key, 0)
    if counts["sample"] != len(snapshot["sample"]):
        raise ValueError("incomplete result set")
    return (
        {
            "sample_seed": snapshot["seed"],
            "population": snapshot["population"],
            "source_series": len(groups),
            "counts": counts,
            "outcomes": outcomes,
            "usage": tokens,
        },
        details,
    )


def records(db, tags):
    for tag in tags:
        row = db.execute("SELECT state,report FROM jobs WHERE tag=?", (tag,)).fetchone()
        if row is None or row[0] != "done":
            yield None
            continue
        history = db.execute(
            "SELECT report FROM attempts WHERE tag=? ORDER BY attempt", (tag,)
        )
        yield {
            "state": row[0],
            "report": json.loads(row[1]),
            "attempts": [json.loads(v[0]) for v in history],
        }


def reconcile(snapshot, state, level, pages, bindings, episodes):
    db = sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        return score(
            records(db, keys(snapshot, level)), snapshot, pages, bindings, episodes
        )
    finally:
        db.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--pages", type=Path, required=True)
    p.add_argument("--bindings", type=Path)
    p.add_argument("--episodes", type=Path)
    p.add_argument("--level", choices=LEVELS, default="balanced")
    p.add_argument(
        "--details", type=Path, help="New private output file. Contains release titles."
    )
    args = p.parse_args()
    result, details = reconcile(
        load(args.snapshot),
        args.state,
        args.level,
        load(args.pages),
        load(args.bindings) if args.bindings else {},
        load(args.episodes) if args.episodes else {},
    )
    if args.details:
        if args.details.exists() or args.details.is_symlink():
            p.error("choose a new details path")
        save(args.details, details)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["outcomes"]["pending"]:
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        sqlite3.Error,
        OSError,
    ) as exc:
        sys.exit("Reconciliation failed: " + type(exc).__name__)
