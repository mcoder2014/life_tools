# AutoBangumi 规则清理插件

适用于 **AutoBangumi 4.0.2、SDK 0.6.0、单个 qBittorrent 实例**。每天检查一次聚合订阅下的历史规则。默认模拟，插件只发 GET 请求并写私有观察记录。AB 鉴权时仍可能更新令牌的最后使用时间。启用真删后每天至多清理一条。作用是减少旧别名干扰，不能保证阻止串番或规则重建。

## 安装

使用 CI 的 `ab-rule-cleanup` 产物里的 `ab-rule-cleanup-0.1.2.zip`，或按下方步骤自行打包。插件未签名，在 AB 进程内执行。开启未签名插件会放宽整个实例的限制，先检查本地和 pip 插件来源。

1. 停止 AB，完整备份同一时点的 `config/` 和 `data/`，包含 SQLite 伴随文件。将两份备份放在仅管理员可读的位置，先在隔离副本演练恢复。不要让副本连接真实 RSS、下载器或媒体。
2. 在含有 AB 持久化 `config/` 的目录执行以下命令。首次安装应创建新目录。容器部署时使用映射到容器内 `/app/config` 的宿主目录。确认 AB 运行用户能读插件、能写 `config/plugin-data/`。

```bash
(
  set -eu
  test -d config
  mkdir -p config/plugins/local
  mkdir config/plugins/local/ab-rule-cleanup
  unzip ab-rule-cleanup-0.1.2.zip -d config/plugins/local/ab-rule-cleanup
)
```

3. 启动 AB，在设置中允许未签名插件，找到“长期无更新规则清理”。在“用户与访问控制”创建专用 `api` 权限令牌，填入插件表单，保持“启用真删除”关闭，保存并启用插件。确认插件状态为 active，AB 主程序已运行。使用 AB 进程内的本机监听端口，容器外的端口映射不参与。
4. 令牌具有写权限。SDK 的密码框和读接口掩码不能加密磁盘配置。保护 `config/`、`data/`、备份与后台账号。排障时只分享脱敏的状态和计数。不要上传配置、原始档案、订阅链接或完整宿主日志。

从 0.1.0 或 0.1.1 升级时先关闭真删、停机并完成上述备份。把原插件目录移出发现目录，按步骤 2 安装完整的新 ZIP。保留原 `config/plugin-data/ab-rule-cleanup/` 及配置。从 0.1.1 升级可沿用只读核对开关，首次安装默认关闭。回退时先关闭真删并停机，另做备份。仅回退到 0.1.0 时需在运行配置中移除插件的 `read_local_conflicts` 字段。切回原插件目录，保留最新档案和完整备份。

## 配置与运行

| 表单字段 | 默认值 | 含义 |
|---|---|---|
| AB API 令牌 | 空 | 无有效令牌不扫描。仅向 `127.0.0.1` 发送 Bearer，禁用环境代理和重定向 |
| AB 本机监听端口 | 7892 | 1 至 65535，直接访问 AB 的 HTTP 端口 |
| 每天执行时间 | 04:00 | AB 进程本地时间，24 小时制 HH:MM，容器需核对时区 |
| 连续未见新接收任务的天数 | 180 | 1 至 3650，累计秒数严格超过天数乘以 86400 才入选 |
| 白名单 | 空 | 按规则数字 ID 添加标签，如逐个输入 `12`、`35` 并回车。保护该 ID，移除后重新观察 |
| 满页时只读核对本机整理冲突 | 关 | `read_local_conflicts` 只在恰好 100 条时按下节核实本机数据库。此项不启用真删 |
| 信任全局空任务列表（有误删风险） | 关 | 单独确认后允许在整个 `Bangumi` 分类没有任务时累计观察期。此项不启用真删 |
| 启用真删除 | 关 | 仅打开时允许 DELETE。关闭后保留以往真删档案的去重保护 |

调度器每 30 秒检查一次，只在设定分钟内运行。重启、重复调度或修改时间不会在同一当地日期再次执行，错过不补跑。当日失败也不重试。示例：在隔离实例保持模拟，把时间设为几分钟后。首次正常检查只建基线。若每天正好间隔 24 小时，第 180 天仍在观察，第 181 天才是候选。先看几轮记录，再决定是否打开真删。模拟期的有效证据会沿用，降低天数可能让已有候选在下次检查直接进入删除流程。

使用单进程 AB 和支持文件锁的本地持久化目录。插件加载时持有排他锁，重复实例不调度。正常重载可延续观察。进程异常退出、活动计数写入失败或无法正常保存结束标记时，下次加载会让旧观察失效。修好存储后重载插件并重新观察，已归档的资源仍受去重保护。

### 接收任务的判断

- `downloaded=true` 表示 AB 投递成功或下载器已有同一资源。按接收处理，无需证明文件下载完毕、整理完毕或精确完成时间。AB 无可靠最后接收时间，不能用建档日期、文件时间或当前没有 qB 任务回填历史。
- 历史种子必须非空且全部有接收证据。已移除 qB 任务、`qb_hash` 为空的老记录可入选。规则的 RSS 链接按逗号拆开、去空段、去重，必须精确对应一个启用、健康且最近 12 小时内检查过的聚合源。检查时间以读取完快照后的时钟为准，允许检查过程中刚完成的 RSS 刷新。允许旧行缺失 `rss_id`，显式冲突则保护。缺失下载器标识只按唯一的 `default` 实例处理。
- 连续成功的每日检查比较整条规则、来源配置、全部关联种子和新匹配计数。新投递、行变化、过滤钩子看到未拦截的匹配都会重新计时。后者有意包括可能投递失败的匹配。漏日、失败、保护、间隔超出 20 至 28 小时均打断观察。两次扫描间发生且未经过钩子、也未留下记录的活动无法检测。
- 下载器必须通过实时连通检查和任务列表查询。检查 AB 可见的 `Bangumi` 分类，按标签、哈希、标题、种子名、同目录或上下级目录判断关联。仍有关联时，即使仅做种也保护。还保护下载器整理冲突、同名或同别名、共享路径、待复核、非正片、禁用、独立源、混合源、资源标识不明确等规则。归档规则仍可能匹配，可以入选。跨分类、外部下载器、目录映射别名或未记录的手工任务无法通过本接口完整识别，有这些情况时加入白名单或保持模拟。

**全局空列表默认中断观察。** 单条旧规则无任务、实例中仍有其它任务时可以正常观察。整个 `Bangumi` 分类为空时，即使连通检查成功，AB 也无法区分真正空闲与故障。[4.0.2 的 qB 适配器](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/downloader/client/qb_downloader.py#L274-L294)遇到 HTTP 503 和空对象时，[汇总接口](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/downloader/download_client.py#L598-L633)可能给出 HTTP 200 和空数组。默认在模拟和临删复查阶段停止，本轮不计入观察期。若删除后才遇到空列表，档案保留为 `pending`。

只有在可靠直连、能独立确认列表确实为空，且已验证故障能正确上报时，才考虑打开“信任全局空任务列表”。开启即接受故障伪装成空列表导致误删的风险。此项不会跳过连通性、连续观察、白名单或删后任务保留检查。来源健康度也只能依据 AB 提供的证据。RSS 站点返回 HTTP 503 时，宿主仍可能给出 `healthy` 和新鲜的 `last_checked_at`。这两个字段不能证明上游正常，订阅异常或长期缺少预期更新时请关闭真删并核对实际来源。

### 整理冲突超过一页时

[4.0.2 的整理冲突查询](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/database/rename_operation.py#L368-L375)只显示最新 100 条，没有总数和下一页。**默认满 100 条就停止本轮。** 首页没有目标规则也不能排除较早的关联冲突。不要清空冲突或放宽目录权限。

若确认 AB、插件和本机 API 属于同一个 4.0.2 进程，使用[官方 SQLite 路径](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/conf/__init__.py#L8)和[宿主 WAL 模式](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/database/engine.py#L30-L45)，可以保持模拟，在后台单独打开“满页时只读核对本机整理冲突”。不要共用插件专用令牌。下次正常扫描后按下文查询 `runs` 和 `checks`，核对已知冲突的规则受到保护、无关规则可建立基线。失败日不计入连续观察。

- 开关只在接口恰好返回 100 条时生效。插件以 AB 工作目录为准，仅对固定 `data/data.db` 开启短时只读连接，使用 `mode=ro`、`query_only` 和一致性读事务。使用现有的 WAL 和 SHM，拒绝软链接。没有自定义路径、写库、修改权限或处理冲突的操作。
- 为排除内容相似的旧备份，仅统计当前专用令牌在这次 GET 期间的[鉴权使用记录](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/application/auth.py#L51-L66)是否唯一命中。核对规则 ID 与目录，检查整理表、条数和全部冲突的更新时间降序。逐条对照接口首页的 ID、状态、类型、规则 ID、目录、新旧任务哈希及时间。仅在内存中使用这些冲突字段。即使旧 ID 已移除，也按目录和任务哈希独立保护，其它规则可继续观察。
- 0.1.2 同时识别普通冲突和[版本替换中产生的冲突](https://github.com/EstrellaXD/Auto_Bangumi/blob/4.0.2/backend/src/module/manager/revision_saga.py#L400-L413)。只接受 `state=conflict` 且 `kind` 为 `conflict` 或 `replacement` 的记录。两类都按规则 ID、保存目录、新任务和可用的旧任务哈希保护关联规则。无关规则仍可观察。未知类型即使只出现在未满页的接口响应里也会停扫。
- 读不到活动库或伴随文件、鉴权审计未更新、接口不一致、时间重复或异常、字段缺失、查询超时或同轮库文件及冲突发生变化时停止。初筛、临删、删后都核对，删后发现问题保留 `pending`。不能用打开此开关来绕过下载器、白名单或时间门槛。异地副本、其它版本、非标准目录或不支持 WAL 的环境请保持关闭。

### 真删和重播

每天从观察最久的候选中取一条，同期按 ID 从小到大。重读规则、来源、任务、整理冲突和种子历史，最后单独再取一次目标规则以识别中途编辑或 ID 复用。验证不变后持久化整份规则、来源和种子行。用独立连接回读并核对去重键，激活过滤后才调用 `DELETE /api/v1/bangumi/delete/{id}?file=false`。插件不调用媒体、下载器或 RSS 写接口。4.0.2 会连带清掉该规则的 AB 种子行，可能停用孤立单番源，所以插件只处理聚合源。

删除后再查目标是否消失、种子是否清空、其它规则 ID、共享源及下载器任务标识是否保留。只使用下载器返回的任务集合证明任务仍在，同哈希的整理冲突仅用于保护规则。用删除前留存的规则和种子对照最新快照，再检查一次无标签任务的哈希、名称和目录、迟到的整理冲突及重建规则。发现变化时保留 pending，暂停后续真删。REST 不支持附加版本条件的原子删除，最后一次读取和删除之间仍有竞态，宿主内部也分步提交。复查能报告可见的异常，无法阻止已提交的删除或还原窗口内已被清掉的新行。建议选订阅和人工维护的低峰期。

`torrent.filter` 在匹配后执行。旧源可能先重建一条规则，重建不等于有新集。相同完整 URL 或可确认的磁力 BTIH 命中存档时拒绝投递，跨规则 ID 和重启生效。不会按标题、季集号、文件名或保存目录拦截新版和新集。仅接受带 40 位十六进制文件名的 `.torrent` 链接或唯一可解析的 BTIH 磁力链作为清理依据。文件名可辅助发现活动，不能证明实际 BTIH。HTTP 地址换域名或参数后可能漏拦，复用同一 URL 也可能挡住替换内容。宿主可能将被过滤条目记成孤儿。插件关闭、档案丢失、钩子异常放行、未走该钩子的下载入口均无法提供完整去重。

## 核对和处置

在持久化目录用 SQLite 只读查询。`since` 是本轮连续观察的起点。`runs` 是每天的结果，`checks` 是逐条判断，`archives` 保存私有档案。检查记录保留历史，没有自动清空操作。请监测可用空间。

```bash
db=config/plugin-data/ab-rule-cleanup/cleanup.sqlite3
sqlite3 -readonly -header -column "$db" <<'SQL'
SELECT day,mode,days,status,target,reason FROM runs ORDER BY day DESC LIMIT 10;
SELECT rid,datetime(since,'unixepoch') AS since_utc,reason FROM checks
 WHERE day=(SELECT max(day) FROM runs) ORDER BY rid;
SELECT day,rid,state,sha256 FROM archives ORDER BY day DESC LIMIT 10;
SQL
```

- `ok` 表示检查完成且没有删除，`deleted` 表示复查通过。`failed` 看 reason。中断可能留下 `scanning` 或 `pending`。API 未授权时检查令牌和端口，存储失败时检查权限、容量和完整性。插件只记录固定原因与 ID，宿主自身日志可能包含标题。
- **只要有 pending 档案就暂停真删。** 先关闭真删。对照规则 ID、规则内容、逐条种子、共享源和下载任务核实实际状态。超时不能证明未删除。若种子已删而规则尚在、ID 已复用或无法核实，保持暂停，按下节恢复。不要盲目重发 DELETE。
- 确认目标和种子均已消失、其余数据完好后，可在停机且另有备份时将那一条 `pending` 标为 `deleted`。确认完全未删除时可标为 `kept`。两者都保留去重记录，原始 `runs` 不被改写。例如替换下列日期和 ID，确认恰好一行受影响后再启动。损坏档案需从可信副本恢复。

```bash
sqlite3 "$db" "UPDATE archives SET state='deleted' WHERE day='2025-07-01' AND rid=12 AND state='pending'; SELECT changes();"
```

### 仅让确认未删的规则重新观察

例如 DELETE 返回 403，经核对规则和种子均完整，可把上一步 SQL 的目标状态换成 `kept`。这会解除全局待查暂停，**仍长期保护关联这些资源的规则**。仅修好令牌或重启不会使该规则再次入选。

若要重新观察，保持真删关闭。先在受控环境逐项核对原 ID、规则、目录、源和全部种子 ID、URL 与档案一致，确认没有部分删除、规则重建或 ID 复用。停机备份后只改插件库的那一条 `kept`。用上面查到的日期、规则 ID 和完整 SHA-256 替换下例，保留所有条件。不要清空档案表、改 `deleted` 行或删除整个插件库。

```bash
sqlite3 -bail "$db" <<'SQL'
BEGIN IMMEDIATE;
UPDATE archives SET state='reobserve'
 WHERE day='2025-07-01' AND rid=12 AND state='kept'
   AND sha256='替换为已核对的完整摘要';
SELECT changes();
SELECT day,rid,state,sha256 FROM archives WHERE day='2025-07-01' AND rid=12;
COMMIT;
SQL
```

只在变更数为 1、状态为 `reobserve` 且摘要未变时确认操作生效。启动后保持模拟，下一次满足条件时核对 `checks` 显示“新基线”，完整观察期重新计算。此状态仅允许原规则 ID 重新观察。所有档案的重播过滤仍生效，其他规则或另一份已删除档案对同资源的保护仍在。如需撤销，在停机备份后按同样的日期、ID 和摘要将该行从 `reobserve` 改回 `kept`。

## 备份、恢复与回滚

停机备份整个 `config/` 和 `data/`。插件的 `cleanup.sqlite3` 与宿主 `data/data.db` 独立，档案含真实订阅与路径，应视作敏感数据。保留删除后的档案副本及安装包。完整恢复时先停机留一份当前副本，在隔离环境成对还原旧目录，不要混用不同时点的 WAL、SHM 文件。先关闭真删并确认规则、种子历史、下载器和源，再恢复运行。整库回滚会回退快照之后的其它修改。

只恢复一条已确认删除的规则时，可在**离线工作目录**放入当前停机副本 `data.db` 和 `cleanup.sqlite3`，替换日期运行以下示例。它只生成 `candidate.db`，不写原库。仅适用于同版标准表结构、ID 未复用、源未变且无同名规则或重复种子。出错时废弃候选库，禁止强制覆盖冲突行。成功后仍须在隔离环境核对规则、目录、偏移、种子总数和来源，验证通过后才考虑在停机状态下替换数据库，保留原库及其伴随文件的独立备份。已恢复的 ID 加入白名单。

```bash
DAY=2025-07-01 python3 - <<'PY'
import hashlib, json, os, sqlite3
from pathlib import Path

os.umask(0o077)
def check(ok):
    if not ok:
        raise SystemExit("核对失败，停止恢复。请检查原始快照、ID、来源和同名记录。")

day = os.environ["DAY"]
ledger = sqlite3.connect("file:cleanup.sqlite3?mode=ro", uri=True)
rid, state, checksum, raw = ledger.execute(
    "SELECT rid,state,sha256,payload FROM archives WHERE day=?", (day,)
).fetchone()
check(state == "deleted" and hashlib.sha256(raw.encode()).hexdigest() == checksum)
saved = json.loads(raw)["evidence"]
rule, rss, rows = saved["rule"], saved["rss"], saved["torrents"]
check(rule["id"] == rid and rows)
src = sqlite3.connect("file:data.db?mode=ro", uri=True)
Path("candidate.db").touch(mode=0o600, exist_ok=False)
dst = sqlite3.connect("candidate.db")
src.backup(dst)
dst.execute("PRAGMA foreign_keys=ON")

def insert(table, obj):
    columns = [r[1] for r in dst.execute(f"PRAGMA table_info({table})")]
    check(set(obj) == set(columns))
    fields = ",".join(f'"{k}"' for k in columns)
    marks = ",".join("?" for k in columns)
    dst.execute(f"INSERT INTO {table} ({fields}) VALUES ({marks})",
                [obj[k] for k in columns])

with dst:
    check(dst.execute("SELECT url,aggregate,enabled FROM rssitem WHERE id=?",
                      (rss["id"],)).fetchone() == (rss["url"], 1, 1))
    check(not dst.execute(
        "SELECT 1 FROM bangumi WHERE id=? OR official_title=? OR title_raw=? OR save_path=?",
        (rid, rule["official_title"], rule["title_raw"], rule["save_path"])
    ).fetchone())
    insert("bangumi", rule)
    for t in rows:
        if "refer_id" in t:
            t["bangumi_id"] = t.pop("refer_id")
        check(t["bangumi_id"] == rid and t["rss_id"] in (None, rss["id"]))
        check(not dst.execute("SELECT 1 FROM torrent WHERE url=? OR id=?",
                              (t["url"], t["id"])).fetchone())
        insert("torrent", t)
    check(not dst.execute("PRAGMA foreign_key_check").fetchone())
    check(dst.execute("PRAGMA integrity_check").fetchone() == ("ok",))
dst.close()
print("请在隔离环境复核 candidate.db，恢复的规则 ID 和种子行数为", rid, len(rows))
PY
```

若只想暂停清理，关闭真删即可。若需卸载，先停止 RSS 刷新，恢复已删除规则所需的 AB 种子去重记录并核实，随后停用插件、撤销专用令牌，移走 `config/plugins/local/ab-rule-cleanup/`，保留私有档案。没有其它未签名插件时可关闭全局允许开关。单独卸载不能撤销删除，且旧源重播将失去插件保护。

## 隔离验证与打包

在 Life Tools 根目录运行，需 Bash、Git、uv 和 Python 3.14 环境。命令使用 [4.0.2 固定源码](https://github.com/EstrellaXD/Auto_Bangumi/tree/84f93f64598d630c09f6fd705c79584fb9deb96d)的锁定依赖、官方 `ab-plugin` 和临时数据库。测试使用构造样本、进程内 HTTP 和真实 qB 适配器的模拟 HTTP 传输，覆盖 SDK 表单、真实宿主加载、鉴权、删除、重启过滤及异常。与 Go 安装和 Release 流程独立。

```bash
(
  set -eu
  temp="$(mktemp -d)"
  trap 'rm -rf -- "$temp"' EXIT
  export UV_CACHE_DIR="$temp/uv-cache" TMPDIR="$temp"
  git clone --depth 1 --branch 4.0.2 https://github.com/EstrellaXD/Auto_Bangumi.git "$temp/ab"
  test "$(git -C "$temp/ab" rev-parse HEAD)" = 84f93f64598d630c09f6fd705c79584fb9deb96d
  backend="$temp/ab/backend"
  uv sync --directory "$backend" --frozen --python 3.14
  export PATH="$backend/.venv/bin:$PATH" PYTHONPATH="$backend/src"
  plugins/autobangumi_rule_cleanup/verify.sh
  unzip -t plugins/autobangumi_rule_cleanup/dist/ab-rule-cleanup-0.1.2.zip
)
```

参考[插件开发指南](https://www.autobangumi.org/dev/plugins)、[REST API](https://www.autobangumi.org/api/)与[设计及验收口径](../specs/2026-12-28-autobangumi-rule-cleanup-design.md)。
