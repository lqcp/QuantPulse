# 计算进程接入协议

新程序使用 ABI 2。只要行情快照、已有交易权限和三种目标表达能满足需求，更换程序时只替换计算包，交易主程序无需重新编译。执行器负责额度、风控、订单、成交和持仓归属。计算程序没有下单接口。

## 安装边界

运行槽位由宿主预先授权。安装包不能选择账户、运行目录、权限集合、订单前缀或资金账本。

| 安装目录 | `engine_id` | 可执行文件 | 权限上限 |
| --- | --- | --- | --- |
| `strategy/rotation/` | `ROTATE236` | `worker-demo`、`worker-live` | 宿主批准的合约清单 |
| `strategy/zhipu/` | `ZHIPUUSDT` | `worker-live` | 仅 `ZHIPUUSDT` |

模拟和实盘分别校验对应文件、会话与运行授权。控制接口将模拟环境称作 `paper`，进程协议中使用 `demo`。同一安装目录中的两个可执行文件共用清单，变更清单前应先停止该目录对应的全部运行会话。

每个槽位同一时间只接入一份计算包，每份包只管理当前执行路线的一个目标方向。增加新市场、扩大标的权限、使用多腿组合、指定价格数量或增加新的行情类型，需要扩展受信接口并重新测试。BNB 对冲以账户级策略注册在同一目录，使用受信任的 Python 计算接口。监控进程验证清单并将清单和两份策略源码的摘要写入本次授权。执行进程仅加载通过核验的源码，独立复核预算与成交，遇到换包即停止继续执行。该接口与宿主处在同一 Python 进程，仅适用于受信任的代码。

## ABI 2 安装包

同一目录下放置 `manifest.json` 和对应环境的可执行文件。清单使用 UTF-8 编码，大小为 1 至 4096 字节，恰好包含以下六项。

```json
{
  "abi": 2,
  "engine_id": "ROTATE236",
  "strategy_id": "sample-reader",
  "name": "快照读取演示",
  "version": "1.0.0",
  "cadence_sec": 60
}
```

- `strategy_id` 应匹配 `[a-z][a-z0-9_-]{0,47}`，其值仅用于标识计算程序。
- `name` 长度为 1 至 64 个字符，可使用中文、英文字母、数字、空格及 `·_+().（）-`，首尾不能有空格。
- `version` 应匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`。更改行为时应更新版本。
- `cadence_sec` 为 1 到 86400 之间的整数秒。它规定请求的时间网格，无法保证每个周期都有一次调用或成交。

可执行文件大小为 1 字节到 64 MiB。发布路径中的 `current` 可为软链接。其下的 `strategy` 目录、槽位目录、清单和程序不得是软链接，须由管理员持有，不得允许组或其他用户写入。清单和程序必须是普通文件，程序必须可执行，不能带有 setuid 或 setgid。建议普通文件用 0644，目录及可执行文件用 0755。

### 身份与隔离

控制器与执行器按相同规则计算包摘要。对清单原始字节、单个 NUL 字节和对应环境的程序原始字节依次计算 SHA-256，取小写十六进制。更换换行或重新排版也会改变摘要。授权绑定程序 ID、版本、周期及摘要。运行中切换发布路径或者替换文件，旧会话不能继续使用新包。

只安装经过审查的可信程序。ABI 2 进程使用空环境启动，工作目录为包目录，关闭无关文件描述符，限制地址空间为 1 GiB、关闭核心转储，并限制新建网络套接字和连接。保留的文件描述符 3 指向已核验的程序本身，便于脚本解释器读取。使用绝对路径的解释器，例如 `#!/usr/bin/python3`。脚本需要定位文件时以工作目录为准。

这些约束不能隔离同一系统用户可访问的全部文件。摘要只覆盖清单和单个可执行文件。程序应自包含，依赖与配置由可信发布管理并保持只读，避免从外部可变文件加载代码。不得依赖密钥、访问账户、写账本或派生脱离监管的后台服务。

## 消息格式

通信使用 Linux Unix 域 `SOCK_SEQPACKET`。标准输入和标准输出连接到同一个双向套接字。每次收发一整个 UTF-8 JSON 对象，单包不超过 65535 字节。不要按行读取，不要向标准输出打印调试信息。宿主发送一个请求，进程只返回一个响应。没有回报时不得主动发送任何消息。

宿主首先用 `hello` 握手，`slot` 固定为 0。握手应在 4 秒内返回布尔值 `true`。

```json
{"abi":2,"id":1,"engine":"ROTATE236","venue":"demo","slot":0,"op":"hello","strategy_id":"sample-reader","version":"1.0.0"}
```

```json
{"abi":2,"id":1,"engine":"ROTATE236","venue":"demo","slot":0,"strategy_id":"sample-reader","version":"1.0.0","ok":true,"result":true}
```

随后每次调用为 `decide`。下面是示意快照和对应的无操作回复。

```json
{
  "abi": 2, "id": 2, "engine": "ROTATE236", "venue": "demo",
  "slot": 1800000000, "op": "decide",
  "strategy_id": "sample-reader", "version": "1.0.0",
  "snapshot": {
    "as_of_ms": 1800000000070,
    "position": null,
    "prices": {"AAPLUSDT": ["123.25", 1800000000010, 1800000000045]}
  }
}
```

```json
{
  "abi": 2, "id": 2, "engine": "ROTATE236", "venue": "demo",
  "slot": 1800000000, "strategy_id": "sample-reader", "version": "1.0.0",
  "ok": true, "result": {"action": "hold"}
}
```

回复必须照抄请求中的 `abi`、`id`、`engine`、`venue`、`slot`、`strategy_id` 和 `version`，并且只增加 `ok` 与 `result`。类型必须匹配。不得带上请求中的 `op` 或 `snapshot`，不得使用重复键。不要自行生成请求编号。

### 时间和数据

- `slot` 为按 UTC Unix 纪元对齐的整数秒，必须能被 `cadence_sec` 整除。只有握手使用 0。回复的处理窗口最多持续该周期与 120 秒中较短者。RPC 等待时间另有上限，取周期与 4 秒中较短者。新协议的回复自提交快照起最多有效 5 秒，使用单调时钟检查。进程重启、持仓变化、撤销授权和包身份变化均使在途回复失效。切换目标或开仓须在原始快照及执行复核时都有该标的的有效行情。
- `snapshot.as_of_ms` 是宿主组装快照的 Unix 毫秒时刻。
- `snapshot.position` 为空仓时为 `null`。有仓位时只包含 `symbol`、`side`、`qty`、`entry`、`opened`。方向为 1 或 -1，数量与开仓均价为十进制字符串，开仓时间为 Unix 秒。只反映当前路线的账本持仓。
- `snapshot.prices[合约名]` 为 `[价格字符串,交易所事件毫秒,本地接收毫秒]`。价格来自当前尚未结束的 30 分钟 K 线的最新成交价。若断线、报价时间超过 5 秒、异常超前、数据冲突或标的超出权限，该项可能缺失。缺失不代表价格为零。
- 快照不提供可用资金、密钥、授权令牌、订单编号、其他实例持仓或历史数据库。计算程序不得把每次调用理解为逐笔行情订阅。

### 允许的意图

| `result` | 执行含义 |
| --- | --- |
| `{"action":"hold"}` | 不因本次回复变更持仓。空仓继续空仓。 |
| `{"action":"flat"}` | 明确请求退出这条路线拥有的仓位。 |
| `{"action":"target","symbol":"AAPLUSDT","side":1}` | 表达单个获准标的的目标方向。1 为多，-1 为空，必须为整数。 |

同标的同方向的目标维持当前仓位，不重复加仓。目标变化时需要先确认原仓和未完成委托的状态，新的开仓仍须通过独立检查。回复不保证成交，也不能指定金额、数量、杠杆、订单类型、账户、价格或撤单范围。

超时、进程中断、版本变化、格式错误、缺失字段或 `ok=false` 均表示本次计算不可用。宿主不会把故障转换为平仓请求。已有订单的回报、保护和独立风控仍按账户规则处理。更换授权、部分成交或持仓变化后，旧结果不能沿用。

### 无交易意图的最小示例

以下脚本只验证握手与快照读取，每次都返回 `hold`。

```python
#!/usr/bin/python3
import json
import socket

channel = socket.socket(fileno=0)
fields = ("abi", "id", "engine", "venue", "slot", "strategy_id", "version")
while True:
    packet = channel.recv(65536)
    if not packet:
        break
    request = json.loads(packet.decode("utf-8"))
    reply = {key: request[key] for key in fields}
    if request["op"] == "hello":
        result = True
    elif request["op"] == "decide":
        snapshot = request["snapshot"]
        result = {"action": "hold"}
    else:
        break
    reply.update(ok=True, result=result)
    channel.send(json.dumps(reply, allow_nan=False).encode("utf-8"))
```

## 旧包兼容与更换步骤

ABI 1 保留原有 `hello` 标的列表、实盘 `configure`、`active`、`choose` 和 `day` 约定，使用原半小时周期。执行器对旧包同样计算清单和可执行文件摘要，额外的日历、标的表与配置随可信发布管理。只有成功返回的 `active=false` 或 `choose=null` 才表达旧协议的空仓目标。新包应使用 ABI 2 明确区分 `hold` 和 `flat`，无需实现旧日历或参数接口。

1. 在隔离目录完成离线验证。从仓库根目录运行 `python3 -B server/tests/port_v2.py` 与 `python3 -B server/tests/contract.py` 检查宿主协议。前者使用测试脚本，后者使用内置旧包，两者不能替代新程序自己的测试。
2. 手动停止受影响的模拟和实盘会话，核实授权已撤销。检查已有仓位、挂单和保护单。停止保留已有仓位和挂单，需要用户管理。未完成交接前禁止新包接管。
3. 在独立发布目录准备可信包，核对权限、清单和每个环境的摘要，按受控发布流程切换。不得直接覆写正在运行的文件。不要改动交易宿主或复用旧的会话授权。
4. 先在模拟环境重新确认新包并验证。需要实盘时，须在支持新协议的配对设备上重新明确确认对应包和风控范围。旧协议的启动确认不能授权新包。回滚也要重新确认。

涉及交易权限边界或运行时协议的修改，需另行审查并运行完整服务端回归 `bash ci/check-server.sh`。
