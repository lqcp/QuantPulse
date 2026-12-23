# QuantPulse · 量化视窗

安卓策略广场和 BNB 手续费对冲试算模块。当前基线为 1.0.14，安卓版本码 15。

## 运行边界

公开构建使用演示数据、示例 IP 和无效的服务器地址，不含生产配对配置、私钥、实盘交易引擎、用户账本或云端凭证。安卓包未签名，不能用于覆盖原应用。策略试算不会提交订单或划转资金。

## 开发与验证

需要 Python 3.10 或以上版本、Node.js 18 或以上版本及 JDK 17。完整的安卓构建还需要设置 ANDROID_HOME，并安装 Android SDK Platform 35 及 Build Tools 35.0.0。

- 在 `bnb_fee_hedge` 中维护试算逻辑、模拟器和页面组件。预算假设见[策略说明](bnb_fee_hedge/README.md)。
- 在 `release15/base-1.0.13.html` 中维护页面模板。修改模板或组件后运行 `python3 -B release15/render.py --write` 更新安卓页面，并将改动一并提交。
- `numeric/mobile` 包含安卓源码和使用模拟数据的本地测试。原生接口的测试使用临时测试密钥。
- 执行下列命令可检查页面一致性、试算预算、安卓生命周期、模拟控制和更新流程，然后构建离线包。

```bash
bash release15/check.sh
bash ci/android-build.sh
python3 -B ci/package.py
```

## 自动检查

对 main 的推送、拉取请求和手动运行均触发测试。主分支验证通过后生成离线 APK、BNB 模拟模块压缩包和包含摘要的清单，在 Actions 中保留三天。工作流只读仓库内容。公开构建和生产发布相互隔离。
