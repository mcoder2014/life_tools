#!/usr/bin/env bash
# 在已安装 SDK、上游 backend 依赖和 pytest 的隔离环境内运行。
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
export PYTHONDONTWRITEBYTECODE=1
export TMPDIR="$work"
export PYTHONPATH="$root:${PYTHONPATH:-}"
cd "$work"
mkdir ab-rule-cleanup
# SDK 会打入源目录下的大多数文件，只交付明确列出的插件源码。
cp "$root"/ab-rule-cleanup/{plugin.toml,cleanup.py,conflicts.py,evidence.py,ledger.py} ab-rule-cleanup/
ab-plugin validate ab-rule-cleanup
ab-plugin pack ab-rule-cleanup
python -m pytest -q -p no:cacheprovider --asyncio-mode=auto "$root/tests"
mkdir -p "$root/dist"
cp dist/ab-rule-cleanup-*.zip "$root/dist/"
