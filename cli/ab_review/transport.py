"""Bound DeepSeek calls and account for them before making network requests."""

import json
import math
import subprocess
import sys
import time

from . import sources, validation
from .sources import Fault

PAUSE = {
    "http_401",
    "http_402",
    "http_403",
    "http_429",
    "missing_key",
    "unsafe_key_permissions",
    "daily_limit",
    "budget_exhausted",
    "paused",
}
UNKNOWN = {"call_interrupted", "deadline_exceeded", "request_outcome_unknown"}


def exchange(host, route, payload, seconds):
    # A socket timeout alone cannot bound DNS or a response that trickles bytes.
    # A separate process also lets subprocess.run kill and reap a stalled request.
    try:
        child = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", "cli.ab_review.transport"],
            input=json.dumps([host, route, payload]).encode(),
            capture_output=True,
            timeout=seconds,
            check=True,
        )
        reply = validation.loads(child.stdout)
    except subprocess.TimeoutExpired:
        raise Fault("deadline_exceeded") from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Fault("request_outcome_unknown") from None
    if "error" in reply:
        raise Fault(reply["error"])
    return reply["body"]


class Metered:
    def __init__(
        self,
        db,
        tag,
        attempt,
        stop,
        *,
        timeout=120,
        daily_limit=300,
        daily_budget_fen=None,
        reserve_fen=0,
    ):
        self.db = db
        self.tag = tag
        self.attempt = attempt
        self.stop = stop
        self.end = time.monotonic() + timeout
        self.limit = daily_limit
        self.budget = daily_budget_fen
        self.reserve = reserve_fen

    def chat(self, model, evidence):
        return sources.chat(model, evidence, transport=self.request)

    def search(self, topic):
        return sources.search(topic, transport=self.request)

    def reserve_call(self, kind):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            if self.stop.is_set():
                raise Fault("paused")
            current = self.db.execute(
                "SELECT attempt,state,due FROM jobs WHERE tag=?", (self.tag,)
            ).fetchone()
            if (
                not current
                or current[:2] != (self.attempt, "running")
                or current[2] <= now
            ):
                raise Fault("call_interrupted")
            if time.monotonic() >= self.end:
                raise Fault("deadline_exceeded")
            count, total = self.db.execute(
                """SELECT count(*),coalesce(sum(CASE WHEN reserved=0 THEN ? ELSE reserved END),0)
                   FROM calls WHERE ts>=?""",
                (self.reserve, now - now % 86400),
            ).fetchone()
            if count >= self.limit:
                raise Fault("daily_limit")
            if self.budget is not None and (
                self.reserve <= 0 or total + self.reserve > self.budget
            ):
                raise Fault("budget_exhausted")
            return self.db.execute(
                "INSERT INTO calls(tag,attempt,ts,kind,status,reserved) VALUES(?,?,?,?,'started',?)",
                (self.tag, self.attempt, now, kind, self.reserve),
            ).lastrowid

    def request(self, host, route, payload):
        kind = payload.get("model", "search")
        try:
            identifier = self.reserve_call(kind)
        except Fault as exc:
            if str(exc) in PAUSE:
                self.stop.set()
            raise
        status = "unknown"
        try:
            if self.stop.is_set():
                raise Fault("paused")
            remaining = self.end - time.monotonic()
            if remaining <= 0 or not math.isfinite(remaining):
                raise Fault("deadline_exceeded")
            data = exchange(host, route, payload, remaining)
            status = "ok"
            return data
        except Fault as exc:
            status = str(exc)
            if status in PAUSE:
                self.stop.set()
            raise
        finally:
            with self.db:
                self.db.execute(
                    "UPDATE calls SET status=? WHERE id=?", (status, identifier)
                )


if __name__ == "__main__":
    host, route, payload = validation.loads(sys.stdin.buffer.read())
    try:
        result = {"body": sources.request(host, route, payload)}
    except Fault as exc:
        result = {"error": str(exc)}
    sys.stdout.write(json.dumps(result))
