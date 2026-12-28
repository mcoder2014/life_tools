"""Exercise the real worker and stub only the boundary that could spend money."""

import json
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cli.ab_review import __main__ as cli
from cli.ab_review import evidence, report, sources, transport, validation, worker

VOTE = {"action": "choose", "candidate": "C1", "season": 1, "episode": 8}


def response(value):
    return json.dumps(
        {
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(value)}}
            ]
        }
    )


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        self.db = root / "jobs.db"
        self.file = root / "snapshot.json"
        self.snap = {
            "rules": [
                {
                    "title": "Dot",
                    "aliases": [],
                    "id": 5,
                    "season": 1,
                    "kind": "episode",
                    "offset": 0,
                }
            ],
            "sample": [
                {
                    "record": 1,
                    "title": "Dot [08]",
                    "release": "e" * 40,
                    "historical_rule": 5,
                }
            ],
            "version": 1,
            "population": 1,
            "seed": 1,
        }
        self.tag = worker.keys(self.snap, "balanced")[0]
        self.args = Namespace(
            state=self.db, live=True, level="balanced", workers=1, outbox=None
        )
        evidence.save(self.file, self.snap)
        mock = patch(
            "cli.ab_review.transport.exchange",
            side_effect=AssertionError("unexpected charge"),
        )
        self.exchange = mock.start()
        self.addCleanup(mock.stop)

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def test_crash_after_reservation_requires_confirmation(self):
        with closing(worker.connect(self.db)) as db:
            attempt = worker.claim(db, self.tag, 1)
            io = transport.Metered(db, self.tag, attempt, threading.Event())
            with patch.object(time, "time", return_value=2):
                io.reserve_call("deepseek-flash")
            self.assertIsNone(worker.claim(db, self.tag, 301))
            self.assertFalse(worker.finish(db, self.tag, attempt, {}, 302))
        self.assertTrue(cli.process(self.file, self.args))
        self.exchange.assert_not_called()
        self.assertEqual(self.args.result_code, 3)
        self.assertEqual(self.query("SELECT state FROM jobs"), [("unknown",)])
        self.args.retry_record = 1
        self.exchange.side_effect = [response(VOTE)]
        self.assertTrue(cli.process(self.file, self.args))
        self.exchange.assert_called_once()
        self.assertEqual(self.args.result_code, 0)
        self.assertEqual(
            self.query("SELECT status FROM calls ORDER BY id"), [("started",), ("ok",)]
        )
        with self.assertRaises(ValueError):
            cli.process(self.file, self.args)

    def test_stale_worker_cannot_reserve_after_reclaim(self):
        with closing(worker.connect(self.db)) as db:
            worker.claim(db, self.tag, 10)
            io = transport.Metered(db, self.tag, 1, threading.Event())
            worker.claim(db, self.tag, 310)
            with self.assertRaisesRegex(sources.Fault, "call_interrupted"):
                io.reserve_call("test")
            self.assertEqual(worker.claim(db, self.tag, 610), 3)
            self.assertIsNone(worker.claim(db, self.tag, 910))
            self.assertEqual(self.query("SELECT state FROM jobs"), [("failed",)])

    def test_exclusive_single_live_writer(self):
        with (
            worker.exclusive(self.db),
            self.assertRaisesRegex(ValueError, "another worker"),
            worker.exclusive(self.db),
        ):
            self.fail("duplicate writer")
        with worker.exclusive(self.db):
            pass

    def test_broken_json_has_failure_exit_and_no_success_count(self):
        self.exchange.side_effect = ["not-json"] * 3
        for now in (1, 61, 361):
            with patch.object(time, "time", return_value=now):
                cli.process(self.file, self.args)
                if now < 361:
                    self.assertEqual(self.args.result_code, 2)
        self.assertEqual(self.exchange.call_count, 3)
        self.assertEqual(self.args.result_code, 3)
        summary, details = report.reconcile(self.snap, self.db, "balanced", {}, {}, {})
        self.assertEqual(report.exit_code(summary), 3)
        self.assertEqual(summary["counts"]["completed"], 0)
        self.assertEqual(details[0]["state"], "failed")
        self.assertNotIn("proposed_episode", details[0])

    def test_status_of_legacy_errors_is_migrated(self):
        self.db.touch(mode=0o600)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(
                "CREATE TABLE jobs(tag TEXT PRIMARY KEY,state TEXT,due INTEGER,attempt INTEGER,report TEXT)"
            )
            db.execute(
                "CREATE TABLE attempts(tag TEXT,attempt INTEGER,ts INTEGER,report TEXT,PRIMARY KEY(tag,attempt))"
            )
            db.execute(
                "INSERT INTO jobs VALUES(?, 'done',0,3,?)",
                (self.tag, '{"error":"network_TimeoutError"}'),
            )
            db.commit()
        summary, _ = report.reconcile(self.snap, self.db, "balanced", {}, {}, {})
        self.assertEqual(report.exit_code(summary), 3)
        cli.process(self.file, self.args)
        self.exchange.assert_not_called()
        self.assertEqual(self.query("SELECT state,streak FROM jobs"), [("failed", 3)])

    def test_consecutive_errors_stop_even_across_one_row_files(self):
        self.args.snapshot = self.db.parent / "inbox"
        self.args.snapshot.mkdir(mode=0o700)
        for i in range(4):
            row = dict(self.snap["sample"][0], record=i + 1, release=str(i) * 40)
            evidence.save(
                self.args.snapshot / f"{i}.json", dict(self.snap, sample=[row])
            )
        self.exchange.side_effect = sources.Fault("http_503")
        with self.assertRaisesRegex(sources.Fault, "Paused"):
            cli.scan(self.args, {})
        self.assertEqual(self.exchange.call_count, 3)
        self.assertEqual(
            self.query("SELECT count(*) FROM jobs WHERE state='retry'"), [(3,)]
        )

    def test_limit_covers_search_and_prevents_additional_requests(self):
        self.exchange.side_effect = [response({"action": "search"})]
        self.args.daily_limit = 1
        with self.assertRaises(sources.Fault):
            cli.process(self.file, self.args)
        self.exchange.assert_called_once()
        self.assertEqual(self.query("SELECT state FROM jobs"), [("paused",)])
        self.assertEqual(self.query("SELECT count(*) FROM calls"), [(1,)])

    def test_budget_reservation_applies_to_followup_vote(self):
        self.exchange.side_effect = [response({"action": "search"}), '{"results":[]}']
        self.args.daily_budget_fen = 10
        self.args.reserve_fen = 5
        with self.assertRaises(sources.Fault):
            cli.process(self.file, self.args)
        self.assertEqual(self.exchange.call_count, 2)
        self.assertEqual(self.query("SELECT sum(reserved) FROM calls"), [(10,)])

    def test_cancel_blocks_tool_and_second_vote(self):
        stop = threading.Event()

        def first(*_):
            stop.set()
            return response({"action": "search"})

        self.exchange.side_effect = first
        with closing(worker.connect(self.db)) as db:
            worker.claim(db, self.tag, int(time.time()))
            io = transport.Metered(db, self.tag, 1, stop)
            result = worker.predict(
                "Dot [08]", worker.catalog(self.snap["rules"]), io=io
            )
            self.assertEqual(result["error"], "paused")
        self.exchange.assert_called_once()

    def test_deadline_includes_first_vote_and_search(self):
        clock = [0]

        def delayed(*args):
            clock[0] += 2
            return response({"action": "search"})

        self.exchange.side_effect = delayed
        self.args.timeout = 1
        with patch.object(time, "monotonic", side_effect=lambda: clock[0]):
            cli.process(self.file, self.args)
        self.exchange.assert_called_once()
        self.assertEqual(self.query("SELECT state FROM jobs"), [("unknown",)])

    def test_timeout_child_is_bounded(self):
        with patch(
            "cli.ab_review.transport.subprocess.run",
            side_effect=subprocess.TimeoutExpired("x", 2),
        ) as execute:
            with self.assertRaisesRegex(sources.Fault, "deadline_exceeded"):
                real_exchange("api.deepseek.com", "/chat/completions", {}, 2)
            self.assertEqual(execute.call_args.kwargs["timeout"], 2)

    def test_block_charges_on_invalid_references(self):
        page = {"id": 2, "title": "T"}
        binding = {
            "2": {
                "title": "T",
                "source_title": "T",
                "season": 1,
                "rules": [5],
                "offset": 0,
            }
        }
        for value in (True, 1.0, -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validation.references({"a" * 40: page}, binding, {"a" * 40: value})
        for key, value in (
            ("offset", False),
            ("rules", [True]),
            ("season", True),
            ("rules", [5, 5]),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validation.references({}, {"2": dict(binding["2"], **{key: value})}, {})

    def test_revoked_or_corrupt_evidence_invalidates_output(self):
        self.args.outbox = self.db.parent / "out"
        self.args.snapshot = self.db.parent / "in"
        self.args.outbox.mkdir(mode=0o700)
        self.args.snapshot.mkdir(mode=0o700)
        self.file.rename(self.args.snapshot / "source.json")
        self.args.bindings = self.db.parent / "refs"
        evidence.save(self.args.bindings, {})
        self.exchange.side_effect = [response(VOTE)]
        finished = {}
        cli.scan(self.args, finished)
        [path] = self.args.outbox.glob("*.json")
        previous = evidence.load(path)
        self.args.bindings.write_text("{")
        cli.scan(self.args, finished)
        current = evidence.load(path)
        self.assertEqual(current["supersedes"], previous["revision"])
        self.assertEqual(current["error"], "invalid_input")
        self.assertEqual(current["details"], [])
        self.exchange.assert_called_once()

    def test_retry_does_not_process_unrelated_rows(self):
        self.exchange.side_effect = [response({"action": "invalid"}), response(VOTE)]
        cli.process(self.file, self.args)
        self.snap["population"] = 2
        self.snap["sample"].append(
            dict(self.snap["sample"][0], record=2, title="Dot [09]", release="d" * 40)
        )
        evidence.save(self.file, self.snap, replace=True)
        self.args.retry_record = 1
        cli.process(self.file, self.args)
        self.assertEqual(self.exchange.call_count, 2)
        self.assertEqual(self.query("SELECT state,attempt FROM jobs"), [("done", 2)])
        self.assertEqual(self.args.result_code, 2)

    def test_real_child_boundary_rejects_other_endpoints(self):
        with self.assertRaisesRegex(sources.Fault, "unexpected_endpoint"):
            real_exchange("other.invalid", "/", {}, 10)

    def test_network_pause_does_not_trigger_followup_in_parallel(self):
        first = threading.Event()
        responded = threading.Event()
        original = worker.finish

        def notify_pause(db, tag, attempt, result, now):
            if result.get("error") == "http_429":
                responded.set()
            return original(db, tag, attempt, result, now)

        def provider(host, route, payload, remaining):
            self.assertEqual(route, "/chat/completions")
            title = json.loads(payload["messages"][1]["content"])["release"]
            if title == "Dot [08]":
                self.assertTrue(first.wait(3))
                raise sources.Fault("http_429")
            first.set()
            self.assertTrue(responded.wait(3))
            return response(VOTE)

        self.snap["population"] = 2
        self.snap["sample"].append(
            dict(self.snap["sample"][0], record=2, title="Dot [09]", release="d" * 40)
        )
        self.exchange.side_effect = provider
        with patch.object(worker, "finish", side_effect=notify_pause):
            self.assertFalse(worker.run(self.snap, self.db, "thorough", 2))
        self.assertEqual(self.exchange.call_count, 2)
        self.assertEqual(
            self.query("SELECT state FROM jobs"), [("paused",), ("paused",)]
        )


real_exchange = transport.exchange
