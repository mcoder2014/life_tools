"""Unattended shadow mode. Neither outcome grants access to a downloader."""

import re
from collections import defaultdict

from .identify import normalized, season_numbers
from .sources import EPISODE_SITES, PARSER


def name_key(name):
    # Preserve punctuation and word boundaries. Never promote a retrieval score
    # or a substring hit to an identity.
    return " ".join(normalized(name).casefold().split())


def source_bindings(rules, pages):
    """Find a unique full title, without looking at the vote or old assignment."""
    index = defaultdict(set)
    works = defaultdict(list)
    for rule in rules:
        if rule["kind"] != "episode":
            continue
        work = (rule["title"], rule["season"])
        works[work].append(rule)
        for name in [rule["title"], *rule["aliases"]]:
            key = name_key(name)
            if sum(c.isalnum() for c in key) >= 4:
                index[key].add(work)

    titles = defaultdict(set)
    for page in pages.values():
        titles[str(page["id"])].add(name_key(page["title"]))
    approved, rejected = {}, {}
    for mid, names in titles.items():
        if len(names) != 1:
            rejected[mid] = "source_title_conflict"
            continue
        title = next(iter(names))
        seasons = season_numbers(title)
        if len(seasons) > 1 or any(s <= 0 for s in seasons):
            rejected[mid] = "source_season_conflict"
            continue
        keys = [title]
        if seasons:
            # Only peel a terminal, explicit season marker. A bare 2 may be
            # part of the work's title and is not evidence of a second season.
            keys.append(
                re.sub(
                    r"\s*(?:第\s*[一二三四五六七八九十\dixvl]+\s*[季期]|"
                    r"(?<![a-z0-9])(?:s(?:eason\s*)?\d{1,2}|season\s+[ivxl]+))$",
                    "",
                    title,
                ).strip()
            )
        candidates = set().union(*(index.get(key, set()) for key in keys))
        if seasons:
            candidates = {w for w in candidates if w[1] in seasons}
        if len(candidates) != 1:
            rejected[mid] = "ambiguous_source" if candidates else "no_exact_source"
            continue
        chosen = next(iter(candidates))
        if not seasons and chosen[1] != 1:
            rejected[mid] = "season_not_explicit"
            continue
        matched = works[chosen]
        if any(r["offset"] or r.get("season_offset") for r in matched):
            rejected[mid] = "offset_uncertain"
            continue
        approved[mid] = {
            "source_title": title,
            "rules": [r["id"] for r in matched],
            "title": chosen[0],
            "season": chosen[1],
            "offset": 0,
        }
    return approved, rejected


def check_source(page, rejected):
    if not page:
        return "no_source"
    if page.get("parser") != PARSER or page.get("host") not in EPISODE_SITES:
        return "stale_source"
    return rejected.get(str(page["id"]))


def category(item):
    if item["state"] not in ("done", "review"):
        return "system"
    issues = set(item["issues"])
    if issues & {
        "target_conflict",
        "duplicate_release",
        "release_conflict",
        "title_conflict",
    }:
        return "versions"
    if issues & {
        "season_conflict",
        "source_season_conflict",
        "season_not_explicit",
        "offset_uncertain",
        "ab_offset_conflict",
        "episode_conflict",
        "episode_uncertain",
        "target_episode_conflict",
    }:
        return "numbering"
    if issues & {"model_unsure", "no_consensus", "model_disagreement", "empty_catalog"}:
        return "model"
    if issues & {"unassigned", "ab_conflict", "source_conflict", "identity_conflict"}:
        return "history"
    return "source"


def notice(details):
    """Do not export release titles, filenames, source IDs, prompts or API errors."""
    return {
        "version": 1,
        "skipped": sorted(
            [d["record"], category(d)] for d in details if d["action"] == "skip"
        ),
    }
