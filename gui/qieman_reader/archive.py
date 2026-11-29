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


def fetch_metadata(number):
    request = Request(page_url(number, PAGE_SIZE), headers={"Accept": "application/json"})
    with urlopen(request, timeout=30) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise ValueError(f"且慢第 {number} 页没有返回帖子列表")
    keys = ("id", "brokerUserId", "type", "createdAt", "isSticky", "deleted")
    return [{**{key: raw[key] for key in keys}, "extra": {"modifyAt": (raw.get("extra") or {}).get("modifyAt")}}
            for raw in rows]


def normalize(raw):
    if (str(raw["brokerUserId"]) != AUTHOR_ID or raw["type"] != 1
            or raw["deleted"] is not False or raw["canView"] is not True):
        return None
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


def plan_updates(conn, start, end, fetch):
    """匿名列表只用于对照编号和修订时间。置顶帖不能截断普通帖的分页。"""
    known = dict(conn.execute("SELECT id, modified_at FROM posts WHERE published_at >= ?", (start,)))
    wanted_pages = {}
    seen = set()
    page = 1
    seen_pages = set()
    previous = None
    while True:
        rows = fetch(page)
        if not rows:
            break
        signature = tuple(r["id"] for r in rows)
        if signature in seen_pages:
            raise ValueError(f"且慢第 {page} 页重复返回了已读页面")
        seen_pages.add(signature)
        wanted = {}
        for raw in rows:
            published = site_time(raw["createdAt"], "seconds")
            if not raw.get("isSticky"):
                if previous and published > previous:
                    raise ValueError(f"且慢第 {page} 页的发布时间排序发生变化，请重新运行")
                previous = published
            if (start <= published <= end and str(raw["brokerUserId"]) == AUTHOR_ID
                    and raw["type"] == 1 and not raw["deleted"] and raw["id"] not in seen):
                seen.add(raw["id"])
                revision = content_revision(raw)
                if known.get(raw["id"], "") < revision:
                    wanted[raw["id"]] = revision
        if wanted:
            wanted_pages[page] = wanted
        if previous and previous < start:
            break
        page += 1
    return wanted_pages, len(seen), page


def read_visible_page(rows, wanted):
    if not isinstance(rows, list):
        raise ValueError("请提供当前且慢页面中的 JSON 帖子列表")
    posts = {}
    for raw in rows:
        if raw["id"] in wanted:
            post = normalize(raw)
            if post is None:
                raise ValueError(f"原帖 {raw['id']} 不可查看。请在 Chrome 登录且慢并确认原帖可读")
            if post["modified_at"] < wanted[raw["id"]]:
                raise ValueError(f"原帖 {raw['id']} 是较早的版本。请刷新且慢列表后重新复制")
            posts[post["id"]] = post
    if posts.keys() != wanted.keys():
        raise ValueError("本页与待更新的原帖编号不符。请确认页码，若列表已变化请重新运行 update")
    return list(posts.values())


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


def download_media(conn):
    pending = conn.execute("SELECT key, url FROM media WHERE data IS NULL ORDER BY url").fetchall()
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


def update(conn, full, read_in_browser):
    now = datetime.now(ZONE)
    latest = None if full else conn.execute("SELECT max(published_at) FROM posts").fetchone()[0]
    start = scan_start(now, latest)
    end = now.replace(tzinfo=None).isoformat(timespec="seconds")
    wanted, count, pages = plan_updates(conn, start, end, fetch_metadata)
    print(f"从 {start[:10]} 核对 {pages} 页、{count} 篇，"
          f"{sum(len(ids) for ids in wanted.values())} 篇需要读取正文。", flush=True)
    posts = read_in_browser(wanted) if wanted else []
    added, changed = save_posts(conn, posts, end)
    print(f"新增 {added} 篇，更新 {changed} 篇。", flush=True)
    downloaded, failed = download_media(conn)
    print(f"新存配图 {downloaded} 张，仍待下载 {failed} 张。", flush=True)
    return 1 if failed else 0
