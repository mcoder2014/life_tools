---
name: qieman-sync
description: 用 Chrome 采集且慢「ETF拯救世界」本人主帖，将新增、修订及有序配图同步到 Home Server 文章收藏，也可从已有 SQLite 档案回填。
---

# 且慢主帖同步

用本 skill 自带的 `scripts/sync.py` 把且慢账号 `793413` 的主帖上传到用户指定的 Home Server。阅读入口是 Home Server 的「文章收藏」。在 `life_tools` 仓库中可直接调用 `$qieman-sync`。下列命令从仓库根目录运行，单独安装的 skill 可从自身目录运行 `python3 scripts/sync.py`。

## 配置一次

1. 在 Home Server「应用凭证」为采集应用授予 `blogs:import`，由管理员把来源 `qieman / 793413` 与该应用绑定。
2. 设置目标地址、Home Server 仓库的 Python SDK 目录和权限为 `0600` 的凭证文件。SDK 也能从 `CQ_HOME_SERVER_ACCESS_KEY` 和 `CQ_HOME_SERVER_SECRET_KEY` 读取凭证。自建 CA 用 `--ca-file` 指定。

```bash
export PYTHONPATH="/path/to/home_server/script"
export CQ_HOME_SERVER_BASE_URL="https://home.example.org"
export CQ_HOME_SERVER_CREDENTIALS_FILE="$HOME/.config/cq-home-server/blog-import.json"
```

3. 首次在线采集，在专用 Chrome 窗口登录且慢，打开一篇原帖确认正文可见，再退出该 Chrome 实例。用户在且慢完成登录。之后脚本在同一 Chrome 资料目录内自动翻页。macOS 支持系统安装的 Google Chrome，Linux 默认使用 `google-chrome`，其他安装位置可设置 `CHROME_BIN`。

```bash
python3 skills/qieman-sync/scripts/sync.py --login
```

## 手动同步

用户要求私人学习收藏时运行下列命令。省略 `--visibility owner` 时，新文章默认对登录用户可见。服务端保留已在站内修改过的可见性。

```bash
python3 skills/qieman-sync/scripts/sync.py --visibility owner
```

| 需求 | 使用方式 |
| --- | --- |
| 首次采集和以后补收 | 运行上面的命令。新档案和此前只收过部分帖子的旧档案，首次在线同步都会倒序核对近三个日历年。完成后从已覆盖的最新帖子向前复查七天，并收取此后的新帖。 |
| 核对较早的编辑 | 加 `--full` 扫描近三年，已确认且无变化的文章会跳过。 |
| 先试一篇 | 加 `--post-id 98167`，用原文地址里的 `postId` 替换示例编号。Chrome 找到指定帖后结束翻页，只取该帖的正文和配图。已有完整档案也可用 `--archive-only --post-id 98167` 直接试传。 |
| 已有档案回填 | 加 `--archive-only`，复用本机正文和原图。老档案若缺少作者头像，首次再加 `--avatar-file /path/to/author.jpg`。 |
| 中途断线 | 重跑原命令。每篇收到成功回执才更新该目标的进度。终端分别显示新增、更新、远端已存在和本机已确认的数量。 |

SQLite 沿用原档案路径。macOS 为 `~/Library/Application Support/QiemanReader/posts.sqlite3`，Linux 为 `~/.local/share/QiemanReader/posts.sqlite3`。用 `--db /path/to/posts.sqlite3` 可指定已有文件，登录和同步应使用同一位置。Chrome 资料存放在档案同目录的 `qieman-chrome/`。

只收录作者的可见主帖，保留原发时间、原文链接、分段和配图顺序。站点将待更新正文标为不可查看时，命令会报出原帖编号，此轮不会上传。账号过期时重新运行 `--login`，正文能在该账号的 Chrome 中阅读后再同步。凭证、正文与 Chrome 资料均保存在用户本机，上传目标仅使用已配置的 Home Server。
