# AutoBangumi 作品与季集复核

**第一次使用**请先读 [Linux 部署、验收与故障恢复](ab_review_deploy.md)。下文是日常操作说明。日常使用建议选择 `--auto`。这条独立的后台流程不参与订阅、投递和改名，运行失败也不会阻止原有下载。

`ab_review` 核对标记为已下载且具有受支持蜜柑详情页的发布标题，回答两个问题。模型能否从混合语言的标题里识别作品和集数？即使它和原规则意见相同，有没有其他证据说明归属可疑？

这是独立的只读工具。适用于 Linux 和 macOS，使用 Python 3.9+ 标准库。从仓库根目录运行，不进入默认安装或发布包。导出器针对 AutoBangumi 4.0.2 的 SQLite 表结构。工具不会安装插件、修改规则、投递种子、移动文件或调用 Emby。

## 不用逐条确认的运行方式

在 Linux 主机上可使用[五分钟定时任务与状态提醒](ab_review_deploy.md#monitor)，首次初始化排除已有下载。后台按需请求模型，[番剧识别跳过提醒](../plugins/autobangumi/review-notice.md)插件只读取跳过摘要和心跳。

```mermaid
flowchart LR
    A[AutoBangumi 现有下载流程] --> B[标记已下载]
    B --> C[AB 照常整理和入库]
    B -.只读抽取新增记录.-> D[核对标题、模型、蜜柑及历史归属]
    D -->|证据一致| E[报告中保存建议]
    D -->|有疑点或不可用| F[跳过本条建议]
    F -.可选.-> G[合并到 AB 通知中心]
```

`--auto` 不需要准备作品绑定表或人工集号对照。自动模式只输出两个业务动作。`suggest` 把建议写进报告，`skip` 结束本次判断并省略季集建议。收到提醒可以不操作。程序不等待回复，不自动移动文件，也无法阻止 AB 自己的误分。`state` 保留底层模型任务的诊断信息，`review` 仅说明模型没有可靠结论，不代表待办。可重试错误会按恢复策略在后台尝试，计费结果不明的任务不自动重发。

1. 蜜柑页面须由当前解析器从受支持的站点采集。将标题做 Unicode 规范化、大小写和空白处理后，按完整作品名或完整别名匹配，保留标点。少于四个字母、数字或汉字的名称、子串命中、同名多解都不给建议。显式季号可用于区分同名作品，第二季及以后缺乏季号就跳过。
2. 独立检查模型、来源、历史规则、原始标题和同批次冲突。匹配规则含非零偏移、AB 待复核标记带非零偏移建议、来源互相矛盾、合集、番外、集号不明或系统异常都会跳过。有标记但建议偏移为零或为空时，记录 `ab_signal=metadata`，仍执行其余检查。详见 [AB 关于 TMDB 更新滞后和偏移提醒的说明](https://github.com/EstrellaXD/Auto_Bangumi/issues/1072#issuecomment-6311880682)。
3. `counts.suggested` 与 `counts.skipped` 合计为样本数。自动核对只能衡量建议覆盖率，不推断真实分季的准确率。可选的 [站内提醒和增量导出](ab_review_deploy.md#auto) 无需下载器写权限。

已完成第 1 节抽样、准备好密钥时，可用下列命令处理一份新快照。只在全新的工作目录初始化一次来源缓存和报告目录。`--fetch-site` 只在有未完成任务时补采缺失的公开来源，允许 `mikanani.me` 和 `mikanime.tv`，遇到重定向不跟随。`--live` 可能产生费用。第二条报告命令只读取本地结果。

```sh
mkdir -m 700 "$work/outbox"
(set -C; printf '{}\n' > "$work/pages.json")
python3 -B -m cli.ab_review "$work/snapshot.json" --auto --live \
  --state "$work/reviews.sqlite" --outbox "$work/outbox" \
  --pages "$work/pages.json" --fetch-site mikanime.tv --daily-limit 300
python3 -B -m cli.ab_review.report "$work/snapshot.json" --auto \
  --pages "$work/pages.json" --state "$work/reviews.sqlite"
```

## 可选的独立标注评测

要量化模型与独立答案的一致性时，可在不带 `--auto` 的情况下按下文建立对照、离线评测。`review_required` 统计未提供建议的业务记录。没有确认按钮，修改对照后重新出报告即可。这个过程只用于排查或评测，不是日常自动模式的前置条件。

```mermaid
flowchart LR
    DB[AB 已下载记录] --> S[只读快照]
    S --> T[发布标题和本地作品目录]
    T --> C[最多六个匿名候选]
    C --> M[DeepSeek 判断作品和原始集号]
    M --> Q[(本地结果库)]
    S --> P[蜜柑单集页的作品编号]
    P --> R{离线核对}
    Q --> R
    H[历史规则和已核准的编号绑定] --> R
    R -->|一致| A[建议季集编号]
    R -->|缺证据或冲突| B[保留原因供复核]
```

假设发布标题是 `[Group] Northbound - 19 [1080p]`。本地规则把英文别名对应到虚构的《北海旅人》。模型选择第二季、原始集号 19。程序还要确认单集页所属作品号、核准的季号、历史规则和偏移量。若第二季从总集号 13 开始，偏移为 -12，才会建议 `S02E07`。假如蜜柑明确写第二季，而候选只有第一季，即使模型和原规则都选第一季，结果仍为 `source_season_conflict`。

同名同季的多个字幕组共用一个候选，输出保留相关规则号。模型没有权力替用户选字幕组。标题召回使用规范化的全名、别名和相邻字符对，短词命中不能确认归属。候选排序、模型选择、来源核对是三个独立步骤。候选目录有遗漏时，模型可能选到相似的旧作。上游也报告过[搜索订阅同时拉取两季](https://github.com/EstrellaXD/Auto_Bangumi/issues/1105#issuecomment-5213708296)和[标题末尾数字不能可靠确定季号](https://github.com/EstrellaXD/Auto_Bangumi/issues/1156#issuecomment-8119049859)。

## 1. 只读抽取快照

```sh
umask 077
work="$(mktemp -d)"
printf '%s\n' "$work"
docker exec -i AutoBangumi python -B - /app/data/data.db --count 100 \
  < cli/ab_review/sample.py > "$work/snapshot.json"
python3 -B -m cli.ab_review "$work/snapshot.json" --state "$work/reviews.sqlite"
```

按实际容器名、数据库路径调整。Docker 在另一台机器时，在 `docker exec` 前加 `ssh -T 主机别名` 即可。容器只需要 Python 和数据库读取权限。最后一条命令默认为预览，不创建任务库、不联网。

- 导出器在同一只读事务内取 `downloaded = 1`、有标题且详情链接为已知蜜柑格式的记录。这个标志不能证明磁盘上已有完整文件。
- 只去除标题两端空白，完全相同的标题保留最早的记录。用随机种子无放回抽样，保留没有历史规则的条目。快照包含种子、总体数、排除数、抽取记录和未删除规则。用 `--seed 42` 可在相同数据和 Python 版本上复现。长期复验直接保存快照。
- `--count` 支持 1 到 1000，不能超过去重后的总体。可改为 `--record 123` 复核单条历史记录。只用正片规则作为候选。番外、合集、多集、模糊集数请单独确认。
- 快照、私有数据库、明细和下文的映射表会透露个人观看偏好，请保存在仓库外。快照不导出订阅地址、下载目录或种子内容。

### 可选的全量冲突审计

抽样会遗漏同名记录。要找出所有可导出的同标题、重复发布和同季集多版本，单独执行下列命令。全量快照须有 1 至 100,000 条符合条件的记录和非空规则目录，可用于 `--audit-only` 或通过本机管道交给 `feed` 筛选新增记录，放进收费监听器也不会触发模型请求。

```sh
docker exec -i AutoBangumi python -B - /app/data/data.db --audit \
  < cli/ab_review/sample.py > "$work/history.json" &&
python3 -B -m cli.ab_review.report "$work/history.json" --audit-only \
  --details "$work/conflicts.json"
```

终端输出审计行数、涉及记录数和各类提示的次数。明细只保留有提示的行。`conflicts` 给出每种冲突的其他记录数及最多 20 个关联记录号。多个发布指向同一作品、季、集可能是不同字幕组、片源或修订版。程序只按历史规则和可解析集号推算，不检查真实路径或文件内容。不要据此删除文件。

## 2. 收集来源并建立独立对照

```sh
python3 -B -m cli.ab_review.evidence "$work/snapshot.json" "$work/pages.json"
```

该命令按发布标识访问公开蜜柑单集页，每次间隔至少一秒，提取作品编号和标题。只访问固定站点，不跟随跳转。可用 `--site mikanime.tv` 指定备用站点。网络或限流中断后可原样续跑。可在另一台能访问该站点的机器执行，再通过安全通道复制结果。重新核验时加 `--refresh`，先移除当前快照中对应的旧缓存，失败项保持缺失。续跑时去掉 `--refresh`。新版保存抓取时间、解析器版本和页面摘要，拒绝同一作品号的矛盾标题、多个作品号及可检测的截断响应。旧缓存可回放，`counts.unversioned_pages` 表示没有这些元数据，不能证明原网页通过了新检查。

对照 `pages.json` 和快照中的 `rules`，人工核准每个作品编号的作品、季、允许的规则号及统一的集号偏移。在看模型结果前建立 `bindings.json`。相同名称的重制版、分割放送和续作建议同时核对所用媒体库的分季。下面为虚构结构示例。

```json
{
  "28": {
    "source_title": "北海旅人 第二季",
    "rules": [7, 12],
    "title": "北海旅人",
    "season": 2,
    "offset": -12
  },
  "29": {"source_title": "另一部作品", "rules": []}
}
```

`28` 是来源作品号，`7` 和 `12` 是本地规则号。空数组表示核对过但没有合法候选，尚未核准的作品直接省略。评测时另建 `episodes.json`，按发布标识记录从原始标题独立读出的集号，例如 `{"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa":19}`。若要独立核对目标编号，值可以改为 `{"raw":19,"season":2,"episode":7}`。标题写明季号且偏移非零时，必须有与计算结果相符的目标标注。`S02E13` 这类已标季集的标题遇到非零偏移，始终保留复核。不要把模型返回值或已有历史归属直接当参照答案。

## 3. 执行模型判断

使用 [DeepSeek 官方接口](https://api-docs.deepseek.com/zh-cn/) 和 [官方搜索](https://api-docs.deepseek.com/zh-cn/guides/search/)。仅在运行模型的机器设置环境变量 `DEEPSEEK_API_KEY` 或 `DEEPSEEK_API_TOKEN`，也可在 `~/.config/life_tools/ab_review.env` 放一行 `DEEPSEEK_API_KEY=实际密钥`，文件属主为当前用户，权限设为 `0600`。进程不需要 SSH、Docker 或下载器权限。

```sh
python3 -B -m cli.ab_review "$work/snapshot.json" \
  --state "$work/reviews.sqlite" --level balanced --workers 2 --live
```

`--live` 允许计费。发给模型的内容包括公开发布标题、候选名、季号、别名及可选的搜索摘要。规则号、原分配、偏移量、发布标识和人工对照不进入提示词。程序会拦截常见凭据和链接格式，发送前仍需确认标题和别名中没有私人备注。

| 档位 | 每条记录单次尝试的调用 |
|---|---|
| `light` | 一次 `deepseek-flash`。要求搜索时转复核 |
| `balanced`（默认） | 先问 Flash。请求检索、未选择或季集解析不一致时，最多追加一次官方搜索和一次 Flash |
| `thorough` | Flash 初判，最多一次搜索，再由 `deepseek-v4-pro` 核验。两次均须明确选择且一致 |

搜索词由程序从标题生成。只保留允许站点的少量摘要，不执行网页或模型指令。返回 JSON 仅允许选候选、请求搜索或待复核。程序独立检查候选编号、季集整数、原始标题中的编号和来源证据。

SQLite 保存成功写回的尝试。缓存按策略版本、档位、规则目录、发布标识和标题区分。修改历史归属或人工对照可以离线重算。改变规则目录、档位或新建任务库可能重新计费。

单批命令只跑一轮。临时失败在 60 秒、300 秒后可再次尝试，单批需原命令重跑，监听会按到期时间扫描。每条记录一次尝试的模型与搜索总时限默认 120 秒，`--timeout` 支持 1 到 240 秒。鉴权、额度、限流或连续三条系统错误会停止当前执行。发出请求后超时或进程中断导致计费结果不明时，任务进入 `unknown`，核账后才显式重试。具体状态、退出码与单条恢复见[故障处理](ab_review_deploy.md#recovery)。

同一状态库只允许一个付费进程。`--daily-limit 300` 默认每天最多登记 300 次请求，按 UTC 零点重置。模型、搜索和复判各算一次。可同时传 `--daily-budget-fen 100 --reserve-fen 2`，按每次预留 2 分、每日最多预留 100 分的示例控制请求数。预留值由操作者依据所用模型和用量估算，实际费用以服务商账单为准。所有入口使用同一份库和相同限额，旧版调用不在新账本中。

## 4. 离线核对与修复

```sh
python3 -B -m cli.ab_review.report "$work/snapshot.json" \
  --state "$work/reviews.sqlite" --level balanced --pages "$work/pages.json" \
  --bindings "$work/bindings.json" --episodes "$work/episodes.json" \
  --details "$work/review-01.json"
```

`--level` 要和模型运行时一致。两张人工对照表和 `--details` 均可省略。没有来源数据时，可将 `{}` 保存到单独的 `pages.json`，相应记录会留待复核。明细需指定新文件名。终端仅输出汇总。退出码 0 表示没有未决任务和系统异常，仍可能需要人工复核。2 表示还有未完成项，3 表示暂停、失败或计费结果不明，1 表示输入、存储或程序错误。参数错误也会返回 2，请同时查看错误输出。

| 结果 | 如何处理 |
|---|---|
| `identity_match` | 已通过现有规则检查。仍要检查标题是否含多集、集号是否按季重置以及偏移量是否适用于本次发布 |
| `unassigned` | 历史记录未关联规则。结合其他提示核对作品、季、偏移和字幕组 |
| `source_season_conflict`、`season_conflict` | 先检查续作及连续编号。蜜柑的第二季可能被媒体库合并到第一季 |
| `needs_binding`、`no_source`、`no_eligible_rule`、`stale_source` | 补来源缓存、核准作品号或补候选目录 |
| `source_changed`、`source_conflict`、`identity_conflict`、`ab_conflict` | 检查同名作品、来源变动、错误规则或缺失别名 |
| `stale_binding`、`offset_uncertain`、`episode_conflict`、`target_episode_conflict` | 核实旧规则、季偏移和分集口径。非零季偏移、非正集号不会自动推算 |
| `model_unsure`、`model_disagreement`、`episode_uncertain` 等 | 保留记录，人工确认，必要时换档位单条重试 |

`selected` 统计模型给出选择的记录。`correct_work_season_episode` 核对作品、季及独立标注的原始集号，排除标题、来源季号或绑定本身的矛盾。历史归属缺失、偏移存疑或同集多版本仍可能计入这项指标。`outcomes` 按每条的首要原因 `reason` 计数，`findings` 统计 `issues` 的全部提示，可能重叠。只有所有检查均通过才提供 `proposed_episode`。`completed` 仅包含已得到判定或业务复核的记录。`review_required` 为其中仍需复核的条数。

同一份快照内，`title_conflict` 表示同标题对应不同发布或规则，`release_conflict` 表示同一发布有不同标题或规则，`duplicate_release` 表示发布重复，`target_conflict` 表示多条发布的历史目标季集相同。所有相关行同时取消建议。跨批次检查须对覆盖相应记录的完整快照执行全量审计。

发现误配时，先保存原任务、规则、路径和做种关系，核对来源及 Emby 实际使用的元数据。修改对照后用原快照重出报告。调整实际文件前另行核实路径占用、同集不同版本、字幕、硬链接和回滚方法。工具不会把任何判断直接转换成文件操作。

## 5. 带人工对照的评测监听模式

```sh
mkdir -p -m 700 "$work/inbox" "$work/outbox"
cp "$work/snapshot.json" "$work/inbox/batch-01.tmp"
mv "$work/inbox/batch-01.tmp" "$work/inbox/batch-01.json"
python3 -B -m cli.ab_review "$work/inbox" --state "$work/reviews.sqlite" \
  --watch --live --outbox "$work/outbox" \
  --pages "$work/pages.json" --bindings "$work/bindings.json" \
  --episodes "$work/episodes.json" --timeout 120 --daily-limit 300
```

每轮处理完等待 15 秒。每批先写临时文件，再原子改名为独立的 `.json`。将对照表与报告放在收件箱外。没有独立标注时可省略 `--episodes` 或提供空对象。付费前校验快照和指定的证据。坏文件会留在原处并记录错误，其余文件继续处理。本节示例只消费已有快照，导出和来源采集由上游负责。日常自动监听使用[自动模式的部署步骤](ab_review_deploy.md#auto)。前台按 Ctrl+C 停止。

同一输入路径对应固定的 `review-<摘要>.json`。收件仍在时，替换来源、绑定或标注会触发重算，已完成的模型判断可复用。报告含 `summary`、`details`、`revision`、`supersedes` 和生成时间。`summary.inputs` 标记版本、档位及输入摘要。结果变化时原子替换，同一位置的旧版会失效，需留档时请先备份。输入失效时写入 `invalid_input`。移出收件箱的历史批次不会自动更新，按第 4 节重新核对。

## 离线测试

```sh
python3 -B -m unittest discover -s cli/ab_review/tests -v
```

测试只使用合成标题、临时 SQLite 和模拟返回，不需要密钥或外部服务。站内插件的离线测试和安装验证见[插件手册](../plugins/autobangumi/review-notice.md#verify)。
