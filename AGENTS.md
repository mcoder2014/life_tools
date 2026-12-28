# AGENTS.md

## 基本判断

这是一个 Go 1.18 的个人小工具仓库，不是框架项目。改动前先问三件事：

1. 这是当前工具真实存在的问题吗？
2. 有没有更简单的改法？
3. 会不会破坏已有命令、配置文件或用户数据？

不要为了抽象而抽象。小工具的正确方向是少概念、少状态、少分支。

## 仓库结构

- `cli/renameV1/`：批量重命名命令行工具，入口是 `package main`。
- `cli/check_keywords/`：敏感词检测工具，构建产物名是 `check_keywords`。
- `cli/retry_exec/`：命令失败重试和失败通知工具。
- `cli/codex_hook_notify/`：Codex lifecycle hook 飞书提醒工具。
- `cli/file_share/`：临时 HTTP 文件分享工具。
- `cli/cq_ddns_client/`：独立 Cloudflare DDNS 客户端，兼容旧 `home_client` YAML，详见 `docs/cli/cq_ddns_client.md`。
- `cli/codex_inspector/`：本机 Codex 历史会话、活跃度和记忆内容只读查看工具，当前是实验 CLI，不进默认安装清单。
- `cli/ab_review/` 提供 AutoBangumi 只读核对命令和用户定时任务。离线测试用 `python3 -B -m unittest discover -s cli/ab_review/tests`。修改提醒格式时同时检查站内插件和 [部署手册](docs/cli/ab_review_deploy.md)。
- `cli/video_subtitle/`：单视频自动生成中文字幕工具，详细说明见 `docs/cli/video_subtitle.md`。
- `emby_plugins/video_subtitle/`：Emby Server 插件，后端调用 `video_subtitle` 生成字幕，详细说明见 `docs/plugins/emby_video_subtitle.md`。
- `plugins/alfred_remote_upload/`：Alfred 5 Workflow，将剪贴板中的图片或 Finder 单文件上传到 SSH 主机，详细说明见 `docs/plugins/alfred_remote_upload.md`。
- [AutoBangumi 插件](plugins/autobangumi/README.md)统一放在 `plugins/autobangumi/<插件 ID>/`，手册在 `docs/plugins/autobangumi/`。修改后按说明在隔离的 4.0.2 宿主环境运行 `plugins/autobangumi/verify.sh`，测试只用临时数据。ZIP 由 Python 工作流上传，独立于 Go 构建和 tag 发布。
- `plugins/dia_tabs/`：Dia MV3 扩展、Python Native Messaging 桥接和 Alfred Workflow，独立构建/安装，说明见 `docs/plugins/dia_tabs.md`；修改时运行 Node/Python 测试、shell/plist 校验及 `plugins/dia_tabs/build.sh`，不进入 Go 构建，CI/3 个 tag 资产由 `.github/workflows/dia-tabs.yml` 管理。
- `plugins/unlanzi_d200x/command_executor/`：Ulanzi D200X 命令执行器，源码、测试和构建入口均在该目录，文档索引见 `plugins/unlanzi_d200x/docs/README.md`。
- `gui/interview_timer/`：macOS 面试悬浮计时 GUI 应用，说明见 `docs/gui/interview_timer.md`。
- `skills/qieman-sync/` 提供 Chrome 采集且慢主帖并上传 Home Server 的脚本与 skill。入口见 `SKILL.md`，回归使用 `python3 -m unittest discover -s skills/qieman-sync/scripts`。
- `docs/cli/`：CLI 工具文档。
- `docs/plugins/`：插件程序文档。
- `docs/gui/`：GUI 程序文档。
- `sample/life_tools/`：示例配置文件。
- `cli/renameV1/testData/`：`renameV1` 的测试数据，包含媒体文件、nfo、bif 等样例。
- `output/`：构建产物目录，不要把它当源码维护。

没有 `Makefile`、`justfile` 或 `Taskfile.yml`。优先遵循 README 和现有脚本。

## 构建与测试

优先使用仓库已有构建入口：

```bash
./build.sh
```

该脚本会构建：

- `./output/renameV1` from `./cli/renameV1/...`
- `./output/check_keywords` from `./cli/check_keywords/...`
- `./output/retry_exec` from `./cli/retry_exec/...`
- `./output/codex_hook_notify` from `./cli/codex_hook_notify/...`
- `./output/file_share` from `./cli/file_share/...`
- `./output/cq_ddns_client` from `./cli/cq_ddns_client/...`

测试优先使用：

```bash
go test ./...
```

也可以按包缩小范围：

```bash
go test ./cli/renameV1
go test ./cli/check_keywords
```

涉及代码、配置、依赖或构建脚本的改动，交付前必须跑相应测试或构建。纯文档改动不需要假装跑 Go 测试，但要检查 diff。

macOS App 不走根目录 `build.sh`。修改 `gui/interview_timer` 时在该目录下验证：

```bash
swift test
swift build --product InterviewTimerApp
./scripts/build_app.sh
```

Alfred Workflow 也不走根目录 `build.sh`。修改 `plugins/alfred_remote_upload` 时运行：

```bash
plugins/alfred_remote_upload/tests/run.sh
plugins/alfred_remote_upload/tests/clipboard_integration.sh
plugins/alfred_remote_upload/build.sh
plutil -lint plugins/alfred_remote_upload/workflow/info.plist
```

Ulanzi D200X Command Executor 也不走根目录 `build.sh`。修改该插件时在 `plugins/unlanzi_d200x/command_executor` 目录运行：

```bash
npm ci
npm test
bash -n build.sh
./build.sh
```

## Ulanzi D200X 插件规则

- `command_executor` 只支持 macOS 和 D200X 普通按键，不要把 Windows、Encoder 或交互式终端行为混入当前实现。
- `com.ulanzi.commandexecutor.ulanziPlugin/libs/` 和 `plugin/vendor/ulanzi-api/` 是固定版本的官方 SDK 快照，不得直接修改；插件行为应在自有源码中实现。
- 修改源码、配置、依赖或构建脚本时，同步核对 `plugins/unlanzi_d200x/docs/`，确保范围、命令和限制与实现一致。
- 自动化验证不能代替实机验证。涉及 Studio 协议、配置持久化、按键反馈或并发执行时，必须在 Ulanzi Studio 和实体 D200X 上验证并记录环境与结果。
- 官方 SDK 的诊断日志可能记录完整 WebSocket payload，其中可能包含命令和环境变量值；只允许在受控本机调试，文档、截图和提交内容不得泄露真实密钥或敏感配置。

## Go 代码规则

- 保持 Go 1.18 兼容，不随手升级语言版本。
- 跟随现有风格：简单 `package main` 工具、标准库优先、必要时使用已有依赖。
- 日志沿用 `github.com/sirupsen/logrus`。
- JSON 沿用 `github.com/json-iterator/go`。
- 测试断言沿用 `github.com/stretchr/testify/require`。
- 不为小工具引入新框架、新配置系统或复杂依赖。
- 不吞掉 `.Error` 或返回值错误；现在已有代码有粗糙处，新增代码不要继续扩大问题。

## `cq_ddns_client` 规则

- 默认配置 `/etc/life_tools/cq_ddns_client.json`；保留 `-conf` 别名和 `.yaml/.yml` 读取兼容。
- 不得记录 Cloudflare Token、完整配置或 SDK HTTP 调试报文。
- Go 测试只使用 loopback HTTP 服务；真实 DNS 验证先运行 `-dry-run`，不把真实 Token 写进仓库。
- DNS 记录必须按域名和类型匹配，更新时保留 TTL、Proxied；创建时沿用 TTL 300、Proxied false。
- 修改工具时同步检查安装脚本、构建脚本、release workflow、示例配置、systemd unit 和 CLI 文档。

## `renameV1` 规则

`renameV1` 会实际修改文件名。默认把它当高风险工具处理。

- `-rename` 会调用 `os.Rename` 执行真实重命名。
- 默认不要使用 `-skip_double_check`，除非测试环境可回滚。
- 修改重命名逻辑前，优先用 `cli/renameV1/testData/` 或临时副本验证。
- 不要直接在真实 NAS、媒体库、下载目录上试新逻辑。
- 配置文件结构以 `ConfigRenameApp`、`ConfigRename`、`RenamePolicy` 为准。
- `fileNames` 里的 `skip` 是占位语义，用来跳过集数，不是普通文件名。
- 当前实现使用临时 UUID 文件名做两阶段重命名，避免目标名互相覆盖；改动时不能破坏这个保护。

## `check_keywords` 规则

`cli/check_keywords` 目录构建出的命令叫 `check_keywords`。

- 程序从 `stdin` 读取内容。
- `PrepareContents` 只保留以 `+` 开头的行，适配 `git diff` 新增内容检查。
- 默认配置路径是 `/etc/life_tools/check_keywords.json`。
- 示例配置在 `sample/life_tools/check_keywords.json`。
- git hook 示例在 `cli/check_keywords/git-hooks/pre-commit`。

不要把真实公司域名、内部仓库、密钥或敏感词写进仓库。示例只能保留假数据或公开无害字符串。

## `video_subtitle` 规则

`video_subtitle` 是 Python 工具，不走 Go 构建入口。完整使用方式、缓存结构和排障流程见 `docs/cli/video_subtitle.md`。

- 真实配置默认在 `/etc/life_tools/video_subtitle.json`，示例配置在 `sample/life_tools/video_subtitle.json`。
- 不要把 TOS、ASR、LLM、TMDB 的真实 key、token、预签名 URL 写入仓库或日志。
- 修改 ASR、split、translation、缓存、CLI 参数时，同步更新 `docs/cli/video_subtitle.md` 和 README 中的简要入口。
- 涉及 LLM 输出结构时，必须保留本地 JSON 校验和失败响应落盘，不能只信 prompt。
- 修改 split 逻辑时，优先用已有 `utterances.json` 或离线 fake LLM 测试，不要直接从真实视频重新烧 ASR。
- 交付前至少运行：`PYTHONDONTWRITEBYTECODE=1 python3 -m unittest cli/video_subtitle/video_subtitle_test.py`。
- 如果改了 Python 文件，还要运行 `PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile cli/video_subtitle/video_subtitle.py cli/video_subtitle/video_subtitle_test.py cli/video_subtitle/lib/*.py`。


### `video_subtitle` 与 Emby 插件兼容性

`emby_plugins/video_subtitle` 不是独立工具，它运行时依赖 `video_subtitle` 的 CLI 行为。修改 `video_subtitle` 时必须同步检查插件是否受影响，尤其是这些边界：

- `/usr/local/bin/video_subtitle` 默认入口是否仍可执行。
- `--input`、`--config`、`--source-language`、`--yes`、`--force-asr`、`--force-split`、`--force-translate` 参数语义是否保持兼容。
- 输出路径是否仍默认写到视频同目录的 `.zh-CN.srt`，且不覆盖已有字幕。
- 工作目录是否仍在视频同目录 `.video_subtitle_work/`，Emby 服务用户需要读写权限。
- stderr/progress 输出变更是否会影响任务历史中的 `StdoutTail`、`StderrTail` 和排障流程。

涉及上述行为时，除 Python 测试外，还要运行：

```bash
dotnet test emby_plugins/video_subtitle/LifeTools.Emby.VideoSubtitle.sln
dotnet build emby_plugins/video_subtitle/LifeTools.Emby.VideoSubtitle.sln
```

如果改了插件构建或安装脚本，还要运行：

```bash
emby_plugins/video_subtitle/build.sh --no-test
emby_plugins/video_subtitle/install.sh --help
```

## 配置与生成物

- `go.mod` / `go.sum` 只有在确实需要依赖变更时才改。
- 不要随手运行 `go get`、`go mod tidy` 或升级依赖；需要时先说明原因和影响。
- `.gitignore` 忽略了 `output`、`bin`、SwiftPM `.build`、macOS `.app`、IDE 文件等生成物。
- `build.sh` 虽然出现在 `.gitignore`，但它是被 git 跟踪的构建入口；不要因为被 ignore 就随手改坏。

## 工作区规则

- 允许读取当前仓库和已安装工具来验证事实。
- 不要覆盖用户未提交改动。
- 改动前先看 `git status --short`。
- 只改和任务直接相关的文件。
- 不使用 `git reset --hard`、`git checkout --`、批量删除或其他破坏性命令，除非用户明确要求。


## Release Workflow 规则

`.github/workflows/release.yml` 负责 tag 发布，不是普通 CI。修改发布流程时要同时关注 Go、Python `video_subtitle` 和 Emby 插件三类产物。
`.github/workflows/swift-mac-app.yml` 负责 `gui/interview_timer` 的 Swift 单测、编译和未签名 `.app` 发布。
`.github/workflows/alfred-workflow.yml` 负责 `plugins/alfred_remote_upload` 的 macOS 离线测试、plist 校验和打包验证。
`.github/workflows/ulanzi-command-executor.yml` 负责 Ulanzi D200X 命令执行器的 macOS 测试、构建和 PR 安装包上传。

- tag 触发规则保持 `v*`，避免普通分支 push 意外创建 Release；`pull_request` 只能做 dry-run，不能创建 Release。
- Go 测试放在 `.github/workflows/go-test.yml`，PR 时必须真实运行 `go test ./...`，不能做成只提醒不阻塞的 reminder。
- Python 单元测试放在 `.github/workflows/python-test.yml`，失败只写 GitHub warning 和 summary，不能阻塞 release workflow。
- Go 二进制包包含稳定 CLI 工具：`renameV1`、`check_keywords`、`retry_exec`、`codex_hook_notify`、`file_share`、`cq_ddns_client`；`codex_inspector` 作为实验工具参与 release 二进制产物，但仍不进入根目录 `install.sh` 默认安装清单。
- `video_subtitle` 只能按源码包发布，不能宣传成免依赖二进制；它仍依赖 Python、ffmpeg、TOS、ASR 和 LLM 配置。
- Emby 插件包只放 `LifeTools.Emby.VideoSubtitle.Emby.dll` 和文档，不要把 `MediaBrowser.*`、`Emby.*` 或核心库 DLL 打进插件发布包。
- `InterviewTimer` macOS App 只在 macOS runner 上构建，tag 发布包为未签名的 `InterviewTimer.app` zip，不要把它塞进根目录 `install.sh` 或 Go 二进制发布包。
- Alfred Workflow 只依赖 macOS/JXA/OpenSSH，发布资产名为 `life_tools_alfred_remote_upload_<tag>.alfredworkflow`；用户主机配置和 MRU 状态不能进入安装包，也不要把它加入根目录 CLI 安装脚本。
- 新增 CLI、构建入口、release 产物或测试要求时，必须检查 `.github/workflows/*` 是否需要同步，避免代码合入后没有 CI 或 tag 发布产物缺失。
- 修改发布包内容时同步更新 `docs/release.md` 和 README 的发布入口。
- 发布 workflow 需要 `permissions: contents: write`，不要扩大到无关权限。

## 文档规则

- README 已经是中文，新增仓库文档优先中文。
- 说明命令时给出可复制命令。
- 设计文档或流程图优先放在 `docs/`；当前仓库没有 `docs/` 时，先确认是否需要创建。
- 修改代码后必须 review 相关文档，确认 README、`docs/`、示例配置和使用说明与实际行为一致；发现不一致时，主动同步更新文档。
- 不要把通用 agent 人格模板塞进项目文档。`AGENTS.md` 只记录这个仓库的真实约束。
