# 且慢原帖时间线

在本机按发布时间从新到旧阅读「ETF拯救世界」的主帖。正文保留原有分段，点击配图可查看原尺寸。月份归档和正文搜索可以一起使用，每篇都能回到且慢原帖。

## 打开阅读页

在仓库根目录运行以下命令，随后打开终端显示的阅读地址。阅读服务使用 Python 3 标准库。已有档案时，断网也可以查看正文和配图。

```bash
python3 gui/qieman_reader/reader.py serve
```

默认地址为 [本机阅读页](http://127.0.0.1:8765/)。按 `Ctrl+C` 可以停止服务。首次使用空库时，先运行下方的更新命令。

## 手动更新

```bash
python3 gui/qieman_reader/reader.py update
```

命令先核对且慢账号 `793413` 的「帖子」栏。已有档案时，从最新已存帖的发布日期向前复查七天，并检查此后发布的所有主帖。是否需要重读正文以作者的编辑时间为准。首次收集会向前查三个日历年，遇到作者列表末尾就停止。

如果有新增或修订，命令会在 Chrome 打开本机导入页。点击页内的且慢列表链接，在已登录的且慢页面全选并复制，回到本机导入页粘贴，点击「导入本页」。有多页时，页面会给出下一页链接。终端会报告新增、更新和已存配图的数量。已有内容均为最新时，命令核对完便退出。

```mermaid
flowchart LR
    A["且慢帖子编号与修订时间"] --> B["手动运行 update"]
    B -->|"有新增或修订"| C["已登录的 Chrome"]
    C -->|"可查看的原帖正文"| D[("本机 SQLite")]
    B -->|"补齐原帖配图"| D
    D --> E["本地 HTML 时间线"]
    D -->|"手动授权导入"| F["Home Server 文章收藏"]
```

| 操作 | 命令或位置 |
|---|---|
| 核对近三年全部帖子的编号和修订时间 | `python3 gui/qieman_reader/reader.py update --full` |
| 在已打开的 Chrome 使用导入页 | `python3 gui/qieman_reader/reader.py update --no-open`，打开终端给出的一次性本机地址 |
| 更换阅读端口 | `python3 gui/qieman_reader/reader.py serve --port 8766` |
| macOS 默认数据库 | `~/Library/Application Support/QiemanReader/posts.sqlite3` |
| Linux 默认数据库 | `~/.local/share/QiemanReader/posts.sqlite3` |
| 指定数据库 | 在 `serve` 或 `update` 前加 `--db "/完整路径/posts.sqlite3"` |

## 手动导入 Home Server

在 Home Server 完成博客迁移后，先在「应用凭证」给自己的采集应用授予 `blogs:import`，再由管理员将 `qieman / 793413` 绑定到该应用和专用的外部作者身份。上传的帖子署原作者的名，可见范围由你的账号管理。日常阅读仍可直接使用本机 SQLite。

### 准备应用凭证

本工具直接调用 Home Server 仓库提供的 Python 客户端。请使用与服务端对应版本的 `script/home_server_api.py`。以下命令中的目录和地址应换成自己的值。

```bash
export PYTHONPATH="/path/to/home_server/script"
export CQ_HOME_SERVER_BASE_URL="https://home.example.org"
export BLOG_CREDENTIALS="$HOME/.config/cq-home-server/blog-import.json"
chmod 600 "$BLOG_CREDENTIALS"
```

凭证文件使用应用管理页下载的 JSON，包含 `access_key` 和 `secret_key`。也可直接设置客户端支持的环境变量 `CQ_HOME_SERVER_ACCESS_KEY`、`CQ_HOME_SERVER_SECRET_KEY` 并省略 `--credentials-file`。客户端通过 HTTPS、AK/SK 换取短期 Bearer。自建 CA 可加 `--ca-file /path/to/ca.pem`。

### 先试传一篇，再回填其余原帖

在本机阅读页选一篇带图原帖，点开原文，从地址里的 `postId` 取编号，替换下面的 `98167`。在 `life_tools` 工作目录运行。

```bash
python3 gui/qieman_reader/reader.py update --target home-server --post-id 98167 --visibility owner --credentials-file "$BLOG_CREDENTIALS"
```

第一次在线运行会核对最新主帖，并从本人公开资料补取真实昵称和头像。到「文章收藏」核对原帖链接、发布时间与图片顺序。用同一个编号再运行一次，服务端返回原来的文章。当目标仅供自己学习时，每次导入加上 `--visibility owner`。省略可见性参数时，新文章默认「登录用户可见」。重传会保留你已在站内设置的可见性。

确认样文后，用已收好的本机档案按时间倒序导入近三年的原帖。

```bash
python3 gui/qieman_reader/reader.py update --target home-server --archive-only --visibility owner --credentials-file "$BLOG_CREDENTIALS"
```

`--archive-only` 全程只访问 Home Server，复用本机正文、原图与已缓存的作者头像。已有档案若从未在线补过头像，可以在首轮离线导入时加 `--avatar-file /path/to/author.jpg` 指定从该作者主页保存的 JPEG 或 PNG。每篇成功后按服务地址和应用分别记录原帖版本。断线后重跑同一命令即可继续，服务端能识别已接收但本机尚未来得及记下的请求。切换应用凭证时将重新核对档案，来源绑定和原帖编号决定站内文章身份。

### 以后手动补收

```bash
python3 gui/qieman_reader/reader.py update --target home-server --visibility owner --credentials-file "$BLOG_CREDENTIALS"
```

普通更新会先沿用原来的 Chrome / SQLite 采集流程，再同步新增或修订的文章。若只有作者的名字或头像发生变化，脚本随一篇已归档的原帖刷新站内资料。想复查更早原帖的编辑，可在这条命令后加 `--full`。单独核对一篇可加 `--post-id`，会实际向服务端重传该篇。

头像按导入目标记一次回执。资料相同，后续新增的纯文字原帖直接发 JSON。若站内原帖已有更高版本，脚本会保留站内资料，并尝试同批下一篇；全部本机版本都落后时，终端会提示先更新原帖。旧档案首次使用此版本会重新确认一次头像。

## 数据范围与保存

- 归档内容为作者本人主帖的标题、正文、原帖链接、发布时间、修订时间和配图。日期按 UTC+8 显示。文章、评论和作者在评论区的回复均在此范围之外。
- 主帖按且慢帖子 ID 去重，图片按原图地址去重。正文和图片数据都在同一个 SQLite 文件里。已归档的旧帖会保留。
- 且慢分别提供列表信息和正文查看权限。本机导入页会核对作者、帖子编号、可见状态和修订时间，从浏览器交给本机的字段只涉及待更新主帖。
- 一次更新所需的正文全部收齐后再写库。配图下载失败会显示对应地址并返回非零状态，下次手动更新可以补齐缺图。
- 备份时可在停止读写后复制数据库文件，也可在运行时使用 SQLite 的 `.backup` 命令。

数据来源为[且慢作者主页](https://qieman.com/content/user-space?contentTab=1&spaceUserId=793413&tabKey=content)。
