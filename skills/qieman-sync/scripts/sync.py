"""在 Chrome 采集 ETF拯救世界的主帖并同步到 Home Server。"""

import argparse
import http.client
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path

from archive import DEFAULT_DB, open_archive
from chrome import AUTHOR_URL, chrome_command, read_page
from home_import import import_to_home


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="在采集用 Chrome 打开且慢作者主页，登录后退出该浏览器")
    mode.add_argument("--archive-only", action="store_true", help="仅上传已有 SQLite 档案")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 档案路径，采集用 Chrome 资料保存在其同目录")
    parser.add_argument("--full", action="store_true", help="重新核对近三年的来源修订")
    parser.add_argument("--base-url", default=os.environ.get("CQ_HOME_SERVER_BASE_URL"), help="Home Server HTTPS 地址")
    parser.add_argument("--credentials-file", type=Path, default=os.environ.get("CQ_HOME_SERVER_CREDENTIALS_FILE"),
                        help="应用凭证文件，也可设置 CQ_HOME_SERVER_CREDENTIALS_FILE 或 SDK 的 AK/SK 环境变量")
    parser.add_argument("--ca-file", type=Path, help="自建 HTTPS 服务的受信任 CA 文件")
    parser.add_argument("--visibility", choices=("authenticated", "owner"), default="authenticated",
                        help="新文章默认登录用户可见，owner 表示仅自己可见")
    parser.add_argument("--post-id", type=int, help="仅上传指定原帖，可重复试传")
    parser.add_argument("--avatar-file", type=Path, help="首次离线导入未缓存头像的旧档案时指定原作者 JPEG/PNG")
    args = parser.parse_args()
    path = args.db.expanduser().resolve()
    profile = path.parent / "qieman-chrome"
    if args.login:
        command = chrome_command(os.environ.get("CHROME_BIN"), profile)
        print("请在新打开的 Chrome 登录且慢，确认能阅读原帖，然后退出这个采集用 Chrome。", flush=True)
        return subprocess.run([*command, AUTHOR_URL], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if not args.base_url:
        parser.error("请设置 --base-url 或 CQ_HOME_SERVER_BASE_URL")
    if args.archive_only and (args.full or not path.is_file()):
        parser.error("--archive-only 需要已有档案，且不能与 --full 一起使用")
    if args.avatar_file and not args.archive_only:
        parser.error("--avatar-file 仅用于离线档案，在线采集会读取来源头像")
    if args.post_id is not None and not (0 < args.post_id < 1 << 63):
        parser.error("--post-id 须为有效的正整数")
    fetch = None if args.archive_only else partial(read_page, chrome_command(os.environ.get("CHROME_BIN"), profile))
    with closing(open_archive(path)) as conn:
        import_to_home(conn, args, fetch)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, sqlite3.Error, ValueError, http.client.HTTPException) as exc:
        sys.exit(f"同步失败，{exc}")
