"""把且慢本机档案按原帖 ID 和版本手动导入 Home Server。"""

import hashlib
import http.client
import json
import os
import secrets
import sqlite3
import sys
from datetime import datetime
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from archive import AUTHOR_ID, PAGE_SIZE, ZONE, page_url, scan_start


AVATAR_LIMIT = 2 << 20
IMAGE_LIMIT = 8 << 20
REQUEST_LIMIT = 64 << 20
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}


def ensure_import_schema(conn):
    """升级旧档案时保留现有采集进度，只有启用站内导入的档案需要这些字段。"""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        columns = {r[1] for r in conn.execute("PRAGMA table_info(sync_state)")}
        if "profile_name" not in columns:
            conn.execute("ALTER TABLE sync_state ADD COLUMN profile_name TEXT")
            conn.execute("ALTER TABLE sync_state ADD COLUMN profile_avatar BLOB")
        if "home_profiles" not in columns:
            conn.execute("ALTER TABLE sync_state ADD COLUMN home_profiles TEXT NOT NULL DEFAULT '{}'")
        conn.execute("""CREATE TABLE IF NOT EXISTS home_server_imports (
            target TEXT NOT NULL, post_id INTEGER NOT NULL, source_version TEXT NOT NULL,
            source_digest TEXT NOT NULL, profile_digest TEXT NOT NULL, remote_id TEXT NOT NULL,
            PRIMARY KEY(target, post_id)) WITHOUT ROWID""")


def read_source_profile():
    # 这一页只取指定作者的公开资料。认证、正文和其他用户的交互数据不参与头像采集。
    url = page_url(1, PAGE_SIZE)
    with urlopen(Request(url, headers={"Accept": "application/json"}), timeout=30) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise ValueError("且慢作者资料没有返回帖子列表")
    author = next((r for r in rows if str(r.get("brokerUserId")) == AUTHOR_ID and r.get("type") == 1
                   and not r.get("deleted") and r.get("userName") and r.get("userAvatarUrl")), None)
    if author is None:
        raise ValueError("且慢作者资料缺少该账号的名称或头像")
    url = urlsplit(author["userAvatarUrl"])
    if url.scheme != "https" or url.netloc != "asset2.qieman.com" or url.fragment:
        raise ValueError("且慢作者头像来源发生变化")
    # 仅向已核对的头像源读取图片；不跟随跳转，也不携带 Home Server 凭证。
    cdn = http.client.HTTPSConnection(url.hostname, timeout=30)
    try:
        cdn.request("GET", url.path + ("?" + url.query if url.query else ""),
                    headers={"Accept": "image/jpeg,image/png"})
        response = cdn.getresponse()
        if response.status != 200:
            raise ValueError(f"且慢头像读取失败，HTTP {response.status}")
        return author["userName"], response.read(AVATAR_LIMIT + 1)
    except http.client.HTTPException as error:
        raise ValueError("且慢头像传输失败") from error
    finally:
        cdn.close()


def author_profile(conn, archive_only, avatar_file):
    cached = conn.execute("SELECT profile_name, profile_avatar FROM sync_state WHERE id=1").fetchone()
    if avatar_file is not None:
        row = conn.execute("""SELECT author_name FROM posts WHERE author_id=?
                             ORDER BY published_at DESC, id DESC LIMIT 1""", (AUTHOR_ID,)).fetchone()
        if row is None:
            raise ValueError("本机档案还没有该作者的主帖")
        name = row[0]
        with avatar_file.open("rb") as image:
            avatar = image.read(AVATAR_LIMIT + 1)
    elif not archive_only:
        name, avatar = read_source_profile()
    elif cached and cached[0] and cached[1]:
        name, avatar = cached
    else:
        raise ValueError("离线档案尚未保存作者头像。可用 --avatar-file 指定原作者头像，或先在线运行一次。")
    if len(avatar) > AVATAR_LIMIT:
        raise ValueError("作者头像超过 2 MiB")
    if avatar.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif avatar.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    else:
        raise ValueError("作者头像须为 JPEG 或 PNG 原图")
    if cached is None:
        raise ValueError("本机档案缺少采集记录，请先运行 update")
    if name != cached[0] or avatar != cached[1]:
        with conn:
            conn.execute("UPDATE sync_state SET profile_name=?, profile_avatar=? WHERE id=1", (name, avatar))
    return name, mime, avatar


def post_request(conn, post, profile, include_avatar, visibility):
    name, avatar_mime, avatar = profile
    content = [{"type": "paragraph", "text": p} for p in post["body"].split("\n\n") if p.strip()]
    payload = {"author": {"display_name": name}, "title": post["title"], "body": content,
               "source_url": post["source_url"], "visibility": visibility}
    for local, remote in (("published_at", "published_at"), ("modified_at", "source_updated_at")):
        stamp = datetime.fromisoformat(post[local])
        payload[remote] = (stamp if stamp.tzinfo else stamp.replace(tzinfo=ZONE)).isoformat()
    urls = json.loads(post["images"])
    files = []
    if urls:
        marks = ",".join("?" for _ in urls)
        rows = conn.execute(f"SELECT url, mime, data FROM media WHERE url IN ({marks})", urls)
        media = {url: (mime, data) for url, mime, data in rows}
        image_bytes = 0
        for n, url in enumerate(urls, 1):
            mime, data = media.get(url, (None, None))
            if mime not in EXTENSIONS or not data:
                raise ValueError(f"原帖 {post['id']} 第 {n} 张配图尚未完整保存，请先运行 update")
            if len(data) > IMAGE_LIMIT:
                raise ValueError(f"原帖 {post['id']} 第 {n} 张配图超过 8 MiB")
            image_bytes += len(data)
            if image_bytes > REQUEST_LIMIT:
                raise ValueError(f"原帖 {post['id']} 的配图总量超过 64 MiB")
            field = f"photo-{n}.{EXTENSIONS[mime]}"
            content.append({"type": "image", "file_ref": field, "label": f"配图 {n}"})
            files.append((field, mime, data))
    if include_avatar:
        field = "avatar." + EXTENSIONS[avatar_mime]
        payload["author"]["avatar_file"] = field
        files.append((field, avatar_mime, avatar))
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if not files:
        return raw, "application/json"
    boundary = "----qieman-" + secrets.token_hex(16)
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\n\r\n'.encode(), raw, b"\r\n"]
    for field, mime, data in files:
        parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{field}"\r\n'
                      f'Content-Type: {mime}\r\n\r\n'.encode(), data, b"\r\n"])
    parts.append(f"--{boundary}--\r\n".encode())
    if sum(map(len, parts)) > REQUEST_LIMIT:
        raise ValueError(f"原帖 {post['id']} 的上传请求超过 64 MiB")
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def archived_posts(conn, target, post_id, start):
    # 每页读取可见的本地元信息并释放游标，再执行网络 PUT。图片只为实际发送的文章加载。
    cursor = None
    while True:
        query = """SELECT p.id,p.published_at,p.modified_at,p.title,p.body,p.images,p.source_url,
                          s.source_digest
                   FROM posts p LEFT JOIN home_server_imports s ON s.target=? AND s.post_id=p.id
                   WHERE p.author_id=?"""
        values = [target, AUTHOR_ID]
        if post_id is not None:
            query += " AND p.id=?"
            values.append(post_id)
        else:
            query += " AND p.published_at>=?"
            values.append(start)
        if cursor:
            query += " AND (p.published_at,p.id)<(?,?)"
            values.extend(cursor)
        rows = conn.execute(query + " ORDER BY p.published_at DESC,p.id DESC LIMIT 100", values).fetchall()
        if not rows:
            return
        yield from rows
        cursor = rows[-1]["published_at"], rows[-1]["id"]


def send_archive(conn, target, profile, visibility, post_id, send):
    """只有服务端确认该原帖后才提交进度。新目标从头读取，旧目标只发送新增、修订或资料变更。"""
    conn.row_factory = sqlite3.Row
    profile_hash = hashlib.sha256(profile[0].encode() + b"\0" + profile[2]).hexdigest()
    state = conn.execute("SELECT home_profiles FROM sync_state WHERE id=1").fetchone()
    profile_pending = not state or json.loads(state[0]).get(target) != profile_hash
    counts = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    start = scan_start(datetime.now(ZONE), None)
    found = False
    for post in archived_posts(conn, target, post_id, start):
        found = True
        source = [post[k] for k in ("title", "body", "images", "published_at", "modified_at", "source_url")]
        digest = hashlib.sha256(json.dumps(source, ensure_ascii=False).encode()).hexdigest()
        if post_id is None and post["source_digest"] == digest and not profile_pending:
            counts["skipped"] += 1
            continue
        raw, mime = post_request(conn, post, profile, profile_pending, visibility)
        path = f"/api/blogs/imports/qieman/{AUTHOR_ID}/posts/{post['id']}"
        result = send(path, raw, mime)
        if (not isinstance(result, dict) or result.get("status") not in ("created", "updated", "unchanged")
                or not isinstance(result.get("id"), str) or not result["id"].isascii()
                or not result["id"].isdigit() or int(result["id"]) <= 0):
            raise ValueError(f"原帖 {post['id']} 未收到有效的导入结果")
        with conn:
            conn.execute("""INSERT INTO home_server_imports
                            (target,post_id,source_version,source_digest,profile_digest,remote_id)
                            VALUES (?,?,?,?,?,?) ON CONFLICT(target,post_id) DO UPDATE SET
                            source_version=excluded.source_version, source_digest=excluded.source_digest,
                            profile_digest=excluded.profile_digest, remote_id=excluded.remote_id
                            WHERE excluded.source_version>=home_server_imports.source_version""",
                         (target, post["id"], post["modified_at"], digest, profile_hash, result["id"]))
            # A stale article skips author updates on the server. Try the next eligible
            # article. A positive receipt and its target-level checkpoint commit together.
            if profile_pending and not result.get("source_newer"):
                confirmed = json.loads(conn.execute("SELECT home_profiles FROM sync_state WHERE id=1").fetchone()[0])
                confirmed[target] = profile_hash
                conn.execute("UPDATE sync_state SET home_profiles=? WHERE id=1", (json.dumps(confirmed),))
                profile_pending = False
        counts[result["status"]] += 1
    if post_id is not None and not found:
        raise ValueError(f"本机档案中没有该作者的原帖 {post_id}")
    if found and profile_pending:
        print("远端原帖版本较新，作者资料尚未同步。请更新本机原帖后再次导入。", file=sys.stderr)
    return counts


def import_to_home(conn, args):
    try:
        import home_server_api as api
    except ModuleNotFoundError as error:
        if error.name != "home_server_api":
            raise
        raise ValueError("请先将 home_server 仓库的 script 目录加入 PYTHONPATH，再运行站内导入。") from error
    try:
        credentials = api.load_credentials(args.credentials_file, os.environ)
        transport = api.HTTPTransport(args.base_url, ca_file=args.ca_file, timeout=60)
        client = api.HomeServerAPI(transport, credentials)
        target = hashlib.sha256((transport.origin + "\n" + credentials.access_key).encode()).hexdigest()
        ensure_import_schema(conn)
        profile = author_profile(conn, args.archive_only, args.avatar_file)

        def send(path, raw, mime):
            try:
                response = client.call("PUT", path, body=raw, headers={"Content-Type": mime})
                return api.business_result(response, (credentials.access_key, credentials.secret_key, client.access_token))
            except api.ClientError as error:
                raise ValueError(f"导入 {path} 失败，{error}") from error

        counts = send_archive(conn, target, profile, args.visibility, args.post_id, send)
    except api.ClientError as error:
        raise ValueError(str(error)) from error
    print(f"Home Server：新增 {counts['created']} 篇，更新 {counts['updated']} 篇，"
          f"远端已存在 {counts['unchanged']} 篇，本机已确认 {counts['skipped']} 篇。")
