"""只有新增或修订的正文需要在用户已登录的 Chrome 中读取。"""

import json
import secrets
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from archive import PAGE_SIZE, page_url, read_visible_page


class ImportHandler(BaseHTTPRequestHandler):
    def reply(self, status, mime, text):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        session = self.server
        if self.path == "/favicon.ico":
            self.reply(204, "text/plain", "")
            return
        if self.path != session.local_path or not session.pending:
            self.send_error(404)
            return
        page, wanted = next(iter(session.pending.items()))
        html = session.template.replace("{{PAGE}}", str(page)).replace("{{WANTED}}", json.dumps(sorted(wanted)))
        html = html.replace("{{SOURCE}}", page_url(page, PAGE_SIZE).replace("&", "&amp;"))
        html = html.replace("{{PAGES_LEFT}}", str(len(session.pending)))
        self.reply(200, "text/html", html)

    def do_POST(self):
        session = self.server
        if self.path != session.local_path or self.headers.get("Origin") != session.origin:
            self.send_error(403)
            return
        if self.headers.get_content_type() != "application/json" or not session.pending:
            self.send_error(400)
            return
        page, wanted = next(iter(session.pending.items()))
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16 * 1024 * 1024:
                raise ValueError("导入数据大小异常")
            payload = json.loads(self.rfile.read(size))
            if payload["page"] != page:
                raise ValueError("页码已变化，请刷新本地导入页")
            posts = read_visible_page(payload["rows"], wanted)
        except (ValueError, TypeError, KeyError) as error:
            self.reply(400, "text/plain", f"导入失败，{error}")
            return
        session.posts.extend(posts)
        del session.pending[page]
        self.reply(200, "application/json", json.dumps({"remaining": len(session.pending), "count": len(session.posts)}))


def read_in_chrome(wanted, open_chrome):
    with HTTPServer(("127.0.0.1", 0), ImportHandler) as server:
        server.pending = dict(wanted)
        server.posts = []
        server.template = Path(__file__).with_name("web").joinpath("import.html").read_text(encoding="utf-8")
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.local_path = "/qieman-update/" + secrets.token_urlsafe(24)
        address = server.origin + server.local_path
        print(f"请在已登录且慢的 Chrome 打开本机导入页：\n{address}", flush=True)
        if open_chrome:
            try:
                if sys.platform == "darwin":
                    subprocess.run(["open", "-a", "Google Chrome", address], check=True)
                elif not webbrowser.get("google-chrome").open(address):
                    print("Chrome 未自动打开，请手动打开上面的导入页。", file=sys.stderr)
            except (OSError, subprocess.SubprocessError, webbrowser.Error) as error:
                print(f"Chrome 未自动打开，请手动打开上面的导入页。{error}", file=sys.stderr)
        while server.pending:
            server.handle_request()
        return server.posts
