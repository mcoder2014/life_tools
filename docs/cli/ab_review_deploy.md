# ab_review 只读部署与故障恢复

这份手册适用于 Linux 主机上的 AutoBangumi 4.0.2 历史记录复核。日常抽样、三个模型档位、绑定示例和结果字段见[使用说明书](ab_review.md)。

**无人值守使用[第 7 节](#auto)的自动模式。** 完成第 1 节安装及第 2 节凭据配置后即可跳到第 7 节。不需要逐条确认。下方第 2 至 4 节的带标注流程适用于独立评测。两种模式都不控制下载和文件，停用复核后 AB 会照常运行。

| 环节 | 谁负责 | 交接物 |
|---|---|---|
| 导出 | 具有 AB 容器访问权限的运维人员，或独立上游任务 | 私有快照。只含已标记下载的记录 |
| 取证 | 可访问蜜柑的机器 | `pages.json`，从发布标识到作品号和标题 |
| 人工评测专用 | 熟悉媒体库的人员 | `bindings.json`，可另备 `episodes.json` 作对照 |
| 模型与报告 | 普通 Linux 用户，可访问 DeepSeek 官方接口 | 私有 SQLite 状态和 JSON 报告 |
| 自动模式 | 保存建议或跳过，可选站内提醒 | 工具不会执行命名、投递或入库操作 |

## 1. 安装和离线验收

以下示例使用 Bash、Git、GNU coreutils、tar、带 SQLite 和 SSL 的 `/usr/bin/python3`（3.9 以上）。下文的定时任务和常驻服务另需 systemd 用户管理器。在已检出待部署提交的仓库根目录运行。使用专用普通用户，不需要给监听器 Docker 套接字、SSH 私钥、媒体目录或 Emby 令牌。只安装源码和文档，不需要 pip。

初次获取源码时，在有仓库读取权限的操作端运行 `git clone https://github.com/mcoder2014/life_tools.git`，然后 `cd life_tools`。默认分支为 `master`。核对 `git log -1 --oneline` 和已审核的提交一致。

**可选的离线安装包。** 在操作端的仓库根目录打包核对命令、提醒插件、离线测试和说明，记录摘要。

```bash
git archive --format=tar --output=ab-review.tar HEAD \
  cli/ab_review docs/cli/ab_review.md docs/cli/ab_review_deploy.md \
  plugins/autobangumi/ab-review-notice plugins/autobangumi/tests/test_notice.py \
  docs/plugins/autobangumi/review-notice.md &&
  sha256sum ab-review.tar
```

把此未压缩包安全传到运行用户的主目录，核对摘要后先设置 `AB_REVIEW_TAR="$HOME/ab-review.tar"`。运行主机仍需 Git 命令来读取包内的提交号，无需仓库工作区或 GitHub 凭据。只接受来自已审核提交的可信包。

下面的命令在仓库根目录执行。离线安装可在任意目录执行。记下 `rev` 以便回滚。打开新终端时，恢复安装方式和变量，再用 `cd "$app/current"` 进入已安装版本。检查既有批次还需恢复 `batch` 和 `record` 变量。

```bash
umask 077
app="$HOME/.local/share/life_tools/ab_review"
work="$HOME/.local/state/life_tools/ab_review/runtime"
keyfile="$HOME/.config/life_tools/ab_review.env"
unit="$HOME/.config/systemd/user/ab-review.service"
archive="${AB_REVIEW_TAR:-}"
if [[ -n "$archive" ]]; then
  rev="$(git get-tar-commit-id < "$archive")"
else
  rev="$(git rev-parse --verify HEAD)"
fi
printf 'release %s\n' "$rev"
```

首次安装使用新建的运行目录。升级独立监听器时先看第 6 节，升级单机定时任务时先看[单机备份与回退](#monitor-rollback)。以下只打包已提交的代码，目标版本已存在时停止，避免覆盖。

```bash
(
  set -euo pipefail
  test -n "$rev"
  /usr/bin/python3 -B -c 'import sqlite3, ssl, sys; assert sys.version_info >= (3, 9)'
  mkdir -p "$app/releases" "$work"/{batches,inbox,outbox,hold} "$(dirname "$keyfile")"
  mkdir "$app/releases/$rev"
  if [[ -n "$archive" ]]; then
    tar -xf "$archive" -C "$app/releases/$rev"
  else
    git archive "$rev" \
      cli/ab_review docs/cli/ab_review.md docs/cli/ab_review_deploy.md \
      plugins/autobangumi/ab-review-notice plugins/autobangumi/tests/test_notice.py \
      docs/plugins/autobangumi/review-notice.md |
      tar -xf - -C "$app/releases/$rev"
  fi
  cd "$app/releases/$rev"
  /usr/bin/python3 -E -s -B -m unittest discover -s cli/ab_review/tests -q
  /usr/bin/python3 -E -s -B -m unittest discover -s plugins/autobangumi/tests -p test_notice.py -q
  for file in pages bindings episodes; do
    if [[ ! -e "$work/$file.json" ]]; then
      (set -C; printf '{}\n' > "$work/$file.json")
    fi
  done
  if [[ ! -e "$app/current" ]]; then
    ln -sT "$app/releases/$rev" "$app/current"
  fi
  stat -c '%a %U %n' "$work" "$work/inbox" "$work/outbox" "$work"/*.json
)
```

预期看到核对工具和站内提醒两组单元测试均为 `OK`，运行目录及子目录为当前用户的 `0700`，数据文件为 `0600`。如有测试失败、权限不符、陌生的既有文件或软链接，先排查。三个空 JSON 对象用于初始化来源、规则绑定与人工季集对照。带标注评测中，来源或绑定缺失的记录会保留复核。自动模式只需要来源缓存。后续命令都在同一个 Bash 会话执行。

## 2. 准备凭据和一条样本

已有专用密钥文件时直接复用，勿传整份个人环境配置。下例用隐藏输入创建文件，拒绝覆盖既有文件。环境变量 `DEEPSEEK_API_KEY` 和 `DEEPSEEK_API_TOKEN` 的优先级高于配置文件，示例统一使用文件。

```bash
unset DEEPSEEK_API_KEY DEEPSEEK_API_TOKEN
cd "$app/current"
if [[ ! -e "$keyfile" ]]; then
  /usr/bin/python3 -B - "$keyfile" <<'PY'
from getpass import getpass
from pathlib import Path
import re, sys
value = getpass("DeepSeek API key: ").strip()
if not re.fullmatch(r"[\w.-]+", value):
    raise SystemExit("Invalid key format")
with Path(sys.argv[1]).open("x", encoding="utf8") as stream:
    stream.write("DEEPSEEK_API_KEY=" + value + "\n")
PY
fi
stat -c '%a %U %n' "$keyfile"
/usr/bin/python3 -E -s -B -c 'from cli.ab_review.sources import key; key(); print("Key file readable")'
```

只检查可读性和格式。确认文件权限为 `0600`。密钥轮换后重启服务。检查公开标题和别名，剔除私人备注。程序的模式过滤无法保证识别全部隐私信息。

**以下为可选的标注评测流程。** 日常无人值守请转到[自动模式](#auto)。

**导出一条。** 在有权限的操作端执行下面命令，把 123 换成已标记下载且有蜜柑详情页的记录号。若导出与模型不在同一台主机，通过已授权的私有通道仅传输快照，在运行用户的 `$work/batches` 下新建批次目录。不要给监听进程增加容器权限。

```bash
batch="$(mktemp -d "$work/batches/batch.XXXXXXXX")"
record=123
docker exec -i AutoBangumi python -B - /app/data/data.db --record "$record" \
  < cli/ab_review/sample.py > "$batch/snapshot.part" &&
  /usr/bin/python3 -E -s -B -m cli.ab_review "$batch/snapshot.part" --state "$work/reviews.sqlite" &&
  mv "$batch/snapshot.part" "$batch/snapshot.json"
```

确认显示 `Sample size: 1` 及 `Dry run`。预览检查快照结构、字段类型、记录和规则主键等，不能证明候选或 API 可用。导出失败的 `.part` 不得投递。跨机器操作时在运行端设好 `batch` 并对收到的 `snapshot.json` 重新执行预览。对新发布持续复核时，上游每次都要明确交付新记录。反复调用 `--count` 会随机抽取历史记录，无法保证覆盖所有新增条目。

**准备本地证据。** 同一时间只运行一个来源采集进程。命令逐条更新已有缓存，重新核验旧条目时先备份再加 `--refresh`，会先撤销本批对应的缓存。遇到失败请检查日志，恢复后去掉 `--refresh` 续跑。

```bash
/usr/bin/python3 -E -s -B -m cli.ab_review.evidence "$batch/snapshot.json" "$work/pages.json"
```

运行主机无法访问蜜柑时，可以在另一台可信机器上用同版本和相同快照，基于原缓存的副本采集。将更新的完整文件传回运行目录的临时文件，检查旧条目和新编号后原子替换。密钥只放在模型主机。按[绑定格式](ab_review.md)编辑 `$work/bindings.json`，核准作品、季、规则号和偏移。核不准的条目直接省略。将独立的集号对照保存到 `$work/episodes.json`，暂时没有标注时保留 `{}`。停监听后再同步替换这三份文件，以免混用新旧版本。

每批保留当时的来源、绑定和人工标注副本，记下核准日期、有效期及规则依据。工具拒绝重复 JSON 键，检查声明的响应长度及作品号、标题冲突。旧缓存中没有解析版本的来源可以回放，但不能追溯核验原页面，建议重新采集。证据有效期仍需人工判断。已移出收件目录的批次需用新证据重新生成报告。

## 3. 单条试跑和报告验收

以下首条带 `--live` 的命令会计费。先关闭同一状态库的其他工作进程。示例中单条尝试的全部模型和搜索请求共用 120 秒时限，150 秒为本次单条命令额外设置的外部时限，批量运行需要另行评估总时长。

```bash
cd "$app/current"
timeout --kill-after=10s 150s /usr/bin/python3 -E -s -B -m cli.ab_review \
  "$batch/snapshot.json" --state "$work/reviews.sqlite" --level balanced --workers 1 \
  --outbox "$work/outbox" --pages "$work/pages.json" --bindings "$work/bindings.json" \
  --episodes "$work/episodes.json" --timeout 120 --daily-limit 300 --live
```

命令退出后独立核对。下面命令与监听共用相同的对照文件，可以反复执行，不调用模型。若有人工集号，核对报告中 `counts.episode_labels` 是否符合预期。

```bash
report_dir="$(mktemp -d "$batch/report.XXXXXXXX")"
/usr/bin/python3 -E -s -B -m cli.ab_review.report "$batch/snapshot.json" \
  --state "$work/reviews.sqlite" --level balanced --pages "$work/pages.json" \
  --bindings "$work/bindings.json" --episodes "$work/episodes.json" --details "$report_dir/details.json"
```

验收先看 `counts.sample`、`counts.completed`、`counts.system_failures` 和 `outcomes`，再核实明细中的 `state`、首要原因 `reason` 和完整的 `issues`。个别非必填计数为零时可省略。退出码 2 表示仍有未完成项或命令行参数错误，3 表示暂停、失败或结果未知。退出码 0 也可能有业务复核。`done` 只表示模型任务成功返回选择，最终建议取决于独立核对。

- 复用相同快照、档位和状态库，已完成的判断不重新调用。报告里的调用统计包含历史尝试与被阻止的请求意图，按第 5 节核对单独的请求账本和服务商账单。
- 任一冲突或证据不足时都应没有 `proposed_episode`。以下为合成数据的预期结果，可用第 1 节的离线测试复验。

| 验收场景 | 预期结果 |
|---|---|
| 标题 `北海旅人S02 [13]` 或“第 2 期”，其他证据指向第一季 | 识别标题中的季号并保留冲突 |
| `S02E13` 已带季内集号，规则偏移为 -12 | 标记 `offset_uncertain`，不建议 `S02E01`。季号加裸数字的连续编号需另核准原始和目标编号 |
| `【01-13】`、`EP07-EP08` 或“番外” | 即使两个模型判断相同也不建议正片集号 |
| 同批次内出现同集多版本或相同发布冲突 | 涉及记录均保留复核。跨批次用[全量审计](ab_review.md)查关联记录，另核对文件和做种关系 |
| 同一个蜜柑作品号在页面内出现两个矛盾标题 | 拒绝矛盾页面。从备份检查原来源，核实后重新采集 |
| 监听中替换人工标注或撤销绑定 | 下一轮重算，原有建议失效，与相同输入的离线报告一致 |

## 4. 可选的 systemd 用户服务

单条通过验收后再考虑启用。只运行一个实例。监听进程每轮处理完后等待 15 秒，按文件名顺序扫描。来源采集及规则核准仍由上游完成。打开监听意味着今后进入收件箱的所有有效任务均可触发付费请求。

先确认 `systemctl --user` 可用，`inbox` 中没有意外任务。以下示例创建用户级单元，首次安装拒绝覆盖同名单元。服务使用独立私有密钥文件，不接受用户管理器中继承的同名环境变量。

```bash
mkdir -p "$(dirname "$unit")"
(
  set -eC
  cat > "$unit" <<'UNIT'
[Unit]
Description=Read-only AutoBangumi release reviews

[Service]
Type=exec
WorkingDirectory=%h/.local/share/life_tools/ab_review/current
UMask=0077
NoNewPrivileges=yes
UnsetEnvironment=DEEPSEEK_API_KEY DEEPSEEK_API_TOKEN
ExecStartPre=/usr/bin/python3 -E -s -B -m json.tool %h/.local/state/life_tools/ab_review/runtime/pages.json /dev/null
ExecStartPre=/usr/bin/python3 -E -s -B -m json.tool %h/.local/state/life_tools/ab_review/runtime/bindings.json /dev/null
ExecStartPre=/usr/bin/python3 -E -s -B -m json.tool %h/.local/state/life_tools/ab_review/runtime/episodes.json /dev/null
ExecStart=/usr/bin/python3 -E -s -B -u -m cli.ab_review %h/.local/state/life_tools/ab_review/runtime/inbox \
    --state %h/.local/state/life_tools/ab_review/runtime/reviews.sqlite \
    --outbox %h/.local/state/life_tools/ab_review/runtime/outbox \
    --pages %h/.local/state/life_tools/ab_review/runtime/pages.json \
    --bindings %h/.local/state/life_tools/ab_review/runtime/bindings.json \
    --episodes %h/.local/state/life_tools/ab_review/runtime/episodes.json \
    --level balanced --workers 1 --timeout 120 --daily-limit 300 --watch --live
Restart=no
TimeoutStopSec=30

[Install]
WantedBy=default.target
UNIT
  systemd-analyze --user verify "$unit"
)
```

检查通过再启动。`Restart=no` 避免限流、鉴权失败和连续错误后循环重启。示例每天按 UTC 零点重置 300 次请求的上限，每次搜索和复判也单独登记。如需限制预留费用，按[说明书](ab_review.md)同时设置 `--daily-budget-fen` 和 `--reserve-fen`，手动命令和服务沿用同一配置。上限按状态库统计，无法约束其他程序或精确预测账单。请监视停服、`Input held`、`Output held`、长时间无报告、异常任务和实际费用。告警由外部监控负责。异常时暂停投递并停服务。

```bash
systemctl --user daemon-reload
systemctl --user start ab-review.service
systemctl --user is-active ab-review.service
journalctl --user -u ab-review.service -n 30 --no-pager
loginctl show-user "$(id -u)" -p Linger
```

**投递测试。** 复用第 3 节已完成的批次，不切换档位或目录。下面的硬链接要求同一文件系统，目标存在时会拒绝重复投递。只对不可变快照这样操作。以后每批使用新目录和新文件名。

```bash
ln "$batch/snapshot.json" "$work/inbox/$(basename "$batch").json"
```

等下一轮扫描后检查 `$work/outbox`。每个输入路径有一个 `review-<摘要>.json`，单条试跑路径和收件箱路径各有一份。按 `details[].record` 对应 AB 记录，比较 `summary.inputs`、`revision` 和 `supersedes`。相同内容不重复出报告，有变化时原子替换。备份旧报告后再撤销证据。需继续跟踪证据变化时保留收件，完成后移出收件目录并保留原批次。移出的报告只代表当时的核对结果。

```bash
ls -lt "$work/outbox"
```

确认运行符合预期后，用 `systemctl --user enable ab-review.service` 设置随用户管理器启动。希望退出登录后常驻时，检查上面的 `Linger=yes`。如为 `no`，由主机管理员评估是否为此用户启用 linger。仅做一次测试时可用 `systemctl --user stop ab-review.service` 停止。

<a id="recovery"></a>
## 5. 超时、错分与中断恢复

以下命令针对第 4 节的独立监听器和标注评测。单机定时任务使用 `ab-review-monitor.service` 和 `~/.local/state/life_tools/ab_review/monitor/`。查账时将数据库路径换成该目录下的 `reviews.sqlite`。切勿把本节带人工绑定和每日 300 次限额的重试命令直接用于自动定时任务。

```bash
systemctl --user status ab-review.service --no-pager
journalctl --user -u ab-review.service --since '1 hour ago' --no-pager
/usr/bin/python3 -B - "$work/reviews.sqlite" <<'PY'
import json, sqlite3, sys
from collections import Counter
from pathlib import Path
db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
try:
    for row in db.execute("""
        SELECT state, attempt, count(*), datetime(min(nullif(due,0)), 'unixepoch')
        FROM jobs GROUP BY state, attempt ORDER BY state, attempt
    """):
        print("state, attempt, count, earliest due UTC", row)
    errors = Counter(json.loads(row[0]).get("error") for row in
                     db.execute("""SELECT report FROM jobs WHERE report IS NOT NULL
                                   AND state IN ('failed','unknown','paused','review','retry')"""))
    errors.pop(None, None)
    print("Review and failure reasons", dict(errors))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone():
        for row in db.execute("""
            SELECT status, count(*), sum(reserved) FROM calls
            WHERE ts >= CAST(strftime('%s','now','start of day') AS INTEGER)
            GROUP BY status
        """):
            print("Today UTC, status, calls, reserved fen", row)
finally:
    db.close()
PY
```

实际批次开始后才有 SQLite 文件。`jobs` 反映模型队列，业务冲突看报告。`calls` 在网络请求之前登记，`started` 可能是中断，也可能仍在执行。记录的预留金额只帮助估算。先核对密钥使用方、时间和服务商账单，不能依据本地行数断定已扣款。

| 现象 | 当前行为 | 恢复操作 |
|---|---|---|
| 连接建立前失败、HTTP 408/5xx、空回复或部分格式错误 | `retry` 最多自动重试两次，间隔 60 秒、300 秒。连续三项系统错误会停止当次执行 | 单批等到期后原命令重跑。监听仍在时会重试，到第三次仍失败则记为 `failed`。部分失败也可能发生计费 |
| 已发送后连接丢失、模型和搜索用完总时限 | 每次 HTTPS I/O 超时 24 秒，默认一次尝试有 120 秒外部调用总时限，子进程超时会被终止。结果不明记为 `unknown` | 原样重跑不会再发该条。核账和检查原因后才考虑显式单条重试 |
| 401/402/403/429、凭据异常或本地预算耗尽 | 暂停新请求、后续搜索和复判，进程退出。已开始的请求可能完成。日限额暂停至次日 UTC 零点 | 排查限流、余额、权限与账单。修复后等待到期再重启，已失败的按下方重试。缺少密钥可能在启动前退出 |
| 断电、写入失败或进程被杀 | 单实例锁随进程退出而释放。`running` 租期 300 秒，到期后重新领取时，有预登记的任务转 `unknown`，未登记的任务可恢复，反复中断会转 `failed` | 保存现场，确认无旧进程、检查权限和剩余空间。等租期后用原库运行，核对 `calls` 与 `attempts`。不要直接删除状态库 |
| `review`、`failed`、`unknown` | 分别为需业务判断、系统失败、结果不明。后两者不计入 `completed` | 业务问题先修来源或对照并离线重算。模型拒答需核对候选。失败任务按需显式重排 |
| 收件文件损坏、对照表无效、输出路径被占 | 付款前校验。异常输入保留原文件，记录摘要并尽量撤回原建议。其他合法输入继续处理。共享对照损坏会影响所有相关批次 | 暂停投递，核实属主、模式和 JSON。坏输入单独移到 `hold`，输出冲突先核实原文件归属。修好后原子替换。不可使用旧建议 |
| 证据失效、错分或暂未完成 | 快照仍在收件目录时，替换证据会触发重算。带 `--outbox` 的报告保留未完成项 | 将历史批次按第 3 节重算。实际误归档先保存原路径、规则、字幕及做种关系，另行恢复。程序没有写入权限要求 |

**在原库显式重试一条。** 先停止监听并确认故障已解除。选择原快照中的 AB 记录号，保持原档位和原状态库。下列命令可能再次计费，只允许重排 `failed`、`unknown` 或 `paused`，保留原尝试与预留记录。相同发布和标题共享模型任务。整批报告仍会展示其他未决项，退出码可能是 2 或 3。

```bash
cd "$app/current"
timeout --kill-after=10s 150s /usr/bin/python3 -E -s -B -m cli.ab_review \
  "$batch/snapshot.json" --state "$work/reviews.sqlite" --level balanced --workers 1 \
  --outbox "$work/outbox" --pages "$work/pages.json" --bindings "$work/bindings.json" \
  --episodes "$work/episodes.json" --timeout 120 --daily-limit 300 \
  --retry-record "$record" --live
```

随后执行第 3 节离线报告。若该项再次进入 `retry`，不要反复重排。可等待到期后用原批次正常重跑，此时批内其他未完成项也可能继续。规则目录改变时先核准新的快照与计费范围。

## 6. 独立监听器的升级、回滚和停用

1. 先暂停投递并停止监听。确认没有其他单批进程写入，等进行中的请求结束，妥善保管备份。下面的复制操作要求服务已停止。
2. 从旧版升级前，先把旧命名的报告移出活动报告目录归档。首次用新版付费命令打开旧库会迁移队列并新增调用账本，保留历史预测，旧 `running` 保守转为 `unknown`。确认第 1 节已创建 `episodes.json`，合并旧的分批标注并核实冲突。旧页面另行刷新。
3. 在新的已审核提交上重新执行第 1 节的版本安装和测试。已有 `current` 会保留原版本。检查新旧缓存兼容性和计费范围，使用隔离批次试跑。更改规则目录或模型档位可能使整批重新计费。
4. 确认后切换版本，检查服务日志和一条已知记录。服务单元若有改动，同步更新并执行 `systemd-analyze --user verify "$unit"` 和 `systemctl --user daemon-reload`。

```bash
backup="$(mktemp -d "$app/backup.XXXXXXXX")" && (
  set -euo pipefail
  if [[ -f "$unit" ]]; then
    systemctl --user stop ab-review.service
    cp -p "$unit" "$backup/ab-review.service"
  fi
  readlink -e "$app/current" > "$backup/release"
  cp -a "$work" "$backup/runtime"
  printf 'backup %s\n' "$backup"
)
```

只有看到最后的 `backup` 路径并确认备份完整后才能继续。备份失败时保留原目录，修复故障后重新备份。没有安装用户单元时跳过所有服务管理步骤。按第 1 节安装新版本、确认 `rev` 指向新提交后再执行切换。回退时把第一行替换成 `target="$(cat "$backup/release")"`，服务需先停止。

```bash
target="$app/releases/$rev"
(
  set -euo pipefail
  test -f "$target/cli/ab_review/__main__.py"
  ln -sT "$target" "$app/current.next"
  mv -Tf "$app/current.next" "$app/current"
)
```

回退前保留故障时的新批次和状态。跨版本回滚时先恢复匹配的状态备份，避免用旧程序打开迁移后的库。先把已停用的 `runtime` 移到单独的新目录保全，确认工作路径不存在后再用 `cp -a "$backup/runtime" "$work"` 恢复。需要恢复旧单元时从备份复制并重新加载。逐一核对备份后的新增记录，避免漏跑或重复扣费。确认版本、权限和收件箱后执行 `systemctl --user start ab-review.service`。

长期停用时运行 `systemctl --user disable --now ab-review.service`，停止外部投递，妥善保存或按需清理私有批次和报告。确认凭据没有其他使用者后再撤销。此服务不改写 AB 或媒体文件，无须为停用复核而还原媒体库。

<a id="auto"></a>
## 7. 自动跳过、增量导出和可选通知

日常使用只需要第 1 节安装、准备专用密钥和本节配置。Linux 本机可读 AB 数据库时优先选择下方的[单个定时任务](#monitor)，无需另外常驻监听或另设导出脚本。后面的独立导出与监听是另一种部署方式，两者选一种，避免重复计费。`--auto` 不读人工绑定、集号文件。先在独立私有目录做小批量验收。正式运行时用一次基线初始化排除全部旧记录，防止上线当天把全部历史送给模型。全程不调用下载、移库或改规则接口。

<a id="monitor"></a>
### 推荐方式，Linux 本机单个定时任务

[定时器](../../cli/ab_review/systemd/ab-review-monitor.timer)在[后台任务](../../cli/ab_review/systemd/ab-review-monitor.service)结束约 5 分钟后再次触发。首次调度是用户管理器启动后约 1 分钟，超过该时间才启用时可能立即触发。使用带 SQLite 只读权限的普通用户，服务不需要 Docker 套接字、管理员权限、下载器凭据或 AB 密码。新建专用状态目录，和先前的抽样、审计及监听目录隔离。不要把状态目录、报告、密钥放进 AB 的配置目录。

检查以下前提后再执行命令。

- 第 1 节已创建 `$app/current`，第 2 节已准备单独的密钥文件。启用站内提醒前，请先阅读[宿主授权说明](#notice-plugin)，用同版本镜像和隔离的模拟数据演练，检查 AB 健康状态及外部通知开关，备份配置、版本和数据库。
- 服务用户能用 SQLite `mode=ro` 打开本地 AB 数据库，能读取相邻的 WAL 和共享内存文件。不要给服务授予数据库写权限，不要以 `immutable=1` 忽略正在使用的 WAL。
- 初始化及每轮扫描都要求有非空规则目录和 1 至 100,000 条符合条件的记录。只核对标记已下载、标题非空且详情页为受支持蜜柑地址的记录。空库或没有符合条件的记录时扫描会报错，不能在空库上初始化。
- 事先建立独立的提醒目录，必须位于 `monitor/` 状态目录树之外。输出只有记录号、固定类别及心跳，不含明细。服务与容器账号不同时，以服务用户为目录属主，组设为 AB 进程在宿主机对应的 GID，目录设为 `2750`。服务仅在文件实际继承指定组时写入 `0640` 摘要。没有组共享需求时可直接用 `0700` 和 `0600`，并在启用前删除初始化命令中的 `--notice-gid 1000`、已安装服务单元中的 `--notice-gid ${AB_NOTICE_GID}` 及配置文件中的 `AB_NOTICE_GID`。完整报告始终为 `0600`。
- 只需要本地核对时，仍保留私有的 `--notice-dir` 用于心跳和摘要，无需挂载或启用插件。需要站内提醒时，建议把提醒目录只读挂入容器的 `/app/config/plugin-data/ab-review-notice/incoming`。已有配置卷时也可以在卷内单独建立此目录，AB 进程通过组权限读取。检查容器重启时不会强制更改目录属主。不得把插件代码目录当作提醒目录。

下例为跨账号共享。在 `~/.config/life_tools/ab-review-monitor.conf` 写入下列四个非机密配置，文件权限 `0600`。路径和组号为示例，须按实际挂载与容器身份替换。不要在此处添加 API 密钥。

```ini
AB_DATABASE=/srv/ab/data/data.db
AB_NOTICE_DIR=/srv/ab/config/plugin-data/ab-review-notice/incoming
AB_NOTICE_GID=1000
AB_EPISODE_SITE=mikanime.tv
```

首次安装时，使用与上述配置相同的实际值。初始化不联网、不计费、不发送通知，二次初始化拒绝覆盖旧游标。预先确认用户管理器可用，按需配置退出登录后运行。先建立基线并安装单元。

```bash
(
  set -euo pipefail
  umask 077
  cd "$app/current"
  runtime="$HOME/.local/state/life_tools/ab_review/monitor"
  units="$HOME/.config/systemd/user"
  mkdir -p "$units"
  /usr/bin/python3 -E -s -B -m cli.ab_review.monitor \
    --database /srv/ab/data/data.db --runtime "$runtime" --init \
    --notice-dir /srv/ab/config/plugin-data/ab-review-notice/incoming \
    --notice-gid 1000 --fetch-site mikanime.tv
  for kind in service timer; do
    name="ab-review-monitor.$kind"
    test ! -e "$units/$name"
    install -m 600 "cli/ab_review/systemd/$name" "$units/$name"
  done
)
```

确认初始化成功后，检查已安装的 `~/.config/systemd/user/ab-review-monitor.service`。同账号且使用私有提醒目录时，移除 `--notice-gid ${AB_NOTICE_GID}`，保留同一行的 `--notice-dir ${AB_NOTICE_DIR}` 和行尾的反斜杠。下面的命令会启动带 `--live` 的服务，新增记录可能产生费用。

```bash
(
  set -euo pipefail
  units="$HOME/.config/systemd/user"
  systemd-analyze --user verify "$units/ab-review-monitor.service" "$units/ab-review-monitor.timer"
  systemctl --user daemon-reload
  systemctl --user enable --now ab-review-monitor.timer
  systemctl --user start ab-review-monitor.service
  systemctl --user list-timers ab-review-monitor.timer
)
```

每轮固定一个只读快照。只处理新增记录，使用 `balanced`、单线程、每条模型与搜索合计 120 秒、每日最多 120 次预登记请求。系统单次运行总上限 20 分钟。模型任务全部结束、报告生成且无需提醒或摘要写入成功时，批次进入 `archive`。尚有待重试任务的批次留在 `inbox`。通知写入失败，保留输入文件，后续重用模型结果。计费不明时没有自动重发。鉴权或连续故障触发 30 分钟暂停，定时器继续采集和更新状态，日限额仍以 UTC 日为准。

后台更新 `health.json`。插件首次读到健康心跳时向通知中心发送连接提醒，出现暂停、故障或心跳超过 30 分钟时合并提醒一次，恢复后发一次连接消息。未使用本定时任务的旧版收件目录从未有心跳时不提醒断线。AB 容器或插件本身停机时无法主动报告故障。

**验收。** 用 `systemctl --user show ab-review-monitor.service -p Result -p ExecMainStatus` 核对退出码，再检查下一次调度、心跳文件中的 `time` 和 `state`、AB 健康状态及通知中心。退出码为 0 时也可能处于 `paused` 或某批次发生错误。正常时心跳为 `ok`，首次建立基线不提交存量。服务在两轮之间显示 inactive 属于正常情况。

<a id="monitor-rollback"></a>
**单机备份与回退。** 先用 `systemctl --user stop ab-review-monitor.timer` 暂停调度，等当前任务完成。紧急停用时执行 `systemctl --user disable --now ab-review-monitor.timer` 和 `systemctl --user stop ab-review-monitor.service`。中断付费请求后按第 5 节核账。

- 确认没有进程写入后，备份整个 `~/.local/state/life_tools/ab_review/monitor/`（含游标、收件、归档、报告、来源缓存和任务库）、`ab-review-monitor.conf`、服务与定时器单元，以及 `readlink -e "$app/current"` 的结果。第 6 节的 `runtime` 备份只涵盖独立监听器。
- 更新时按第 1 节安装并测试新版本，按第 6 节的符号链接切换步骤选择目标版本，核对单元、组号和目录。回退时切回备份记录的代码和对应单元，保留当前游标及计费记录，先检查兼容性和备份后新增的批次。不要重新执行 `--init` 或用旧库覆盖实时数据。
- 用 `systemd-analyze --user verify` 校验两个单元后执行 `systemctl --user daemon-reload`，再执行 `systemctl --user enable --now ab-review-monitor.timer` 并复核心跳。撤回站内提醒时[单独停用该插件](../plugins/autobangumi/review-notice.md#停用)，保留其他插件的配置和档案。

<a id="watch"></a>
### 从同一台主机导出新增记录

下面在 AB 所在主机执行。运行导出任务的用户须有可用的容器读取权限。示例假设该操作端能直接执行 `docker exec`，且运行 `feed` 的用户是私有工作目录属主。如果必须分权，由授权的导出端负责管道左侧，右侧使用复核工具的普通用户。不要把 Docker 套接字挂入监听进程。全量历史只经本机管道在内存中处理。

```bash
cd "$app/current"
umask 077
mkdir -p "$work/notices"
ab_review_export_new() (
  set -euo pipefail
  docker exec -i AutoBangumi python -B - /app/data/data.db --audit \
    < cli/ab_review/sample.py |
    /usr/bin/python3 -E -s -B -m cli.ab_review.feed \
      --cursor "$work/seen.json" --inbox "$work/inbox" "$@"
)
ab_review_export_new --init
```

首次预期 `Baseline ready 0`。`seen.json` 保存记录号和发布标识组合的摘要，不含标题和订阅链接。再次初始化会拒绝覆盖。后续可把上面的函数定义和下方命令保存到同一个 Bash 脚本，按第 1 节恢复 `app`、`work` 和工作目录。用现有定时器每 10 分钟执行一次。定时脚本不含 `--init`。

```bash
ab_review_export_new
```

每轮只导出新增且符合条件的记录，每批最多 100 条。较小记录号晚些时候才标记为已下载也能被发现。同一记录已处理后只改变标题或规则不会重新投递。清理旧记录不会让保留项重新计费。同一记录号后来对应全新的发布标识时，视作新任务。AB 内删除记录不会同步删除本工具的私有报告和历史快照。收件成功才推进游标。数据库重建、目录迁移或导出范围大幅变化前先停定时器，备份并核实游标，防止把旧记录当新增。报告和收件目录请按自己的保留期归档。

### 启用后台监听

`pages.json` 初始值为 `{}`，第 1 节已创建。若曾使用旧版无来源域名的缓存，请先备份再按说明书刷新，或使用新的空缓存。示例选择蜜柑备用站点。缺少页面、网络问题、模型不确定或原生偏移冲突时不自动采用推算的季集。

```bash
cd "$app/current"
/usr/bin/python3 -E -s -B -u -m cli.ab_review "$work/inbox" \
  --state "$work/reviews.sqlite" --outbox "$work/outbox" \
  --auto --pages "$work/pages.json" --fetch-site mikanime.tv \
  --notice-dir "$work/notices" \
  --level balanced --workers 1 --timeout 120 --daily-limit 300 --watch --live
```

常驻时复用第 4 节用户单元，删除对 `bindings.json`、`episodes.json` 的两行 `ExecStartPre`，将 `ExecStart` 中的 `--bindings` 和 `--episodes` 两行替换成以下内容，保留 `--pages` 和最后一行运行参数。先停掉前台命令，检查单元再启动。如果不需要站内通知，省略 `--notice-dir` 即可。

```ini
    --auto --fetch-site mikanime.tv \
    --notice-dir %h/.local/state/life_tools/ab_review/runtime/notices \
```

每条只有给建议或跳过两种结果。收到提醒无需处理。第 5 节的系统错误退出码和限流停机策略仍生效，复核服务停机不会影响 AB。运维层面仍需监控进程、输入和费用。重启前检查限流、账户、权限等故障。提前退出、没有生成报告的进程故障无法保证生成站内消息。

<a id="notice-plugin"></a>
### 可选的 AB 通知中心插件

[番剧识别跳过提醒的安装、验收和停用](../plugins/autobangumi/review-notice.md)涵盖宿主授权、目录映射、消息内容和去重。插件源码位于 [plugins/autobangumi/ab-review-notice/](../../plugins/autobangumi/ab-review-notice/)，可使用同版本 ZIP 或第 1 节归档中的两个源码文件安装。

只向 AB 共享摘要目录。单机定时任务使用 `AB_NOTICE_DIR`，独立监听器示例使用 `$work/notices`。**停用插件后，单机定时任务仍须保留可写的 `--notice-dir`**，独立监听器可省略此参数。允许未签名插件是宿主全局设置，已有其他本地或 pip 插件运行时不要直接关闭。

内置 `offset_review` 和这个插件的提醒相互独立。AB 自带的提示可能只是连载集数暂时超过 TMDB 记录。程序不替用户应用偏移，不清除原有标记。[AB 4.0.2 的通知路由](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/api/notification.py) 支持读取、已读、删除和测试推送，未提供创建任意站内消息的接口。
