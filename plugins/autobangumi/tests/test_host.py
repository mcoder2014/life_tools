"""只在临时目录加载 4.0.2，通过 ASGI 调真实 REST、鉴权、ORM 和 RSS 过滤器。"""

import asyncio
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import httpx2
import pytest
from ab_sdk import points
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel


def check_restore_example(path):
    # 逐字运行说明书中的离线恢复步骤，源库只读，输出须同时保留未清理的规则。
    guide = (
        Path(__file__).resolve().parents[3] / "docs/plugins/autobangumi/rule-cleanup.md"
    )
    snippet = (
        guide.read_text()
        .split("DAY=2025-07-01 python3 - <<'PY'\n", 1)[1]
        .split("\nPY\n", 1)[0]
    )
    for src, dst in ((path, "cleanup.sqlite3"), ("data/data.db", "data.db")):
        with (
            closing(sqlite3.connect(src)) as source,
            closing(sqlite3.connect(dst)) as copy,
        ):
            source.backup(copy)
    subprocess.run(
        [sys.executable, "-c", snippet],
        env={**os.environ, "DAY": "2025-01-03"},
        check=True,
    )
    with closing(sqlite3.connect("candidate.db")) as db:
        assert db.execute("SELECT id FROM bangumi ORDER BY id").fetchall() == [
            (3,),
            (5,),
        ]
        assert db.execute(
            "SELECT bangumi_id FROM torrent ORDER BY bangumi_id"
        ).fetchall() == [(3,), (5,)]


@pytest.fixture
def packages():
    return Path("dist").resolve()


@pytest.fixture
async def isolated(tmp_path, monkeypatch, packages):
    # AB 初次 import 即会写 config，必须先隔离 cwd 和环境变量。
    package = packages / "ab-rule-cleanup-0.1.2.zip"
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("AB_"):
            monkeypatch.delenv(key)
    with ZipFile(package) as archive:
        assert sorted(archive.namelist()) == [
            "cleanup.py",
            "conflicts.py",
            "evidence.py",
            "ledger.py",
            "plugin.toml",
        ]
        archive.extractall("local/ab-rule-cleanup")
    from module.database import combine
    from module.database.engine import _set_sqlite_pragmas_async

    Path("data").mkdir(exist_ok=True)
    engine = create_async_engine("sqlite+aiosqlite:///data/data.db")
    event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas_async)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    monkeypatch.setattr(
        combine,
        "async_session_factory",
        async_sessionmaker(engine, expire_on_commit=False),
    )
    yield engine
    await engine.dispose()


def discover_local():
    from module.plugin.loader import discover

    return discover(
        local_root=Path("local"),
        builtin_root=Path("absent"),
        catalog_root=Path("absent"),
        entry_point_group="test-none",
    )


async def test_installed_plugins_coexist(isolated, packages, monkeypatch):
    """两个独立 ZIP 同时启用。通过真实的宿主通知中心和 KV 验证重载去重。"""
    from module.conf import settings
    from module.database import Database
    from module.models import Config
    from module.plugin import PluginManager, context, host

    notice, cleanup = "ab-review-notice", "ab-rule-cleanup"
    with ZipFile(packages / f"{notice}-0.2.0.zip") as archive:
        assert sorted(archive.namelist()) == ["notice_plugin.py", "plugin.toml"]
        archive.extractall(Path("local") / notice)
    monkeypatch.setattr(settings.notification, "enable", False)
    conf = Config()
    conf.plugins.allow_unsigned = True
    conf.plugins.enabled.update({notice: True, cleanup: True})
    conf.plugins.options[cleanup] = {"api_token": "test-only"}
    manager = PluginManager(
        conf, registry=host.get_registry(), discover_fn=discover_local
    )
    await manager.start()
    try:
        states = {s.id: s.state for s in manager.statuses()}
        assert states == {notice: "active", cleanup: "active"}
        root = Path("config/plugin-data")
        incoming = root / notice / "incoming"
        incoming.mkdir(parents=True)
        heartbeat = {"version": 1, "state": "ok", "time": int(time.time())}
        (incoming / "health.json").write_text(json.dumps(heartbeat))
        (incoming / ("skip-" + "a" * 64 + ".json")).write_text(
            json.dumps({"version": 1, "skipped": [[7, "source"], [8, "model"]]})
        )
        for _ in range(2):
            tasks = manager.registry.providers(points.SCHEDULED_TASK)
            assert tasks[cleanup + "/daily"].factory().interval == 30
            digest = tasks[notice + "/digest"].factory()
            assert (digest.initial_delay, digest.interval) == (30, 900)
            await digest.run()
            await asyncio.gather(*context._notify_tasks)
            await manager.reload(notice)
        async with Database() as db:
            messages = await db.inbox.list()
            assert sorted(m.kind for m in messages) == [
                notice + ".connected",
                notice + ".skipped",
            ]
            assert all(m.count == 1 for m in messages)
            assert any("#7、#8" in m.body for m in messages)
        conf.plugins.enabled[notice] = False
        await manager.apply_settings()
        assert set(manager.registry.providers(points.SCHEDULED_TASK)) == {
            cleanup + "/daily"
        }
        assert (root / cleanup / "cleanup.sqlite3").is_file()
        assert not (root / notice / "cleanup.sqlite3").exists()
    finally:
        await manager.stop()


@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "conflict-page",
        "local-id-101",
        "local-path-150",
        "local-new-hash",
        "local-old-hash",
        "local-success",
        "local-replacement-page-hash",
        "local-replacement-150-old-hash",
        "local-replacement-150-id",
        "local-replacement-150-path",
        "local-replacement-success",
        "local-late",
        "late-hash",
        "late-directory",
        "late-conflict",
        "qb-503",
        "empty-trusted",
    ],
)
async def test_installed_package_and_real_delete(isolated, monkeypatch, scenario):
    from module.api import program, v1
    from module.checker import Checker
    from module.database import Database
    from module.downloader.client.qb_downloader import QbDownloader
    from module.downloader.download_client import _reset_client_cache
    from module.manager.revision_saga import RevisionSaga
    from module.manager.torrent import TorrentManager
    from module.models import Bangumi, Config, RenameOperation, RSSItem, Torrent
    from module.plugin import PluginManager, host
    from module.rss.engine import RSSEngine

    now = datetime(2025, 1, 1, 4, tzinfo=UTC)
    url = "https://example.invalid/Download/" + "a" * 40 + ".torrent"
    source = "https://example.invalid/aggregate"
    fields = {
        "official_title": "Example Show",
        "title_raw": "Example Show",
        "season": 1,
        "group_name": "Demo",
        "rss_link": f", {source}, ",
        "filter": "",
        "save_path": "/example/Season 1",
        "archived": True,
    }
    async with Database() as db:
        user = await db.user.create_user("example", secrets.token_hex(16))
        _, raw = await db.auth.create_api_token(user.id, name="test", scope="api")
        db.add(
            RSSItem(
                id=8,
                url=source,
                enabled=True,
                aggregate=True,
                connection_status="healthy",
            )
        )
        db.add(Bangumi(id=3, **fields))
        db.add(
            Bangumi(
                id=5,
                official_title="Another",
                title_raw="Another",
                save_path="/other",
                rss_link=source,
            )
        )
        await db.commit()
        db.add(
            Torrent(
                bangumi_id=3,
                rss_id=8,
                name="[Demo] Example Show - 01",
                url=url,
                downloaded=True,
            )
        )
        db.add(
            Torrent(
                bangumi_id=5,
                rss_id=8,
                name="Other",
                url="https://example.invalid/other",
                downloaded=True,
            )
        )
        await db.commit()
    media = Path("media-sentinel")
    media.write_text("unchanged")
    # 唯一的下载器边界使用替身，模拟旧任务已移除、另有无关下载在运行。
    busy = {
        "hash": "b" * 40,
        "name": "Other",
        "tags": "ab:5",
        "save_path": "/other",
        "downloader_id": "default",
        "progress": 0.25,
        "state": "downloading",
    }
    listed = [busy]
    # 仅替换 qB 的 HTTP 传输，保留真实登录、可达性检查、任务适配器和 REST。
    _reset_client_cache()
    fail_list = False
    if scenario == "empty-trusted":
        listed.clear()

    def qb_response(request):
        if request.url.path.endswith("/auth/login"):
            return httpx2.Response(200, text="Ok.")
        assert request.url.path.endswith("/torrents/info")
        assert request.url.params["category"] == "Bangumi"
        if fail_list:
            return httpx2.Response(503, json={})
        return httpx2.Response(200, json=listed)

    qb = httpx2.AsyncClient(transport=httpx2.MockTransport(qb_response))
    monkeypatch.setattr(QbDownloader, "_new_client", lambda self: qb)

    local = scenario.startswith("local-")
    replacements = scenario.startswith("local-replacement-")
    local_success = scenario in {"local-success", "local-replacement-success"}

    async def conflicts(count):
        planned = []
        async with Database() as db:
            for i in range(count):
                # 最新 100 条的规则 ID 均无关，仍要独立检查目录和两个任务哈希。
                related = i == 0 and not local
                replacement = replacements and i in (0, count - 1)
                owner = 900 + i % 16 if local else 5
                if (
                    related
                    or (scenario == "local-id-101" and i == count - 101)
                    or (scenario == "local-replacement-150-id" and i == 0)
                ):
                    owner = 3
                same_path = related or (
                    scenario in {"local-path-150", "local-replacement-150-path"}
                    and i == 0
                )
                same_new = (scenario == "local-new-hash" and i == 0) or (
                    scenario == "local-replacement-page-hash" and i == count - 1
                )
                same_old = (
                    scenario in {"local-old-hash", "local-replacement-150-old-hash"}
                    and i == 0
                )
                op = RenameOperation(
                    state="planned" if replacement else "conflict",
                    kind="replacement" if replacement else "conflict",
                    staged_path=f"staged-{i}.mkv" if replacement else None,
                    downloader_type="qbittorrent:0123456789ab",
                    bangumi_id=owner,
                    new_task_id="a" * 40 if same_new else f"{i + 1:040x}",
                    old_task_id="a" * 40
                    if same_old
                    else (None if i < 16 and not replacement else f"{i + 500:040x}"),
                    save_path=fields["save_path"] if same_path else f"/other/{i % 18}",
                    source_path=f"example-{i}.mkv",
                    target_path=f"target-{i}.mkv",
                    updated_at=now + timedelta(seconds=i, microseconds=i % 2),
                )
                db.add(op)
                if replacement:
                    planned.append(op)
            await db.commit()
        # 让 4.0.2 实际取得替换租约并因旧任务消失而转入冲突，固定时钟使两条落在首尾。
        for op in planned:
            saga = RevisionSaga()
            saga.events = []
            with patch(
                "module.database.rename_operation.utc_now", return_value=op.updated_at
            ):
                await saga._advance_replacement(
                    operation=op,
                    info={"hash": op.new_task_id},
                    prepared=None,
                    all_infos=[],
                    bangumi_name="Example",
                    episode_offset=0,
                    existing_tags=None,
                )
            assert len(saga.events) == 1
            async with Database() as db:
                saved = await db.rename_operation.get(op.id)
                assert (saved.kind, saved.state, saved.old_task_id) == (
                    "replacement",
                    "conflict",
                    op.old_task_id,
                )

    delete = TorrentManager.delete_rule

    async def raced(manager, rid, file=False):
        if scenario == "local-late":
            async with Database() as db:
                hidden = await db.rename_operation.get(1)
                hidden.bangumi_id = rid
                await db.commit()
        if scenario.startswith("late-"):
            # 客户端已通过所有预检。插入没有 ab:<id> 的新任务或整理冲突。
            if scenario == "late-conflict":
                await conflicts(1)
            else:
                same_hash = scenario == "late-hash"
                listed.append(
                    dict(
                        busy,
                        tags="",
                        hash=("a" if same_hash else "c") * 40,
                        save_path="/other" if same_hash else fields["save_path"],
                    )
                )
        return await delete(manager, rid, file)

    monkeypatch.setattr(TorrentManager, "delete_rule", raced)
    remove_tasks = AsyncMock(side_effect=AssertionError("downloader mutation"))
    monkeypatch.setattr(TorrentManager, "delete_torrents", remove_tasks)
    # 发行镜像由构建流程写版本号。源码树的默认值是 DEV_VERSION。
    monkeypatch.setattr(program, "VERSION", "4.0.2")
    app = FastAPI()
    app.state.ctx = SimpleNamespace(
        is_running=True, first_run=False, check_downloader=Checker.check_downloader
    )
    app.include_router(v1, prefix="/api")
    pid = "ab-rule-cleanup"
    conf = Config()
    conf.plugins.allow_unsigned = True
    conf.plugins.enabled[pid] = True
    conf.plugins.options[pid] = {"api_token": raw, "days": 1, "delete_enabled": True}
    if local:
        conf.plugins.options[pid]["read_local_conflicts"] = True
        await conflicts(150)
    if scenario == "empty-trusted":
        conf.plugins.options[pid]["trust_empty_downloads"] = True
    manager = PluginManager(
        conf, registry=host.get_registry(), discover_fn=discover_local
    )
    await manager.start()
    host.set_runner(manager.runner)
    try:
        (status,) = manager.statuses()
        assert status.state == "active", status.error
        assert status.config_schema["properties"]["api_token"]["secret"] is True
        assert (
            status.config_schema["properties"]["read_local_conflicts"]["default"]
            is False
        )
        from module.plugin.secrets import mask_options

        assert (
            mask_options(conf.plugins.options[pid], status.config_schema)["api_token"]
            == "********"
        )
        task = manager.registry.providers(points.SCHEDULED_TASK)[
            pid + "/daily"
        ].factory()
        assert task.interval == 30
        client = partial(httpx2.AsyncClient, transport=httpx2.ASGITransport(app=app))
        async with client(base_url="http://test") as unauthenticated:
            assert (
                await unauthenticated.get("/api/v1/bangumi/get/all")
            ).status_code == 401
        code = sys.modules["ab_plugin_ab_rule_cleanup.cleanup"]
        for day in range(3):
            current = now + timedelta(days=day)
            if day == 2 and scenario == "qb-503":
                fail_list = True
                async with client(
                    base_url="http://test", headers={"Authorization": f"Bearer {raw}"}
                ) as http:
                    assert (await http.get("/api/v1/check/downloader")).json() is True
                    response = await http.get("/api/v1/downloader/torrents")
                    assert response.status_code == 200 and response.json() == []
            if day == 2 and (scenario == "conflict-page" or local):
                if not local:
                    await conflicts(101)
                async with client(
                    base_url="http://test", headers={"Authorization": f"Bearer {raw}"}
                ) as http:
                    page = (
                        await http.get("/api/v1/downloader/rename-conflicts")
                    ).json()
                    assert len(page) == 100 and all(
                        row["bangumi_id"] != 3 for row in page
                    )
                    if replacements:
                        assert (page[0]["id"], page[0]["kind"]) == (150, "replacement")
                        assert page[-1]["id"] == 51
            async with Database() as db:
                feed = await db.rss.search_id(8)
                feed.last_checked_at = current.isoformat()
                await db.commit()
            with (
                patch.object(code, "local_now", return_value=current),
                patch.object(httpx2, "AsyncClient", client),
            ):
                await task.run()
        path = Path("config/plugin-data") / pid / "cleanup.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            results = db.execute(
                "SELECT status,reason FROM runs ORDER BY day"
            ).fetchall()
            if local:
                with closing(
                    sqlite3.connect("file:data/data.db?mode=ro", uri=True)
                ) as ab:
                    assert ab.execute(
                        "SELECT count(*) FROM rename_operation WHERE state='conflict'"
                    ).fetchone() == (150,)
                if scenario == "local-late":
                    assert results[-1][0] == "failed" and "冲突" in results[-1][1]
                    assert db.execute("SELECT state FROM archives").fetchone() == (
                        "pending",
                    )
                    return
                if not local_success:
                    assert results == [("ok", None)] * 3
                    reason = (
                        "仍有关联任务"
                        if "hash" in scenario
                        else "下载器仍有关联或整理冲突"
                    )
                    assert (
                        db.execute("SELECT reason FROM checks WHERE rid=3").fetchall()
                        == [(reason,)] * 3
                    )
                    assert db.execute("SELECT count(*) FROM archives").fetchone() == (
                        0,
                    )
                    async with Database() as ab:
                        assert await ab.bangumi.search_id(3)
                    return
            if scenario in {"conflict-page", "qb-503"}:
                problem = "100" if scenario == "conflict-page" else "空列表"
                assert results[-1][0] == "failed" and problem in results[-1][1]
                assert db.execute("SELECT count(*) FROM archives").fetchone() == (0,)
                async with Database() as ab:
                    assert await ab.bangumi.search_id(3)
                    assert len(await ab.torrent.search_by_bangumi_id(3)) == 1
                return
            if scenario.startswith("late-"):
                assert results[-1][0] == "failed" and "删除后待核对" in results[-1][1]
                assert db.execute("SELECT state FROM archives").fetchone() == (
                    "pending",
                )
                async with Database() as ab:
                    assert await ab.bangumi.search_id(3) is None
                return
            assert results == [("ok", None), ("ok", None), ("deleted", None)], (
                db.execute("SELECT reason FROM checks").fetchall()
            )
            data = json.loads(db.execute("SELECT payload FROM archives").fetchone()[0])
            assert data["evidence"]["torrents"][0]["url"] == url
            assert raw.encode() not in path.read_bytes()
        check_restore_example(path)
        assert media.read_text() == "unchanged"
        remove_tasks.assert_not_awaited()
        if local_success:
            # 停机后用手册生成的候选库替换隔离宿主的库，重新打开 WAL，验证新快照。
            await isolated.dispose()
            Path("data/data.db").rename("before-restore.db")
            Path("candidate.db").rename("data/data.db")
            options = code.Options(**conf.plugins.options[pid])
            async with client(
                base_url="http://test/api/v1/",
                headers={"Authorization": f"Bearer {raw}"},
            ) as http:
                restored = await code.Snapshot.read(http, options)
                assert set(restored.rules) == {3, 5} and len(restored.local[1]) == 150
                if replacements:
                    assert restored.local[1][-1]["kind"] == "replacement"
            return
        async with Database() as db:
            assert [r.id for r in await db.bangumi.search_all()] == [5]
            assert [r.bangumi_id for r in await db.torrent.search_all()] == [5]
            assert (await db.rss.search_id(8)).enabled
            # 模拟聚合源先重建规则，再实际走宿主 check_new、匹配、过滤和投递。
            db.add(Bangumi(id=9, **fields))
            await db.commit()
        await manager.reload(pid)
        async with Database() as db:
            from module.downloader import AddResult

            engine = RSSEngine(db)
            new_url = url.replace("a" * 40, "c" * 40)
            revised_url = url.replace("a" * 40, "d" * 40)
            sample = [
                Torrent(name="[Demo] Example Show - " + number, url=link, rss_id=8)
                for number, link in [
                    ("01", url),
                    ("02", new_url),
                    ("01v2", revised_url),
                ]
            ]
            assert len(await db.torrent.check_new(sample)) == 3
            engine._get_torrents = AsyncMock(return_value=sample)
            add = AsyncMock(return_value=AddResult.ADDED)
            pool = SimpleNamespace(
                get=AsyncMock(return_value=SimpleNamespace(add_torrent=add))
            )
            await engine.refresh_rss(pool)
            assert [call.args[0].url for call in add.await_args_list] == [
                new_url,
                revised_url,
            ]
    finally:
        host.set_runner(None)
        await manager.stop()
        _reset_client_cache()
        await qb.aclose()
