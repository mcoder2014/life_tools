"""Offline reconciliation. Bindings and independent episode annotations never enter the prompt."""

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import automatic, validation
from .evidence import load, save
from .identify import LEVELS, issues, norm, numbers
from .sources import PARSER
from .worker import disposition, fingerprint, keys

REPORT_VERSION = 2


def batch_conflicts(rows, details, rules):
    # Keep the original evidence for every affected row, including the first one.
    indexes = {
        name: defaultdict(list)
        for name in ("title_conflict", "release_conflict", "target_conflict")
    }
    for i, (row, item) in enumerate(zip(rows, details)):
        identity = (row["release"], row["historical_rule"])
        indexes["title_conflict"][row["title"].strip()].append((i, identity))
        indexes["release_conflict"][row["release"]].append(
            (i, (row["title"], row["historical_rule"]))
        )
        # A conflicting row may have no suggestion, but still occupy the same
        # historical target. Include it even when the model abstained.
        rule = rules.get(row["historical_rule"])
        _, raw = numbers(row["title"])
        if rule and raw and rule["kind"] == "episode":
            key = (norm(rule["title"]), rule["season"], raw + rule["offset"])
            indexes["target_conflict"][key].append((i, row["release"]))
    for issue, groups in indexes.items():
        for members in groups.values():
            if len(members) < 2:
                continue
            conflict = issue
            if len({value for _, value in members}) < 2:
                if issue != "release_conflict":
                    continue
                conflict = "duplicate_release"
            # Bound link storage even for thousands of rows with the same title.
            peers = [(i, rows[i]["record"]) for i, _ in members[:21]]
            for index, _ in members:
                item = details[index]
                item["issues"].append(conflict)
                item.setdefault("conflicts", {})[conflict] = {
                    "count": len(members) - 1,
                    "records": [record for i, record in peers if i != index][:20],
                }


def audit(snapshot):
    """Detect cross-record inconsistencies even without an API key or any model votes."""
    validation.snapshot(snapshot)
    rows = snapshot["sample"]
    details = [
        {
            "record": r["record"],
            "release_title": r["title"],
            "historical_rule": r["historical_rule"],
            "issues": [],
        }
        for r in rows
    ]
    batch_conflicts(rows, details, {r["id"]: r for r in snapshot["rules"]})
    conflicts = [d for d in details if d["issues"]]
    return {
        "mode": "audit_only",
        "records": len(rows),
        "flagged_records": len(conflicts),
        "findings": Counter(k for d in conflicts for k in d["issues"]),
    }, conflicts


def score(records, snapshot, pages, bindings, episodes, *, auto=False):
    validation.snapshot(snapshot)
    validation.references(pages, bindings, episodes)
    if auto:
        if bindings or episodes:
            raise ValueError("automatic mode takes no manual labels")
        bindings, rejected = automatic.source_bindings(snapshot["rules"], pages)
    counts, outcomes, tokens, findings = Counter(), Counter(), Counter(), Counter()
    rules = {r["id"]: r for r in snapshot["rules"]}
    details = []
    groups = set()
    billed = set()
    for row, record in zip(snapshot["sample"], records):
        counts["sample"] += 1
        page = pages.get(row["release"])
        approved = None
        if page:
            groups.add(page["id"])
            counts["source_pages"] += 1
            if "parser" not in page:
                counts["unversioned_pages"] += 1
            ref = bindings.get(str(page["id"]))
            if ref and norm(page["title"]) == norm(ref["source_title"]):
                approved = ref
                counts["bound" if ref["rules"] else "known_missing"] += 1
        annotation = episodes.get(row["release"])
        gold = annotation["raw"] if isinstance(annotation, dict) else annotation
        counts["episode_labels"] += int(gold is not None)
        state = record["state"] if record else "pending"
        result = record["report"] if record else {}
        item = {
            "record": row["record"],
            "historical_rule": row["historical_rule"],
            "source": page,
            "release_title": row["title"],
            "prediction": result,
            "state": state,
        }
        if auto:
            signal = snapshot.get("ab_signals", {}).get(str(row["historical_rule"]))
            if signal:
                item["ab_signal"] = signal
                counts["ab_" + signal] += 1
        details.append(item)
        if record and record.get("tag", row["record"]) not in billed:
            billed.add(record.get("tag", row["record"]))
            for attempt in record["attempts"]:
                counts["search_attempts"] += int(bool(attempt.get("search_attempted")))
                for call in attempt.get("calls", []):
                    counts[call["model"]] += 1
                    for name in (
                        "prompt_tokens",
                        "completion_tokens",
                        "prompt_cache_hit_tokens",
                    ):
                        tokens[name] += call.get(name, 0)
        if state in ("failed", "unknown", "paused"):
            counts["system_failures"] += 1
        elif state not in ("done", "review"):
            counts["pending"] += 1
            item["issues"] = ["pending"]
            continue
        else:
            counts["completed"] += 1
        problems = issues(
            result,
            row["historical_rule"],
            page,
            bindings,
            rules,
            row["title"],
            annotation,
        )
        if auto:
            if item.get("ab_signal") == "offset":
                problems.append("ab_offset_conflict")
            rejection = automatic.check_source(page, rejected)
            if rejection:
                problems = [p for p in problems if p != "needs_binding"]
                if rejection not in problems:
                    problems.append(rejection)
        elif page and page.get("parser", PARSER) != PARSER:
            problems.append("stale_source")
        if state != "done" and not problems:
            problems.append(state)
        item["issues"] = problems
        choice = result.get("selected")
        if choice:
            counts["selected"] += 1
            if gold == choice["episode"]:
                counts["raw_episode_correct"] += 1
            if approved and approved["rules"]:
                if not set(problems) - {
                    "unassigned",
                    "source_conflict",
                    "ab_conflict",
                    "episode_conflict",
                    "offset_uncertain",
                }:
                    counts["correct_work_season"] += 1
                    if gold == choice["episode"] and "episode_conflict" not in problems:
                        counts["correct_work_season_episode"] += 1
            elif approved is not None:
                counts["selected_without_valid_candidate"] += 1
            if not problems:
                number = choice["episode"] + rules[row["historical_rule"]]["offset"]
                item["proposed_episode"] = f"S{choice['season']:02d}E{number:02d}"

    if len(details) != len(snapshot["sample"]):
        raise ValueError("incomplete result set")
    batch_conflicts(snapshot["sample"], details, rules)
    for item in details:
        if item["issues"]:
            item.pop("proposed_episode", None)
            item["reason"] = item["issues"][0]
            findings.update(item["issues"])
        else:
            item["reason"] = "identity_match"
        outcomes[item["reason"]] += 1
        if auto:
            item["action"] = "suggest" if "proposed_episode" in item else "skip"
    if auto:
        counts["suggested"] = outcomes.get("identity_match", 0)
        counts["skipped"] = len(details) - counts["suggested"]
        # Automatic title matching cannot serve as independent gold labels.
        for metric in ("correct_work_season", "correct_work_season_episode"):
            counts.pop(metric, None)
        counts["auto_matched"] = counts.pop("bound", 0)
    else:
        counts["review_required"] = counts["completed"] - outcomes["identity_match"]
    return {
        "sample_seed": snapshot["seed"],
        "population": snapshot["population"],
        "source_series": len(groups),
        "counts": counts,
        "outcomes": outcomes,
        "findings": findings,
        "usage": tokens,
    }, details


def records(db, tags):
    for tag in tags:
        row = db.execute("SELECT state,report FROM jobs WHERE tag=?", (tag,)).fetchone()
        if row is None:
            yield None
            continue
        result = validation.loads(row[1]) if row[1] else {}
        state = disposition(result) if row[0] == "done" else row[0]
        history = db.execute(
            "SELECT report FROM attempts WHERE tag=? ORDER BY attempt", (tag,)
        )
        yield {
            "state": state,
            "tag": tag,
            "report": result,
            "attempts": [validation.loads(v[0]) for v in history],
        }


def reconcile(snapshot, state, level, pages, bindings, episodes, *, auto=False):
    db = sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        summary, details = score(
            records(db, keys(snapshot, level)),
            snapshot,
            pages,
            bindings,
            episodes,
            auto=auto,
        )
    finally:
        db.close()
    summary["inputs"] = {
        "version": REPORT_VERSION,
        "level": level,
        "snapshot": fingerprint(snapshot),
        "pages": fingerprint(pages),
        "bindings": fingerprint(bindings),
        "episodes": fingerprint(episodes),
    }
    if auto:
        summary["inputs"]["mode"] = "automatic"
    return summary, details


def exit_code(summary):
    if summary["counts"]["system_failures"]:
        return 3
    return 2 if summary["counts"]["pending"] else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("--state", type=Path)
    p.add_argument(
        "--audit-only",
        action="store_true",
        help="check per-record snapshot for collisions without predictions",
    )
    p.add_argument(
        "--auto",
        action="store_true",
        help="use exact source matches, skip all unresolved records",
    )
    p.add_argument("--pages", type=Path)
    p.add_argument("--bindings", type=Path)
    p.add_argument("--episodes", type=Path)
    p.add_argument("--level", choices=LEVELS, default="balanced")
    p.add_argument(
        "--details", type=Path, help="New private output file. Contains release titles."
    )
    args = p.parse_args()
    if args.auto and (args.audit_only or args.bindings or args.episodes):
        p.error("--auto requires a model report without manual labels")
    data = load(args.snapshot)
    if args.audit_only:
        if not data.get("audit") or any(
            (args.pages, args.bindings, args.episodes, args.state)
        ):
            p.error(
                "--audit-only requires a --audit snapshot and no model state or evidence flags"
            )
        result, details = audit(data)
    else:
        if not args.state or not args.pages:
            p.error("--state and --pages are required for model reports")
        result, details = reconcile(
            data,
            args.state,
            args.level,
            load(args.pages),
            load(args.bindings) if args.bindings else {},
            load(args.episodes) if args.episodes else {},
            auto=args.auto,
        )
    if args.details:
        if args.details.exists() or args.details.is_symlink():
            p.error("choose a new details path")
        save(args.details, details)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if args.audit_only else exit_code(result))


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
