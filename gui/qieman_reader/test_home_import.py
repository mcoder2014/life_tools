import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

from archive import SCHEMA, ZONE, normalize, save_posts
from home_import import author_profile, ensure_import_schema, send_archive
from test_reader import raw_post


def decode_request(body, mime):
    if mime == "application/json":
        return json.loads(body), {}
    form = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + mime + "\r\n\r\n").encode() + body)
    fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
              for part in form.iter_parts()}
    return json.loads(fields.pop("payload")), fields


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.profile = ("ETF拯救世界", "image/jpeg", b"\xff\xd8\xffreal-avatar")
        today = datetime.now(ZONE).date()
        self.posts = [normalize(raw_post(15 - n, (today - timedelta(days=n)).isoformat())) for n in range(3)]
        self.urls = ["https://cdn-community.qieman.com/b.png", "https://cdn-community.qieman.com/a.png"]
        self.posts[0]["images"] = json.dumps(self.urls)
        save_posts(self.conn, self.posts, today.isoformat())
        self.conn.executemany("UPDATE media SET mime='image/png',data=? WHERE url=?",
                              [(b"first", self.urls[0]), (b"second", self.urls[1])])
        self.conn.commit()
        ensure_import_schema(self.conn)

    def test_order_fields_visibility_original_dates_and_incremental_sync(self):
        calls = []

        def upload(path, body, mime):
            payload, files = decode_request(body, mime)
            calls.append((path, payload, files, mime))
            return {"id": str(700 + int(path.rsplit("/", 1)[1])), "status": "created"}

        stats = send_archive(self.conn, "target-a", self.profile, "owner", None, upload)
        self.assertEqual(stats["created"], 3)
        self.assertEqual([c[0] for c in calls], [f"/api/blogs/imports/qieman/793413/posts/{n}" for n in (15, 14, 13)])
        _, first, files, _ = calls[0]
        self.assertEqual(first["author"]["display_name"], "ETF拯救世界")
        self.assertEqual(files[first["author"]["avatar_file"]], self.profile[2])
        self.assertEqual(first["visibility"], "owner")
        self.assertEqual(first["source_url"], self.posts[0]["source_url"])
        self.assertEqual(first["published_at"], self.posts[0]["published_at"] + "+08:00")
        self.assertEqual(datetime.fromisoformat(first["source_updated_at"]),
                         datetime.fromisoformat(self.posts[0]["modified_at"]).replace(tzinfo=ZONE))
        self.assertEqual([p["text"] for p in first["body"][:2]], ["第一段", "第二段"])
        self.assertEqual([files[p["file_ref"]] for p in first["body"][2:]], [b"first", b"second"])
        self.assertEqual(calls[1][3], "application/json")
        self.assertNotIn("avatar_file", calls[1][1]["author"])
        self.assertEqual(send_archive(self.conn, "target-a", self.profile, "authenticated", None, upload)["skipped"], 3)
        self.assertEqual(len(calls), 3)
        edited = dict(self.posts[-1], body="补充", modified_at=self.posts[-1]["published_at"] + ".999")
        save_posts(self.conn, [edited], edited["modified_at"])
        self.assertEqual(send_archive(self.conn, "target-a", self.profile, "owner", None, upload)["skipped"], 2)
        self.assertEqual(calls[-1][1]["body"], [{"type": "paragraph", "text": "补充"}])
        updated_profile = (self.profile[0], self.profile[1], b"\xff\xd8\xffnew-avatar")
        self.assertEqual(send_archive(self.conn, "target-a", updated_profile, "owner", None, upload)["skipped"], 2)
        self.assertEqual(calls[-1][2]["avatar.jpg"], updated_profile[2])
        self.assertEqual(send_archive(self.conn, "target-b", updated_profile, "owner", None, upload)["created"], 3)

    def test_only_confirmed_remote_results_advance_and_single_post_can_replay(self):
        attempts = []

        def send(path, body, mime):
            number = path.split("/")[-1]
            attempts.append(number)
            if attempts == ["15", "14"]:
                raise ConnectionError("断开")
            return {"id": str(1000 + int(number)), "status": "unchanged" if number != "15" else "created"}

        with self.assertRaises(ConnectionError):
            send_archive(self.conn, "a", self.profile, "owner", None, send)
        stats = send_archive(self.conn, "a", self.profile, "owner", None, send)
        self.assertEqual((stats["skipped"], stats["unchanged"]), (1, 2))
        self.assertEqual(attempts, ["15", "14", "14", "13"])
        with self.assertRaisesRegex(ValueError, "有效的导入结果"):
            send_archive(self.conn, "b", self.profile, "owner", 15, lambda *unused: {"id": "44"})
        self.assertEqual(self.conn.execute("SELECT count(*) FROM home_server_imports WHERE target='b'").fetchone()[0], 0)
        self.assertEqual(send_archive(self.conn, "a", self.profile, "owner", 14, send)["unchanged"], 1)
        with self.assertRaisesRegex(ValueError, "没有该作者的原帖"):
            send_archive(self.conn, "a", self.profile, "owner", 9999, send)

    def test_missing_image_fails_entire_post_before_transmission(self):
        self.conn.execute("UPDATE media SET data=NULL WHERE url=?", (self.urls[-1],))
        with self.assertRaisesRegex(ValueError, "第 2 张配图"):
            send_archive(self.conn, "x", self.profile, "owner", 15,
                         lambda *unused: self.fail("缺图不应上传"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM home_server_imports").fetchone()[0], 0)

    def test_archive_upgrade_and_first_offline_avatar(self):
        ensure_import_schema(self.conn)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM posts").fetchone()[0], len(self.posts))
        with patch("home_import.read_source_profile", side_effect=AssertionError("离线导入访问了且慢")):
            with self.assertRaisesRegex(ValueError, "离线档案尚未保存"):
                author_profile(self.conn, True, None)
            with tempfile.TemporaryDirectory() as directory:
                avatar = Path(directory) / "avatar.jpg"
                avatar.write_bytes(self.profile[2])
                self.assertEqual(author_profile(self.conn, True, avatar), self.profile)
            self.assertEqual(author_profile(self.conn, True, None), self.profile)

    def test_old_archive_rows_are_filtered_for_normal_first_backfill(self):
        old = normalize(raw_post(1, "2000-01-01"))
        save_posts(self.conn, [old], self.posts[0]["published_at"])
        results = []

        def send(path, body, mime):
            results.append(path)
            return {"id": "18", "status": "created"}

        self.assertEqual(send_archive(self.conn, "x", self.profile, "owner", None, send)["created"], 3)
        self.assertFalse(any(path.endswith("/1") for path in results))
