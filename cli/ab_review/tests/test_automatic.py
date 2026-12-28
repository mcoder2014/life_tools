"""No personal data, model traffic, production plugins or real notification channels."""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

from cli.ab_review import __main__ as cli
from cli.ab_review import automatic, evidence, feed, report, sources, worker


class Automatic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.rule = {
            "id": 4,
            "title": "北海旅人",
            "aliases": ["Northbound"],
            "kind": "episode",
            "offset": 0,
            "season": 1,
        }
        self.row = {
            "title": "Northbound [07]",
            "record": 123,
            "release": "a" * 40,
            "historical_rule": 4,
        }
        self.snap = {
            "seed": 1,
            "version": 1,
            "population": 1,
            "rules": [self.rule],
            "sample": [self.row],
        }
        self.pages = {
            self.row["release"]: {
                "title": "北海旅人",
                "id": 45,
                "host": "mikanime.tv",
                "parser": sources.PARSER,
                "fetched_at": 1,
                "digest": "a" * 64,
            }
        }
        self.page = self.pages[self.row["release"]]
        self.vote = {
            "selected": {
                "title": self.rule["title"],
                "season": 1,
                "episode": 7,
                "rules": [4],
            }
        }
        self.job = {"state": "done", "report": self.vote, "attempts": []}
        self.inbox = self.base / "inbox"
        self.outbox = self.base / "outbox"
        self.notices = self.base / "notices"
        for folder in (self.inbox, self.outbox, self.notices):
            folder.mkdir(mode=0o700)

    def decide(self):
        metrics, [item] = report.score(
            [self.job], self.snap, self.pages, {}, {}, auto=True
        )
        self.assertNotIn("review_required", metrics["counts"])
        self.assertNotIn("correct_work_season", metrics["counts"])
        self.assertEqual(
            metrics["counts"]["skipped"] + metrics["counts"]["suggested"], 1
        )
        self.assertEqual(item["action"] == "suggest", "proposed_episode" in item)
        return item

    def test_exact_source_never_uses_history_to_pick_a_candidate(self):
        self.assertEqual(self.decide()["proposed_episode"], "S01E07")
        self.page.update(title="NORTHBOUND")
        self.assertEqual(self.decide()["action"], "suggest")
        self.snap["rules"].append(dict(self.rule, id=5, title="北方列车"))
        self.assertIn("ambiguous_source", self.decide()["issues"])

    def test_no_partial_or_short_match(self):
        self.rule["aliases"] += ["Blue", "海"]
        for name in ("North", "海", "Blue season finale", "北海旅人 新作"):
            self.page.update(title=name)
            self.assertEqual(self.decide()["action"], "skip")

    def test_untrusted_or_unavailable_pages_skip(self):
        prior = self.pages
        self.pages = {}
        self.assertEqual(self.decide()["action"], "skip")
        self.pages = prior
        self.pages["b" * 40] = dict(self.page, title="另一部作品")
        self.assertIn("source_title_conflict", self.decide()["issues"])
        del self.pages["b" * 40]
        self.pages[self.row["release"]] = {"title": "北海旅人", "id": 45}
        self.assertIn("stale_source", self.decide()["issues"])

    def test_automatic_mode_rejects_manual_answers(self):
        with self.assertRaises(ValueError):
            report.score(
                [self.job],
                self.snap,
                self.pages,
                {},
                {self.row["release"]: 7},
                auto=True,
            )

    def test_explicit_season_and_offset_signals(self):
        self.snap.update(ab_signals={"4": "offset"})
        self.assertIn("ab_offset_conflict", self.decide()["issues"])
        self.snap.update(ab_signals={"4": "metadata"})
        self.assertEqual(self.decide()["action"], "suggest")
        self.rule.update(season=2)
        self.vote["selected"]["season"] = 2
        self.assertIn("season_not_explicit", self.decide()["issues"])
        self.page.update(title="北海旅人 第二季")
        self.assertEqual(self.decide()["proposed_episode"], "S02E07")
        self.rule.update(offset=-3)
        self.assertIn("offset_uncertain", self.decide()["issues"])

    def test_wrong_model_and_history_never_force_a_suggestion(self):
        self.row.update(historical_rule=None)
        self.assertIn("unassigned", self.decide()["issues"])
        self.row.update(historical_rule=4)
        self.vote["selected"].update(episode=8)
        self.assertEqual(self.decide()["action"], "skip")
        self.job.update(state="review", report={"error": "model_unsure"})
        self.assertEqual(automatic.category(self.decide()), "model")

    def test_processing_errors_skip_without_an_approval_task(self):
        for state in ("failed", "unknown", "paused", "retry", "running"):
            self.job.update(state=state, report={"error": "request_outcome_unknown"})
            skipped = self.decide()
            self.assertEqual(skipped["action"], "skip")
            self.assertEqual(
                automatic.notice([skipped]),
                {"version": 1, "skipped": [[123, "system"]]},
            )

    @patch("cli.ab_review.sources.request")
    def test_secondary_site_is_fixed_and_evidence_records_origin(self, request):
        request.return_value = (
            '<p class="bangumi-title"><a href="/Home/Bangumi/45">北海旅人</a></p>'
        )
        self.assertEqual(
            sources.fetch("a" * 40, host="mikanime.tv")["host"], "mikanime.tv"
        )
        with self.assertRaises(sources.Fault):
            sources.fetch("a" * 40, host="example.com")
        request.assert_called_once_with("mikanime.tv", "/Home/Episode/" + "a" * 40)

    def test_watch_auto_gathers_evidence_and_exports_no_raw_text(self):
        args = Namespace(
            auto=True,
            snapshot=self.inbox,
            outbox=self.outbox,
            notice_dir=self.notices,
            live=True,
            level="balanced",
            workers=1,
            fetch_site="mikanime.tv",
            state=self.base / "jobs.sqlite",
            pages=self.base / "pages.json",
        )
        evidence.save(self.inbox / "one.json", self.snap)
        evidence.save(args.pages, {})
        with (
            patch.object(evidence.time, "sleep"),
            patch.object(evidence, "fetch", side_effect=sources.Fault("http_302")),
            patch.object(worker, "predict", return_value=self.vote) as paid,
        ):
            cli.scan(args, {})
            [out] = self.outbox.glob("*.json")
            self.assertEqual(evidence.load(out)["details"][0]["action"], "skip")
            [notice] = self.notices.glob("*.json")
            self.assertEqual(
                evidence.load(notice), {"version": 1, "skipped": [[123, "source"]]}
            )
            stamp = notice.stat().st_mtime_ns
            cli.scan(args, {})
            self.assertEqual(stamp, notice.stat().st_mtime_ns)
            evidence.save(args.pages, self.pages, replace=True)
            cli.scan(args, {})
            self.assertEqual(evidence.load(notice)["skipped"], [])
            self.assertEqual(evidence.load(out)["details"][0]["action"], "suggest")
            paid.assert_called_once()

    def test_notice_failure_cannot_change_a_decision(self):
        self.job.update(state="failed", report={"error": "number_range"})
        item = self.decide()
        with patch.object(cli, "save", side_effect=OSError("read-only")):
            cli.write_notice(self.notices, [item])
        self.assertEqual(item["action"], "skip")

    def test_incremental_source_skips_backlog_and_includes_late_download(self):
        cursor = self.base / "seen.json"
        self.snap.update(audit=True)
        with self.assertRaises(ValueError):
            feed.enqueue(self.snap, cursor, self.inbox)
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox, init=True), 0)
        self.assertFalse(list(self.inbox.iterdir()))
        self.snap["population"] = 2
        self.snap["sample"].append(dict(self.row, record=39, release="b" * 40))
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 1)
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 0)
        [path] = self.inbox.glob("*.json")
        batch = evidence.load(path)
        self.assertEqual([r["record"] for r in batch["sample"]], [39])
        self.assertFalse(batch["audit"])
        self.assertNotIn(self.row["title"], cursor.read_text())
        with self.assertRaises(FileExistsError):
            feed.enqueue(self.snap, cursor, self.inbox, init=True)

    def test_history_pruning_does_not_resubmit_survivors(self):
        cursor = self.base / "seen.json"
        other = dict(self.row, record=45, release="b" * 40)
        self.snap.update(audit=True, population=2, sample=[self.row, other])
        feed.enqueue(self.snap, cursor, self.inbox, init=True)
        self.snap.update(population=1, sample=[other])
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 0)
        self.snap.update(population=2, sample=[self.row, other])
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 0)
        # Same numeric ID for a genuinely different release is still new.
        self.snap["sample"][0] = dict(self.row, release="c" * 40)
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 1)
        [path] = self.inbox.glob("*.json")
        self.assertEqual(
            [r["release"] for r in evidence.load(path)["sample"]], ["c" * 40]
        )

    def test_bad_feed_and_failed_publish_do_not_advance_cursor(self):
        cursor = self.base / "seen.json"
        with self.assertRaises(ValueError):
            feed.enqueue(self.snap, cursor, self.inbox, init=True)
        self.snap.update(audit=True)
        feed.enqueue(self.snap, cursor, self.inbox, init=True)
        self.snap.update(population=2)
        self.snap["sample"].append(dict(self.row, record=456, release="b" * 40))
        before = cursor.read_bytes()
        with (
            patch.object(feed, "save", side_effect=OSError("full")),
            self.assertRaises(OSError),
        ):
            feed.enqueue(self.snap, cursor, self.inbox)
        self.assertEqual(cursor.read_bytes(), before)
        self.assertEqual(feed.enqueue(self.snap, cursor, self.inbox), 1)


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_digest_groups_deduplicates_and_rejects_invalid_files(self):
        sdk = types.ModuleType("ab_sdk")
        sdk.Plugin = object
        sdk.points = types.SimpleNamespace(SCHEDULED_TASK="scheduled_task")
        sdk.provider = lambda *a, **kw: lambda f: f
        modules = {
            "ab_sdk": sdk,
            "ab_sdk.events": types.SimpleNamespace(SystemEvent=object),
            "ab_sdk.tasks": types.SimpleNamespace(ScheduledTask=Mock()),
        }
        path = (
            Path(__file__).resolve().parents[1]
            / "plugin"
            / "ab-review-notice"
            / "notice_plugin.py"
        )
        spec = importlib.util.spec_from_file_location("test_notice_plugin", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        values = {}

        async def get(key, default):
            return values.get(key, default)

        async def put(key, value):
            values[key] = value

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "incoming"
            folder.mkdir()
            context = types.SimpleNamespace(
                data_dir=folder.parent,
                log=Mock(),
                bus=Mock(),
                kv=types.SimpleNamespace(get=get, set=put),
            )
            for i, rows in enumerate(
                [
                    [[1, "system"], [2, "source"]],
                    [[2, "source"], [3, "history"]],
                    [[True, "system"]],
                    [[4, "arbitrary"]],
                ]
            ):
                (folder / ("skip-" + str(i) * 64 + ".json")).write_text(
                    json.dumps({"version": 1, "skipped": rows})
                )
            for _ in range(2):
                plugin = module.ReviewNoticePlugin()
                plugin.ctx = context
                await plugin.digest()
            context.bus.publish.assert_called_once()
            event = context.bus.publish.call_args.args[0]
            self.assertEqual(event.total, 3)
            self.assertIn("无需确认", event.describe()[1])
            self.assertNotIn(
                "arbitrary",
                str(event.payload() if hasattr(event, "payload") else event),
            )
            beat = folder / "health.json"
            now = int(module.time.time())
            for state, stamp, expected in (
                ("ok", now, 2),
                ("ok", now, 2),
                ("ok", now - 1801, 3),
                ("paused", now, 3),
                ("ok", now, 4),
            ):
                beat.write_text(
                    json.dumps({"version": 1, "time": stamp, "state": state})
                )
                await plugin.digest()
                self.assertEqual(context.bus.publish.call_count, expected)
            self.assertEqual(
                context.bus.publish.call_args.args[0].kind, "ab-review-notice.connected"
            )
