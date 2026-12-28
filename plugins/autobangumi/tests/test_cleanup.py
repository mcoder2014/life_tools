"""使用真实 SDK 和进程内 HTTP transport，所有数据均为构造样本。"""

import asyncio
import base64
import hashlib
import importlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
import pytest
from ab_sdk.ingest import TorrentInfo
from ab_sdk.testing import create_plugin
from pydantic import ValidationError

plugin = importlib.import_module("ab-rule-cleanup.cleanup")
start = datetime(2025, 1, 1, 4, tzinfo=UTC)
feed = "https://example.invalid/feed"
client_class = httpx2.AsyncClient


def rule(i):
    return {
        "id": i,
        "official_title": f"样例剧{i}",
        "title_raw": f"Test Series {i}",
        "season": 1,
        "group_name": "Demo",
        "episode_type": "episode",
        "archived": True,
        "deleted": False,
        "needs_review": False,
        "save_path": f"/demo/Series{i}/Season 1",
        "rss_link": f" , {feed}, ,",
        "downloader_id": None,
    }


def torrent(i, owner=1):
    return {
        "id": i,
        "refer_id": owner,
        "rss_id": 5,
        "name": f"样例发布 {i}",
        "url": f"https://example.invalid/Download/{i:040x}.torrent",
        "qb_hash": None,
        "downloader_id": "default",
        "downloaded": True,
    }


def task(**changes):
    return dict(
        {
            "downloader_id": "default",
            "name": "Other",
            "tags": "",
            "hash": "f" * 40,
            "save_path": "/demo/Unrelated",
            "progress": 0.1,
            "state": "downloading",
        },
        **changes,
    )


class Backend:
    def __init__(self):
        self.rules = [rule(1)]
        self.rows = {1: [torrent(1)]}
        self.feeds = [
            {
                "id": 5,
                "url": feed,
                "aggregate": True,
                "enabled": True,
                "connection_status": "healthy",
                "last_checked_at": start.isoformat(),
            }
        ]
        self.tasks, self.conflicts, self.calls = (
            [task(hash="d" * 40, name="Unrelated")],
            [],
            [],
        )
        self.inject = lambda path: None

    def respond(self, req):
        assert req.headers["Authorization"] == "Bearer dummy"
        assert str(req.url).startswith("http://127.0.0.1:7892/api/v1/")
        path = str(req.url).split("/api/v1/")[1]
        self.calls.append((req.method, path))
        override = self.inject(path)
        if override is not None:
            return override
        if req.method == "DELETE":
            rid = int(path.split("/")[2].split("?")[0])
            assert path == f"bangumi/delete/{rid}?file=false"
            self.rules = [r for r in self.rules if r["id"] != rid]
            self.rows.pop(rid)
            return httpx2.Response(
                200, json={"msg_en": "Delete rule for demo.", "msg_zh": "删除成功"}
            )
        assert req.method == "GET"
        if path.startswith("bangumi/get/") and path != "bangumi/get/all":
            data = next(r for r in self.rules if r["id"] == int(path.split("/")[-1]))
        elif path.startswith("bangumi/") and path.endswith("/torrents"):
            data = self.rows.get(int(path.split("/")[1]), [])
        else:
            data = {
                "status": {"status": True, "version": "4.0.2"},
                "check/downloader": True,
                "downloader/instances": {
                    "default": "default",
                    "instances": [{"id": "default", "provider": "qbittorrent"}],
                },
                "downloader/torrents": self.tasks,
                "downloader/rename-conflicts": self.conflicts,
                "rss": self.feeds,
                "bangumi/get/all": self.rules,
            }[path]
        return httpx2.Response(200, json=data)

    async def tick(self, day, **shift):
        now = start + timedelta(days=day, **shift)
        self.feeds[0]["last_checked_at"] = now.isoformat()

        def client(**kwargs):
            assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
            return client_class(transport=httpx2.MockTransport(self.respond), **kwargs)

        with (
            patch.object(plugin, "local_now", return_value=now),
            patch.object(httpx2, "AsyncClient", client),
        ):
            await self.obj.daily().run()

    @property
    def deletes(self):
        return [p for method, p in self.calls if method == "DELETE"]

    def query(self, sql):
        return self.obj.ledger.db.execute(sql).fetchone()

    async def warm(self):
        self.obj.config.days = 1
        self.obj.config.delete_enabled = True
        await self.tick(0)
        await self.tick(1)
        assert self.query("SELECT reason FROM checks ORDER BY day DESC") == ("观察中",)
        assert not self.deletes


@pytest.fixture
async def ab(tmp_path):
    api = Backend()
    api.obj, _ = create_plugin(
        plugin.RuleCleanup, {"api_token": "dummy"}, data_dir=tmp_path
    )
    await api.obj.setup()
    yield api
    await api.obj.teardown()


@pytest.mark.parametrize(
    "bad",
    [
        {"at": "24:00"},
        {"at": "04:60"},
        {"days": 0},
        {"days": True},
        {"port": 65536},
        {"delete_enabled": "true"},
        {"trust_empty_downloads": "true"},
        {"read_local_conflicts": "true"},
        {"read_local_conflicts": 1},
        {"database_path": "other.db"},
        {"delete_enabled": 1},
        {"protected_ids": ["1,2"]},
        {"protected_ids": ["01"]},
        {"protected_ids": [1]},
        {"url": "https://example.invalid"},
    ],
)
def test_strict_options(bad):
    with pytest.raises(ValidationError):
        plugin.Options(**bad)


async def test_calendar_and_cold_start(ab):
    assert ab.obj.config.at == "04:00" and ab.obj.config.days == 180
    assert not ab.obj.config.delete_enabled and not ab.obj.config.read_local_conflicts
    await ab.tick(0, minutes=-1)
    assert not ab.calls
    for day in range(181):
        await ab.tick(day)
    assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("观察中",)
    await ab.tick(181)
    assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("超过阈值",)
    assert not ab.deletes and not ab.obj.blocked
    ab.obj.config.delete_enabled = True
    await ab.tick(181, seconds=30)
    assert not ab.deletes
    await ab.tick(182)
    assert ab.deletes == ["bangumi/delete/1?file=false"]


async def test_removed_legacy_tasks_backup_before_delete_and_restart(ab):
    ab.rows[1] = [torrent(i) for i in range(1, 13)]
    ab.rows[1][0].update(rss_id=None, downloader_id=None)
    ab.rows[1][1]["url"] = "magnet:?xt=urn:btih:" + "a" * 40
    ab.tasks = [task()]
    await ab.warm()
    old = ab.rows[1][0]

    def inspect(path):
        if path.startswith("bangumi/delete"):
            state, raw = ab.query("SELECT state,payload FROM archives")
            assert state == "pending"
            assert json.loads(raw)["evidence"]["torrents"] == ab.rows[1]
            assert "dummy" not in raw
            assert not ab.obj.accept(
                TorrentInfo("再播", old["url"]), None, SimpleNamespace(id=99)
            ).accept

    ab.inject = inspect
    await ab.tick(2)
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("deleted",)
    assert ab.tasks == [task()] and ab.feeds[0]["enabled"]
    assert ab.obj.ledger.path.stat().st_mode & 0o777 == 0o600
    await ab.obj.teardown()
    await ab.obj.setup()
    ab.obj.config.delete_enabled = False

    def allowed(url):
        return ab.obj.accept(
            TorrentInfo(old["name"], url), None, SimpleNamespace(id=8)
        ).accept

    assert not allowed(old["url"])
    b32 = base64.b32encode(bytes.fromhex("a" * 40)).decode()
    assert not allowed("magnet:?dn=renamed&xt=urn:btih:" + b32)
    assert allowed(torrent(20)["url"]) and allowed("magnet:?xt=urn:btih:" + "b" * 40)
    assert allowed("magnet:?xt=broken")
    assert allowed("magnet:?xt=urn:btih:" + "a" * 40 + "&xt=urn:btih:" + "b" * 40)


@pytest.mark.parametrize(
    "case",
    [
        "protected",
        "empty",
        "unknown-url",
        "untouched",
        "wrong-owner",
        "wrong-rss",
        "wrong-instance",
        "duplicate",
        "disabled",
        "review",
        "empty-path",
        "alias",
        "name",
        "folder",
        "suggested",
        "malformed",
        "standalone",
        "mixed",
        "broken",
        "stale",
        "future",
        "paused-feed",
        "missing-rss",
        "conflict",
        "tag",
        "hash",
        "task-path",
        "task-parent",
        "task-name",
        "task-alias",
        "active",
        "seeding",
        "qb-hash",
    ],
)
async def test_protect(ab, case):
    await ab.warm()
    r, t, f = ab.rules[0], ab.rows[1][0], ab.feeds[0]
    match case:
        case "protected":
            ab.obj.config.protected_ids = ["1"]
        case "empty":
            ab.rows[1] = []
        case "unknown-url":
            t["url"] = "https://example.invalid/latest"
        case "untouched":
            t["downloaded"] = False
        case "wrong-owner":
            t["refer_id"] = 9
        case "wrong-rss":
            t["rss_id"] = 9
        case "wrong-instance":
            t["downloader_id"] = "unknown"
        case "duplicate":
            ab.rows[1].append(dict(t, id=2))
        case "disabled":
            r["deleted"] = True
        case "review":
            r["needs_review"] = True
        case "empty-path":
            r["save_path"] = None
        case "suggested":
            r["suggested_episode_offset"] = 0
        case "malformed":
            r["title_aliases"] = "not-json"
        case "alias":
            ab.rules.append(dict(rule(2), title_aliases=json.dumps([r["title_raw"]])))
        case "name":
            ab.rules.append(dict(rule(2), official_title=r["official_title"], season=2))
        case "folder":
            ab.rules.append(dict(rule(2), save_path=r["save_path"] + "/"))
        case "standalone":
            f["aggregate"] = False
        case "mixed":
            r["rss_link"] += ",https://example.invalid/single"
        case "broken":
            f["connection_status"] = "error"
        case "paused-feed":
            f["enabled"] = False
        case "missing-rss":
            r["rss_link"] = ",  ,"
        case "future" | "stale":

            def change(path):
                if path == "rss":
                    f["last_checked_at"] = (
                        start + timedelta(days=3 if case == "future" else 1)
                    ).isoformat()

            ab.inject = change
        case "conflict":
            ab.conflicts = [
                {
                    "id": 8,
                    "save_path": r["save_path"],
                    "kind": "conflict",
                    "state": "conflict",
                    "new_task_id": "e" * 40,
                    "old_task_id": None,
                    "bangumi_id": None,
                }
            ]
        case "tag":
            ab.tasks = [task(tags="extra, ab:1")]
        case "hash":
            ab.tasks = [task(hash=f"{1:040x}")]
        case "task-path":
            ab.tasks = [task(save_path=r["save_path"].replace("/", "\\") + "/sub")]
        case "task-parent":
            ab.tasks = [task(save_path="/demo/series1")]
        case "task-name":
            ab.tasks = [task(name=t["name"])]
        case "task-alias":
            r["title_aliases"] = '["Other"]'
            ab.tasks = [task()]
        case "active":
            ab.tasks = [task(name="Test Series 1 Episode 8")]
        case "seeding":
            ab.tasks = [task(tags="ab:1,ab:renamed", progress=1, state="uploading")]
        case "qb-hash":
            t["qb_hash"] = "f" * 40
            ab.tasks = [task()]
        case _:
            pytest.fail("unknown case")
    await ab.tick(2)
    assert not ab.deletes
    assert ab.query("SELECT since FROM checks WHERE rid=1 ORDER BY day DESC") == (None,)


@pytest.mark.parametrize(
    "case", ["new", "removed", "edit", "gap", "hook", "rebuild", "clock"]
)
async def test_reset_observation(ab, case):
    await ab.warm()
    match case:
        case "new":
            ab.rows[1].append(torrent(2))
        case "removed":
            ab.rows[1] = [torrent(3)]
        case "edit":
            ab.rules[0]["episode_offset"] = 1
        case "hook":
            ab.obj.accept(
                TorrentInfo("新任务", torrent(2)["url"]), None, SimpleNamespace(id=1)
            )
        case "rebuild":
            ab.rules[0]["title_raw"] = "Reused id"
        case "clock":
            ab.obj.config.at = "10:00"
    await ab.tick(3 if case == "gap" else 2, hours=6 if case == "clock" else 0)
    assert not ab.deletes
    assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("新基线",)


@pytest.mark.parametrize(
    "case",
    [
        "denied",
        "down",
        "timeout",
        "redirect",
        "empty-partial",
        "missing",
        "new-version",
        "broken-json",
        "duplicates",
        "bad-task",
    ],
)
async def test_api_fault_is_not_a_quiet_day(ab, case, caplog):
    await ab.warm()

    def inject(path):
        if path == "check/downloader" and case == "down":
            return httpx2.Response(200, json=False)
        if path == "downloader/instances" and case == "empty-partial":
            return httpx2.Response(
                200,
                json={
                    "default": "default",
                    "instances": [
                        {"id": "default", "provider": "qbittorrent"},
                        {"id": "other", "provider": "qbittorrent"},
                    ],
                },
            )
        if path == "status" and case == "new-version":
            return httpx2.Response(200, json={"status": True, "version": "4.1.0"})
        if path == "downloader/torrents" and case == "bad-task":
            return httpx2.Response(200, json=[{"downloader_id": "default"}])
        if path == "bangumi/1/torrents":
            match case:
                case "timeout":
                    raise httpx2.ReadTimeout("private-detail")
                case "denied":
                    return httpx2.Response(401, json={"message": "private-detail"})
                case "redirect":
                    return httpx2.Response(
                        307,
                        headers={"Location": "https://example.invalid/private-detail"},
                    )
                case "missing":
                    return httpx2.Response(503)
                case "broken-json":
                    return httpx2.Response(200, text="private-detail")
                case "duplicates":
                    return httpx2.Response(200, json=[torrent(1)] * 2)

    ab.inject = inject
    await ab.tick(2)
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)
    assert (
        "dummy" not in caplog.text
        and "private-detail" not in caplog.text
        and feed not in caplog.text
    )
    ab.inject = lambda p: None
    await ab.tick(3)
    assert not ab.deletes
    assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("新基线",)


@pytest.mark.parametrize(
    "case", ["active", "new-task", "edited", "source", "disappeared", "hook"]
)
async def test_race_at_recheck(ab, case):
    await ab.warm()
    count = 0

    def mutate(path):
        nonlocal count
        if path == "bangumi/get/all":
            count += 1
            if count == 2:
                match case:
                    case "active":
                        ab.tasks.append(task(tags="ab:1"))
                    case "new-task":
                        ab.rows[1].append(torrent(2))
                    case "edited":
                        ab.rules[0]["season"] = 2
                    case "source":
                        ab.feeds[0]["aggregate"] = False
                    case "disappeared":
                        ab.rules = []
                    case "hook":
                        ab.obj.accept(
                            TorrentInfo("新投递", torrent(2)["url"]),
                            None,
                            SimpleNamespace(id=1),
                        )

    ab.inject = mutate
    await ab.tick(2)
    assert count == 2 and not ab.deletes
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)
    assert not ab.obj.blocked


@pytest.mark.parametrize("case", ["write", "read", "changed", "activity"])
async def test_no_delete_without_durable_verified_copy(ab, case):
    await ab.warm()
    db = ab.obj.ledger.db
    match case:
        case "write":
            db.execute(
                "CREATE TRIGGER full BEFORE INSERT ON archives BEGIN SELECT RAISE(ABORT,'full'); END;"
            )
        case "changed":
            db.execute(
                "CREATE TRIGGER damage AFTER INSERT ON archives BEGIN UPDATE archives SET payload='{}'; END;"
            )
        case "activity":
            with patch.object(
                ab.obj.ledger, "touch", side_effect=sqlite3.OperationalError()
            ):
                ab.obj.accept(
                    TorrentInfo("task", torrent(2)["url"]), None, SimpleNamespace(id=1)
                )
    if case == "read":
        with patch("sqlite3.connect", side_effect=sqlite3.OperationalError()):
            await ab.tick(2)
    else:
        await ab.tick(2)
    assert not ab.deletes and not ab.obj.blocked
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)


@pytest.mark.parametrize(
    "case",
    [
        "refused",
        "timeout",
        "unchanged",
        "retained",
        "disabled",
        "disconnected",
        "task-loss",
        "cancel",
    ],
)
async def test_hold_when_delete_result_unknown(ab, case):
    ab.tasks = [task()]
    ab.rules.append(rule(2))
    ab.rows[2] = [torrent(2, 2)]
    await ab.warm()

    def interrupt(path):
        if path.startswith("bangumi/delete"):
            match case:
                case "refused":
                    return httpx2.Response(403)
                case "timeout":
                    raise httpx2.ReadTimeout("lost")
                case "cancel":
                    raise asyncio.CancelledError
                case "unchanged":
                    return httpx2.Response(200, json={"msg_en": "ok"})
                case "disabled":
                    ab.feeds[0]["enabled"] = False
                case "task-loss":
                    ab.tasks.clear()
        elif ab.deletes:
            if case == "retained" and path == "bangumi/1/torrents":
                return httpx2.Response(200, json=[torrent(1)])
            if case == "disconnected" and path == "rss":
                return httpx2.Response(500)

    ab.inject = interrupt
    if case == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await ab.tick(2)
    else:
        await ab.tick(2)
    assert ab.query("SELECT state FROM archives") == ("pending",)
    await ab.obj.teardown()
    await ab.obj.setup()
    assert not ab.obj.accept(
        TorrentInfo("再播", torrent(1)["url"]), None, SimpleNamespace(id=2)
    ).accept
    ab.inject = lambda p: None
    ab.feeds[0]["enabled"] = True
    for i in range(3, 8):
        await ab.tick(i)
    assert ab.deletes == ["bangumi/delete/1?file=false"]
    assert ab.obj.ledger.unresolved()


async def test_one_per_day_and_concurrent_instances(ab):
    ab.rules.append(rule(2))
    ab.rows[2] = [torrent(2, 2)]
    await ab.warm()
    second, _ = create_plugin(
        plugin.RuleCleanup, ab.obj.config.model_dump(), data_dir=ab.obj.ctx.data_dir
    )
    await second.setup()
    entered, release = asyncio.Event(), asyncio.Event()
    original = ab.obj.scan

    async def slow(client, now):
        entered.set()
        await release.wait()
        await original(client, now)

    with patch.object(ab.obj, "scan", slow):
        running = asyncio.create_task(ab.tick(2))
        await asyncio.wait_for(entered.wait(), timeout=3)
        await second.tick()
        release.set()
        await running
    await second.teardown()
    assert len(ab.deletes) == 1 and len(ab.rules) == 1
    await ab.tick(2)
    assert len(ab.deletes) == 1
    await ab.tick(3)
    assert len(ab.deletes) == 2


async def test_missing_token_and_mask(ab):
    assert "dummy" not in repr(ab.obj.config)
    for i, value in enumerate(["", "********", "a\nb"]):
        ab.obj.config.api_token = value
        await ab.tick(i)
    assert not ab.calls


async def test_damaged_archive_keeps_other_replay_guards(ab):
    ab.rules.append(rule(2))
    ab.rows[2] = [torrent(2, 2)]
    await ab.warm()
    await ab.tick(2)
    await ab.tick(3)
    db = ab.obj.ledger.db
    with db:
        db.execute("UPDATE archives SET payload='{}' WHERE rid=1")
    await ab.obj.teardown()
    await ab.obj.setup()
    assert ab.obj.unsafe
    assert not ab.obj.accept(
        TorrentInfo("再播", torrent(2)["url"]), None, SimpleNamespace(id=3)
    ).accept
    ab.rules = [rule(3)]
    ab.rows[3] = [torrent(3, 3)]
    for i in range(4, 8):
        await ab.tick(i)
    assert len(ab.deletes) == 2


async def test_activity_during_delete_requires_manual_check(ab):
    await ab.warm()

    def change(path):
        if path.startswith("bangumi/delete"):
            ab.obj.accept(
                TorrentInfo("新投递", torrent(2)["url"]), None, SimpleNamespace(id=1)
            )

    ab.inject = change
    await ab.tick(2)
    assert ab.obj.ledger.unresolved() and len(ab.deletes) == 1


@pytest.mark.parametrize(
    "case",
    ["full", "truncated-fields", "last-edit", "name", "old-hash", "alias", "late-full"],
)
async def test_final_recheck_and_late_activity(ab, case):
    await ab.warm()
    conflict = {
        "id": 1,
        "save_path": "/other",
        "kind": "conflict",
        "state": "conflict",
        "bangumi_id": None,
        "new_task_id": "b" * 40,
        "old_task_id": None,
    }
    full = [dict(conflict, id=i + 1, new_task_id=f"{i + 800:040x}") for i in range(100)]
    if case == "full":
        ab.conflicts = full
    if case == "truncated-fields":
        ab.conflicts = [dict(conflict, new_task_id=None)]

    def inject(path):
        if path == "bangumi/get/1" and case == "last-edit":
            ab.rules[0]["episode_offset"] = 5
        if path.startswith("bangumi/delete"):
            if case == "name":
                ab.tasks.append(task(name=torrent(1)["name"]))
            if case == "old-hash":
                ab.conflicts = [dict(conflict, old_task_id=f"{1:040x}")]
            if case == "alias":
                ab.rules.append(dict(rule(7), title_aliases='["Test Series 1"]'))
            if case == "late-full":
                ab.conflicts = full

    ab.inject = inject
    await ab.tick(2)
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)
    if case in ("full", "truncated-fields", "last-edit"):
        assert not ab.deletes
    else:
        assert len(ab.deletes) == 1 and ab.obj.ledger.unresolved()


@pytest.mark.parametrize("kind", ["write-error", "crash", "healthy"])
async def test_observation_survives_only_clean_reload(ab, kind):
    await ab.warm()
    if kind == "write-error":
        with patch.object(
            ab.obj.ledger, "touch", side_effect=sqlite3.OperationalError()
        ):
            ab.obj.accept(
                TorrentInfo("新投递", torrent(2)["url"]), None, SimpleNamespace(id=1)
            )
        assert ab.obj.unsafe
    if kind == "crash":
        # 模拟进程直接退出，只释放系统资源，不执行正常 teardown。
        ab.obj.ledger.db.close()
        ab.obj.ledger.lock.close()
    else:
        await ab.obj.teardown()
    await ab.obj.setup()
    await ab.tick(2)
    if kind == "healthy":
        assert len(ab.deletes) == 1
    else:
        assert not ab.deletes
        assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("新基线",)
        await ab.tick(3)
        assert not ab.deletes
        await ab.tick(4)
        assert len(ab.deletes) == 1


async def test_conflict_cannot_mask_disappearing_task(ab):
    ab.tasks.append(task())
    await ab.warm()

    def inject(path):
        if path.startswith("bangumi/delete"):
            ab.tasks.pop()
            ab.conflicts.append(
                {
                    "id": 1,
                    "save_path": "/other",
                    "kind": "conflict",
                    "state": "conflict",
                    "bangumi_id": None,
                    "new_task_id": "f" * 40,
                    "old_task_id": None,
                }
            )

    ab.inject = inject
    await ab.tick(2)
    assert len(ab.deletes) == 1 and ab.obj.ledger.unresolved()


@pytest.mark.parametrize(
    "kind,old_task,expected",
    [
        ("conflict", None, "超过阈值"),
        ("replacement", "b" * 40, "超过阈值"),
        ("replacement", f"{1:040x}", "仍有关联任务"),
        ("replacement", "invalid", None),
        ("unknown", "b" * 40, None),
        (None, "b" * 40, None),
    ],
)
async def test_short_conflict_page_kinds(ab, kind, old_task, expected):
    await ab.warm()
    ab.conflicts = [
        {
            "id": 1,
            "kind": kind,
            "state": "conflict",
            "save_path": "/other",
            "bangumi_id": None,
            "new_task_id": "c" * 40,
            "old_task_id": old_task,
        }
    ]
    await ab.tick(2)
    if expected is None:
        assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)
    else:
        assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == (expected,)
    assert bool(ab.deletes) == (expected == "超过阈值")


@pytest.fixture
def full_page(ab, tmp_path, monkeypatch):
    # 真实 WAL，保持宿主写连接打开。所有测试只在 pytest 临时目录创建这一份宿主库。
    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    ab.obj.config.read_local_conflicts = True
    with closing(sqlite3.connect("data/data.db")) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE api_token(token_hash,scope,last_used_at,revoked_at);
            CREATE TABLE bangumi(id INTEGER PRIMARY KEY, save_path);
            CREATE TABLE rename_operation(
                id INTEGER PRIMARY KEY, state, kind, downloader_type, bangumi_id,
                save_path, new_task_id, old_task_id, updated_at
            );
        """)
        db.execute(
            "INSERT INTO api_token VALUES(?,'api',NULL,NULL)",
            (hashlib.sha256(b"dummy").hexdigest(),),
        )
        db.execute("INSERT INTO bangumi VALUES(1,?)", (rule(1)["save_path"],))
        for i in range(150, 0, -1):
            stamp = (start + timedelta(seconds=i)).replace(tzinfo=None)
            row = {
                "id": i,
                "state": "conflict",
                "kind": "conflict",
                "downloader_type": "qbittorrent:abcdef012345",
                "bangumi_id": 71,
                "save_path": "/unrelated",
                "new_task_id": f"{i + 500:040x}",
                "old_task_id": None,
                "updated_at": stamp.isoformat(" ", timespec="microseconds"),
            }
            db.execute(
                "INSERT INTO rename_operation VALUES(?,?,?,?,?,?,?,?,?)",
                tuple(row.values()),
            )
            if i > 50:
                ab.conflicts.append(dict(row, updated_at=stamp.isoformat() + "Z"))
        db.commit()

        def host(path):
            if path == "downloader/rename-conflicts":
                stamp = datetime.now(UTC).replace(tzinfo=None)
                db.execute(
                    "UPDATE api_token SET last_used_at=?",
                    (stamp.isoformat(" ", timespec="microseconds"),),
                )
                db.commit()
            if path.startswith("bangumi/delete"):
                db.execute("DELETE FROM bangumi WHERE id=1")
                db.commit()

        ab.inject = host
        yield db


@pytest.mark.parametrize("size", [99, 100, 101])
async def test_local_only_for_opted_in_exactly_full_page(ab, full_page, size):
    if size == 99:
        ab.conflicts.pop()
    if size == 100:
        ab.obj.config.read_local_conflicts = False
    if size == 101:
        ab.conflicts.append(dict(ab.conflicts[0], id=50))
    evidence = importlib.import_module("ab-rule-cleanup.evidence")
    with patch.object(evidence, "local_snapshot") as read:
        await ab.tick(0)
        read.assert_not_called()
    assert ab.query("SELECT status FROM runs") == (("ok" if size == 99 else "failed"),)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "symlink",
        "no-wal",
        "stale-copy",
        "wrong-rule",
        "wrong-scope",
        "short",
        "page-order",
        "page-id",
        "page-old",
        "page-dir",
        "page-time",
        "page-type",
        "page-kind",
        "page-unknown",
        "hidden-replacement-bad-hash",
        "hidden-time",
        "hidden-tie",
        "hidden-kind",
        "hidden-type",
        "hidden-path",
        "hidden-new",
        "hidden-old",
        "hidden-owner",
        "read-error",
    ],
)
async def test_unverified_full_page_stops_before_delete(ab, full_page, case):
    db = full_page
    await ab.warm()
    match case:
        case "missing" | "symlink":
            file = Path("data/data.db")
            file.rename("copy.db")
            if case == "symlink":
                file.symlink_to("../copy.db")
        case "no-wal":
            db.close()
        case "stale-copy":
            # 首页、规则和令牌相同，但 API 的鉴权使用记录没有更新到这份旧库。
            ab.inject = lambda path: None
        case "wrong-rule":
            db.execute("UPDATE bangumi SET save_path='/private-other'")
        case "wrong-scope":
            db.execute("UPDATE api_token SET scope='mcp'")
        case "short":
            db.execute("DELETE FROM rename_operation WHERE id<=51")
        case "page-order":
            ab.conflicts.reverse()
        case "page-id":
            ab.conflicts[-1]["id"] = 999
        case "page-old":
            del ab.conflicts[1]["old_task_id"]
        case "page-dir":
            ab.conflicts[49]["save_path"] = "/private-other"
        case "page-time":
            ab.conflicts[0]["updated_at"] = "2025-01-01T00:00:00Z"
        case "page-type":
            ab.conflicts[2]["bangumi_id"] = 71.0
        case "page-kind":
            ab.conflicts[0]["kind"] = "replacement"
        case "page-unknown":
            db.execute("UPDATE rename_operation SET kind='bad' WHERE id=150")
            ab.conflicts[0]["kind"] = "bad"
        case "hidden-replacement-bad-hash":
            db.execute(
                "UPDATE rename_operation SET kind='replacement', old_task_id='?' WHERE id=1"
            )
        case "hidden-time":
            db.execute("UPDATE rename_operation SET updated_at='0' WHERE id=1")
        case "hidden-tie":
            db.execute(
                "UPDATE rename_operation SET updated_at=(SELECT updated_at FROM rename_operation WHERE id=51) WHERE id=50"
            )
        case "hidden-kind":
            db.execute("UPDATE rename_operation SET kind='bad' WHERE id=1")
        case "hidden-type":
            db.execute("UPDATE rename_operation SET downloader_type='bad' WHERE id=1")
        case "hidden-path":
            db.execute(
                "UPDATE rename_operation SET save_path='/private-other/../x' WHERE id=1"
            )
        case "hidden-new":
            db.execute("UPDATE rename_operation SET new_task_id=NULL WHERE id=1")
        case "hidden-old":
            db.execute("UPDATE rename_operation SET old_task_id='?' WHERE id=1")
        case "hidden-owner":
            db.execute("UPDATE rename_operation SET bangumi_id=0 WHERE id=1")
        case "read-error":
            db.execute("DROP TABLE rename_operation")
    if case == "no-wal":
        ab.inject = lambda path: None
    else:
        db.commit()
    await ab.tick(2)
    status, why = ab.query("SELECT status,reason FROM runs ORDER BY day DESC")
    assert status == "failed" and not ab.deletes and not ab.obj.ledger.unresolved()
    assert "private-other" not in why and "dummy" not in why
    if case == "missing":
        assert not file.exists()


@pytest.mark.parametrize(
    "phase", ["in-read", "simulate", "recheck", "last", "after", "stable"]
)
async def test_local_conflicts_consistency_and_readonly(ab, full_page, phase):
    await ab.warm()
    if phase == "simulate":
        ab.obj.config.delete_enabled = False
    host = ab.inject
    module = importlib.import_module("ab-rule-cleanup.conflicts")
    read = module.read_rows
    calls = 0

    def change():
        # 首页完全不变。只改第 150 条，仍必须使本轮失效。
        full_page.execute("UPDATE rename_operation SET bangumi_id=72 WHERE id=1")
        full_page.commit()

    def inject(path):
        nonlocal calls
        host(path)
        if path == "downloader/rename-conflicts":
            calls += 1
            if (phase, calls) in {("recheck", 2), ("after", 3)}:
                change()
        if (phase, path) in {
            ("simulate", "bangumi/1/torrents"),
            ("last", "bangumi/get/1"),
        }:
            change()

    def checked(db, page):
        assert db.in_transaction and db.execute("PRAGMA query_only").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("UPDATE rename_operation SET state='done' WHERE 0")
        if phase == "in-read":
            change()
        return read(db, page)

    ab.inject = inject
    with patch.object(module, "read_rows", checked):
        await ab.tick(2)
    status, why = ab.query("SELECT status,reason FROM runs ORDER BY day DESC")
    if phase == "stable":
        assert status == "deleted" and calls == 3 and not ab.obj.ledger.unresolved()
    else:
        assert status == "failed" and "变化" in why
        assert bool(ab.obj.ledger.unresolved()) == (phase == "after")
    assert len(ab.deletes) == int(phase in {"after", "stable"})


async def test_rss_can_refresh_during_snapshot(ab):
    original = ab.respond
    clock = start

    def respond(req):
        nonlocal clock
        if req.url.path.endswith("/rss"):
            clock += timedelta(seconds=3)
            ab.feeds[0]["last_checked_at"] = clock.isoformat()
        return original(req)

    def client(**kwargs):
        return client_class(transport=httpx2.MockTransport(respond), **kwargs)

    with (
        patch.object(plugin, "local_now", lambda: clock),
        patch.object(httpx2, "AsyncClient", client),
    ):
        await ab.obj.tick()
    assert ab.query("SELECT reason FROM checks") == ("新基线",)


async def test_review_flag_after_fetching_history(ab):
    await ab.warm()
    count = 0

    def inject(path):
        nonlocal count
        if path == "bangumi/1/torrents":
            count += 1
            if count == 2:
                ab.rules[0]["needs_review"] = True

    ab.inject = inject
    await ab.tick(2)
    assert count == 2 and not ab.deletes
    assert ab.query("SELECT status FROM runs ORDER BY day DESC") == ("failed",)


@pytest.mark.parametrize("stage", ["simulation", "initial", "recheck", "after"])
async def test_global_empty_snapshots_interrupt_observation(ab, stage):
    assert not ab.obj.config.trust_empty_downloads
    if stage != "simulation":
        await ab.warm()
    lists = 0

    def inject(path):
        nonlocal lists
        if path == "downloader/torrents":
            lists += 1
            if (
                lists
                == {"simulation": 1, "initial": 1, "recheck": 2, "after": 3}[stage]
            ):
                return httpx2.Response(200, json=[])

    ab.inject = inject
    await ab.tick(2)
    status, reason = ab.query("SELECT status,reason FROM runs ORDER BY day DESC")
    assert status == "failed" and "空列表" in reason
    if stage == "after":
        assert len(ab.deletes) == 1 and ab.obj.ledger.unresolved()
    else:
        assert not ab.deletes and not ab.obj.ledger.unresolved()
        await ab.tick(3)
        assert ab.query("SELECT reason FROM checks ORDER BY day DESC") == ("新基线",)


async def test_explicit_empty_snapshot_still_needs_observation_and_delete_opt_in(ab):
    ab.tasks.clear()
    ab.obj.config.days = 1
    ab.obj.config.trust_empty_downloads = True
    for i in range(3):
        await ab.tick(i)
    assert not ab.deletes and ab.query(
        "SELECT reason FROM checks ORDER BY day DESC"
    ) == ("超过阈值",)
    ab.obj.config.delete_enabled = True
    ab.inject = lambda path: (
        httpx2.Response(200, json=False) if path == "check/downloader" else None
    )
    await ab.tick(3)
    assert not ab.deletes
    ab.inject = lambda path: None
    for i in range(4, 7):
        await ab.tick(i)
    assert len(ab.deletes) == 1


async def test_kept_reobserve_only_original_id_without_losing_replay(ab):
    ab.rules.append(rule(2))
    ab.rows[2] = [torrent(2, 2)]
    await ab.warm()
    await ab.tick(2)
    ab.inject = lambda path: (
        httpx2.Response(403) if path.startswith("bangumi/delete") else None
    )
    await ab.tick(3)
    assert ab.query("SELECT state FROM archives WHERE rid=2") == ("pending",)
    ab.inject = lambda path: None
    path = ab.obj.ledger.path

    async def resolve(old, new):
        await ab.obj.teardown()
        with closing(sqlite3.connect(path)) as db, db:
            (checksum,) = db.execute(
                "SELECT sha256 FROM archives WHERE rid=2"
            ).fetchone()
            assert (
                db.execute(
                    "UPDATE archives SET state=? WHERE day=? AND rid=? AND state=? AND sha256=?",
                    (new, "2025-01-04", 2, old, checksum),
                ).rowcount
                == 1
            )
        await ab.obj.setup()
        for i in (1, 2):
            assert not ab.obj.accept(
                TorrentInfo("再播", torrent(i)["url"]), None, SimpleNamespace(id=99)
            ).accept

    await resolve("pending", "kept")
    for day in range(4, 7):
        await ab.tick(day)
    assert ab.query("SELECT reason FROM checks WHERE rid=2 ORDER BY day DESC") == (
        "曾清理的资源重新关联",
    )
    assert len(ab.deletes) == 2
    await resolve("kept", "reobserve")
    ab.rules.append(rule(3))
    ab.rows[3] = [torrent(2, 3)]
    await ab.tick(7)
    assert ab.query("SELECT reason FROM checks WHERE rid=3 ORDER BY day DESC") == (
        "曾清理的资源重新关联",
    )
    assert ab.query("SELECT reason FROM checks WHERE rid=2 ORDER BY day DESC") == (
        "新基线",
    )
    ab.rules.pop()
    del ab.rows[3]
    await ab.tick(8)
    assert len(ab.deletes) == 2
    await ab.tick(9)
    assert len(ab.deletes) == 3
    assert ab.query("SELECT count(*) FROM archives WHERE state='deleted'") == (2,)
    await ab.obj.teardown()
    await ab.obj.setup()
    for i in (1, 2):
        assert ab.obj.blocked["url:" + torrent(i)["url"]] is None
        assert not ab.obj.accept(
            TorrentInfo("再播", torrent(i)["url"]), None, SimpleNamespace(id=99)
        ).accept
