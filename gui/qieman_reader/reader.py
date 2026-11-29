"""本地且慢时间线。运行 python3 reader.py --help 查看入口。"""

import argparse
import hashlib
import http.client
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from archive import DEFAULT_DB, open_archive, update
from browser_update import read_in_chrome
from home_import import import_to_home


WEB = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/reader.js": ("reader.js", "text/javascript; charset=utf-8"),
          "/reader.css": ("reader.css", "text/css; charset=utf-8")}
PER_PAGE = 12


def archive_summary(conn):
    total, first, last = conn.execute(
        "SELECT count(*), min(published_at), max(published_at) FROM posts"
    ).fetchone()
    months = conn.execute("""SELECT substr(published_at, 1, 7) AS month, count(*) AS count
                             FROM posts GROUP BY month ORDER BY month DESC""")
    images, saved = conn.execute("SELECT count(*), count(mime) FROM media").fetchone()
    checked = conn.execute("SELECT checked_at FROM sync_state WHERE id=1").fetchone()
    return {"total": total, "first": first, "last": last, "images": images, "saved_images": saved,
            "checked_at": checked[0] if checked else None, "months": [dict(row) for row in months]}


def read_posts(conn, month, term, cursor):
    conditions = []
    params = []
    if month:
        if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
            raise ValueError("月份格式应为 YYYY-MM")
        start = date.fromisoformat(month + "-01")
        next_month = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        conditions.append("published_at >= ? AND published_at < ?")
        params.extend([start.isoformat(), next_month.isoformat()])
    if term:
        conditions.append("(instr(lower(body), lower(?)) > 0 OR instr(lower(title), lower(?)) > 0)")
        params.extend([term, term])
    where = " AND ".join(conditions) or "1"
    total = None
    if cursor:
        stamp, _, post_id = cursor.partition(",")
        if not re.fullmatch(r"[1-9][0-9]{0,17}", post_id):
            raise ValueError("阅读位置无效")
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")
        where += " AND (published_at, id) < (?, ?)"
        params.extend([stamp, int(post_id)])
    else:
        total = conn.execute(f"SELECT count(*) FROM posts WHERE {where}", params).fetchone()[0]
    rows = conn.execute(f"""SELECT id, published_at, title, body, images, source_url FROM posts
                            WHERE {where} ORDER BY published_at DESC, id DESC LIMIT ?""",
                        [*params, PER_PAGE + 1]).fetchall()
    posts = []
    for row in rows[:PER_PAGE]:
        post = dict(row)
        post["images"] = ["/images/" + hashlib.sha256(url.encode()).hexdigest()
                          for url in json.loads(post["images"])]
        posts.append(post)
    next_cursor = None
    if len(rows) > PER_PAGE:
        tail = posts[-1]
        next_cursor = f"{tail['published_at']},{tail['id']}"
    return {"posts": posts, "cursor": next_cursor, "total": total}


class ReaderHandler(BaseHTTPRequestHandler):
    def reply(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        request = urlsplit(self.path)
        if request.path in ASSETS:
            file, mime = ASSETS[request.path]
            self.reply(200, mime, (WEB / file).read_bytes())
            return
        if request.path == "/favicon.ico":
            self.reply(204, "image/x-icon", b"")
            return
        with closing(sqlite3.connect(self.server.db_uri, uri=True, timeout=15)) as conn:
            conn.row_factory = sqlite3.Row
            if request.path == "/api/summary":
                result = archive_summary(conn)
            elif request.path == "/api/posts":
                query = parse_qs(request.query)
                try:
                    result = read_posts(conn, *(query.get(k, [""])[0] for k in ("month", "q", "cursor")))
                except ValueError as error:
                    self.reply(400, "text/plain; charset=utf-8", str(error).encode())
                    return
            elif re.fullmatch(r"/images/[0-9a-f]{64}", request.path):
                image = conn.execute("SELECT mime, data FROM media WHERE key=? AND mime IS NOT NULL",
                                     (request.path.rsplit("/", 1)[1],)).fetchone()
                if image is None:
                    self.send_error(404, "Image is not archived")
                else:
                    self.reply(200, image["mime"], image["data"])
                return
            else:
                self.send_error(404)
                return
        self.reply(200, "application/json; charset=utf-8", json.dumps(result, ensure_ascii=False).encode())


def main():
    parser = argparse.ArgumentParser(description="ETF拯救世界 · 本地学习档案")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 文件位置")
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("update", help="手动收集最近主帖及缺少的配图")
    sync.add_argument("--full", action="store_true", help="核对截至今天的近三年全部帖子编号和修订时间")
    sync.add_argument("--no-open", action="store_true", help="需要读取正文时，打印本机导入网址并等待")
    sync.add_argument("--target", choices=("local", "home-server"), default="local", help="本机归档或同步到 Home Server")
    sync.add_argument("--archive-only", action="store_true", help="只上传已有档案，不访问且慢")
    sync.add_argument("--base-url", help="Home Server HTTPS origin，亦可设置 CQ_HOME_SERVER_BASE_URL")
    sync.add_argument("--credentials-file", type=Path, help="Home Server 应用的私有凭证 JSON")
    sync.add_argument("--ca-file", type=Path, help="服务端 HTTPS 的自定义受信任 CA")
    sync.add_argument("--visibility", choices=("authenticated", "owner"), help="新导入文章的可见性，默认登录用户可见")
    sync.add_argument("--post-id", type=int, help="单独试传或核对档案中的一篇原帖")
    sync.add_argument("--avatar-file", type=Path, help="首次离线导入使用的原作者 JPEG/PNG 头像")
    serve = commands.add_parser("serve", help="在本机启动阅读页")
    serve.add_argument("--port", type=int, default=8765, help="本机监听端口，默认 8765")
    args = parser.parse_args()
    path = args.db.expanduser().resolve()
    if args.command == "update":
        if args.target == "local" and any((args.archive_only, args.base_url, args.credentials_file,
                                           args.ca_file, args.visibility, args.avatar_file, args.post_id is not None)):
            parser.error("站内导入参数需要 --target home-server")
        if args.target == "home-server":
            args.base_url = args.base_url or os.environ.get("CQ_HOME_SERVER_BASE_URL")
            args.visibility = args.visibility or "authenticated"
            if not args.base_url:
                parser.error("请设置 --base-url 或 CQ_HOME_SERVER_BASE_URL")
            if args.archive_only and (args.full or args.no_open):
                parser.error("--archive-only 只读取已有档案，不能和 --full 或 --no-open 一起使用")
            if args.avatar_file and not args.archive_only:
                parser.error("--avatar-file 仅用于 --archive-only，在线运行会取得来源作者头像")
            if args.archive_only and not path.is_file():
                parser.error("找不到已有档案，请先运行 update")
            if args.post_id is not None and not (0 < args.post_id < 1 << 63):
                parser.error("--post-id 须为有效的正整数")
        with closing(open_archive(path)) as conn:
            if not args.archive_only:
                status = update(conn, args.full, partial(read_in_chrome, open_chrome=not args.no_open))
                if status:
                    return status
            if args.target == "home-server":
                import_to_home(conn, args)
            return 0
    if not path.is_file():
        parser.exit(1, f"还没有本地档案。请先运行 update 创建 {path}\n")
    with ThreadingHTTPServer(("127.0.0.1", args.port), ReaderHandler) as server:
        server.db_uri = path.as_uri() + "?mode=ro"
        print(f"阅读地址 http://127.0.0.1:{server.server_port}/\n数据库 {path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("阅读服务已停止。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, sqlite3.Error, ValueError, http.client.HTTPException) as exc:
        sys.exit(f"操作失败，{exc}")
