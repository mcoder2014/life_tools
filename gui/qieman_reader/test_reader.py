import sqlite3
import unittest
from datetime import datetime

from archive import SCHEMA, ZONE, normalize, plan_updates, read_visible_page, save_posts, scan_start
from reader import read_posts


def raw_post(number, day):
    return {"id": number, "brokerUserId": "793413", "userName": "ETF拯救世界", "type": 1,
            "createdAt": day + "T12:00:00", "modified": day + "T12:00:00.1", "extra": {}, "isSticky": False,
            "canView": True, "deleted": False, "content": {"title": "", "images": [], "contents": [
                {"contentType": 1, "detail": "第一段\n\n第二段"}]}, "commentList": [{"detail": "读者评论"}]}


class ReaderTests(unittest.TestCase):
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

    def test_metadata_does_not_stand_in_for_visible_body(self):
        raw = raw_post(12, "2026-11-28")
        raw["extra"]["modifyAt"] = "2026-11-28 12:08:30"
        private = dict(raw, canView=False)
        other = dict(raw, id=13, brokerUserId="999")
        pinned = dict(raw_post(1, "2020-01-01"), isSticky=True)
        older = raw_post(8, "2026-11-20")
        pages = {1: [pinned, private, other], 2: [older]}
        wanted, count, last = plan_updates(self.db, "2026-11-25", "2026-11-30", pages.__getitem__)
        self.assertEqual((wanted, count, last), ({1: {12: "2026-11-28T12:08:30.000"}}, 1, 2))
        with self.assertRaisesRegex(ValueError, "不可查看"):
            read_visible_page([private], wanted[1])
        with self.assertRaisesRegex(ValueError, "编号不符"):
            read_visible_page([older], wanted[1])
        with self.assertRaisesRegex(ValueError, "较早的版本"):
            read_visible_page([dict(raw, extra={})], wanted[1])
        self.assertEqual(self.db.execute("SELECT count(*) FROM posts").fetchone()[0], 0)
        visible = read_visible_page([raw, other, pinned], wanted[1])
        save_posts(self.db, visible, raw["createdAt"])
        private["modified"] = "2026-11-29T13:00:00"
        self.assertEqual(plan_updates(self.db, "2026-11-25", "2026-11-30", pages.__getitem__)[0], {})

    def test_keyset_cursor_and_literal_search(self):
        rows = [normalize(raw_post(n, "2026-11-28")) for n in range(1, 15)]
        rows[0]["body"] = "组合占比 5%"
        rows.append(normalize(raw_post(15, "2025-12-31")))
        save_posts(self.db, rows, "2026-11-29T12:00:00")
        first = read_posts(self.db, "2026-11", "", "")
        second = read_posts(self.db, "2026-11", "", first["cursor"])
        ids = [r["id"] for r in first["posts"] + second["posts"]]
        self.assertEqual(ids, list(range(14, 0, -1)))
        self.assertIsNone(second["cursor"])
        self.assertEqual(read_posts(self.db, "", "%", "")["total"], 1)
        self.assertEqual(read_posts(self.db, "2025-12", "", "")["total"], 1)

    def test_rolling_window_and_repeated_page(self):
        self.assertEqual(scan_start(datetime(2024, 2, 29, tzinfo=ZONE), None), "2021-02-28T00:00:00")
        self.assertEqual(scan_start(datetime(2026, 11, 29, tzinfo=ZONE), "2026-11-28T14:47:51"),
                         "2026-11-21T00:00:00")
        with self.assertRaisesRegex(ValueError, "重复"):
            plan_updates(self.db, "2023-01-01", "2026-12-31", lambda _: [raw_post(1, "2026-11-28")])
