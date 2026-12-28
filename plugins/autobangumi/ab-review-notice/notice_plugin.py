"""Optional AutoBangumi plugin. No downloader, RSS, model or database access."""

import asyncio
import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import ClassVar

from ab_sdk import Plugin, points, provider
from ab_sdk.events import SystemEvent
from ab_sdk.tasks import ScheduledTask

LABELS = {
    "source": "来源或名称不明确",
    "numbering": "季集存疑",
    "versions": "多个发布冲突",
    "history": "历史关联缺失或冲突",
    "model": "模型未确定",
    "system": "服务异常或未完成",
}
DAY = 86400


def read_recent(folder, now):
    """Read bounded, non-executable records only. Do not import report content."""
    if folder.is_symlink() or not folder.is_dir():
        return {}, 0
    recent = {}
    invalid = 0
    for path in folder.glob("skip-*.json"):
        try:
            if not re.fullmatch(r"skip-[0-9a-f]{64}\.json", path.name):
                continue
            stat = path.lstat()
            if not 0 <= now - stat.st_mtime < DAY:
                continue
            if path.is_symlink() or not path.is_file() or stat.st_size > 65536:
                raise ValueError
            data = json.loads(path.read_bytes())
            rows = data["skipped"]
            if data["version"] != 1 or not isinstance(rows, list) or len(rows) > 1000:
                raise ValueError
            batch = {}
            for record, kind in rows:
                if (
                    type(record) is not int
                    or not 0 < record < 2**63
                    or kind not in LABELS
                ):
                    raise ValueError
                batch[record] = kind
            for record, kind in batch.items():
                if record not in recent or recent[record][0] < stat.st_mtime:
                    recent[record] = (stat.st_mtime, kind)
        except (KeyError, TypeError, OSError, ValueError, RecursionError):
            invalid += 1
    return {record: value[1] for record, value in recent.items()}, invalid


@dataclass(frozen=True)
class Skipped(SystemEvent):
    kind: ClassVar[str] = "ab-review-notice.skipped"
    severity: ClassVar[str] = "warning"
    once: ClassVar[bool] = True
    batch: str
    total: int
    reasons: str
    examples: str

    def dedup_key(self):
        return f"{self.kind}:{self.batch}"

    def describe(self):
        return (
            f"番剧识别已跳过 {self.total} 条",
            f"{self.reasons}。AB 记录号 {self.examples}。原下载流程不受影响，无需确认。",
        )


def read_heartbeat(folder, now):
    if folder.is_symlink():
        return "error"
    path = folder / "health.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 256:
            return "error" if path.exists() else None
        data = json.loads(path.read_bytes())
        ts = data["time"]
        if (
            data["version"] != 1
            or type(ts) is not int
            or ts > now + 60
            or data["state"] not in ("ok", "error", "paused")
        ):
            return "error"
        return data["state"] if now - ts <= 1800 else "stale"
    except (OSError, TypeError, ValueError, KeyError):
        return "error"


@dataclass(frozen=True)
class Connected(SystemEvent):
    kind: ClassVar[str] = "ab-review-notice.connected"

    def describe(self):
        return (
            "番剧自动核对已连接",
            "后台会核对新增记录。无法判断时跳过并汇总提醒，原下载流程不受影响，无需确认。",
        )


@dataclass(frozen=True)
class Unavailable(SystemEvent):
    kind: ClassVar[str] = "ab-review-notice.unavailable"
    severity: ClassVar[str] = "warning"

    def describe(self):
        return (
            "番剧自动核对暂不可用",
            "后台任务暂停、发生错误或超过 30 分钟没有更新。AutoBangumi 继续按原流程下载。",
        )


class ReviewNoticePlugin(Plugin):
    @provider(points.SCHEDULED_TASK, id="digest")
    def task(self):
        return ScheduledTask(self.digest, interval=900, initial_delay=30)

    async def digest(self):
        now = int(time.time())
        folder = self.ctx.data_dir / "incoming"
        current = await asyncio.to_thread(read_heartbeat, folder, now)
        previous = await self.ctx.kv.get("health", None)
        # A standalone listener without the monitor has no heartbeat contract.
        if current is not None or previous is not None:
            healthy = current == "ok"
            if healthy != previous:
                self.ctx.bus.publish(Connected() if healthy else Unavailable())
                await self.ctx.kv.set("health", healthy)
        rows, invalid = await asyncio.to_thread(read_recent, folder, now + 1)
        if invalid:
            self.ctx.log.warning("跳过 %d 份格式异常的提醒文件", invalid)
        seen = await self.ctx.kv.get("recent", {})
        seen = {
            k: v for k, v in seen.items() if isinstance(v, int) and now - v < 2 * DAY
        }
        new = sorted((r, kind) for r, kind in rows.items() if str(r) not in seen)
        if not new:
            return
        counts = Counter(kind for _, kind in new)
        event = Skipped(
            batch=hashlib.sha256(json.dumps(new).encode()).hexdigest(),
            total=len(new),
            reasons="、".join(
                f"{label} {counts[k]} 条" for k, label in LABELS.items() if counts[k]
            ),
            examples="、".join(f"#{r}" for r, _ in new[:5])
            + (" 等" if len(new) > 5 else ""),
        )
        self.ctx.bus.publish(event)
        # The SDK schedules delivery asynchronously and has no receipt. Its
        # once+dedup_key protects the inbox if the process dies before kv.set.
        seen.update({str(r): now for r, _ in new})
        await self.ctx.kv.set("recent", seen)
