# QuantPulse · 量化视窗

本仓库包含六个服务端模块、安卓客户端及 [BNB 手续费对冲策略](bnb_fee_hedge/README.md)。本次安卓发布目标为 **1.0.16**，版本码 **17**。正式版本以应用内更新渠道的签名包为准。

原版 236 合约轮选的模拟盘、实盘和手机回测均以 **每半小时止损 2.5%** 为基准。智谱专版仍为 3%。已签署的实盘计划沿用确认时的参数。旧版手机仍可能提交 3%，请先更新手机端并核对启动确认页。

**部署代码不会自动启动 BNB 对冲。** 模拟盘和实盘使用独立的会话、预算和账本，可以分别启动和停止。实盘需要在配对设备上另行确认。停止后已有仓位和挂单保留，用户需要自行管理。

## 服务端代码

| 模块 | 目录 | 主要职责 |
| --- | --- | --- |
| 行情 | `server/market` | 行情和账户数据流、报价缓存 |
| 存储 | `server/storage` | PostgreSQL 账本、历史数据与快照 |
| 策略 | `server/strategy` | 智谱、轮选策略及策略进程接口 |
| 风控 | `server/risk` | 交易权限、仓位计算、风险检查 |
| 执行 | `server/execution` | 下单、成交处理与退出管理 |
| 监控与控制 | `server/monitor` | 状态上报、手机指令、策略注册与会话管理 |

BNB 模块位于 `bnb_fee_hedge/`。其预算计算、运行逻辑和交易所适配分别由 `hedge.py`、`runner.py`、`exchange.py` 实现。控制器负责验证指令，独立进程按模拟盘或实盘读取对应数据。只改既有策略的判断逻辑时，优先在该策略目录内完成。如果修改了协议、账户权限或风控约束，也要同步验证受影响的模块。

## 本地构建与验证

在仓库根目录运行。需要 Python 3.10 或更高版本、Node.js 18 或更高版本和 JDK 17。安卓构建需要设置 `ANDROID_HOME`，并安装 Android SDK Platform 35 和 Build Tools 35.0.0。

服务端使用 Linux、GNU Make 和支持 C++17 的编译器。Ubuntu 依赖包括 `build-essential`、`libpq-dev`、`libjson-c-dev`、`libssl-dev`、`libcurl4-openssl-dev`、`libsqlite3-dev`、`python3-cryptography` 和 `python3-psycopg2`。服务端检查使用系统 Python。SQLite 用于离线测试夹具。

```bash
bash release15/check.sh
bash ci/android-build.sh
python3 -B ci/package.py
```

第一条命令检查界面、策略、模拟事件、安卓生命周期及更新流程，并调用 `ci/check-server.sh`。该脚本在临时目录编译服务端目标，执行模拟交易所回归和接口检查。只运行服务端检查可使用 `bash ci/check-server.sh`。后两条命令在 `dist/` 下生成未签名 APK、BNB 模块压缩包和构建摘要。

## GitHub 自动化与部署边界

1. 向 `main` 推送、提交以 `main` 为目标的拉取请求或手动触发工作流时，GitHub Actions 按仓库配置执行检查和构建。工作流只读仓库，主分支构建产物保留三天。
2. 公开源码使用演示配置。Actions 生成的离线 APK 不含正式签名，无法覆盖已安装的正式版。不要提交配对码、交易所凭据、正式服务地址、用户账本或签名文件。
3. 部署代理单独安装在受信任的主机上。代理核对仓库、推送者、指定工作流和当前主分支提交，再按本机授权的范围处理版本。拉取请求和手动检查不会触发正式发布。改动受信任的工作流后，需在主机侧重新核验。
4. 六个模块均纳入源码管理和构建检查。哪些服务能自动切换、何时生效取决于部署代理配置。核对部署结果时，同时查看对应提交的检查记录、主机实际使用的版本及应用内更新渠道。Actions 通过仅说明构建检查通过。

## 安卓更新

安卓源码在 `numeric/mobile/`，页面模板在 `release15/base-1.0.13.html`。页面组件在 `bnb_fee_hedge/plaza.js` 和 `plaza.css`。开发时可运行 `python3 -B release15/render.py --write` 生成页面。

正式更新需要明确的版本请求。修改页面、组件或安卓 Java 后，在本地使用 `ci/prepare_update.py` 生成下一版本，再验证并提交。版本码必须连续递增。以下命令适用于 **1.0.16 已成功发布且本地仍为版本码 17** 时准备后续更新。

```bash
python3 -B ci/prepare_update.py --code 18 --notes "填写本次面向用户的更新说明"
bash release15/check.sh
bash ci/android-build.sh
python3 -B ci/package.py
```

- 一起核对源码、`numeric/mobile/AndroidManifest.xml`、`numeric/mobile/assets/index.html` 和 `ci/android-release.json`，确认版本、说明和页面摘要一致后再提交到 `main`。生成清单本身不会发布。
- 正式发布由主机侧单独完成。代理限定可构建的原生文件、包名、图标与权限。允许范围内的 Java 改动需在受隔离的编译环境中重新构建。增加原生文件、权限或更改资源需先审查并更新主机端规则。
- 发布流程校验应用签名、包内文件和版本顺序。只有上一版本记录仍匹配时才能替换更新记录。请在手机「我的 → 账户与设置 → 检查更新」确认可用版本，并在目标设备上验证安装。
