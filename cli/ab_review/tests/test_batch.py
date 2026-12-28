import sqlite3
import tempfile
import unittest
from argparse import Namespace
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from cli.ab_review import __main__ as cli
from cli.ab_review import evidence, report, sample, worker


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "ab sqlite #1.db"
        self.state = self.root / "jobs.sqlite"
        url = "https://mikanani.me/Home/Episode/"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE torrent(id INTEGER PRIMARY KEY,name TEXT,homepage TEXT,bangumi_id INTEGER,downloaded INTEGER);
                CREATE TABLE bangumi(id INTEGER PRIMARY KEY,official_title TEXT,title_raw TEXT,title_aliases TEXT,
                   season INTEGER,season_offset INTEGER,episode_offset INTEGER,episode_type TEXT,deleted INTEGER);
                INSERT INTO bangumi VALUES
                (8,'故事','Story','["Story","物語"]',2,0,-12,'episode',0),
                (9,'删除','Old','[]',1,0,0,'episode',1);
            """)
            db.executemany(
                "INSERT INTO torrent VALUES(?,?,?,?,?)",
                [
                    (1, "Story [13]", url + "a" * 40, 8, 1),
                    (2, "Story [14]", url + "b" * 40, None, 1),
                    (3, " Story [13] ", url + "c" * 40, 8, 1),
                    (4, "Story [15]", url + "d" * 40, 8, 0),
                    (5, "Story [16]", url + "e" * 40 + "?token=secret", 8, 1),
                ],
            )
            db.commit()
        self.data = sample.snapshot(self.path, 2, 123)
        self.vote = {
            "selected": {"rules": [8], "title": "故事", "season": 2, "episode": 13},
            "calls": [{"model": "deepseek-flash", "prompt_tokens": 11}],
        }

    def test_sample_distinct_and_readonly(self):
        before = self.path.read_bytes()
        self.assertEqual(self.data, sample.snapshot(self.path, 2, 123))
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.data["population"], 2)
        self.assertEqual(self.data["downloaded"], 4)
        self.assertEqual(self.data["unsupported"], 1)
        self.assertEqual({row["record"] for row in self.data["sample"]}, {1, 2})
        self.assertEqual(len(self.data["rules"]), 1)
        self.assertEqual(self.data["rules"][0]["aliases"], ["Story", "物語"])
        self.assertNotIn("secret", str(self.data))
        self.assertNotIn("https:", str(self.data))

    def test_ab_signals_do_not_change_model_cache_or_include_deleted_rules(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                ALTER TABLE bangumi ADD COLUMN needs_review INTEGER DEFAULT 1;
                ALTER TABLE bangumi ADD COLUMN suggested_episode_offset INTEGER DEFAULT 0;
                ALTER TABLE bangumi ADD COLUMN suggested_season_offset INTEGER DEFAULT 0;
            """)
            current = sample.snapshot(self.path, 2, 123)
            self.assertEqual(current["ab_signals"], {"8": "metadata"})
            db.execute("UPDATE bangumi SET suggested_episode_offset=-12")
            db.commit()
        changed = sample.snapshot(self.path, 2, 123)
        self.assertEqual(changed["ab_signals"], {"8": "offset"})
        self.assertEqual(
            worker.keys(changed, "balanced"), worker.keys(self.data, "balanced")
        )

    def test_exact_record_and_missing_record(self):
        self.assertEqual(sample.snapshot(self.path, 1, 0, 3)["sample"][0]["record"], 3)
        for record in (4, 5, 9):
            with self.assertRaises(ValueError):
                sample.snapshot(self.path, 1, 0, record)
        with self.assertRaises(ValueError):
            sample.snapshot(self.path, 3, 0)

    def test_stale_worker_result_cannot_replace_new_one(self):
        with closing(worker.connect(self.state)) as db:
            self.assertEqual(worker.claim(db, "job", 1), 1)
            self.assertIsNone(worker.claim(db, "job", 300))
            self.assertEqual(worker.claim(db, "job", 301), 2)
            self.assertFalse(worker.finish(db, "job", 1, {}, 302))
            self.assertTrue(worker.finish(db, "job", 2, self.vote, 303))
            self.assertIsNone(worker.claim(db, "job", 999))

    def test_transient_retry_limits(self):
        with closing(worker.connect(self.state)) as db:
            for attempt, now, delay in ((1, 1, 60), (2, 61, 300), (3, 361, 300)):
                self.assertEqual(worker.claim(db, "job", now), attempt)
                worker.finish(
                    db, "job", attempt, {"error": "network_TimeoutError"}, now
                )
                self.assertIsNone(worker.claim(db, "job", now + delay - 1))
            self.assertIsNone(worker.claim(db, "job", 999))
            self.assertEqual(
                db.execute("SELECT count(*) FROM attempts").fetchone()[0], 3
            )

    @patch("builtins.print")
    def test_credential_problem_pauses_and_allows_recovery(self, log):
        predict = Mock(return_value={"error": "http_401"})
        with patch.object(worker.time, "time", return_value=1):
            self.assertFalse(worker.run(self.data, self.state, "light", 1, predict))
        predict.assert_called_once()
        log.assert_called_once_with(1, "http_401", flush=True)
        with patch.object(worker.time, "time", return_value=61):
            self.assertTrue(
                worker.run(
                    self.data, self.state, "light", 1, Mock(return_value=self.vote)
                )
            )
        self.assertTrue(worker.complete(self.data, self.state, "light"))

    def test_parallel_cache_ignores_history_but_tracks_catalog_and_level(self):
        predict = Mock(return_value=self.vote)
        worker.run(self.data, self.state, "balanced", 2, predict)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.data["sample"][0]["historical_rule"] = 99
        worker.run(self.data, self.state, "balanced", 2, predict)
        self.assertEqual(predict.call_count, 2)
        self.assertFalse(worker.complete(self.data, self.state, "thorough"))
        self.data["rules"][0]["title"] = "Changed"
        self.assertFalse(worker.complete(self.data, self.state, "balanced"))

    def test_reject_insecure_or_unrelated_state(self):
        self.path.chmod(0o600)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            worker.connect(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.state.touch(mode=0o644)
        self.state.chmod(0o644)
        with self.assertRaises(ValueError):
            worker.connect(self.state)

    @patch.object(cli, "run")
    def test_dry_run_no_network_or_files(self, run):
        path = self.root / "snapshot.json"
        evidence.save(path, self.data)
        args = Namespace(snapshot=path, state=self.state, level="light", live=False)
        self.assertTrue(cli.process(path, args))
        run.assert_not_called()
        self.assertFalse(self.state.exists())

    @patch.object(cli, "process", return_value=True)
    def test_watch_private_inbox(self, process):
        path = self.root / "001.json"
        evidence.save(path, self.data)
        args = Namespace(snapshot=self.root, state=self.state)
        finished = {}
        cli.scan(args, finished)
        cli.scan(args, finished)
        process.assert_called_once_with(path, args)
        path.chmod(0o644)
        with patch("builtins.print") as warning:
            cli.scan(args, finished)
            warning.assert_called_once()
        process.assert_called_once_with(path, args)
        self.assertNotIn(path, finished)

    @patch.object(cli, "run")
    def test_cached_watch_produces_private_review_without_evidence(self, run):
        one = sample.snapshot(self.path, 1, 0, 1)
        worker.run(one, self.state, "balanced", 1, Mock(return_value=self.vote))
        inbox, outbox = self.root / "in", self.root / "out"
        for directory in (inbox, outbox):
            directory.mkdir(mode=0o700)
        evidence.save(inbox / "task.json", one)
        args = Namespace(
            snapshot=inbox,
            state=self.state,
            level="balanced",
            live=True,
            outbox=outbox,
            pages=None,
            bindings=None,
        )
        cli.scan(args, {})
        cli.scan(args, {})
        run.assert_not_called()
        [output] = outbox.glob("*.json")
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        item = evidence.load(output)["details"][0]
        self.assertEqual(item["reason"], "no_source")
        self.assertNotIn("proposed_episode", item)

    def test_end_to_end_offline_report(self):
        one = sample.snapshot(self.path, 1, 0, 1)
        worker.run(one, self.state, "balanced", 1, Mock(return_value=self.vote))
        pages = {"a" * 40: {"id": 42, "title": "故事 第二季"}}
        bindings = {
            "42": {
                "source_title": "故事 第二季",
                "rules": [8],
                "title": "故事",
                "season": 2,
                "offset": -12,
            }
        }
        episodes = {"a" * 40: 13}
        with closing(worker.connect(self.state)) as db:

            def score():
                return report.score(
                    report.records(db, worker.keys(one, "balanced")),
                    one,
                    pages,
                    bindings,
                    episodes,
                )

            summary, details = score()
            self.assertEqual(summary["counts"]["correct_work_season_episode"], 1)
            self.assertEqual(summary["usage"]["prompt_tokens"], 11)
            self.assertEqual(details[0]["proposed_episode"], "S02E01")
            self.assertNotIn("Story", str(summary))
            episodes["a" * 40] = 14
            self.assertEqual(score()[1][0]["reason"], "episode_conflict")
            episodes.clear()
            bindings.clear()
            summary, details = score()
            self.assertEqual(summary["counts"]["correct_work_season_episode"], 0)
            self.assertEqual(details[0]["reason"], "needs_binding")
            self.assertNotIn("proposed_episode", details[0])

    def test_pending_is_not_a_success(self):
        summary, rows = report.score([None, None], self.data, {}, {}, {})
        self.assertEqual(summary["outcomes"], {"pending": 2})
        self.assertEqual(summary["counts"]["selected"], 0)
        self.assertEqual(len(rows), 2)
