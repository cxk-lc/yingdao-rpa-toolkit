# 调度应用与恢复查询

所有示例在用户项目目录执行。PowerShell 的 `$yd` 指向本技能目录下的 `scripts/yd.py`。命令中的示例值须换为已核实的值。按步骤核对，禁止整段批量运行。

## 准备与预览

应用完整名称须精确且唯一。编号与企业账号或显示名冲突、匹配多条、结果不完整时停下核实。已知 ID 和完整账号时可跳过名称查询。`--app-id` 的别名 `--robot-uuid` 指应用，机器人设备 UUID 不能代替它。并行查找只用于同时解析两个名称。

```powershell
python $yd job prepare --app-name "示例应用" --robot-name "7号" --parallel-lookups --param "月份=2026-12" --param "页数=10:int" --priority high --wait-timeout-seconds 600 --run-timeout 900
```

`job prepare` 允许只读查询，预览并不锁定机器人。若只允许本地预览，必须加 `--dry-run`，此时名称可能仍是占位符。已知目标也可用 `job start --dry-run` 先预览。确认地址、应用、目标、参数、选项和幂等 UUID，与用户授权逐项核对。

## 提交与查询

仅在用户明确要求执行且范围匹配后提交。下面的 `$appId`、`$account`、`$key` 分别来自已核实的预览，须保持原环境和原始参数。参数文件变化时重新预览。

```powershell
python $yd job start --app-id $appId --account-name $account --idempotent-uuid $key --param "月份=2026-12" --param "页数=10:int" --priority high --wait-timeout-seconds 600 --run-timeout 900 --wait --first-query-delay 5
```

不加 `--wait` 只取提交结果。已知任务使用原 ID，单次查询可去掉 `--wait`。

```powershell
python $yd job query --job-uuid $jobUuid --wait --interval 30 --max-wait 1800
```

- 首查默认立即进行。`--first-query-delay` 仅用于启动并等待，需非负且小于本地等待上限。轮询间隔最小 5 秒。首查延迟、请求和退避均受等待预算约束。等待超时不会取消远端任务。
- `--priority` 取 `high`、`middle`（默认）或 `low`。服务端排队上限 `--wait-timeout-seconds` 与运行上限 `--run-timeout` 分别允许 60 至 950400 秒。运行上限需要客户端 5.10+。`--timeout` 控制单次 HTTP 请求。
- 账号、`--auto-robot`、`--robot-group-uuid` 互斥。省略时先取配置默认目标，再无则自动。用户明确同意自动时两步均传 `--auto-robot`。只咨询推荐用 `robot recommend`。指定机器人非空闲须先让用户选择排队或改派，离线排队可能超时。详见[调度规则](robot-scheduling.md)。
- 分组两步均传 `--robot-group-uuid "$group" --execute-scope any`（组内任一台）。只有获得全组执行的明确授权才可把两步的 `any` 都改成 `all`。不得携带账号或 `--queue-if-busy`。

## 输入参数

`--param "名称=值:类型"` 可重复，默认 `str`，也支持 `int`、`float`、`bool`、`file`（文件 URL，工具不上传）。`--params-file` 读取 UTF-8 JSON，简单对象如 `{"月份":"2026-12"}` 的值按字符串处理。显式类型用数组。

```json
[
  {"name":"页数","value":10,"type":"int"},
  {"name":"比率","value":0.5,"type":"float"},
  {"name":"导出","value":false,"type":"bool"},
  {"name":"附件","value":"https://example.test/report.csv","type":"file"}
]
```

命令行与文件参数合并后不可重名，序列化后最多 8000 字符。按名称识别密码、令牌等字段，展示前检查自定义字段。仅提交原始输入，禁止复制脱敏预览或把敏感数据放进命令历史。

## 异常恢复

| 情况 | 下一步 |
|---|---|
| `not_submitted` | 处理参数、身份或忙碌决策。改派、范围或参数变化须重新核对预览和授权。 |
| `submitted`，轮询中断、网络错误或凭据过期 | 保留任务 ID 与幂等 UUID。同环境恢复后只执行 `job query --job-uuid $jobUuid`。即使退出非零也禁止再次启动。 |
| `unknown`、缺少启动响应 | 保留幂等 UUID。用 `robot tasks --app-id $appId` 与 `app runs --app-id $appId` 核对账号、触发时间和任务。找到后按原 ID 查询，暂未查到也不能断言未提交。 |
| 用户授权重试同次未知提交 | 必须复用原幂等 UUID（最多 36 位）、原参数、实际目标及选项。自动选择可能变化，先核实原账号。标识或目标缺失时人工核实，禁止自动重发。独立新任务使用新 UUID。 |
| 终态为 `error/stopped/skipped/cancel` | 退出码 5，报告原因、必要输出与任务 ID，检查 `remark`，谨慎处理截图地址。仅 `finish` 成功。 |

计时含义、返回结构和退出码见[输出契约](output-contract.md)。
