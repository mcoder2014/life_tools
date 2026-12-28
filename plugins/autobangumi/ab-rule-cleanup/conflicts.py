"""仅为 4.0.2 满页冲突补全证据。固定路径、固定投影，不持有跨请求的数据库连接。"""

import hashlib
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import monotonic

# 4.0.2 的 _replacement_conflict 只改变 state，保留原有的 replacement 类型。
CONFLICT_KINDS = ("conflict", "replacement")


class Unverified(Exception):
    """只传递固定原因，不能带出 SQLite 错误、路径或鉴权数据。"""


def identity():
    # 活跃的 4.0.2 使用 WAL。要求伴随文件已由宿主打开，禁止跟随软链接或自行创建。
    if not stat.S_ISDIR(Path("data").lstat().st_mode):
        raise Unverified("本机数据目录异常")
    files = []
    for name in ("data/data.db", "data/data.db-wal", "data/data.db-shm"):
        info = Path(name).lstat()
        if not stat.S_ISREG(info.st_mode):
            raise Unverified("本机数据库文件异常")
        files.append((info.st_dev, info.st_ino))
    return files


def verify_host(db, token, start, end):
    # 相同首页也可能来自旧备份。只查询本插件专用令牌在本次 GET 窗口内的命中数。
    # 4.0.2 的鉴权审计写入可能失败，此时没有同库证据，必须停扫。
    count = db.execute(
        """SELECT count(*) FROM api_token
           WHERE token_hash=? AND scope='api' AND revoked_at IS NULL
             AND last_used_at BETWEEN ? AND ?""",
        (
            hashlib.sha256(token.encode()).hexdigest(),
            start.replace(tzinfo=None).isoformat(" ", timespec="microseconds"),
            end.replace(tzinfo=None).isoformat(" ", timespec="microseconds"),
        ),
    ).fetchone()
    if count != (1,):
        raise Unverified("无法核实本机库与本次 API 请求属于同一宿主")


def read_rows(db, page):
    # 从表本身完整读取，不使用任意放大的 LIMIT。另核对计数，不能用截断结果判断无关联。
    count = db.execute(
        "SELECT count(*) FROM rename_operation WHERE state='conflict'"
    ).fetchone()[0]
    cursor = db.execute("""
        SELECT id, state, kind, downloader_type, bangumi_id, save_path,
               new_task_id, old_task_id, updated_at
        FROM rename_operation NOT INDEXED WHERE state='conflict' ORDER BY updated_at DESC
    """)
    fields = [column[0] for column in cursor.description]
    rows = []
    last = None
    for index, values in enumerate(cursor):
        row = dict(zip(fields, values, strict=True))
        stamp = datetime.fromisoformat(row["updated_at"])
        if (
            stamp.tzinfo is not None
            or stamp.isoformat(" ", timespec="microseconds") != row["updated_at"]
            or (last is not None and stamp >= last)
            or row["kind"] not in CONFLICT_KINDS
            or not re.fullmatch(
                r"qbittorrent(?::[0-9a-f]{12})?", row["downloader_type"]
            )
            or re.search(r"[\x00-\x1f\x7f]", row["save_path"])
            or row["save_path"].startswith("//")
        ):
            raise Unverified("本机整理冲突身份、路径或时间顺序不可信")
        last = stamp
        row["updated_at"] = stamp.isoformat()
        # 逐项比对 API 顺序及类型。独立验证所有页的 ID、目录和任务哈希交由 Snapshot。
        if page is not None and index < len(page):
            item = page[index]
            # SQLite 存无时区的 UTC。4.0.2 返回的 ISO 时间可能带 UTC 的 Z 后缀。
            if item.get("updated_at") == row["updated_at"] + "Z":
                item = dict(item, updated_at=row["updated_at"])
            if any(
                key not in item
                or type(item[key]) is not type(value)
                or item[key] != value
                for key, value in row.items()
            ):
                raise Unverified("本机整理冲突与接口首页不一致")
        rows.append(row)
    if len(rows) != count or count < 100:
        raise Unverified("本机整理冲突读取不完整")
    return rows


def local_snapshot(rules, page=None, token=None, start=None, end=None):
    """每次 API 满页时核实宿主。后续同步复读用于对比期间有无换库或冲突变化。"""
    try:
        files = identity()
        with closing(
            sqlite3.connect(
                "file:data/data.db?mode=ro&cache=private", uri=True, timeout=0.2
            )
        ) as db:
            # immutable 会忽略未合并的 WAL。短读事务内不等待网络，也不更改宿主设置。
            deadline = monotonic() + 0.5
            db.set_progress_handler(lambda: monotonic() > deadline, 1000)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            version = db.execute("PRAGMA data_version").fetchone()
            db.execute("BEGIN")
            if (
                db.execute("PRAGMA query_only").fetchone() != (1,)
                or db.execute("PRAGMA journal_mode").fetchone() != ("wal",)
                or db.execute("PRAGMA quick_check('rename_operation')").fetchall()
                != [("ok",)]
            ):
                raise Unverified("本机整理冲突库检查失败")
            if page is not None:
                verify_host(db, token, start, end)
            actual = db.execute(
                "SELECT id, save_path FROM bangumi ORDER BY id"
            ).fetchall()
            if actual != [(rid, rules[rid]["save_path"]) for rid in sorted(rules)]:
                raise Unverified("本机规则或目录与接口不一致")
            rows = read_rows(db, page)
            db.rollback()
            if (
                db.execute("PRAGMA data_version").fetchone() != version
                or identity() != files
            ):
                raise Unverified("读取期间本机库发生变化")
        return files, rows
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError):
        raise Unverified("本机整理冲突读取或校验失败") from None
