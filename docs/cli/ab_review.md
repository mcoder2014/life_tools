# AutoBangumi 作品与季集复核

**第一次使用**请先读 [Linux 部署、验收与故障恢复](ab_review_deploy.md)。下文是日常操作说明。所有结果仅供人工复核，当前版本没有接入下载前的订阅处理流程。

`ab_review` 用已下载的种子标题做回放，回答两个问题。模型能否从混合语言的标题里识别作品和集数？即使它和原规则意见相同，有没有其他证据说明归属可疑？

这是独立的只读工具。适用于 Linux 和 macOS，使用 Python 3.9+ 标准库。从仓库根目录运行，不进入默认安装或发布包。导出器针对 AutoBangumi 4.0.2 的 SQLite 表结构。工具不会安装插件、修改规则、投递种子、移动文件或调用 Emby。

## 一条记录怎样处理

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

同名同季的多个字幕组共用一个候选，输出保留相关规则号。模型没有权力替用户选字幕组。标题召回使用规范化的全名、别名和相邻字符对，短词命中不能确认归属。候选排序、模型选择、来源核对是三个独立步骤。候选目录有遗漏时，模型可能选到相似的旧作。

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

## 2. 收集来源并建立独立对照

```sh
python3 -B -m cli.ab_review.evidence "$work/snapshot.json" "$work/pages.json"
```

该命令按发布标识访问公开蜜柑单集页，每次间隔至少一秒，提取作品编号和标题。只访问固定站点，不跟随跳转。网络或限流中断后可原样续跑。可在另一台能访问该站点的机器执行，再通过安全通道复制结果。要更新已有证据，使用新文件名。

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

`28` 是来源作品号，`7` 和 `12` 是本地规则号。空数组表示核对过但没有合法候选，尚未核准的作品直接省略。评测时另建 `episodes.json`，按发布标识记录从原始标题独立读出的集号，例如 `{"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa":19}`。不要把模型返回值或已有历史归属直接当参照答案。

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

单批命令只跑一轮。网络超时等可重试错误会在 60 秒、300 秒后分别允许再次执行，普通单批需手工重跑。监听器会在后续扫描重试，但遇到鉴权、余额或限流错误会退出。第三次仍失败会以错误原因结束，原样重跑会复用失败结果。恢复步骤见[故障处理](ab_review_deploy.md#recovery)。

## 4. 离线核对与修复

```sh
python3 -B -m cli.ab_review.report "$work/snapshot.json" \
  --state "$work/reviews.sqlite" --level balanced --pages "$work/pages.json" \
  --bindings "$work/bindings.json" --episodes "$work/episodes.json" \
  --details "$work/review-01.json"
```

`--level` 要和模型运行时一致。两张人工对照表和 `--details` 均可省略。没有来源数据时，可将 `{}` 保存到单独的 `pages.json`，相应记录会留待复核。明细需指定新文件名。终端仅输出汇总，`pending` 表示尚未完成，退出码为 2。

| 结果 | 如何处理 |
|---|---|
| `identity_match` | 已通过现有规则检查。仍要检查标题是否含多集、集号是否按季重置以及偏移量是否适用于本次发布 |
| `unassigned` | 历史记录未关联规则。程序只检查到候选与绑定的规则号有交集，还须核对作品、季、偏移和字幕组 |
| `source_season_conflict`、`season_conflict` | 先检查续作及连续编号。蜜柑的第二季可能被媒体库合并到第一季 |
| `needs_binding`、`no_source`、`no_eligible_rule` | 补来源缓存、核准作品号或补候选目录 |
| `source_changed`、`source_conflict`、`identity_conflict`、`ab_conflict` | 检查同名作品、来源变动、错误规则或缺失别名 |
| `stale_binding`、`offset_uncertain`、`episode_conflict` | 核实旧规则、季偏移和分集口径。非零季偏移、非正集号不会自动推算 |
| `model_unsure`、`model_disagreement`、`episode_uncertain` 等 | 保留记录，人工确认，必要时换档位单条重试 |

`selected` 表示模型给出选择。`correct_work_season_episode` 只比较模型选择与人工作品、季和原始集号对照。即使程序另外发现季号冲突，此计数也可能增加。`outcomes` 还考虑历史归属，每条记录只返回一个原因，可能存在其他未显示的冲突。没有人工集号标注时，程序仍会校对标题里的数字，但无法报告独立集号准确率。

发现误配时，先保存原任务、规则、路径和做种关系，核对来源及 Emby 实际使用的元数据。修改对照后用原快照重出报告。调整实际文件前另行核实路径占用、同集不同版本、字幕、硬链接和回滚方法。工具不会把任何判断直接转换成文件操作。

## 5. 可选的本地监听模式

```sh
mkdir -m 700 "$work/inbox" "$work/outbox"
cp "$work/snapshot.json" "$work/inbox/batch-01.tmp"
mv "$work/inbox/batch-01.tmp" "$work/inbox/batch-01.json"
python3 -B -m cli.ab_review "$work/inbox" --state "$work/reviews.sqlite" \
  --watch --live --outbox "$work/outbox" \
  --pages "$work/pages.json" --bindings "$work/bindings.json"
```

每轮扫描结束后等待 15 秒，无新任务时不联网。每份快照使用独立文件名，先写临时文件再原子改名为 `.json`，不要把映射表或明细放进收件目录。输出为私有 JSON，包含 `summary` 和 `details`。输出文件名取决于整份快照和明细，重新导出时随机种子改变可能多出一份报告。监听不读取 `episodes.json`，要使用人工集号对照、更新来源或重新核对，按第 4 步操作。监听期间传入的新任务可能持续产生费用，前台按 Ctrl+C 停止。

监听模式只消费已有快照。上游仍需按需导出新记录并更新来源缓存。正式接入前还需分别验证建规前、投递前两处决策，以及目标文件占用和任务归属。

## 离线测试

```sh
python3 -B -m unittest discover -s cli/ab_review/tests -v
```

测试只使用合成标题、临时 SQLite 和模拟返回，不需要密钥或外部服务。
