"""Exercise a timer run against a temporary local catalog. Never open the network."""

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cli.ab_review import __main__ as cli
from cli.ab_review import evidence, monitor, sources, worker


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "runtime"
        self.notices = self.root / "incoming"
        self.notices.mkdir(mode=0o700)
        self.db = self.root / "ab.db"
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE torrent(id INTEGER PRIMARY KEY,name TEXT,homepage TEXT,bangumi_id INTEGER,downloaded INTEGER);
                CREATE TABLE bangumi(id INTEGER PRIMARY KEY,official_title TEXT,title_raw TEXT,title_aliases TEXT,
                   season INTEGER,season_offset INTEGER,episode_offset INTEGER,episode_type TEXT,deleted INTEGER);
                INSERT INTO bangumi VALUES(8,'北海旅人','Northbound','[]',1,0,0,'episode',0);
                INSERT INTO torrent VALUES(1,'Northbound [01]','https://mikanime.tv/Home/Episode/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',8,1);
                INSERT INTO torrent VALUES(2,'Northbound [02]','https://mikanime.tv/Home/Episode/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',8,0);
            """)
        for module, name in [
            (monitor, "key"),
            (evidence, "fetch"),
            (worker, "predict"),
        ]:
            mock = patch.object(module, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.fetch.side_effect = sources.Fault("http_302")
        self.predict.return_value = {"error": "model_unsure"}

    def invoke(self, *flags):
        command = [
            "monitor",
            "--database",
            str(self.db),
            "--runtime",
            str(self.state),
            "--notice-dir",
            str(self.notices),
            "--fetch-site",
            "mikanime.tv",
            *flags,
        ]
        with patch.object(sys, "argv", command), patch.object(evidence.time, "sleep"):
            monitor.main()

    def download(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE torrent SET downloaded=1")
            db.commit()

    def test_baseline_has_no_calls_or_alerts(self):
        original = self.db.read_bytes()
        self.invoke("--init")
        self.assertFalse(list(self.notices.iterdir()))
        self.invoke("--live")
        self.assertEqual(self.db.read_bytes(), original)
        self.fetch.assert_not_called()
        self.predict.assert_not_called()
        self.assertEqual(evidence.load(self.notices / "health.json")["state"], "ok")
        with self.assertRaises(ValueError):
            self.invoke("--init")

    def test_automatic_skip_published_and_archived_once(self):
        self.invoke("--init")
        self.download()
        original = self.db.read_bytes()
        self.invoke("--live")
        self.invoke("--live")
        self.assertEqual(self.db.read_bytes(), original)
        self.predict.assert_called_once()
        self.fetch.assert_called_once()
        [path] = self.notices.glob("skip-*.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(evidence.load(path), {"version": 1, "skipped": [[2, "model"]]})
        self.assertFalse(list((self.state / "inbox").iterdir()))
        self.assertEqual(len(list((self.state / "archive").iterdir())), 1)

    def test_notice_write_failure_preserves_input_for_retry(self):
        self.invoke("--init")
        self.download()
        with patch.object(cli, "write_notice", return_value=False):
            self.invoke("--live")
        self.assertEqual(evidence.load(self.notices / "health.json")["state"], "error")
        self.assertTrue(list((self.state / "inbox").iterdir()))
        self.invoke("--live")
        self.predict.assert_called_once()
        self.assertTrue(list(self.notices.glob("skip-*.json")))

    def test_request_pause_does_not_rebill_on_timer_restart(self):
        self.invoke("--init")
        self.download()
        self.predict.return_value = {"error": "http_429"}
        self.invoke("--live")
        self.invoke("--live")
        self.predict.assert_called_once()
        self.assertEqual(evidence.load(self.notices / "health.json")["state"], "paused")

    def test_explicit_group_only_for_anonymous_files(self):
        self.notices.chmod(0o2750)
        gid = str(self.notices.stat().st_gid)
        self.invoke("--init", "--notice-gid", gid)
        self.download()
        self.invoke("--live", "--notice-gid", gid)
        self.invoke("--live", "--notice-gid", gid)
        for path in self.notices.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(str(path.stat().st_gid), gid)
            self.assertNotIn("Northbound", path.read_text())
        [report] = (self.state / "outbox").glob("*.json")
        self.assertEqual(report.stat().st_mode & 0o777, 0o600)

    def test_shared_or_linked_paths_are_rejected(self):
        self.notices.chmod(0o2750)
        with self.assertRaises(ValueError):
            self.invoke("--init")
        with self.assertRaises(ValueError):
            self.invoke("--init", "--notice-gid", str(self.notices.stat().st_gid + 1))
        self.notices.chmod(0o700)
        (self.notices / "health.json").symlink_to(self.db)
        with self.assertRaises(ValueError):
            self.invoke("--init")

    def test_no_baseline_fails_without_sending_backlog(self):
        self.invoke("--init")
        (self.state / "seen.json").rename(self.state / "moved.json")
        with self.assertRaises(ValueError):
            self.invoke("--live")
        self.predict.assert_not_called()
        self.assertEqual(evidence.load(self.notices / "health.json")["state"], "error")
