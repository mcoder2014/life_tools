"""Validate private files before paid work. Never echo user input in errors."""

import json
import re


def unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate_json_key")
        result[name] = value
    return result


def invalid_number(_):
    raise ValueError("invalid_json_number")


def loads(text):
    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_number)


def require(condition):
    if not condition:
        raise ValueError("invalid_review_data")


def integer(value, low=1, high=2**63 - 1):
    require(type(value) is int and low <= value <= high)


def string(value, limit=512):
    require(isinstance(value, str) and value.strip() and len(value) <= limit)
    value.encode("utf8")


def release(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value))


def snapshot(data):
    require(isinstance(data, dict))
    integer(data.get("version"), 1, 1)
    integer(data.get("seed"), -(2**63))
    integer(data.get("population"))
    audit = data.get("audit", False)
    require(type(audit) is bool)
    items = data.get("sample")
    require(isinstance(items, list) and 0 < len(items) <= data["population"])
    require(len(items) <= (100000 if audit else 1000))
    require(isinstance(data.get("rules"), list) and data["rules"])
    signals = data.get("ab_signals", {})
    require(isinstance(signals, dict))
    for key, kind in signals.items():
        require(isinstance(key, str) and re.fullmatch("[1-9][0-9]{0,18}", key))
        require(kind in ("offset", "metadata"))
    seen = set()
    for row in items:
        require(isinstance(row, dict) and "historical_rule" in row)
        integer(row.get("record"))
        require(row["record"] not in seen)
        seen.add(row["record"])
        if row["historical_rule"] is not None:
            integer(row["historical_rule"])
        string(row.get("title"), 2048)
        release(row.get("release"))
    seen.clear()
    for row in data["rules"]:
        require(isinstance(row, dict))
        integer(row.get("id"))
        require(row["id"] not in seen)
        seen.add(row["id"])
        string(row.get("title"))
        string(row.get("kind"))
        integer(row.get("season"), 1 if row["kind"] == "episode" else 0, 99)
        integer(row.get("offset"), -9999, 9999)
        integer(row.get("season_offset", 0), -99, 99)
        require(isinstance(row.get("aliases"), list))
        for name in row["aliases"]:
            string(name)


def references(pages, bindings, episodes):
    require(all(isinstance(x, dict) for x in (pages, bindings, episodes)))
    for token, page in pages.items():
        release(token)
        require(isinstance(page, dict))
        integer(page.get("id"), 1, 999999999)
        string(page.get("title"))
        if {"parser", "fetched_at", "digest"}.intersection(page):
            integer(page.get("parser"))
            integer(page.get("fetched_at"))
            require(
                isinstance(page.get("digest"), str)
                and re.fullmatch("[0-9a-f]{64}", page["digest"])
            )
    for mid, b in bindings.items():
        require(isinstance(mid, str) and re.fullmatch("[1-9][0-9]{0,8}", mid))
        require(isinstance(b, dict))
        string(b.get("source_title"))
        ids = b.get("rules")
        require(isinstance(ids, list))
        for rule_id in ids:
            integer(rule_id)
        require(len(set(ids)) == len(ids))
        if ids:
            string(b.get("title"))
            integer(b.get("season"), 1, 99)
            integer(b.get("offset"), -9999, 9999)
    for token, episode in episodes.items():
        release(token)
        if isinstance(episode, dict):
            require(set(episode) == {"raw", "season", "episode"})
            integer(episode["raw"], 1, 9999)
            integer(episode["season"], 1, 99)
            integer(episode["episode"], 1, 9999)
        else:
            integer(episode, 1, 9999)
