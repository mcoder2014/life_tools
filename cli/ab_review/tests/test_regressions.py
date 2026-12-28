"""Regression cases from the independent review. No network or real credentials."""

import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from cli.ab_review import __main__ as cli
from cli.ab_review import evidence, identify, report, sample, sources, worker


class ReviewRegression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "jobs.sqlite"
        self.rule = {
            "title": "蓝星",
            "season": 1,
            "offset": 0,
            "aliases": ["BlueStar"],
            "kind": "episode",
            "id": 7,
        }
        self.row = {
            "record": 1,
            "title": "BlueStar [08]",
            "historical_rule": 7,
            "release": "a" * 40,
        }
        self.snap = {
            "version": 1,
            "population": 1,
            "seed": 1,
            "rules": [self.rule],
            "sample": [self.row],
        }
        self.pages = {"a" * 40: {"id": 28, "title": "蓝星"}}
        self.bindings = {
            "28": {
                "source_title": "蓝星",
                "title": "蓝星",
                "rules": [7],
                "season": 1,
                "offset": 0,
            }
        }
        self.labels = {"a" * 40: 8}
        self.inbox, self.outbox = self.root / "in", self.root / "out"
        self.inbox.mkdir(mode=0o700)
        self.outbox.mkdir(mode=0o700)
        self.args = Namespace(
            snapshot=self.inbox,
            state=self.db,
            workers=1,
            level="balanced",
            live=True,
            outbox=self.outbox,
            pages=self.root / "pages",
            bindings=self.root / "bindings",
            episodes=self.root / "episodes",
        )
        for path, data in [
            (self.args.pages, self.pages),
            (self.args.bindings, self.bindings),
            (self.args.episodes, self.labels),
        ]:
            evidence.save(path, data)
        self.path = self.inbox / "good.json"
        evidence.save(self.path, self.snap)

    def prediction(self, title=None, episode=8, season=1, level="balanced"):
        fake = Mock()
        fake.chat.return_value = (
            {
                "action": "choose",
                "candidate": "C1",
                "season": season,
                "episode": episode,
            },
            {},
        )
        fake.search.return_value = []
        return identify.predict(
            title or self.row["title"],
            identify.catalog(self.snap["rules"]),
            level,
            io=fake,
        )

    def score(self, *votes):
        records = [{"state": "done", "report": v, "attempts": [v]} for v in votes]
        return report.score(records, self.snap, self.pages, self.bindings, self.labels)

    def test_mixed_ranges_specials_and_seasons_never_pass(self):
        for title in (
            "BlueStar S01E07+S01E08 [1080p]",
            "BlueStar EP07-EP08 [1080p]",
            "BlueStar EP07 & EP08 [1080p]",
            "蓝星S02 [08]",
            "BlueStar Season II [08]",
            "BlueStar 【01-08】 [08]",
            "BlueStar 第2期 [08]",
            "蓝星 [08] [番外]",
            "BlueStar Special [08]",
            "BlueStar [08] [总集篇]",
            "BlueStar 01~08 [08]",
        ):
            with self.subTest(title=title):
                self.row["title"] = title
                for level in ("light", "balanced", "thorough"):
                    _, [item] = self.score(self.prediction(level=level))
                    self.assertNotIn("proposed_episode", item)
                    self.assertNotEqual(item["reason"], "identity_match")

    def test_dont_double_apply_offset(self):
        self.row["title"] = "BlueStar S02E13"
        self.rule.update(season=2, offset=-12)
        self.bindings["28"].update(season=2, offset=-12)
        self.labels["a" * 40] = 13
        _, [item] = self.score(self.prediction(season=2, episode=13))
        self.assertEqual(item["reason"], "offset_uncertain")
        self.assertNotIn("proposed_episode", item)

    def test_repeat_source_id_cannot_hide_conflicting_title(self):
        html = '<p class="bangumi-title"><a href="/Home/Bangumi/28">蓝星 第二季</a></p>'
        script = (
            '<script id="mikan-data">{"bangumiId":28,"bangumiTitle":"蓝星"}</script>'
        )
        for page in (html + script, script + html, html + html.replace(" 第二季", "")):
            with self.assertRaises(sources.Fault):
                sources.detail(page)

    @patch("cli.ab_review.sources.http.client.HTTPSConnection")
    def test_truncated_body(self, https):
        response = https.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "30"
        response.read.return_value = b"short"
        with self.assertRaisesRegex(sources.Fault, "truncated"):
            sources.request(sources.MIKAN, "/Home/Episode/" + "a" * 40)

    def test_duplicate_json_keys_are_not_last_wins(self):
        self.path.write_text('{"source":1,"source":2}')
        with self.assertRaises(ValueError):
            evidence.load(self.path)
        result = '{"action":"review","action":"choose","candidate":"C1","season":1,"episode":8}'
        data = {"choices": [{"finish_reason": "stop", "message": {"content": result}}]}
        with (
            patch.object(sources, "request", return_value=json.dumps(data)),
            self.assertRaises((ValueError, sources.Fault)),
        ):
            sources.chat(sources.FLASH, {})

    def test_unassigned_does_not_hide_bad_binding_or_gold(self):
        self.row["historical_rule"] = None
        self.bindings["28"].update(season=2, title="Other", offset=-12)
        self.labels["a" * 40] = 9
        _, [item] = self.score(self.prediction())
        self.assertTrue(
            {"unassigned", "stale_binding", "episode_conflict"} <= set(item["issues"])
        )

    def test_model_unsure_does_not_hide_wrong_history(self):
        self.row["historical_rule"] = 99
        _, [item] = self.score({"error": "model_unsure"})
        self.assertIn("source_conflict", item["issues"])

    def test_conflicting_raw_title_excludes_match_metric_and_old_cache(self):
        trusted = self.prediction()
        self.row["title"] = "BlueStar S02E08"
        summary, [item] = self.score(trusted)
        self.assertNotIn("proposed_episode", item)
        self.assertEqual(summary["counts"]["correct_work_season_episode"], 0)

    def test_batch_collisions_with_revisions_and_reused_releases(self):
        self.snap["sample"] += [
            dict(self.row, record=2, release="b" * 40, historical_rule=8),
            dict(self.row, record=3, release="c" * 40, title="BlueStar [08v2]"),
            dict(self.row, record=4, title="BlueStar [09]"),
        ]
        self.snap["population"] = 4
        for token in ("b", "c"):
            self.pages[token * 40] = self.pages["a" * 40]
        _, items = self.score(
            self.prediction(),
            self.prediction(),
            self.prediction(),
            self.prediction("BlueStar [09]", 9),
        )
        self.assertTrue(all("proposed_episode" not in item for item in items))
        self.assertIn("release_conflict", items[3]["issues"])
        self.assertIn("target_conflict", items[2]["issues"])
        self.assertIn("title_conflict", items[1]["issues"])
        self.assertEqual(
            items[0]["conflicts"]["release_conflict"], {"count": 1, "records": [4]}
        )
        self.assertEqual(items[1]["conflicts"]["title_conflict"]["records"], [1])

    def test_audit_preserves_duplicate_titles(self):
        path = self.root / "test.db"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE torrent(id,name,homepage,bangumi_id,downloaded);
            CREATE TABLE bangumi(id,official_title,title_raw,title_aliases,season,season_offset,episode_offset,episode_type,deleted);
            INSERT INTO bangumi VALUES (7,'蓝星','BlueStar','[]',1,0,0,'episode',0);
            """)
            for idx, c in enumerate("ab", 1):
                db.execute(
                    "INSERT INTO torrent VALUES(?,?,?,?,?)",
                    (
                        idx,
                        "BlueStar [08]",
                        "https://mikanani.me/Home/Episode/" + c * 40,
                        7,
                        1,
                    ),
                )
            db.commit()
        self.assertEqual(len(sample.snapshot(path, 1, 42, audit=True)["sample"]), 2)

    def test_watch_matches_offline_and_replaces_revoked_report(self):
        worker.run(
            self.snap, self.db, "balanced", 1, Mock(return_value=self.prediction())
        )
        finished = {}
        cli.scan(self.args, finished)
        [path] = self.outbox.glob("*.json")
        original = evidence.load(path)
        self.assertEqual(original["details"][0]["reason"], "identity_match")
        evidence.save(self.args.episodes, {"a" * 40: 9}, replace=True)
        with patch.object(cli, "run", side_effect=AssertionError("would pay twice")):
            cli.scan(self.args, finished)
            new = evidence.load(path)
            self.assertEqual(new["details"][0]["reason"], "episode_conflict")
            self.assertNotEqual(new["revision"], original["revision"])
            evidence.save(self.args.bindings, {}, replace=True)
            cli.scan(self.args, finished)
            self.assertIn("needs_binding", evidence.load(path)["details"][0]["issues"])
        self.assertEqual(len(list(self.outbox.glob("*.json"))), 1)

    @patch.object(
        cli, "run", side_effect=AssertionError("must validate before charging")
    )
    def test_invalid_schema_before_api(self, run):
        del self.snap["seed"]
        evidence.save(self.path, self.snap, replace=True)
        with self.assertRaises(ValueError):
            cli.process(self.path, self.args)
        self.bindings["28"]["season"] = True
        evidence.save(self.args.bindings, self.bindings, replace=True)
        evidence.save(self.path, dict(self.snap, seed=1), replace=True)
        with self.assertRaises(ValueError):
            cli.process(self.path, self.args)
        run.assert_not_called()

    def test_bad_inbox_file_does_not_block_valid_job(self):
        worker.run(
            self.snap, self.db, "balanced", 1, Mock(return_value=self.prediction())
        )
        bad = self.inbox / "00bad.json"
        bad.write_text("broken")
        bad.chmod(0o600)
        cli.scan(self.args, {})
        self.assertTrue(
            any(evidence.load(p).get("details") for p in self.outbox.glob("*.json"))
        )

    def test_unrelated_outbox_is_preserved_and_skipped_before_charging(self):
        bad = self.inbox / "00occupied.json"
        evidence.save(bad, self.snap)
        slot = worker.fingerprint(str(bad.absolute()))
        occupied = self.outbox / f"review-{slot}.json"
        evidence.save(occupied, {"belongs": "elsewhere"})
        worker.run(
            self.snap, self.db, "balanced", 1, Mock(return_value=self.prediction())
        )
        with patch.object(cli, "complete", wraps=cli.complete) as complete:
            cli.scan(self.args, {})
        self.assertEqual(
            complete.call_count, 2
        )  # only the valid snapshot reaches the worker
        self.assertEqual(evidence.load(occupied), {"belongs": "elsewhere"})
        self.assertEqual(len(list(self.outbox.glob("*.json"))), 2)

    def test_audit_snapshot_cannot_trigger_paid_work(self):
        evidence.save(self.path, dict(self.snap, audit=True), replace=True)
        with self.assertRaises(ValueError):
            cli.process(self.path, self.args)
        self.assertFalse(self.db.exists())

    @patch("cli.ab_review.sources.key", return_value="unused")
    @patch("cli.ab_review.sources.http.client.HTTPSConnection")
    def test_timeout_before_and_after_sending(self, https, key):
        conn = https.return_value
        conn.connect.side_effect = TimeoutError
        with self.assertRaisesRegex(sources.Fault, "network_TimeoutError"):
            sources.request(sources.DEEPSEEK, "/chat/completions", {"test": True})
        conn.request.assert_not_called()
        conn.connect.side_effect = None
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.getheader.return_value = "20"
        conn.getresponse.return_value.read.return_value = b"short"
        with self.assertRaisesRegex(sources.Fault, "request_outcome_unknown"):
            sources.request(sources.DEEPSEEK, "/chat/completions", {"test": True})
        conn.getresponse.side_effect = TimeoutError
        with self.assertRaisesRegex(sources.Fault, "request_outcome_unknown"):
            sources.request(sources.DEEPSEEK, "/chat/completions", {"test": True})
        self.assertEqual(
            worker.disposition({"error": "request_outcome_unknown"}), "unknown"
        )

    def test_failures_are_not_done_and_allow_targeted_retry(self):
        with closing(worker.connect(self.db)) as db:
            tag = worker.keys(self.snap, "balanced")[0]
            for now in (1, 61, 361):
                a = worker.claim(db, tag, now)
                worker.finish(db, tag, a, {"error": "network_TimeoutError"}, now)
            self.assertEqual(
                db.execute("SELECT state FROM jobs").fetchone()[0], "failed"
            )
            worker.requeue(db, tag)
            self.assertEqual(worker.claim(db, tag, 400), 4)
            worker.finish(db, tag, 4, self.prediction(), 401)
            self.assertEqual(
                db.execute("SELECT count(*) FROM attempts").fetchone()[0], 4
            )

    def test_approval_applies_only_to_correct_adjusted_episode(self):
        self.row["title"] = "BlueStar 第二季 - 19 [1080p]"
        self.rule.update(season=2, offset=-12)
        self.bindings["28"].update(season=2, offset=-12)
        vote = self.prediction(season=2, episode=19)
        self.labels["a" * 40] = 19
        self.assertIn("offset_uncertain", self.score(vote)[1][0]["issues"])
        self.labels["a" * 40] = {"raw": 19, "season": 2, "episode": 7}
        self.assertEqual(self.score(vote)[1][0]["proposed_episode"], "S02E07")
        self.labels["a" * 40]["episode"] = 8
        self.assertIn("target_episode_conflict", self.score(vote)[1][0]["issues"])
        self.labels["a" * 40]["episode"] = 7
        self.row["title"] = "BlueStar S02E19"
        self.assertIn("offset_uncertain", self.score(vote)[1][0]["issues"])

    def test_offline_audit_without_predictions(self):
        self.snap.update(audit=True, population=3)
        self.snap["sample"] += [
            dict(self.row, record=2, release="b" * 40, title="BlueStar [08v2]"),
            dict(self.row, record=3),
        ]
        totals, rows = report.audit(self.snap)
        self.assertEqual(totals["flagged_records"], 3)
        self.assertEqual(totals["findings"]["duplicate_release"], 2)
        self.assertTrue(all("target_conflict" in row["issues"] for row in rows))

    def test_refresh_failure_does_not_keep_stale_evidence(self):
        with (
            patch.object(evidence.time, "sleep"),
            patch.object(evidence, "fetch", side_effect=sources.Fault("http_403")),
        ):
            self.assertFalse(evidence.collect(self.snap, self.args.pages, refresh=True))
        self.assertEqual(evidence.load(self.args.pages), {})
