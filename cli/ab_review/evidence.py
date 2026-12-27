"""Fetch a private, resumable series index. Can run separately from the paid worker."""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from .sources import Fault, fetch


def load(path):
    with path.open(encoding="utf8") as handle:
        return json.load(handle)


def save(path, data, *, replace=False):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf8", delete=False
    ) as f:
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.close()
            if replace:
                os.replace(f.name, path)
            else:
                os.link(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def collect(snapshot, out):
    if out.is_symlink():
        raise ValueError("unsafe cache path")
    cache = load(out) if out.exists() else {}
    if not isinstance(cache, dict) or not all(
        re.fullmatch("[0-9a-f]{40}", k)
        and isinstance(v, dict)
        and type(v.get("id")) is int
        and isinstance(v.get("title"), str)
        for k, v in cache.items()
    ):
        raise ValueError("expected a series cache")
    success = 0
    for row in snapshot["sample"]:
        release = row["release"]
        if release in cache:
            continue
        time.sleep(1)
        try:
            cache[release] = fetch(release)
        except (Fault, ValueError, TypeError, AttributeError) as exc:
            code = str(exc) if isinstance(exc, Fault) else "invalid_page"
            print("No evidence:", code, flush=True)
            if code in ("http_403", "http_429") or code.startswith("network_"):
                break
            continue
        save(out, cache, replace=True)
        success += 1
        if success % 10 == 0:
            print("Resolved:", success, flush=True)
    print("Cached:", len(cache))
    return all(r["release"] in cache for r in snapshot["sample"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.snapshot.resolve() == args.output.resolve():
        parser.error("use a separate output file")
    try:
        if not collect(load(args.snapshot), args.output):
            sys.exit("Incomplete cache. Resume with the same arguments.")
    except (ValueError, TypeError, OSError, LookupError) as exc:
        sys.exit("Collection failed: " + type(exc).__name__)
