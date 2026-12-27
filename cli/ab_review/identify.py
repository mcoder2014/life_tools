"""Blind prediction, followed by a separate, conservative identity check."""

import re
import unicodedata

from . import sources
from .sources import FLASH, PRO, Fault, public_text

LEVELS = ("light", "balanced", "thorough")
VERSION = 1


def norm(value):
    return "".join(
        c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum()
    )


def numbers(title):
    """Read a single numbered TV release. Never guess a batch, decimal, date or resolution."""
    raw = unicodedata.normalize("NFKC", title)
    if re.search(
        r"(?i)\b(?:ova|oad|pv|sp|batch|ncop|nced|movie)\d*\b|合集|特[別别]篇|剧场版|劇場版|全集|"
        r"(?:\[|第|E| - )\d+\s*[-~～–+&.]\s*E?\d+(?!\s*次元)",
        raw,
    ):
        return None, None
    seasons = season_numbers(raw)
    matches = re.findall(
        r"(?i)(?:[\[【]\s*|第\s*|\bS\d{1,2}E|\s+-\s+|\bEP?\s*)"
        r"(\d{1,4})(?:v\d{1,2})?(?=\s*(?:[\]】集话話\[(【]|$|\.(?:mkv|mp4)$))",
        raw,
    )
    if len(matches) != 1 or len(seasons) > 1 or not int(matches[0]):
        return None, None
    if (
        1900 <= int(matches[0]) <= 2099 or int(matches[0]) in (480, 720, 1080, 2160)
    ) and not re.search(r"(?i)(第|E)" + matches[0], raw):
        return None, None
    return next(iter(seasons), None), int(matches[0])


def catalog(rules):
    """Different groups can share one identity. Never choose a group on the model's behalf."""
    by_work = {}
    for row in rules:
        if row["kind"] != "episode" or not row["title"]:
            continue
        if type(row["season"]) is not int or not 1 <= row["season"] <= 99:
            raise ValueError("invalid regular season")
        key = (row["title"], row["season"])
        entry = by_work.setdefault(
            key, {"title": key[0], "season": key[1], "aliases": [], "rules": []}
        )
        entry["rules"].append(row["id"])
        for a in row["aliases"]:
            if a and a != entry["title"] and a not in entry["aliases"]:
                entry["aliases"].append(a)
    return list(by_work.values())


def rank(title, works, limit=6):
    """Retrieve plausible works without using the historical assignment or the source page."""
    raw = norm(title)

    def bigrams(text):
        return {text[i : i + 2] for i in range(len(text) - 1)}

    grams = bigrams(raw)

    def score(name):
        name = norm(name)
        if len(name) < 2:
            return 0
        if name in raw and len(name) >= 4:
            return 2 + len(name) / max(1, len(raw))
        pairs = bigrams(name)
        return len(pairs & grams) / (len(pairs) + 1)

    scores = [
        (max(score(v) for v in [w["title"], *w["aliases"]]), idx)
        for idx, w in enumerate(works)
    ]
    # Don't let a high retrieval rank turn into an implicit answer in the prompt.
    top = [idx for _, idx in sorted(scores, key=lambda pair: -pair[0])[:limit]]
    return {f"C{n}": works[idx] for n, idx in enumerate(sorted(top), 1)}


def parse_answer(reply, choices):
    if not isinstance(reply, dict):
        raise Fault("answer_type")
    if reply == {"action": "search"}:
        return None
    if reply.get("action") == "review" and set(reply) <= {"action", "title"}:
        if not isinstance(reply.get("title", ""), str):
            raise Fault("answer_schema")
        return None
    if (
        set(reply) != {"action", "candidate", "season", "episode"}
        or reply["action"] != "choose"
    ):
        raise Fault("answer_schema")
    name = reply["candidate"]
    if not isinstance(name, str) or name not in choices:
        raise Fault("unknown_candidate")
    if any(
        type(reply[k]) is not int or not 0 < reply[k] <= maxval
        for k, maxval in (("season", 99), ("episode", 9999))
    ):
        raise Fault("number_range")
    entry = choices[name]
    if entry["season"] != reply["season"]:
        raise Fault("season_outside_candidate")
    return {
        "rules": entry["rules"],
        "title": entry["title"],
        "season": reply["season"],
        "episode": reply["episode"],
    }


def predict(title, works, level="balanced", io=sources):
    """No source ID, directory, history or binding in the model's inputs."""
    result = {"calls": [], "sources": [], "level": level}
    try:
        raw = public_text(title, 430)
        if level not in LEVELS:
            raise Fault("bad_level")
        candidates = rank(raw, works)
        if not candidates:
            raise Fault("empty_catalog")
        evidence = {
            "release": raw,
            "can_search": level != "light",
            "candidates": {
                code: {
                    "title": public_text(entry["title"]),
                    "season": entry["season"],
                    "aliases": [public_text(t) for t in entry["aliases"][:5]],
                }
                for code, entry in candidates.items()
            },
        }
        result["shortlist"] = [c["rules"] for c in candidates.values()]

        def ask(model):
            cost = {"model": model}
            result["calls"].append(cost)
            reply, usage = io.chat(model, evidence)
            cost.update(usage)
            vote = parse_answer(reply, candidates)
            cost["vote"] = vote if vote else reply["action"]
            if reply["action"] == "review" and reply.get("title"):
                result["proposal"] = public_text(reply["title"])
            return vote

        first = selected = ask(FLASH)
        season, episode = numbers(raw)
        unclear = (
            not first
            or episode != first["episode"]
            or (season and first["season"] != season)
        )
        if level == "thorough" or (level == "balanced" and unclear):
            topic = re.sub(r"^\s*(?:\[[^]]+\]|【[^】]+】)\s*", "", raw).strip()[:120]
            if topic:
                result["search_attempted"] = True
                hits = io.search(topic)
                result["sources"] = [h["ref"] for h in hits]
                evidence["public_search"] = hits
            evidence["can_search"] = False
            selected = ask(PRO if level == "thorough" else FLASH)
            if first and first != selected:
                raise Fault("model_disagreement")
            if not first and level == "thorough":
                raise Fault("no_consensus")
        if not selected:
            raise Fault("model_unsure")
        result["selected"] = selected
        if episode != selected["episode"]:
            raise Fault("episode_uncertain")
        if season is not None and season != selected["season"]:
            raise Fault("season_conflict")
    except Fault as err:
        result["error"] = str(err)
    except (TypeError, AttributeError, ValueError, LookupError) as err:
        result["error"] = "invalid_" + type(err).__name__
    return result


def check(prediction, rule_id, page, bindings, rules):
    """Compare *after* prediction. A match never authorizes downloading or moving a file."""
    if prediction.get("error"):
        return prediction["error"]
    choice = prediction.get("selected")
    if not choice:
        return "no_selection"
    if not page:
        return "no_source"
    seasons = season_numbers(page["title"])
    if seasons and seasons != {choice["season"]}:
        return "source_season_conflict"
    approved = bindings.get(str(page["id"]))
    if not approved:
        return "needs_binding"
    if norm(approved["source_title"]) != norm(page["title"]):
        return "source_changed"
    if not approved["rules"]:
        return "no_eligible_rule"
    if not set(approved["rules"]).intersection(choice["rules"]):
        return "identity_conflict"
    if rule_id is None:
        return "unassigned"
    if rule_id not in approved["rules"]:
        return "source_conflict"
    if rule_id not in choice["rules"]:
        return "ab_conflict"
    rule = rules.get(rule_id)
    if (
        not rule
        or rule["title"] != choice["title"]
        or rule["season"] != choice["season"]
    ):
        return "stale_binding"
    if (
        approved["season"] != choice["season"]
        or approved["title"] != choice["title"]
        or rule["offset"] != approved["offset"]
        or rule.get("season_offset", 0)
    ):
        return "stale_binding"
    if (
        type(rule["offset"]) is not int
        or not 1 <= choice["episode"] + rule["offset"] <= 9999
    ):
        return "offset_uncertain"
    return "identity_match"


def season_numbers(title):
    raw = unicodedata.normalize("NFKC", title)
    seasons = set()
    for x in re.findall(
        r"(?i)(?:\bS(?:eason\s*)?(\d{1,2})(?=E|\b)|\b(\d{1,2})(?:nd|st|rd|th)\s+season\b|第\s*([一二三四五六七八九十\d]+)\s*季)",
        raw,
    ):
        value = next(filter(bool, x))
        if value.isdecimal():
            seasons.add(int(value))
        elif len(value) == 1:
            seasons.add("一二三四五六七八九十".index(value) + 1)
        else:
            seasons.add(-1)
    return seasons
