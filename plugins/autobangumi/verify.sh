#!/usr/bin/env bash
# 在已安装 SDK、上游 backend 依赖和 pytest 的隔离环境内运行。
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/ab-plugins.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
export PYTHONDONTWRITEBYTECODE=1
export TMPDIR="$work"
export PYTHONPATH="$root:${PYTHONPATH:-}"
cd "$work"
mkdir ab-rule-cleanup ab-review-notice
# SDK 会打入源目录下的大多数文件，只交付明确列出的插件源码。
cp "$root"/ab-rule-cleanup/{plugin.toml,cleanup.py,conflicts.py,evidence.py,ledger.py} ab-rule-cleanup/
cp "$root"/ab-review-notice/{plugin.toml,notice_plugin.py} ab-review-notice/
for plugin in ab-review-notice ab-rule-cleanup; do
  ab-plugin validate "$plugin"
  ab-plugin pack "$plugin"
done
python -m pytest -q -p no:cacheprovider --asyncio-mode=auto "$root/tests"
mkdir -p "$root/dist"
cp dist/ab-review-notice-*.zip dist/ab-rule-cleanup-*.zip "$root/dist/"
