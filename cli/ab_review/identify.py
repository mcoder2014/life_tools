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


def normalized(title):
    return unicodedata.normalize("NFKC", title)


def season_numbers(title):
    """Use ASCII boundaries so a Han character next to S02 does not hide it."""
    seasons = set()
    roman = [
        "I",
        "II",
        "III",
        "IV",
        "V",
        "VI",
        "VII",
        "VIII",
        "IX",
        "X",
        "XI",
        "XII",
        "XIII",
        "XIV",
        "XV",
        "XVI",
        "XVII",
        "XVIII",
        "XIX",
        "XX",
    ]
    for groups in re.findall(
        r"(?i)(?<![a-z0-9])S(?:eason\s*)?(\d{1,2})(?!\d)|"
        r"(?<![a-z0-9])season\s+([ivxl]+)(?![a-z])|"
        r"(?<![a-z0-9])(\d{1,2})(?:nd|st|rd|th)\s+season(?![a-z])|"
        r"第\s*([一二三四五六七八九十\dIVXL]+)\s*[季期]",
        normalized(title),
    ):
        value = next(filter(bool, groups)).upper()
        if value.isdecimal():
            seasons.add(int(value))
        elif value in roman:
            seasons.add(roman.index(value) + 1)
        elif value in "一二三四五六七八九十" and len(value) == 1:
            seasons.add("一二三四五六七八九十".index(value) + 1)
        else:
            seasons.add(-1)
    return seasons


def numbers(title):
    """A local veto. Even unanimous votes cannot choose one episode out of a range."""
    raw = normalized(title)
    if re.search(
        r"(?i)(?<![a-z])(?:ova|oad|ona\s+special|specials?|pv|sp|batch|extras?|ncop|nced|op|ed|movie|recap)\d*(?![a-z])|"
        r"合集|特[別别]篇|番外|[總总]集篇|剧场版|劇場版|全集|短篇|外传|外傳|"
        r"(?<!\d)\d{1,4}(?:v\d+)?(?:集|话|話)?\s*(?:[-~–—+&、/]|至|到|and)\s*"
        r"(?:S\d{1,2}\s*)?(?:EP?|第)?\s*\d{1,4}(?!\d)|"
        r"(?:[\[【]|第|E[P]?| - )\s*\d+\.\d+|"
        r"(?:S\d{1,2})?EP?\d+\s*EP?\d+",
        raw,
    ):
        return None, None
    seasons = season_numbers(raw)
    # Count every explicit identifier before checking the single-episode syntax.
    labels = re.findall(
        r"(?i)(?<![a-z0-9])(?:S\d{1,2}\s*)?EP?\s*\d+|第\s*\d+\s*[集话話]", raw
    )
    if len(labels) > 1 or len(seasons) > 1 or any(s <= 0 for s in seasons):
        return None, None
    matches = re.findall(
        r"(?i)(?:[\[【]\s*|第\s*|(?<![a-z0-9])(?:S\d{1,2}\s*)?EP?\s*|\s+-\s+)"
        r"(\d{1,4})(?:v\d{1,2})?(?=\s*(?:[\]】集话話\[(【]|$|\.(?:mkv|mp4)$))",
        raw,
    )
    if len(matches) != 1 or not int(matches[0]):
        return None, None
    value = int(matches[0])
    if (1900 <= value <= 2099 or value in (480, 720, 1080, 2160)) and not labels:
        return None, None
    return next(iter(seasons), None), value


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
    except (
        TypeError,
        AttributeError,
        ValueError,
        LookupError,
        OverflowError,
        RecursionError,
    ) as err:
        result["error"] = "invalid_" + type(err).__name__
    return result


def issues(prediction, rule_id, page, bindings, rules, title=None, gold=None):
    """Collect independent evidence even when the model abstains or AB lost a rule."""
    target = gold if isinstance(gold, dict) else None
    if target:
        gold = target["raw"]
    problems = []
    choice = prediction.get("selected")
    if prediction.get("error"):
        problems.append(prediction["error"])
    elif not choice:
        problems.append("no_selection")
    seasons = set()
    if title is not None:
        seasons = season_numbers(title)
        _, raw = numbers(title)
        if raw is None or (choice and raw != choice["episode"]):
            problems.append("episode_uncertain")
        if choice and seasons and seasons != {choice["season"]}:
            problems.append("season_conflict")
        if raw is not None and gold is not None and raw != gold:
            problems.append("episode_conflict")
    if choice and gold is not None and gold != choice["episode"]:
        problems.append("episode_conflict")

    rule = rules.get(rule_id)
    approved = bindings.get(str(page["id"])) if page else None
    if not page:
        problems.append("no_source")
    else:
        page_seasons = season_numbers(page["title"])
        if page_seasons and any(
            page_seasons != {entry["season"]}
            for entry in (choice, rule, approved)
            if entry and "season" in entry
        ):
            problems.append("source_season_conflict")
        if not approved:
            problems.append("needs_binding")
        elif norm(approved["source_title"]) != norm(page["title"]):
            problems.append("source_changed")

    if approved:
        ids = approved["rules"]
        if not ids:
            problems.append("no_eligible_rule")
        else:
            if choice and not set(ids).intersection(choice["rules"]):
                problems.append("identity_conflict")
            if rule_id is not None and rule_id not in ids:
                problems.append("source_conflict")
            if choice and (
                choice["title"] != approved["title"]
                or choice["season"] != approved["season"]
            ):
                problems.append("stale_binding")
            if choice and rule_id in ids and rule_id not in choice["rules"]:
                problems.append("ab_conflict")
            for rid in ids:
                bound = rules.get(rid)
                if (
                    not bound
                    or bound["kind"] != "episode"
                    or bound.get("season_offset", 0)
                    or any(
                        bound[k] != approved[k] for k in ("title", "season", "offset")
                    )
                ):
                    problems.append("stale_binding")
                    break
            if seasons and seasons != {approved["season"]}:
                problems.append("season_conflict")
    if rule_id is None:
        problems.append("unassigned")
    elif choice and rule_id not in choice["rules"]:
        problems.append("ab_conflict")
    elif not rule or (
        choice
        and (rule["title"] != choice["title"] or rule["season"] != choice["season"])
    ):
        problems.append("stale_binding")
    if choice and rule:
        offset = rule["offset"]
        if type(offset) is not int or not 1 <= choice["episode"] + offset <= 9999:
            problems.append("offset_uncertain")
        else:
            adjusted = choice["episode"] + offset
            if target and (
                target["season"] != choice["season"] or target["episode"] != adjusted
            ):
                problems.append("target_episode_conflict")
            if offset and seasons:
                # Explicit SxxEyy is already season-relative. A season heading plus
                # a bare number needs a separate label for the intended destination.
                explicit = re.search(
                    r"(?i)S\d{1,2}[\s._-]*EP?\s*\d+", normalized(title)
                )
                if explicit or not target:
                    problems.append("offset_uncertain")
    return list(dict.fromkeys(problems))


def check(prediction, rule_id, page, bindings, rules):
    findings = issues(prediction, rule_id, page, bindings, rules)
    return findings[0] if findings else "identity_match"
