"""且慢作者主帖的采集与 SQLite 归档。时间统一按 UTC+8 保存。"""

import calendar
import hashlib
import http.client
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


AUTHOR_ID = "793413"
SITE = "https://qieman.com"
FEED = SITE + "/pmdj/v2/community/space/userCenterPost/list"
ZONE = timezone(timedelta(hours=8))
DATA_HOME = (Path.home() / "Library/Application Support" if sys.platform == "darwin"
             else Path.home() / ".local/share")
DEFAULT_DB = DATA_HOME / "QiemanReader/posts.sqlite3"
PAGE_SIZE = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY, author_id TEXT NOT NULL, author_name TEXT NOT NULL,
    published_at TEXT NOT NULL, modified_at TEXT NOT NULL, title TEXT NOT NULL,
    body TEXT NOT NULL, images TEXT NOT NULL, source_url TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_timeline ON posts(published_at DESC, id DESC);
CREATE TABLE IF NOT EXISTS media (
    key TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, mime TEXT, data BLOB
);
CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK(id = 1), checked_at TEXT NOT NULL
);
"""

UPSERT_POST = """
INSERT INTO posts(id, author_id, author_name, published_at, modified_at, title, body, images, source_url)
VALUES (:id, :author_id, :author_name, :published_at, :modified_at, :title, :body, :images, :source_url)
ON CONFLICT(id) DO UPDATE SET
    author_name=excluded.author_name, published_at=excluded.published_at, modified_at=excluded.modified_at,
    title=excluded.title, body=excluded.body, images=excluded.images
WHERE excluded.modified_at >= posts.modified_at AND
    (posts.author_name, posts.published_at, posts.modified_at, posts.title, posts.body, posts.images) <>
    (excluded.author_name, excluded.published_at, excluded.modified_at, excluded.title, excluded.body, excluded.images)
"""


def open_archive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.executescript(SCHEMA)
    return conn


def site_time(value, precision):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(ZONE).replace(tzinfo=None)
    return stamp.isoformat(timespec=precision)


def content_revision(raw):
    # 且慢的 modified 也随社区互动变化，正文编辑时间单独记录在 extra.modifyAt。
    edited = (raw.get("extra") or {}).get("modifyAt")
    return site_time(edited or raw["createdAt"], "milliseconds")


def scan_start(now, latest):
    year = now.year - 3
    day = min(now.day, calendar.monthrange(year, now.month)[1])
    first = now.date().replace(year=year, day=day)
    if latest:
        first = max(first, datetime.fromisoformat(latest).date() - timedelta(days=7))
    return first.isoformat() + "T00:00:00"


def page_url(number, size):
    query = urlencode({"pageNum": number, "pageSize": size, "postType": 1,
                       "spaceUserId": AUTHOR_ID, "contentVersion": 0, "orderBy": "byCreatedAt"})
    return FEED + "?" + query


def normalize(raw):
    if raw.get("canView") is not True:
        raise ValueError(f"原帖 {raw['id']} 不可查看。请运行 --login，在 Chrome 确认该账号可读原帖。")
    content = raw["content"]
    text = []
    pictures = list(content.get("images") or [])
    for block in content.get("contents") or []:
        kind, value = block["contentType"], block["detail"]
        if kind == 1:
            text.append(value)
        elif kind == 2:
            pictures.append(value)
        else:
            raise ValueError(f"原帖 {raw['id']} 含未识别正文类型 {kind}")
    pictures = list(dict.fromkeys(pictures))
    for url in pictures:
        address = urlsplit(url)
        if address.scheme != "https" or address.netloc != "cdn-community.qieman.com":
            raise ValueError(f"原帖 {raw['id']} 的配图来源发生变化")
    body = "\n\n".join(text)
    title = content.get("title") or raw.get("title") or ""
    if not (body.strip() or pictures or title) or raw.get("richContent") or raw.get("files"):
        raise ValueError(f"原帖 {raw['id']} 缺少可识别正文或包含新格式附件")
    return {"id": raw["id"], "author_id": AUTHOR_ID, "author_name": raw["userName"],
            "published_at": site_time(raw["createdAt"], "seconds"),
            "modified_at": content_revision(raw), "title": title, "body": body,
            "images": json.dumps(pictures, ensure_ascii=False),
            "source_url": SITE + "/content/content-detail?postId=" + str(raw["id"])}


def collect_pages(conn, start, end, read_page, post_id):
    """在同一份 Chrome 页面里比对版本并取正文。置顶帖不参与翻页截止判断。"""
    known = {} if post_id is not None else dict(
        conn.execute("SELECT id, modified_at FROM posts WHERE published_at >= ?", (start,)))
    posts = []
    author = None
    seen = set()
    page = 1
    seen_pages = set()
    previous = None
    while True:
        rows = read_page(page)
        if not rows:
            break
        signature = tuple(r["id"] for r in rows)
        if signature in seen_pages:
            raise ValueError(f"且慢第 {page} 页重复返回了已读页面")
        seen_pages.add(signature)
        for raw in rows:
            published = site_time(raw["createdAt"], "seconds")
            if not raw.get("isSticky"):
                if previous and published > previous:
                    raise ValueError(f"且慢第 {page} 页的发布时间排序发生变化，请重新运行")
                previous = published
            if str(raw["brokerUserId"]) != AUTHOR_ID or raw["type"] != 1 or raw["deleted"] is not False:
                continue
            if author is None and raw.get("userName") and raw.get("userAvatarUrl"):
                author = (raw["userName"], raw["userAvatarUrl"])
            if post_id is not None and raw["id"] != post_id:
                continue
            if not start <= published <= end or raw["id"] in seen:
                continue
            seen.add(raw["id"])
            if post_id is not None or known.get(raw["id"], "") < content_revision(raw):
                posts.append(normalize(raw))
        if (post_id is not None and posts) or (previous and previous < start):
            break
        page += 1
    if post_id is not None and not posts:
        raise ValueError(f"且慢近三年的本人主帖中未找到 {post_id}。已归档的旧帖可用 --archive-only 试传。")
    return posts, author, len(seen), page


def save_posts(conn, posts, checked_at):
    urls = {url for post in posts for url in json.loads(post["images"])}
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute("SELECT count(*) FROM posts").fetchone()[0]
        changes = conn.total_changes
        conn.executemany(UPSERT_POST, posts)
        written = conn.total_changes - changes
        added = conn.execute("SELECT count(*) FROM posts").fetchone()[0] - before
        conn.executemany("INSERT INTO media(key, url) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                         [(hashlib.sha256(url.encode()).hexdigest(), url) for url in urls])
        conn.execute("""INSERT INTO sync_state(id, checked_at) VALUES (1, ?)
                        ON CONFLICT(id) DO UPDATE SET checked_at=max(checked_at, excluded.checked_at)""",
                     (checked_at,))
    return added, written - added


def download_media(conn, urls):
    sql = "SELECT key, url FROM media WHERE data IS NULL"
    if urls is not None:
        if not urls:
            return 0, 0
        sql += " AND url IN (" + ",".join("?" for _ in urls) + ")"
    pending = conn.execute(sql + " ORDER BY url", urls or ()).fetchall()
    failed = 0
    for index, (key, url) in enumerate(pending, 1):
        try:
            request = Request(url, headers={"Accept": "image/*"})
            with urlopen(request, timeout=45) as response:
                blob = response.read()
            if blob.startswith(b"\xff\xd8\xff"):
                mime = "image/jpeg"
            elif blob.startswith(b"\x89PNG\r\n\x1a\n"):
                mime = "image/png"
            elif blob.startswith((b"GIF87a", b"GIF89a")):
                mime = "image/gif"
            elif blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
                mime = "image/webp"
            else:
                raise ValueError("文件格式无法识别")
            with conn:
                conn.execute("UPDATE media SET mime=?, data=? WHERE key=? AND data IS NULL", (mime, blob, key))
        except (OSError, ValueError, http.client.HTTPException) as error:
            failed += 1
            print(f"配图 {url} 下载失败，{error}", file=sys.stderr, flush=True)
        if index % 25 == 0 or index == len(pending):
            print(f"已处理配图 {index}/{len(pending)}", flush=True)
    return len(pending) - failed, failed


def update(conn, full, read_page, post_id):
    now = datetime.now(ZONE)
    covered = conn.execute("SELECT feed_latest_at FROM sync_state WHERE id=1").fetchone()
    start = scan_start(now, covered[0] if covered and not full and post_id is None else None)
    end = now.replace(tzinfo=None).isoformat(timespec="seconds")
    posts, author, count, pages = collect_pages(conn, start, end, read_page, post_id)
    if author is None:
        raise ValueError("且慢列表缺少目标作者的名称或头像，请在 Chrome 核对作者主页。")
    added, changed = save_posts(conn, posts, end)
    print(f"Chrome 自 {start[:10]} 核对 {pages} 页、{count} 篇，新增 {added} 篇，更新 {changed} 篇。", flush=True)
    urls = None
    if post_id is not None:
        urls = json.loads(conn.execute("SELECT images FROM posts WHERE id=?", (post_id,)).fetchone()[0])
    downloaded, failed = download_media(conn, urls)
    if failed:
        raise ValueError(f"新存配图 {downloaded} 张，仍有 {failed} 张待下载。重跑原命令可补齐。")
    print(f"新存配图 {downloaded} 张。", flush=True)
    # 仅完整扫描可以推进窗口。旧档和单篇试传没有覆盖更早的来源页。
    if post_id is None:
        with conn:
            conn.execute("""UPDATE sync_state SET feed_latest_at=max(feed_latest_at, coalesce((
                            SELECT max(published_at) FROM posts WHERE author_id=? AND published_at<=?
                            ), ?)) WHERE id=1""", (AUTHOR_ID, end, end))
    return author
