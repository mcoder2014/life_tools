import http.client
import io
import sqlite3
import subprocess
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, call, patch

from archive import SCHEMA, ZONE, collect_pages, download_media, normalize, save_posts, scan_start, update
from chrome import read_page
from home_import import ensure_import_schema


def raw_post(number, day):
    return {"id": number, "brokerUserId": "793413", "userName": "ETF拯救世界", "type": 1,
            "createdAt": day + "T12:00:00", "modified": day + "T12:00:00.1", "extra": {}, "isSticky": False,
            "canView": True, "deleted": False, "content": {"title": "", "images": [], "contents": [
                {"contentType": 1, "detail": "第一段\n\n第二段"}]}, "commentList": [{"detail": "读者评论"}]}


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.addCleanup(self.db.close)

    def test_body_gallery_and_idempotent_edits(self):
        raw = raw_post(10, "2026-11-26")
        url = "https://cdn-community.qieman.com/demo.png"
        raw["content"]["images"] = [url]
        raw["content"]["contents"].append({"contentType": 2, "detail": url})
        original = normalize(raw)
        self.assertEqual(original["body"], "第一段\n\n第二段")
        self.assertEqual(original["images"].count(url), 1)
        self.assertEqual(save_posts(self.db, [original], raw["createdAt"]), (1, 0))
        self.assertEqual(save_posts(self.db, [original], raw["createdAt"]), (0, 0))
        edited = dict(original, body="新正文", modified_at="2026-11-27T12:00:00.000")
        self.assertEqual(save_posts(self.db, [edited], edited["modified_at"]), (0, 1))
        self.assertEqual(save_posts(self.db, [original], raw["createdAt"]), (0, 0))
        self.assertEqual(self.db.execute("SELECT body FROM posts").fetchone()[0], "新正文")

    def test_chrome_page_filters_authors_checks_visibility_and_keeps_versions(self):
        raw = raw_post(12, "2026-11-28")
        raw["extra"]["modifyAt"] = "2026-11-28 12:08:30"
        private = dict(raw, canView=False)
        other = dict(raw, id=13, brokerUserId="999", userName="其他人", userAvatarUrl="https://example.org/other.jpg")
        raw["userAvatarUrl"] = "https://asset2.qieman.com/author.jpg"
        pinned = dict(raw_post(1, "2020-01-01"), isSticky=True)
        older = raw_post(8, "2026-11-20")
        pages = {1: [pinned, other, private], 2: [older]}
        with self.assertRaisesRegex(ValueError, "不可查看"):
            collect_pages(self.db, "2026-11-25", "2026-11-30", pages.__getitem__, None)
        self.assertEqual(self.db.execute("SELECT count(*) FROM posts").fetchone()[0], 0)
        pages[1][-1] = raw
        posts, author, count, last = collect_pages(self.db, "2026-11-25", "2026-11-30", pages.__getitem__, None)
        self.assertEqual((author, count, last), (("ETF拯救世界", raw["userAvatarUrl"]), 1, 2))
        self.assertEqual([p["id"] for p in posts], [12])
        self.assertEqual(posts[0]["modified_at"], "2026-11-28T12:08:30.000")
        save_posts(self.db, posts, raw["createdAt"])
        raw["modified"] = "2026-11-29T13:00:00"
        self.assertEqual(collect_pages(self.db, "2026-11-25", "2026-11-30", pages.__getitem__, None)[0], [])

    def test_picture_only_posts_and_one_interrupted_download(self):
        raw = raw_post(18, "2026-11-28")
        raw["content"] = {"images": ["https://cdn-community.qieman.com/a.png", "https://cdn-community.qieman.com/b.png"]}
        post = normalize(raw)
        self.assertEqual(post["body"], "")
        raw["content"]["contents"] = None
        self.assertEqual(normalize(raw), post)
        save_posts(self.db, [post], post["published_at"])
        image = b"\x89PNG\r\n\x1a\ndata"
        with patch("archive.urlopen", side_effect=[http.client.IncompleteRead(b""), io.BytesIO(image)]):
            self.assertEqual(download_media(self.db, None), (1, 1))
        rows = self.db.execute("SELECT data FROM media ORDER BY url").fetchall()
        self.assertEqual([r[0] for r in rows], [None, image])

    def test_chrome_reads_escaped_json_and_rejects_non_feed_pages(self):
        html = b'<html><body>Pretty print<pre>[{"text":"&lt;pre&gt; &amp;amp;"}]</pre></body></html>'
        with patch("chrome.subprocess.run", return_value=subprocess.CompletedProcess([], 0, html)) as run:
            self.assertEqual(read_page(["chrome"], 2), [{"text": "<pre> &amp;"}])
            command = run.call_args.args[0]
            self.assertIn("--headless", command)
            self.assertIn("pageNum=2", command[-1])
        for html, message in [(b"<form>login</form>", "未显示"), (b"<pre>{}</pre>", "没有返回")]:
            with self.subTest(html=html), patch("chrome.subprocess.run", return_value=subprocess.CompletedProcess([], 0, html)):
                with self.assertRaisesRegex(ValueError, message):
                    read_page(["chrome"], 1)

    def test_rolling_window_and_repeated_page(self):
        self.assertEqual(scan_start(datetime(2024, 2, 29, tzinfo=ZONE), None), "2021-02-28T00:00:00")
        self.assertEqual(scan_start(datetime(2026, 11, 29, tzinfo=ZONE), "2026-11-28T14:47:51"),
                         "2026-11-21T00:00:00")
        with self.assertRaisesRegex(ValueError, "重复"):
            collect_pages(self.db, "2023-01-01", "2026-12-31", lambda _: [raw_post(1, "2026-11-28")], None)

    def test_incomplete_old_archive_gets_one_full_scan_then_incremental(self):
        yesterday = datetime.now(ZONE).date() - timedelta(days=1)
        latest = raw_post(15, yesterday.isoformat())
        latest["userAvatarUrl"] = "https://asset2.qieman.com/author.jpg"
        old = raw_post(8, (yesterday - timedelta(days=150)).isoformat())
        older = raw_post(7, (yesterday - timedelta(days=400)).isoformat())
        save_posts(self.db, [normalize(latest)], latest["createdAt"])
        ensure_import_schema(self.db)
        read_page = Mock(side_effect={1: [latest], 2: [old], 3: [older], 4: []}.__getitem__)
        with patch("sys.stdout", new_callable=io.StringIO):
            update(self.db, False, read_page, None)
            self.assertEqual(read_page.call_args_list, [call(1), call(2), call(3), call(4)])
            self.assertEqual(self.db.execute("SELECT count(*) FROM posts").fetchone()[0], 3)
            read_page.reset_mock()
            update(self.db, False, read_page, None)
            self.assertEqual(read_page.call_args_list, [call(1), call(2)])
        self.assertEqual(self.db.execute("SELECT feed_latest_at FROM sync_state").fetchone()[0], latest["createdAt"])

    def test_one_online_post_skips_other_bodies_pictures_and_does_not_advance_window(self):
        day = (datetime.now(ZONE).date() - timedelta(days=1)).isoformat()
        target, blocked, pending = (raw_post(i, day) for i in (11, 12, 13))
        target["userAvatarUrl"] = "https://asset2.qieman.com/author.jpg"
        target["content"]["images"] = ["https://cdn-community.qieman.com/target.png"]
        pending["content"]["images"] = ["https://cdn-community.qieman.com/old.png"]
        blocked["canView"] = False
        save_posts(self.db, [normalize(pending)], pending["createdAt"])
        ensure_import_schema(self.db)
        with patch("archive.urlopen", return_value=io.BytesIO(b"\x89PNG\r\n\x1a\nfixture")) as download, \
             patch("sys.stdout", new_callable=io.StringIO):
            update(self.db, False, {1: [blocked, target]}.__getitem__, 11)
        download.assert_called_once()
        self.assertEqual(download.call_args.args[0].full_url, target["content"]["images"][0])
        self.assertEqual(self.db.execute("SELECT feed_latest_at FROM sync_state").fetchone()[0], "")
        self.assertEqual(self.db.execute("SELECT count(*) FROM posts WHERE id=12").fetchone()[0], 0)
        self.assertIsNone(self.db.execute("SELECT data FROM media WHERE url=?", (pending["content"]["images"][0],)).fetchone()[0])
