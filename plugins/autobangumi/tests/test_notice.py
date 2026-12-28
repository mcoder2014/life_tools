"""站内提醒离线测试。仅使用模拟 SDK、临时文件和内存消息。"""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_digest_groups_deduplicates_and_rejects_invalid_files(self):
        sdk = types.ModuleType("ab_sdk")
        sdk.Plugin = object
        sdk.points = types.SimpleNamespace(SCHEDULED_TASK="scheduled_task")
        sdk.provider = lambda *a, **kw: lambda f: f
        modules = {
            "ab_sdk": sdk,
            "ab_sdk.events": types.SimpleNamespace(SystemEvent=object),
            "ab_sdk.tasks": types.SimpleNamespace(ScheduledTask=Mock()),
        }
        path = (
            Path(__file__).resolve().parents[1]
            / "ab-review-notice"
            / "notice_plugin.py"
        )
        spec = importlib.util.spec_from_file_location("test_notice_plugin", path)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        values = {}

        async def get(key, default):
            return values.get(key, default)

        async def put(key, value):
            values[key] = value

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "incoming"
            folder.mkdir()
            context = types.SimpleNamespace(
                data_dir=folder.parent,
                log=Mock(),
                bus=Mock(),
                kv=types.SimpleNamespace(get=get, set=put),
            )
            for i, rows in enumerate(
                [
                    [[1, "system"], [2, "source"]],
                    [[2, "source"], [3, "history"]],
                    [[True, "system"]],
                    [[4, "arbitrary"]],
                ]
            ):
                (folder / ("skip-" + str(i) * 64 + ".json")).write_text(
                    json.dumps({"version": 1, "skipped": rows})
                )
            for _ in range(2):
                plugin = module.ReviewNoticePlugin()
                plugin.ctx = context
                await plugin.digest()
            context.bus.publish.assert_called_once()
            event = context.bus.publish.call_args.args[0]
            self.assertEqual(event.total, 3)
            self.assertIn("无需确认", event.describe()[1])
            self.assertNotIn(
                "arbitrary",
                str(event.payload() if hasattr(event, "payload") else event),
            )
            beat = folder / "health.json"
            now = int(module.time.time())
            for state, stamp, expected in (
                ("ok", now, 2),
                ("ok", now, 2),
                ("ok", now - 1801, 3),
                ("paused", now, 3),
                ("ok", now, 4),
            ):
                beat.write_text(
                    json.dumps({"version": 1, "time": stamp, "state": state})
                )
                await plugin.digest()
                self.assertEqual(context.bus.publish.call_count, expected)
            self.assertEqual(
                context.bus.publish.call_args.args[0].kind, "ab-review-notice.connected"
            )
