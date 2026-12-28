# ab_review 只读部署与故障恢复

这份手册适用于 Linux 主机上的 AutoBangumi 4.0.2 历史记录复核。日常抽样、三个模型档位、绑定示例和结果字段见[使用说明书](ab_review.md)。

**当前仅适合有人监督的小规模只读试用。** 建议先跑一条，人工检查后再做限时监听测试。监听器不会自动发现 AB 的新下载。它没有下载器写权限需求，也不会暂停或修复原下载。出现异常时，停止复核服务即可，AB 会照常运行。

| 环节 | 谁负责 | 交接物 |
|---|---|---|
| 导出 | 具有 AB 容器访问权限的运维人员，或独立上游任务 | 私有快照。只含已标记下载的记录 |
| 取证 | 可访问蜜柑的机器 | `pages.json`，从发布标识到作品号和标题 |
| 核准 | 熟悉媒体库的人员 | `bindings.json`，可另备 `episodes.json` 作对照 |
| 模型与报告 | 普通 Linux 用户，可访问 DeepSeek 官方接口 | 私有 SQLite 状态和 JSON 报告 |
| 处置 | 人工检查冲突及实际文件 | 工具不会执行命名、投递或入库操作 |

## 1. 安装和离线验收

以下示例使用 Bash、Git、GNU coreutils、tar、带 SQLite 和 SSL 的 `/usr/bin/python3`（3.9 以上）。后台模式另需 systemd 用户服务。在已检出待部署提交的仓库根目录运行。使用专用普通用户，不需要给监听器 Docker 套接字、SSH 私钥、媒体目录或 Emby 令牌。只安装源码和文档，不需要 pip。

初次获取源码时，在有仓库读取权限的操作端运行 `git clone https://github.com/mcoder2014/life_tools.git`，然后 `cd life_tools`。试用尚未合并的 PR #24 时，在新克隆中执行 `git fetch origin refs/pull/24/head && git switch --detach FETCH_HEAD`。核对 `git log -1 --oneline` 和已审核的提交一致。

**离线安装可选。** 在操作端的仓库根目录运行 `git archive --format=tar --output=ab-review.tar HEAD cli/ab_review docs/cli/ab_review.md docs/cli/ab_review_deploy.md`，用 `sha256sum ab-review.tar` 记录摘要。把此未压缩包安全传到运行用户的主目录，核对摘要后先设置 `AB_REVIEW_TAR="$HOME/ab-review.tar"`。运行主机仍需 Git 命令来读取包内的提交号，无需仓库工作区或 GitHub 凭据。只接受来自已审核提交的可信包。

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

首次安装使用新建的运行目录。升级已有服务时先看第 6 节。以下只打包已提交的代码，目标版本已存在时停止，避免覆盖。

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
    git archive "$rev" cli/ab_review docs/cli/ab_review.md docs/cli/ab_review_deploy.md |
      tar -xf - -C "$app/releases/$rev"
  fi
  cd "$app/releases/$rev"
  /usr/bin/python3 -E -s -B -m unittest discover -s cli/ab_review/tests -q
  for file in pages bindings; do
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

预期看到单元测试 `OK`，运行目录及子目录为当前用户的 `0700`，数据文件为 `0600`。如有测试失败、权限不符、陌生的既有文件或软链接，先排查。两个空 JSON 对象只允许生成缺少证据的待复核结果。后续命令都在同一个 Bash 会话执行。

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

**导出一条。** 在有权限的操作端执行下面命令，把 123 换成已标记下载且有蜜柑详情页的记录号。若导出与模型不在同一台主机，通过已授权的私有通道仅传输快照，在运行用户的 `$work/batches` 下新建批次目录。不要给监听进程增加容器权限。

```bash
batch="$(mktemp -d "$work/batches/batch.XXXXXXXX")"
record=123
docker exec -i AutoBangumi python -B - /app/data/data.db --record "$record" \
  < cli/ab_review/sample.py > "$batch/snapshot.part" &&
  /usr/bin/python3 -E -s -B -m cli.ab_review "$batch/snapshot.part" --state "$work/reviews.sqlite" &&
  mv "$batch/snapshot.part" "$batch/snapshot.json"
```

确认显示 `Sample size: 1` 及 `Dry run`。预览只检查快照版本、数量和目录非空，不能证明证据、候选或 API 可用。导出失败的 `.part` 不得投递。跨机器操作时在运行端设好 `batch` 并对收到的 `snapshot.json` 重新执行预览。对新发布持续复核时，上游每次都要明确交付新记录。反复调用 `--count` 会随机抽取历史记录，无法保证覆盖所有新增条目。

**准备本地证据。** 同一时间只运行一个来源采集进程。命令逐条更新已有缓存，若要重新核验旧条目请使用新文件。遇到网络超时或限流先保留缓存，恢复后执行同一命令。

```bash
/usr/bin/python3 -E -s -B -m cli.ab_review.evidence "$batch/snapshot.json" "$work/pages.json"
```

运行主机无法访问蜜柑时，可以在另一台可信机器上用同版本和相同快照，基于原缓存的副本采集。将更新的完整文件传回运行目录的临时文件，检查旧条目和新编号后原子替换。密钥只放在模型主机。按[绑定格式](ab_review.md)编辑 `$work/bindings.json`，核准作品、季、规则号和偏移。核不准的条目直接省略。先暂停收件，再更新这两份文件，以免混用新旧版本。

每批保留当时的来源、绑定和人工标注副本，记下核准日期、有效期及规则依据。核对是否有重复 JSON 键、冲突编号或缺页。程序不会自动证明网络响应完整、拒绝重复键或检查证据是否过期。撤销绑定后请手动标记旧报告作废，再用更新后的证据离线复算。

## 3. 单条试跑和报告验收

以下首条带 `--live` 的命令会计费。先关闭同一状态库的其他工作进程。150 秒是示例为单条批次设置的外部时限。批量运行需要另行评估总时长。

```bash
cd "$app/current"
timeout --kill-after=10s 150s /usr/bin/python3 -E -s -B -m cli.ab_review \
  "$batch/snapshot.json" --state "$work/reviews.sqlite" --level balanced --workers 1 --live
```

命令退出后独立核对。以下可重复执行，不调用模型。将本批的人工原始集号对照保存为 `$batch/episodes.json`，下列报告和隔离重试会自动使用。若没有该文件，两者都不做人工集号对照。

```bash
report_dir="$(mktemp -d "$batch/report.XXXXXXXX")"
labels=()
if [[ -f "$batch/episodes.json" ]]; then
  labels=(--episodes "$batch/episodes.json")
fi
/usr/bin/python3 -E -s -B -m cli.ab_review.report "$batch/snapshot.json" \
  --state "$work/reviews.sqlite" --level balanced --pages "$work/pages.json" \
  --bindings "$work/bindings.json" "${labels[@]}" --details "$report_dir/details.json"
```

验收先看 `counts.sample`、`counts.completed` 和 `outcomes`，再核实明细中的 `reason`。出现 `pending` 时报告退出码为 2，其他复核原因也可能返回 0。`done` 只表示处理结束。不要凭进程退出码、`selected` 或 `identity_match` 直接决定投递。

- 空绑定应当进入复核。来源明确写第二季、模型选择第一季时应当进入冲突或拒绝给建议。检查异常条目没有 `proposed_episode`。
- 用相同快照、档位和库重跑，已完成的记录会复用原结果。汇总中的调用数来自既有尝试记录，不能据此推断本次新增费用。
- 请对照原始发布、实际分季、标题中的集号口径、字幕组和目标文件。下面是已知限制，遇到同类标题请手工确认。

| 需要停下检查的情况 | 为什么需要复核 |
|---|---|
| 标题为 `北海旅人S02 [13]`，来源页未标季 | 中文与 S 紧邻时季号可能漏检。如果模型、绑定和历史规则都指向第一季，结果可能是 `S01E13` |
| `S02E13` 已是季内集号，规则偏移为 -12 | 程序会继续计算偏移并建议 `S02E01`。即使人工原始集号标注为 13，也没有校验目标集号 |
| 标题使用“第 2 期”、`【01-13】`、`EP07-EP08` 或“番外” | 一些写法会漏检，可能把双集当作第 8 集，或把番外当作正片。双模型一致也可能出错 |
| 同标题多个发布、同集不同版本、修订版 | 标题抽样会丢弃相同标题后续记录。报告没有跨记录占用检查，两个版本可能都建议同一个季集。审计时逐条核对原记录和实际路径 |
| 同一个蜜柑作品号在页面内出现两个矛盾标题 | 后读到的标题可能覆盖前者。保留原始页面证据，先核实作品和分季，再更新绑定 |
| 监听报告给出建议，人工集号与之有分歧 | 监听没有独立集号输入。请另跑带 `--episodes` 的离线核对，遇到冲突暂停采纳 |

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
ExecStart=/usr/bin/python3 -E -s -B -u -m cli.ab_review %h/.local/state/life_tools/ab_review/runtime/inbox \
    --state %h/.local/state/life_tools/ab_review/runtime/reviews.sqlite \
    --outbox %h/.local/state/life_tools/ab_review/runtime/outbox \
    --pages %h/.local/state/life_tools/ab_review/runtime/pages.json \
    --bindings %h/.local/state/life_tools/ab_review/runtime/bindings.json \
    --level balanced --workers 1 --watch --live
Restart=no
TimeoutStopSec=30

[Install]
WantedBy=default.target
UNIT
  systemd-analyze --user verify "$unit"
)
```

检查通过后启动。`Restart=no` 使鉴权失败、限流和损坏输入可被发现，避免自动重启反复消耗重试次数。需要有人监控服务状态和未处理批次。程序没有内置日预算、自动告警或全局停用开关。试用前限定收件批数、时间和费用上限，试用期间检查最后一次成功出报告的时间、未出报告的收件、缺来源占比及账户账单。超预算或报告停滞时暂停投递并停服务。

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

等下一轮扫描后检查 `$work/outbox`。输出为 `<摘要>.json`，包含 `summary` 和 `details`。按 `details[].record` 对应 AB 记录，逐项核实。监听不会读取 `episodes.json`。有人工集号时以第 3 节带标注的离线复核为准。不要根据新报告的文件数统计新下载数。确认已收到报告后，将完成的收件文件移出监听目录，保留原批次供复查。

```bash
ls -lt "$work/outbox"
```

确认运行符合预期后，用 `systemctl --user enable ab-review.service` 设置随用户管理器启动。希望退出登录后常驻时，检查上面的 `Linger=yes`。如为 `no`，由主机管理员评估是否为此用户启用 linger。仅做一次测试时可用 `systemctl --user stop ab-review.service` 停止。

<a id="recovery"></a>
## 5. 超时、错分与中断恢复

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
                     db.execute("SELECT report FROM jobs WHERE state='done'"))
    errors.pop(None, None)
    print("Terminal prediction errors", dict(errors))
finally:
    db.close()
PY
```

需先运行过实际批次才会有 SQLite 文件。以上统计针对整个状态库，业务冲突仍需查看具体报告。任务首次被领取才写入库，未入库的收件文件也要核对。必要时保留批次和日志后停服务排查。排查坏输入时用 `/usr/bin/python3 -B -m json.tool "$batch/snapshot.json" /dev/null` 检查语法。将确认异常的收件文件移出后，再启动其他批次。

| 现象 | 当前行为 | 恢复操作 |
|---|---|---|
| 网络超时、HTTP 408/5xx、输出空或截断 | 每次 HTTPS 连接配置 24 秒 I/O 超时。一次判断可能有两次模型调用和一次搜索。没有整条任务硬时限 | 单批命令首次失败后等 60 秒，第二次再等 300 秒，用同一快照、档位和库重跑。正常监听会在到期后的扫描重试 |
| 请求久不结束 | 300 秒租期只控制何时可重新领取，不会中止旧请求。当前扫描可能一直等它 | 先确认无进展，停止旧进程，检查状态库，租期到期后再启动。单条可用第 3 节的外部时限。服务的 `TimeoutStopSec` 只控制停止过程 |
| 401/402/403/429 或密钥错误 | 单批中止，监听也会退出。双线程时另一条已开始的任务仍可能继续搜索或复判。缺密钥时可能在启动前直接退出 | 保持单线程，检查凭据、余额及限流原因，确认恢复后再启动。不要自动循环重启。前两次请求错误仍按到期时间重试 |
| 进程被杀、断电、数据库锁定 | 未写回的任务可能仍为 `running`，旧结果在新领取后无法覆盖新结果。上游收到请求但本地尚未写回时可能重复计费 | 保留原始快照和状态库，核实只剩一个实例、可用磁盘和数据库权限。等待租期后重启或重跑。不可把数据库直接删掉重建 |
| 第三次仍失败、无效 JSON 回复或模型拒答 | 第三次临时错误以及多种永久错误都会保存为 `done`。连续三次领取后都中断时，下次领取会记录 `abandoned_repeatedly`。原样重跑不会再请求该项 | 先修复根因，再按下方方法隔离重试单条。模型拒答先人工判断候选是否齐全 |
| 无效快照、文件权限不符、来源文件损坏 | 一条异常输入可以让整个监听进程退出。报告读取证据可能发生在模型调用之后 | 停服务，在私有目录中逐份预览快照和检查 JSON、属主、模式。把确认异常的文件移到 `hold`，根因修复后原子重新投递，再启动服务 |
| 来源不可用、标注变更、结果冲突 | 缓存不会主动刷新。已处理的快照不会因证据变更而自动重算 | 修复来源或核准的映射后运行第 3 节离线报告。无证据时继续待复核。涉及误归档时先记录原规则、文件、字幕和做种关系，另行审批恢复 |
| 任务结束但没有报告 | 还有待重试项时整个批次暂不出报告。缺少 `--outbox` 也仅保存预测 | 对照批次执行 `report` 查看 `pending` 和已完成项，检查报告路径、文件权限和日志 |

**隔离重试单条。** 仅在确认原任务已终结且确有必要后操作，可能重新计费。替换下方的记录号，使用原快照，单独保存此次重试及报告。不会改写原库的终态。若规则已变，应重新导出该记录并核准新映射。

```bash
(
  set -euo pipefail
  cd "$app/current"
  retry_dir="$(mktemp -d "$batch/retry.XXXXXXXX")"
  printf 'retry %s\n' "$retry_dir"
  /usr/bin/python3 -B - "$batch/snapshot.json" "$record" "$retry_dir/one.json" <<'PY'
from pathlib import Path
import json, sys
data = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
data["sample"] = [r for r in data["sample"] if r["record"] == int(sys.argv[2])]
if len(data["sample"]) != 1:
    raise SystemExit("Expected exactly one record")
with Path(sys.argv[3]).open("x", encoding="utf8") as out:
    json.dump(data, out, ensure_ascii=False)
PY
  timeout --kill-after=10s 150s /usr/bin/python3 -E -s -B -m cli.ab_review \
    "$retry_dir/one.json" --state "$retry_dir/retry.sqlite" --level balanced --live
  labels=()
  if [[ -f "$batch/episodes.json" ]]; then
    labels=(--episodes "$batch/episodes.json")
  fi
  /usr/bin/python3 -E -s -B -m cli.ab_review.report "$retry_dir/one.json" \
    --state "$retry_dir/retry.sqlite" --pages "$work/pages.json" \
    --bindings "$work/bindings.json" "${labels[@]}" --details "$retry_dir/result.json"
)
```

如果隔离重试再次出现暂时错误，用打印的目录和同一 `retry.sqlite` 继续，切勿每次都新建重试库。人工决定采纳哪份报告，监听器不会自动读取隔离库。

## 6. 升级、回滚和停用

1. 先暂停投递并停止监听。确认没有其他单批进程写入，等进行中的请求结束，妥善保管备份。下面的复制操作要求服务已停止。
2. 在新的已审核提交上重新执行第 1 节的版本安装和测试。已有 `current` 会保留原版本。检查新旧缓存兼容性和计费范围，使用隔离批次试跑。更改规则目录或模型档位可能使整批重新计费。
3. 确认后切换版本，检查服务日志和一条已知记录。服务单元若有改动，同步更新并执行 `systemd-analyze --user verify "$unit"` 和 `systemctl --user daemon-reload`。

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

回退前保留故障时的新批次和状态。若需恢复旧状态，先把已停用的 `runtime` 移到单独的新目录保全，确认工作路径不存在后再用 `cp -a "$backup/runtime" "$work"` 恢复。需要恢复旧单元时从备份复制并重新加载。逐一核对备份后的新增记录，避免漏跑或重复扣费。确认版本、权限和收件箱后执行 `systemctl --user start ab-review.service`。

长期停用时运行 `systemctl --user disable --now ab-review.service`，停止外部投递，妥善保存或按需清理私有批次和报告。确认凭据没有其他使用者后再撤销。此服务不改写 AB 或媒体文件，无须为停用复核而还原媒体库。

## 接管下载前仍需完成的工作

这里提供的部署方案到只读复核为止。以下能力尚未实现，开启 `--watch` 也不会生效。

1. 在自动建规前和实际投递前接入同一个持久任务。相同发布和目标只能成功投递一次。异常时保留任务，默认阻止投递并通知人工处理。
2. 将监听与离线核对统一到同一条证据链。区分连续编号和季内编号，验证目标集号，对多集、矛盾来源、未知分季保留复核。
3. 给整条任务设置硬时限，遇到限流停止后续调用。隔离坏输入，支持单条重放和失败告警。重启后核实原任务再补投。
4. 写入前核对下载器任务归属、目标占用、字幕和硬链接，验证原子防覆盖与回滚。用新的独立样本加入故障测试，验收通过后再考虑切换。
