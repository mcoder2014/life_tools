"""AutoBangumi 4.0.2 原生插件。"""

import asyncio
import sqlite3
from datetime import datetime
from typing import Annotated

import httpx2
from ab_sdk import Plugin, Verdict, hook, points, provider, secret_field
from ab_sdk.tasks import ScheduledTask
from pydantic import BaseModel, ConfigDict, Field

from .conflicts import Unverified
from .evidence import Protect, Snapshot, Stop, history, positive, replay_keys, request
from .ledger import Ledger, digest, encode


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    api_token: str = secret_field(
        title="AB API 令牌", description="仅限本机，需 api 权限。", repr=False
    )
    port: int = Field(7892, ge=1, le=65535, title="AB 本机监听端口")
    at: str = Field(
        "04:00",
        pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$",
        title="每天执行时间（本地 HH:MM）",
    )
    days: int = Field(180, ge=1, le=3650, title="连续未见新接收任务的天数（严格超过）")
    protected_ids: list[Annotated[str, Field(pattern=r"^[1-9][0-9]*$")]] = Field(
        default=[], title="白名单", description="逐个输入规则数字 ID，按回车确认。"
    )
    read_local_conflicts: bool = Field(
        False,
        title="满页时只读核对本机整理冲突",
        description="仅适用 4.0.2 单实例。接口满 100 条时只读核对 data/data.db，不能核实时停扫。",
    )
    trust_empty_downloads: bool = Field(
        False,
        title="信任全局空任务列表（有误删风险）",
        description="默认中断观察。仅在可靠直连并确认 qB 故障不会被转换为空列表时开启。",
    )
    delete_enabled: bool = Field(
        False,
        title="启用真删除",
        description="关闭时仅模拟。已有档案的旧资源去重始终生效。",
    )


def local_now():
    return datetime.now().astimezone()


class RuleCleanup(Plugin[Options]):
    config_model = Options

    async def setup(self):
        self.stopped = False
        self.owner = False
        self.unsafe = True
        self.ledger = Ledger(self.ctx.data_dir)
        self.owner = self.ledger.observe()
        if not self.owner:
            self.ctx.log.warning("已有清理实例运行，本实例不调度扫描")
        self.blocked, self.unsafe = self.ledger.load_archives()
        if self.unsafe:
            self.ctx.log.error("档案校验失败，已暂停清理，请从备份恢复")
        if self.ledger.unresolved():
            self.ctx.log.warning("有待核对的删除档案，已暂停真删除")

    async def teardown(self):
        self.stopped = True
        if hasattr(self, "ledger"):
            self.ledger.close(self.owner and not self.unsafe)

    @provider(points.SCHEDULED_TASK, id="daily")
    def daily(self):
        return ScheduledTask(run=self.tick, interval=30)

    @hook(points.TORRENT_FILTER, priority=10)
    def accept(self, torrent, release, bangumi):
        # 不看规则 ID、标题或集号，旧 URL 经聚合源重新匹配到别的规则也生效。
        if any(k in self.blocked for k in replay_keys({"url": torrent.url})):
            return Verdict.reject("已清理规则曾接收的资源")
        if positive(bangumi.id):
            try:
                self.ledger.touch(bangumi.id)
            except sqlite3.Error:
                self.unsafe = True
                self.ctx.log.error("活动记录写入失败，已暂停清理")
        return Verdict.ok()

    async def tick(self):
        now = local_now()
        if not self.owner or self.stopped or now.strftime("%H:%M") != self.config.at:
            return
        try:
            if self.ledger.start(now, self.config):
                await self.run_once(now)
        except Exception:  # noqa: BLE001 — SDK 会记录未捕获异常的原文
            # SDK 会把抛出的异常文本记入日志，禁止把外部错误信息传给它。
            self.ctx.log.error("无法锁定或记录清理任务，请核对私有目录及运行记录")

    async def run_once(self, now):
        day = now.date().isoformat()
        try:
            token = self.config.api_token
            if (
                not token
                or token == "********"
                or not token.isascii()
                or not token.isprintable()
                or " " in token
            ):
                raise Stop("请配置有效的 api 令牌")
            async with (
                asyncio.timeout(900),
                httpx2.AsyncClient(
                    base_url=f"http://127.0.0.1:{self.config.port}/api/v1/",
                    headers={"Authorization": f"Bearer {token}"},
                    follow_redirects=False,
                    trust_env=False,
                    timeout=15,
                ) as client,
            ):
                await self.scan(client, now)
            return
        except (Stop, Unverified) as e:
            why = str(e)
        except TimeoutError:
            why = "扫描超时"
        except (sqlite3.Error, OSError):
            why = "私有存储或备份失败"
        except Exception:  # noqa: BLE001 — SDK 会记录未捕获异常的原文
            why = "数据结构异常或内部错误"
        self.ctx.log.error("清理中止，核对 runs 和 pending 档案。%s", why)
        if not self.stopped:
            self.ledger.finish(day, "failed", why)

    async def scan(self, client, now):
        day = now.date().isoformat()
        timestamp = int(now.timestamp())
        previous = self.ledger.previous(now)
        snapshot = await Snapshot.read(client, self.config)
        # 在获取快照之后判断源的新鲜度，允许读取期间完成的正常 RSS 刷新。
        observed_at = local_now()
        checks, candidates = [], []
        for rid in sorted(snapshot.rules):
            try:
                rule = snapshot.rules[rid]
                feed = snapshot.rule_source(
                    rule, self.config.protected_ids, observed_at
                )
                rows = await history(client, rid)
                evidence = snapshot.evidence(rule, feed, rows, self.blocked)
            except Protect as e:
                checks.append((day, rid, None, None, str(e)))
                continue
            signature = digest(encode([evidence, self.ledger.generation(rid)]))
            last, since = previous.get(rid, (None, None))
            if last != signature or since is None:
                since, reason = timestamp, "新基线"
            elif timestamp - since > self.config.days * 86400:
                candidates.append((since, rid, signature))
                reason = "超过阈值"
            else:
                reason = "观察中"
            checks.append((day, rid, signature, since, reason))
        # 逐条查询可能耗时，模拟运行也不能以已变化的本地冲突作为观察证据。
        snapshot.recheck_local()
        self.ledger.record(checks)
        self.ctx.log.info(
            "清理检查 %d 条，候选 %d 条，真删除=%s",
            len(checks),
            len(candidates),
            self.config.delete_enabled,
        )
        if self.unsafe:
            raise Stop("活动记录或档案不可靠")
        if not candidates or not self.config.delete_enabled:
            self.ledger.finish(day, "ok")
            return
        if self.ledger.unresolved():
            raise Stop("上次删除结果待核对")
        # 固定每天至多一条，优先观察最久者。任一步异常均不会继续尝试下一条。
        since, rid, signature = min(candidates)
        if self.ledger.load_archives() != (self.blocked, False):
            raise Stop("历史档案变化")
        try:
            latest = await Snapshot.read(client, self.config, previous=snapshot)
            if rid not in latest.rules:
                raise Stop("复查时规则已消失")
            rule = latest.rules[rid]
            feed = latest.rule_source(rule, self.config.protected_ids, local_now())
            rows = await history(client, rid)
            evidence = latest.evidence(rule, feed, rows, self.blocked)
        except Protect as e:
            raise Stop(f"复查保护 {rid}，{e}") from None
        # 列表读取后还有下载器、冲突、种子等请求。再读单条规则，检测期间编辑或 ID 复用。
        if await request(client, f"bangumi/get/{rid}") != rule:
            raise Stop(f"临删前规则变化 {rid}")
        latest.recheck_local()
        generation = self.ledger.generation(rid)
        if signature != digest(encode([evidence, generation])):
            raise Stop(f"复查时证据变化 {rid}")
        if self.stopped or self.unsafe:
            raise Stop("插件状态变化")
        # 最后一次读到发起请求之间不再 await；REST 没有条件删除，仍存在竞态窗口。
        keys = self.ledger.backup(day, evidence, since, now)
        self.blocked.update(dict.fromkeys(keys))
        result = await request(client, f"bangumi/delete/{rid}?file=false", delete=True)
        if (
            not isinstance(result, dict)
            or not result.get("msg_en")
            or result.get("status", True) is not True
        ):
            raise Stop("删除响应异常")
        if await history(client, rid):
            raise Stop("删除后种子记录仍在")
        after = await Snapshot.read(client, self.config, previous=latest)
        if rid in after.rules or not (
            latest.rules.keys() - {rid} <= after.rules.keys()
        ):
            raise Stop("删除后规则列表发生意外变化")
        if self.ledger.generation(rid) != generation or self.unsafe:
            raise Stop("删除期间出现新匹配或活动记录失败")
        # 复用删除前的全部保护。此时原 URL 已进入 blocked，复核时只检查实际活动。
        try:
            feed = after.rule_source(rule, self.config.protected_ids, local_now())
            verified = after.evidence(rule, feed, rows, {})
        except Protect as e:
            raise Stop(f"删除后待核对 {rid}，{e}") from None
        if verified != evidence or not latest.downloads <= after.downloads:
            raise Stop("删除后订阅或下载任务发生变化")
        self.ledger.confirmed(day)
        self.ctx.log.info("已核实删除规则 %d，保留 %d 个去重标识", rid, len(keys))
