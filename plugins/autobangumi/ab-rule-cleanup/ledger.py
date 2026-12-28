"""仅使用 ctx.data_dir 内独立的 SQLite 文件，不连接宿主数据库。"""

import fcntl
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import timedelta

from .evidence import Stop, replay_keys


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Ledger:
    def __init__(self, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        self.path = directory / "cleanup.sqlite3"
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        self.db = sqlite3.connect(self.path, timeout=0.1)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                day TEXT PRIMARY KEY, started INTEGER, mode TEXT, days INTEGER,
                status TEXT, target INTEGER, reason TEXT
            );
            CREATE TABLE IF NOT EXISTS checks(
                day TEXT, rid INTEGER, signature TEXT, since INTEGER, reason TEXT,
                PRIMARY KEY(day, rid)
            );
            CREATE TABLE IF NOT EXISTS activity(rid INTEGER PRIMARY KEY, generation INTEGER);
            CREATE TABLE IF NOT EXISTS observer(id INTEGER PRIMARY KEY, epoch INTEGER, dirty INTEGER);
            CREATE TABLE IF NOT EXISTS archives(
                day TEXT PRIMARY KEY, rid INTEGER, state TEXT, sha256 TEXT, payload TEXT
            );
        """)

    def observe(self):
        # 先持久化未正常结束的标记，再接受匹配。磁盘满时不能指望还能写入失败记录。
        # 进程退出自动释放锁，只有正常 teardown 且所有活动写入成功才清除标记。
        self.lock = self.path.with_suffix(".lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            return False
        with self.db:
            self.epoch = self.db.execute("""
                INSERT INTO observer VALUES(1,0,1)
                ON CONFLICT(id) DO UPDATE SET epoch=epoch+dirty,dirty=1
                RETURNING epoch
            """).fetchone()[0]
        return True

    def close(self, healthy):
        try:
            if healthy:
                with self.db:
                    self.db.execute("UPDATE observer SET dirty=0 WHERE id=1")
        finally:
            self.db.close()
            if hasattr(self, "lock"):
                self.lock.close()

    def start(self, now, config):
        day = now.date().isoformat()
        with self.db:
            # 跨重启、调时和重复 tick，每个本地日只能抢占一次。失败也不自动重试。
            if self.db.execute("SELECT 1 FROM runs WHERE day>=?", (day,)).fetchone():
                return False
            self.db.execute(
                "INSERT INTO runs VALUES(?,?,?,?,'scanning',NULL,NULL)",
                (
                    day,
                    int(now.timestamp()),
                    "delete" if config.delete_enabled else "dry-run",
                    config.days,
                ),
            )
        return True

    def finish(self, day, status, reason=None):
        with self.db:
            self.db.execute(
                "UPDATE runs SET status=?,reason=? WHERE day=?", (status, reason, day)
            )

    def touch(self, rid):
        # 投递失败时 AB 不一定留下种子行。过滤钩子见到的新匹配也要打断观察。
        with self.db:
            self.db.execute(
                """
                INSERT INTO activity VALUES(?,1)
                ON CONFLICT(rid) DO UPDATE SET generation=generation+1
            """,
                (rid,),
            )

    def generation(self, rid):
        row = self.db.execute(
            "SELECT generation FROM activity WHERE rid=?", (rid,)
        ).fetchone()
        return self.epoch, row[0] if row else 0

    def previous(self, now):
        # 漏跑、失败、前一天没有该规则或明显时钟跳变，都不能延续观察期。
        day = (now.date() - timedelta(days=1)).isoformat()
        return {
            rid: (sig, since)
            for rid, sig, since in self.db.execute(
                """
            SELECT rid,signature,since FROM checks JOIN runs USING(day)
            WHERE day=? AND status IN ('ok','deleted') AND since <= started
              AND ? - started BETWEEN 72000 AND 100800
        """,
                (day, int(now.timestamp())),
            )
        }

    def record(self, rows):
        with self.db:
            self.db.executemany("INSERT INTO checks VALUES(?,?,?,?,?)", rows)

    def load_archives(self):
        keys, damaged = {}, False
        # 重启后也要保留结果不明的删除所对应的保护，不能等到下次定时扫描才载入。
        for rid, state, payload, checksum in self.db.execute(
            "SELECT rid,state,payload,sha256 FROM archives"
        ):
            # 单份损坏时禁止继续删除，同时保住其它可验证档案的过滤能力。
            if not isinstance(payload, str) or digest(payload) != checksum:
                damaged = True
                continue
            evidence = json.loads(payload)["evidence"]
            if rid != evidence["rule"]["id"] or not evidence["torrents"]:
                damaged = True
                continue
            # 所有键都用于拦截重播。值仅决定可重新观察的规则 ID，None 表示持续保护。
            # 同一键还受另一份档案保护时，单条 reobserve 不能解除其它保护。
            owner = rid if state == "reobserve" else None
            for t in evidence["torrents"]:
                for key in replay_keys(t):
                    keys[key] = owner if keys.get(key, owner) == owner else None
        return keys, damaged

    def unresolved(self):
        return self.db.execute(
            "SELECT 1 FROM archives WHERE state='pending'"
        ).fetchone()

    def backup(self, day, evidence, since, now):
        rid = evidence["rule"]["id"]
        payload = encode(
            {
                "observed_since": since,
                "checked_at": now.isoformat(),
                "evidence": evidence,
            }
        )
        checksum = digest(payload)
        with self.db:
            self.db.execute(
                "INSERT INTO archives VALUES(?,?,'pending',?,?)",
                (day, rid, checksum, payload),
            )
            self.db.execute(
                "UPDATE runs SET status='pending',target=? WHERE day=?", (rid, day)
            )
        # 必须从另一个只读连接读回已提交的档案，验证整份快照和可重建的去重键。
        with closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as reader:
            row = reader.execute(
                "SELECT sha256,payload FROM archives WHERE day=?", (day,)
            ).fetchone()
        if row != (checksum, payload):
            raise Stop("档案回读失败")
        saved = json.loads(row[1])["evidence"]
        keys = set().union(*(replay_keys(t) for t in saved["torrents"]))
        if not keys or any("url:" + t["url"] not in keys for t in evidence["torrents"]):
            raise Stop("档案去重验证失败")
        return keys

    def confirmed(self, day):
        with self.db:
            self.db.execute("UPDATE archives SET state='deleted' WHERE day=?", (day,))
            self.db.execute("UPDATE runs SET status='deleted' WHERE day=?", (day,))
