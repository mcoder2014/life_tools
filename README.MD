# life_tools

个人日常使用的小工具集合，按应用类型组织源码：命令行程序放在 `cli/`，独立插件放在 `plugins/`，Emby 插件放在 `emby_plugins/`，图形界面程序放在 `gui/`。

## 界面预览

下面这些工具带有浏览器或桌面界面，截图均使用脱敏演示数据。点击截图可进入对应文档。

| Codex Inspector：总览 | Codex Inspector：会话详情 |
|---|---|
| [<img src="docs/assets/codex_inspector/overview-1440.png" alt="Codex Inspector Overview" width="520">](docs/cli/codex_inspector.md) | [<img src="docs/assets/codex_inspector/sessions-1440.png" alt="Codex Inspector Sessions" width="520">](docs/cli/codex_inspector.md) |
| 本机只读查看 Codex 会话数量、token 用量、活跃度热力图和最近 session。 | 按原生交互顺序查看 user、assistant、tool call、tool result 和 raw JSONL。 |

| file_share | Emby 字幕插件 | InterviewTimer |
|---|---|---|
| [<img src="docs/assets/file_share/overview-1440.png" alt="file_share browser UI" width="340">](docs/cli/file_share.md) | [<img src="docs/assets/emby_video_subtitle/control-page-1440.png" alt="Emby video subtitle plugin" width="340">](docs/plugins/emby_video_subtitle.md) | [<img src="docs/assets/interview_timer/panel.png" alt="InterviewTimer floating panel" width="260">](docs/gui/interview_timer.md) |
| 临时启动本机只读 HTTP 文件分享服务，支持浏览、下载和目录打包。 | 在 Emby Web 中选择媒体、配置参数并提交字幕生成任务。 | macOS 悬浮面试计时器，按模板推进多环节流程。 |

## 快速安装

支持 Linux 和 macOS。仓库根目录执行下面命令，默认安装稳定命令行工具：`renameV1`、`check_keywords`、`retry_exec`、`codex_hook_notify`、`video_subtitle`、`file_share`、`cq_ddns_client`。

```bash
./install.sh
```

只安装指定工具：

```bash
./install.sh --tool retry_exec
./install.sh --tool renameV1 --tool check_keywords
./install.sh --tools retry_exec,codex_hook_notify
./install.sh --tool file_share
./install.sh --tool cq_ddns_client
```

自定义安装目录和配置目录：

```bash
./install.sh --prefix "$HOME/.local" --config-dir "$HOME/.config/life_tools"
```

`video_subtitle` 的 Python 依赖默认不会自动安装，需要时显式开启：

```bash
./install.sh --tool video_subtitle --with-python-deps
```

完整安装说明见 [docs/install.md](docs/install.md)。

## 工具清单

| 分类 | 工具 | 源码目录 | 产物/入口 | 简述 | 详细文档 |
|---|---|---|---|---|---|
| CLI | `renameV1` | `cli/renameV1/` | `renameV1` | 按配置批量重命名媒体文件 | [docs/cli/renameV1.md](docs/cli/renameV1.md) |
| CLI | `check_keywords` | `cli/check_keywords/` | `check_keywords` | 检查 git diff 新增行中的敏感词或正则 | [docs/cli/check_keywords.md](docs/cli/check_keywords.md) |
| CLI | `retry_exec` | `cli/retry_exec/` | `retry_exec` | 给任意命令增加重试、退避和失败通知 | [docs/cli/retry_exec.md](docs/cli/retry_exec.md) |
| CLI | `codex_hook_notify` | `cli/codex_hook_notify/` | `codex_hook_notify` | 接收 Codex hook 并推送飞书提醒 | [docs/cli/codex_hook_notify.md](docs/cli/codex_hook_notify.md) |
| CLI | `file_share` | `cli/file_share/` | `file_share` | 临时启动只读 HTTP 文件分享服务 | [docs/cli/file_share.md](docs/cli/file_share.md) |
| CLI | `cq_ddns_client` | `cli/cq_ddns_client/` | `cq_ddns_client` | 独立更新 Cloudflare IPv4/IPv6 DNS，兼容旧 home_client 配置 | [docs/cli/cq_ddns_client.md](docs/cli/cq_ddns_client.md) |
| CLI | `video_subtitle` | `cli/video_subtitle/` | `video_subtitle` | 为单个视频生成简体中文字幕 | [docs/cli/video_subtitle.md](docs/cli/video_subtitle.md) |
| Experimental CLI | `codex_inspector` | `cli/codex_inspector/` | `codex_inspector` | 本机只读查看 Codex 会话、token 用量、活跃度和记忆内容 | [docs/cli/codex_inspector.md](docs/cli/codex_inspector.md) |
| Experimental CLI | `ab_review` | `cli/ab_review/` | `python3 -m cli.ab_review` | 定时只读核对 AutoBangumi 新增记录，DeepSeek 无法判断时跳过，可选站内摘要和状态提醒 | [使用说明](docs/cli/ab_review.md) · [部署与恢复](docs/cli/ab_review_deploy.md) |
| Plugin | Alfred Remote Upload | `plugins/alfred_remote_upload/` | `Remote Upload.alfredworkflow` | 将剪贴板图片或 Finder 单文件上传到 SSH 主机，并复制远端路径 | [docs/plugins/alfred_remote_upload.md](docs/plugins/alfred_remote_upload.md) |
| Plugin | AutoBangumi 站内提醒 | `plugins/autobangumi/ab-review-notice/` | `ab-review-notice-0.2.0.zip` | 汇总 `ab_review` 的跳过记录，按心跳提示连接状态，不参与下载 | [安装、验收和停用](docs/plugins/autobangumi/review-notice.md) |
| Plugin | AutoBangumi 规则清理 | `plugins/autobangumi/ab-rule-cleanup/` | `ab-rule-cleanup-0.1.2.zip` | 默认模拟，观察期默认 180 天，显式开启真删后每天最多清理一条规则 | [安装、验证和恢复](docs/plugins/autobangumi/rule-cleanup.md) |
| Plugin | Dia Tabs | `plugins/dia_tabs/` | MV3 扩展 + `Dia Tabs.alfredworkflow` | 保存原始网页标题，批量复制链接，通过 Alfred 搜索并精确激活已有标签 | [docs/plugins/dia_tabs.md](docs/plugins/dia_tabs.md) |
| Plugin | Ulanzi D200X Command Executor | `plugins/unlanzi_d200x/command_executor/` | `.ulanziPlugin` | 每个按键独立配置并执行 macOS Shell 命令 | [插件文档](plugins/unlanzi_d200x/docs/README.md) |
| Plugin | Emby 字幕插件 | `emby_plugins/video_subtitle/` | `LifeTools.Emby.VideoSubtitle.Emby.dll` | 在 Emby 后台调用 `video_subtitle` 生成字幕 | [docs/plugins/emby_video_subtitle.md](docs/plugins/emby_video_subtitle.md) |
| GUI | InterviewTimer | `gui/interview_timer/` | `InterviewTimer.app` | macOS 面试悬浮计时器 | [docs/gui/interview_timer.md](docs/gui/interview_timer.md) |
| CLI / Skill | 且慢主帖同步 | `skills/qieman-sync/` | `python3 skills/qieman-sync/scripts/sync.py` | 用 Chrome 收集 ETF拯救世界的主帖及配图，增量上传到 Home Server 文章收藏 | [登录、采集与回填](skills/qieman-sync/SKILL.md) |

## 项目结构

| 路径 | 内容 |
|---|---|
| `cli/` | 命令行工具源码。Go CLI 和 Python CLI 都放在这里。 |
| `plugins/` | 独立插件源码，包括 Alfred Workflow、Dia Tabs、Ulanzi 和 [AutoBangumi](plugins/autobangumi/README.md)。 |
| `emby_plugins/` | 插件类应用源码。当前只有 Emby 字幕插件。 |
| `gui/` | GUI 应用源码。当前只有 InterviewTimer macOS App。 |
| `skills/` | 可单独使用的技能和配套脚本，包括且慢主帖同步。 |
| `docs/cli/` | CLI 工具的设计、结构、流程和使用文档。 |
| `docs/plugins/` | 插件类应用的设计、结构、流程和部署文档。 |
| `docs/gui/` | GUI 应用的设计、结构、流程和安装文档。 |
| `sample/life_tools/` | 示例配置文件。 |
| `build.sh` | 构建 Go CLI 工具到 `output/`。 |
| `install.sh` | 安装 CLI 工具、示例配置和可选 hook。 |

`codex_inspector` 当前是实验工具，不在根目录 `install.sh` 默认稳定安装清单中。需要快速试用时使用专用安装脚本，默认安装到用户级目录 `$HOME/.local/bin`，不会写 `/usr/local`、`/etc`，也不会主动 sudo：

```bash
./cli/codex_inspector/install.sh
codex_inspector -addr 127.0.0.1:8787
```

macOS 和 Linux 都支持自定义前缀；只有显式传 `--system` 或 `--allow-sudo` 时才会尝试写系统目录：

```bash
./cli/codex_inspector/install.sh --prefix "$HOME/.local"
./cli/codex_inspector/install.sh --system
```

也可以不安装，直接单独构建：

```bash
go build -o output/codex_inspector ./cli/codex_inspector/...
./output/codex_inspector -addr 127.0.0.1:8787
```

历史 session summary 会写入本机 SQLite cache，加速重复浏览；可通过 `-cache-path` 指定位置，或用 `-no-cache` 禁用。

cache 是派生数据，不写入 `~/.codex`。服务启动时只打开已有 cache；cache 缺失时页面仍会实时解析 JSONL，Diagnostics 页面可以手动创建。已有健康 cache 会按 `-cache-workers` 后台补齐历史 session，默认 2 个 worker，`0` 表示关闭自动补齐：

```bash
codex_inspector -cache-workers 2
codex_inspector -cache-workers 0
```

Diagnostics 支持查看 cache 状态并执行 `Create cache`、`Fill missing cache`、`Backup and rebuild cache`。损坏 cache 会先重命名为 `.corrupt.<timestamp>.bak`，再新建 cache。

## 构建与验证

构建 Go CLI：

```bash
./build.sh
```

Python CLI 语法检查：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile \
  cli/video_subtitle/video_subtitle.py \
  cli/video_subtitle/video_subtitle_test.py \
  cli/video_subtitle/lib/*.py
```

AutoBangumi 的只读核对工具和站内提醒可使用 Python 3.9+ 离线测试，无需密钥。

```bash
python3 -B -m unittest discover -s cli/ab_review/tests
python3 -B -m unittest discover -s plugins/autobangumi/tests -p test_notice.py
```

AutoBangumi 4.0.2 插件的[隔离验证与打包](plugins/autobangumi/README.md#verify)使用 Python 3.14、SDK 0.6.0 和锁定的宿主依赖。安装包可从对应提交的 Python Test Reminder 工作流下载，不随根目录安装脚本或 GitHub Release 分发。

Emby 插件验证：

```bash
dotnet test emby_plugins/video_subtitle/LifeTools.Emby.VideoSubtitle.sln
dotnet build emby_plugins/video_subtitle/LifeTools.Emby.VideoSubtitle.sln
```

InterviewTimer 验证：

```bash
cd gui/interview_timer
swift test
swift build --product InterviewTimerApp
./scripts/build_app.sh
```

Alfred Remote Upload 验证与打包：

```bash
plugins/alfred_remote_upload/tests/run.sh
plugins/alfred_remote_upload/tests/clipboard_integration.sh
plugins/alfred_remote_upload/build.sh
```

Ulanzi D200X Command Executor 验证与打包：

```bash
cd plugins/unlanzi_d200x/command_executor
npm ci
npm test
./build.sh
```

具体工具的测试和排障入口见各自详细文档。

## 发布

推送 `v*` tag 会通过 GitHub Actions 构建 GitHub Release 资产，包括 Linux/macOS Go 二进制包、`video_subtitle` 源码包、Emby 插件包、Alfred Workflow 和未签名的 `InterviewTimer.app` 包。Go 二进制包包含 `codex_inspector`，但它仍是实验工具，不进入默认安装清单。发布流程见 [docs/release.md](docs/release.md)。
