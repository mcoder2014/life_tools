"""校验 4.0.2 REST 证据，满页时可显式启用本机只读补全。"""

import base64
import json
import posixpath
import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx2

from .conflicts import CONFLICT_KINDS, local_snapshot


class Stop(Exception):
    """本轮不能继续。不要把外部数据、异常文本放进消息。"""


class Protect(Exception):
    """单条规则证据不足。"""


def require(condition, why):
    if not condition:
        raise Protect(why)


def positive(value):
    return type(value) is int and value > 0


def nonempty(value):
    return isinstance(value, str) and value.strip() != ""


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{40}", value)


def resource(url: str) -> str | None:
    """磁力链取唯一 BTIH；40 位文件名仅作下载器关联线索，不当作实际 BTIH。"""
    try:
        parts = urlsplit(url)
        if parts.scheme == "magnet":
            xt = parse_qs(parts.query, keep_blank_values=True).get("xt", [])
            if len(xt) == 1 and xt[0].lower().startswith("urn:btih:"):
                value = xt[0][9:]
                if re.fullmatch("[a-zA-Z2-7]{32}", value):
                    return base64.b32decode(value.upper()).hex()
                if valid_hash(value):
                    return value.lower()
        elif parts.scheme in ("https", "http") and parts.hostname:
            match = re.fullmatch(
                r"([a-fA-F0-9]{40})\.torrent", parts.path.split("/")[-1]
            )
            if match:
                return match[1].lower()
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def replay_keys(row):
    """AB 按完整 URL 去重。只有磁力链或显式 qb_hash 才能跨 URL 认定同一 BTIH。"""
    url = row["url"]
    if not nonempty(url):
        return set()
    keys = {"url:" + url}
    if url.lower().startswith("magnet:") and (btih := resource(url)):
        keys.add("btih:" + btih)
    if row.get("qb_hash"):
        keys.add("btih:" + row["qb_hash"].lower())
    return keys


async def request(client, path, *, delete=False):
    # 除固定 DELETE 外全部只读。禁止跟随登录页等重定向，避免泄漏 Bearer。
    try:
        response = await client.request("DELETE" if delete else "GET", path)
        if response.status_code != 200:
            raise Stop(f"{path} HTTP {response.status_code}")
        return response.json()
    except (httpx2.HTTPError, ValueError):
        raise Stop(f"{path} 请求或响应异常") from None


def by_id(rows):
    if not isinstance(rows, list):
        raise Stop("列表响应无效")
    found = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not positive(row.get("id"))
            or row["id"] in found
        ):
            raise Stop("记录 ID 无效或重复")
        found[row["id"]] = row
    return found


async def history(client, rid):
    rows = by_id(await request(client, f"bangumi/{rid}/torrents"))
    return [rows[i] for i in sorted(rows)]


def source(rule, feeds, now):
    # 与 4.0.2 的 _disable_orphan_sub_rss 同步处理旧数据中的首尾逗号和空段。
    links = {u.strip() for u in (rule.get("rss_link") or "").split(",") if u.strip()}
    require(len(links) == 1, "缺少来源或混合订阅")
    matches = [f for f in feeds.values() if f.get("url") in links]
    require(len(matches) == 1, "来源不唯一")
    feed = matches[0]
    require(feed.get("aggregate") is True, "独立订阅可能被停用")
    require(
        feed.get("enabled") is True
        and feed.get("connection_status") == "healthy"
        and not feed.get("last_error"),
        "订阅停用或不健康",
    )
    try:
        checked = datetime.fromisoformat(feed["last_checked_at"])
        fresh = checked.tzinfo and 0 <= (now - checked).total_seconds() < 12 * 3600
    except (KeyError, TypeError, ValueError):
        fresh = False
    require(fresh, "订阅检查时间未知或不新鲜")
    return feed


def normal(text):
    return (
        unicodedata.normalize("NFKC", text).strip().casefold() if nonempty(text) else ""
    )


def folder(text):
    path = normal(text).replace("\\", "/")
    if not re.match(r"^(?:/|[a-z]:/)", path) or ".." in path.split("/"):
        return ""
    path = posixpath.normpath(path).rstrip("/")
    return path + "/" if path and not path.endswith(":") else ""


def overlaps(a, b):
    return a and b and (a.startswith(b) or b.startswith(a))


def titles(rule):
    try:
        aliases = json.loads(rule.get("title_aliases") or "[]")
    except (TypeError, ValueError):
        return set()
    if not isinstance(aliases, list) or not all(map(nonempty, aliases)):
        return set()
    raw = rule.get("title_raw")
    if not nonempty(raw):
        return set()
    return {normal(s) for s in [rule.get("official_title"), raw, *aliases]} - {""}


class Snapshot:
    """同一轮共享下载器、规则、RSS 列表。删除前另取新快照。"""

    @classmethod
    async def read(cls, client, config, previous=None):
        status = await request(client, "status")
        if status.get("version") != "4.0.2" or status.get("status") is not True:
            raise Stop("仅支持运行中的 AB 4.0.2")
        instances = await request(client, "downloader/instances")
        default = instances.get("default")
        # 列表 API 会静默略过不可达的实例，多实例时不能以缺席证明安全。
        if not nonempty(default) or instances.get("instances") != [
            {"id": default, "provider": "qbittorrent"}
        ]:
            raise Stop("需要单个 qBittorrent 实例")
        if await request(client, "check/downloader") is not True:
            raise Stop("下载器不可达")
        rules = by_id(await request(client, "bangumi/get/all"))
        feeds = by_id(await request(client, "rss"))
        tasks = await request(client, "downloader/torrents")
        # 4.0.2 会将 qB 的 503 + {} 转成 200 + []，登录探测仍能成功。
        # 所有快照共用此门槛，包括删除后的复查；空列表不构成默认的无活动证据。
        if tasks == [] and not config.trust_empty_downloads:
            raise Stop("下载器返回全局空列表，无法排除接口故障")
        # list_conflicts(limit=100) 没有 total 或下一页。仅在满页且明确授权时读宿主库。
        start = datetime.now(UTC)
        page = await request(client, "downloader/rename-conflicts")
        end = datetime.now(UTC)
        conflicts = by_id(page)
        local = None
        if len(conflicts) >= 100:
            if len(conflicts) != 100 or not config.read_local_conflicts:
                raise Stop("整理冲突列表达到 100 条上限，无法排除遗漏")
            local = local_snapshot(rules, page, config.api_token, start, end)
            conflicts = by_id(local[1])
        if previous is not None and previous.local != local:
            raise Stop("复核时本机整理冲突或库文件变化")
        return cls(default, rules, feeds, tasks, conflicts, local)

    def recheck_local(self):
        if self.local is not None and self.local != local_snapshot(self.rules):
            raise Stop("扫描期间本机整理冲突或库文件变化")

    def __init__(self, instance, rules, feeds, tasks, conflicts, local):
        self.local = local
        self.instance, self.rules, self.feeds = instance, rules, feeds
        self.names = {i: titles(rule) for i, rule in rules.items()}
        self.paths = {i: folder(rule.get("save_path")) for i, rule in rules.items()}
        self.task_hashes, self.busy_ids, self.busy_paths, self.busy_names = (
            set(),
            set(),
            set(),
            set(),
        )
        if not isinstance(tasks, list):
            raise Stop("下载器列表无效")
        for task in tasks:
            h = task["hash"].lower()
            path = folder(task.get("save_path"))
            name = normal(task.get("name"))
            if (
                task.get("downloader_id") != instance
                or not valid_hash(h)
                or h in self.task_hashes
                or not path
                or not name
                or not isinstance(task.get("tags"), str)
            ):
                raise Stop("下载器数据不完整或重复")
            self.task_hashes.add(h)
            self.busy_names.add(name)
            self.busy_paths.add(path)
            self.busy_ids.update(
                int(i) for i in re.findall(r"\bab:([0-9]+)\b", task["tags"])
            )
        # 复核任务是否保留只看下载器。整理冲突中的同一 hash 不能证明任务还在。
        self.downloads = self.task_hashes.copy()
        for conflict in conflicts.values():
            path = folder(conflict.get("save_path"))
            if (
                not path
                or conflict.get("state") != "conflict"
                or conflict.get("kind") not in CONFLICT_KINDS
                or not valid_hash(conflict.get("new_task_id"))
                or ("bangumi_id" not in conflict or "old_task_id" not in conflict)
                or (
                    conflict["bangumi_id"] is not None
                    and not positive(conflict["bangumi_id"])
                )
                or (
                    conflict["old_task_id"] is not None
                    and not valid_hash(conflict["old_task_id"])
                )
            ):
                raise Stop("整理冲突信息不完整")
            self.busy_paths.add(path)
            self.busy_ids.add(conflict.get("bangumi_id"))
            for key in ("new_task_id", "old_task_id"):
                if conflict.get(key):
                    self.task_hashes.add(conflict[key].lower())

    def rule_source(self, rule, protected, now):
        # 删除后仍可用原始规则对照新快照检查无标签任务、重建规则和迟到的冲突。
        rid, path, names = rule["id"], folder(rule.get("save_path")), titles(rule)
        require(str(rid) not in protected, "白名单")
        require(
            rule.get("deleted") is False and rule.get("episode_type") == "episode",
            "已禁用或非正片",
        )
        require(
            rule.get("needs_review") is False
            and not rule.get("needs_review_reason")
            and rule.get("suggested_episode_offset") is None
            and rule.get("suggested_season_offset") is None,
            "有待复核项",
        )
        require(
            path
            and names
            and nonempty(rule.get("official_title"))
            and positive(rule.get("season"))
            and "group_name" in rule,
            "规则身份或目录不明",
        )
        for other in self.rules:
            if other != rid and (
                names & self.names[other] or overlaps(path, self.paths[other])
            ):
                raise Protect("共用目录、同名或别名冲突")
        # 只要仍可关联任务就保护，包括暂停、已完成或仅做种的任务。旧任务不一定带标签。
        require(
            rid not in self.busy_ids
            and not any(overlaps(path, p) for p in self.busy_paths)
            and not any(n in task for n in names for task in self.busy_names),
            "下载器仍有关联或整理冲突",
        )
        feed = source(rule, self.feeds, now)
        require(
            all(
                obj.get("downloader_id") in (None, self.instance)
                for obj in (rule, feed)
            ),
            "下载器归属变化",
        )
        return feed

    def evidence(self, rule, feed, rows, blocked):
        rid = rule["id"]
        require(rows, "无关联历史")
        seen = set()
        for row in rows:
            owner = row.get("refer_id", row.get("bangumi_id"))
            # 迁移前的空实例仅能归入唯一的 default；缺失 rss_id 由规则的唯一精确链接佐证。
            rss = row.get("rss_id")
            require(
                positive(owner)
                and owner == rid
                and row.get("bangumi_id", rid) == rid
                and (rss is None or positive(rss) and rss == feed["id"])
                and (row.get("downloader_id") or "default") == self.instance,
                "种子归属不明",
            )
            require(row.get("downloaded") is True, "种子未投递或状态不明")
            url = row.get("url")
            h = resource(url)
            qb = (row.get("qb_hash") or "").lower()
            require(
                h
                and h not in seen
                and nonempty(row.get("name"))
                and (not qb or valid_hash(qb))
                and not (qb and url.lower().startswith("magnet:") and h != qb),
                "资源标识不明或冲突",
            )
            require(
                h not in self.task_hashes
                and qb not in self.task_hashes
                and normal(row["name"]) not in self.busy_names,
                "仍有关联任务",
            )
            # 只有人工确认未删并明确恢复观察的原 ID 可以再次建立基线。
            require(
                all(blocked.get(k, rid) == rid for k in replay_keys(row)),
                "曾清理的资源重新关联",
            )
            seen.add(h)
        return {
            "rule": rule,
            "rss": {k: v for k, v in feed.items() if k != "last_checked_at"},
            "torrents": rows,
        }
