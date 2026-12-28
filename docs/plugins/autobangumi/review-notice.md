# AutoBangumi 番剧识别跳过提醒

`ab-review-notice` 0.2.0 面向 AutoBangumi 4.0.2，已验证 SDK 0.6.0。[清单](../../../plugins/autobangumi/ab-review-notice/plugin.toml)允许 SDK 0.6.x。[插件](../../../plugins/autobangumi/ab-review-notice/notice_plugin.py)只注册定时任务，读取后台写出的摘要和心跳，使用宿主 KV 保存去重状态。它不需要 AB 令牌或模型密钥，不拦截下载，也不清理规则。

先在 AB 进程外配置 [ab_review 后台](../../cli/ab_review_deploy.md#monitor)。只装插件不会产生核对结果。后台只给建议或跳过，不会改动下载、命名或归档。若只需要本地报告，可以不装插件。

## 安装

1. 核实[未签名插件的授权范围](https://www.autobangumi.org/feature/plugins.html)。本插件在 AB 进程内运行。允许未签名插件会影响整个实例，请先核实其他本地和 pip 插件的来源。备份现有配置和数据。
2. 从 [Python Test Reminder](https://github.com/mcoder2014/life_tools/actions/workflows/python-test.yml) 工作流下载 `ab-review-notice` 产物，解开外层压缩包。首次安装时停止 AB，在包含持久化 `config/` 和下列 ZIP 的目录执行命令。容器内该配置目录通常为 `/app/config`。升级前先将旧代码目录移出插件发现目录，保留插件数据。

```bash
(
  set -eu
  test -d config
  mkdir -p config/plugins/local
  mkdir config/plugins/local/ab-review-notice
  unzip ab-review-notice-0.2.0.zip -d config/plugins/local/ab-review-notice
)
```

也可从已审核的源码或离线归档取出 `plugins/autobangumi/ab-review-notice/`。安装目录中只需 `plugin.toml` 和 `notice_plugin.py`，两个文件都直接放在 `config/plugins/local/ab-review-notice/` 下。

3. 将以下对应的宿主机目录单独只读挂载到容器内的 `/app/config/plugin-data/ab-review-notice/incoming`。如果已经映射了整个配置卷，也可让后台直接写入该卷内的对应子目录。只共享 `incoming/`，不得共享密钥、完整报告、任务库或媒体目录。

| 后台方式 | 宿主机上的摘要目录 | 站内消息 |
|---|---|---|
| [单机定时任务](../../cli/ab_review_deploy.md#monitor) | `ab-review-monitor.conf` 的 `AB_NOTICE_DIR` | 跳过摘要和心跳状态变化 |
| [独立导出与监听](../../cli/ab_review_deploy.md#watch) | 监听器 `--notice-dir` 的实际值，示例为 `$work/notices` | 只有跳过摘要 |

同账号使用 `0700` 目录和 `0600` 文件。单机定时任务跨账号时使用[专用组配置](../../cli/ab_review_deploy.md#monitor)。独立监听器没有 `--notice-gid` 选项，需要让 AB 进程以同一文件属主身份读取。检查容器启动后权限仍然正确。

4. 启动 AB，在“设置 → 插件”中允许未签名插件，单独启用“番剧识别跳过提醒”。核实插件版本和运行状态。只需站内提醒时保持外部通知关闭，开启外部渠道后宿主也可能转发这些 [SystemEvent 消息](https://www.autobangumi.org/dev/plugins/events.html)。

<a id="verify"></a>
## 验收

- AB 主程序运行时，插件首次等待约 30 秒，每轮结束后等待 15 分钟。首次读到正常心跳时应有一条连接消息。暂停、出错、心跳超过 30 分钟或已有心跳消失时提示不可用，恢复后重新提示连接。未读到过心跳时不会因缺少心跳文件而告警。
- 插件汇总最近 24 小时内更新的跳过摘要。同一记录号在 48 小时内去重，每条消息显示总数、分类和最多 5 个记录号，不带标题、链接、文件路径或模型原文。相同批次还受宿主通知中心去重约束。收到提醒无需逐条确认。
- SDK 异步发布没有送达回执。AB 或插件停机、共享目录读不到、消息未入库都可能造成漏报。先核实后台状态和目录权限，结果以本地报告为准。不要在生产目录写入模拟记录。

在仓库或已解包的离线安装目录中，可使用 Python 3.9+ 标准库运行离线测试。双插件的宿主验证和打包需要[完整仓库](https://github.com/mcoder2014/life_tools/tree/master/plugins/autobangumi#verify)。

```bash
python3 -B -m unittest discover -s plugins/autobangumi/tests -p test_notice.py
```

## 停用

关闭本插件，保留其他启用项。只有确认没有其他本地或 pip 插件依赖时，才关闭全局未签名插件开关。

- 单机定时任务仍需 `--notice-dir` 写入心跳。保留该目录即可，也可先停定时器和任务，将 `AB_NOTICE_DIR` 改为状态目录以外的私有可写目录，按账号调整 `--notice-gid`，再恢复定时任务。不要重新初始化游标。
- 独立监听器可在停机后移除 `--notice-dir`。修改 systemd 单元后运行 `systemctl --user daemon-reload` 并重启对应服务。
- 确认后台仍能写入所需目录后，再取消专用通知挂载。停用整套核对工具见[部署与回退](../../cli/ab_review_deploy.md#monitor)。
