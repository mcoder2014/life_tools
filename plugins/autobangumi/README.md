# AutoBangumi 插件

适配 AutoBangumi 4.0.2 和 SDK 0.6.0。每个插件目录以插件 ID 命名，独立安装到 `config/plugins/local/<插件 ID>/`。解压后该目录下应直接看到 `plugin.toml`。请勿复制整个 `autobangumi/`、`tests/` 或 `dist/` 到宿主的插件目录。

| 插件源码 | 功能和默认行为 | 安装与恢复 |
|---|---|---|
| [ab-review-notice](ab-review-notice/) | 汇总 `ab_review` 写出的跳过摘要和心跳，只向 AB 发布通知 | [番剧识别跳过提醒](../../docs/plugins/autobangumi/review-notice.md) |
| [ab-rule-cleanup](ab-rule-cleanup/) | 检查聚合订阅下的旧规则。需单独配置 AB API 令牌，默认每天 04:00 模拟检查，观察期 180 天 | [长期无更新规则清理](../../docs/plugins/autobangumi/rule-cleanup.md) |

两个插件可以单独启停。站内提醒需要在宿主外另行运行 [ab_review 核对工具](../../docs/cli/ab_review.md)，只向插件共享 `incoming/`。规则清理独立运行，使用自己的专用令牌和私有档案。清理插件不读取模型报告，核对建议也不会触发规则删除。

## 获取安装包

在 [Python Test Reminder](https://github.com/mcoder2014/life_tools/actions/workflows/python-test.yml) 对应提交的运行记录中，检查 AutoBangumi 任务的测试与打包步骤。下载以插件 ID 命名的 artifact，解开外层压缩包后使用其中的 `<插件 ID>-<版本>.zip`。也可以按下文自行打包。根目录 `install.sh` 和 tag Release 均不分发这些插件。

安装包未签名。插件在 AB 进程内运行，[允许未签名插件](https://www.autobangumi.org/feature/plugins.html)会影响整个实例。安装前备份配置和数据，核实本地及 pip 插件来源。卸载时先确认其他插件是否仍依赖这一开关。

<a id="verify"></a>
## 隔离验证与打包

在 Life Tools 根目录运行，需 Bash、Git、uv 和 Python 3.14 环境。命令使用 [4.0.2 固定源码](https://github.com/EstrellaXD/Auto_Bangumi/tree/84f93f64598d630c09f6fd705c79584fb9deb96d)的锁定依赖、官方 `ab-plugin` 和临时数据库。测试使用构造样本、进程内 HTTP 和真实 qB 适配器的模拟 HTTP 传输，覆盖 SDK 表单、真实宿主加载、鉴权、删除、重启过滤及异常。联测会从两个 ZIP 同时加载插件，核对站内消息、重载去重及单独停用。测试通过后，脚本把各自的 ZIP 写入 `plugins/autobangumi/dist/`。

```bash
(
  set -eu
  temp="$(mktemp -d)"
  trap 'rm -rf -- "$temp"' EXIT
  export UV_CACHE_DIR="$temp/uv-cache" UV_PYTHON_INSTALL_DIR="$temp/python" TMPDIR="$temp"
  git clone --depth 1 --branch 4.0.2 https://github.com/EstrellaXD/Auto_Bangumi.git "$temp/ab"
  test "$(git -C "$temp/ab" rev-parse HEAD)" = 84f93f64598d630c09f6fd705c79584fb9deb96d
  backend="$temp/ab/backend"
  uv sync --directory "$backend" --frozen --python 3.14
  export PATH="$backend/.venv/bin:$PATH" PYTHONPATH="$backend/src"
  plugins/autobangumi/verify.sh
  unzip -t plugins/autobangumi/dist/ab-review-notice-0.2.0.zip
  unzip -t plugins/autobangumi/dist/ab-rule-cleanup-0.1.2.zip
)
```
