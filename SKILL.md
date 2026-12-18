---
name: yingdao-rpa-toolkit
displayName: yingdao-rpa-toolkit
description: 用影刀 ShadowBot 开放 API 查应用、企业账号、机器人状态与任务历史，推荐空闲机器人，按授权调度 RPA 应用并查询结果、输出或耗时，配置和检查凭据。
agent_created: true
metadata:
  version: "0.1.5"
---

# 影刀 RPA 工具包

保持用户项目工作目录以发现 `.yingdao/config.json`。用 Python 3.10+ 调用本文件所在目录的 `scripts/yd.py`，下文省略此前缀。日常命令都加 `--format compact` 取得单行 JSON。仅直接传递令牌时用 `auth token --format text` 管道。默认 JSON 保留完整结构，接口排查用 `--format json --timing`。仅支持云端 API，不操作本机客户端，不支持停止、重跑接口、运行日志、上传或改账号。

## 选择命令

常规任务直接调用。首次配置读 `references/auth.md`，复杂参数、分组或故障才读对应章节，已读内容不重复加载。

| 需求 | 命令 | 按需参考 |
|---|---|---|
| 配置、鉴权 | `config init`、`config show`、`auth check`、`auth token` | [凭据](references/auth.md) |
| 查在线、空闲 | `robot info --name 账号` | [状态](references/robot-info.md) |
| 推荐、自动选择 | `robot recommend --app-id ID` | [调度](references/robot-scheduling.md) |
| 企业账号 | `account list --keyword 关键词` | [账号](references/account-list.md) |
| 应用、运行历史 | `app list --app-name 名称`、`app runs --app-id ID` | [应用](references/app-list.md) |
| 任务队列或历史 | `robot tasks --app-id ID`，可加 `--status running` | [历史](references/robot-tasks.md) |
| 执行应用 | `job prepare` → `job start` | [参数与恢复](references/job-dispatch.md) |
| 已有任务 | `job query --job-uuid ID`，可加 `--wait` | [输出](references/output-contract.md) |

四个列表命令按需加 `--fields 字段1,字段2`、`--limit N` 或 `--summary`，不重复手算。默认单页，完整统计用 `--all --summary`，`--limit` 不限制统计。核对 `complete`，不完整时说明范围和原因。保持原筛选按 `resume` 的页码或游标、方向、页大小和 `--offset` 续读。

## 快速调度

1. `job prepare --app-name "示例应用" --robot-name "7号" --parallel-lookups --format compact`。已知应用用 `--app-id`，已知账号填完整值。带齐原参数及选项。允许只读联网，`ready=true` 只表示预览就绪。首次提交前核对实际环境、应用、目标、脱敏参数、优先级、超时、范围及幂等 UUID。歧义、编号冲突、结果不全或身份不符就停下核实。
2. 已获授权且核对无误后，`job start --app-id "<appId>" --account-name "<完整账号>" --idempotent-uuid "<预览UUID>" --wait --format compact`。同环境复用解析结果和原参数来源、选项，禁止提交掩码或占位符。已知短任务可加 `--first-query-delay 5`，默认立即首查，后续默认 30 秒，最小 5 秒。长任务可先取 ID。

两步均可用 `--auto-robot` 或 `--robot-group-uuid` 替换账号。`robotUuid` 是应用 ID。正式提交会实时预检指定账号，无需重复查状态、应用和账号。配置未变且鉴权正常时免重复检查。

## 授权与安全

- 咨询、推荐只读。仅预览加 `--dry-run`，禁止联网、写盘。未经用户明确授权不得提交，须明确应用、目标（含默认或自动）、参数、范围和次数。分组 `--execute-scope all` 须单独明确全员执行。
- 禁止编造应用 ID、账号、后缀或任务 ID。自动模式只选空闲，优先近期成功次数多者。指定机器人忙碌时列出排队和空闲候选，等待用户选择，禁止自行改派或加 `--queue-if-busy`。
- 切换环境先用 `config show` 核对地址、来源和隔离字段，禁止跨环境使用凭据。完整令牌仅由 `auth token` 在内存中直接传给下一命令，禁用 `--save`。密钥、令牌、敏感参数不得进入回复、日志或无关文件。检查自定义字段，按需最少展示个人信息。

## 判断与恢复

- `ok` 表示命令成功。检查 `data.submissionStatus`，`not_submitted` 按错误处理。`submitted` 即使超时或中断也要报告原 `jobUuid`，只用它恢复查询，禁止重复启动。仅 `finish` 表示执行成功。
- `unknown` 或响应不完整时先按应用、账号、时间核对历史，禁止自动重发。用户授权重试同次提交须复用原幂等 UUID、目标和参数，缺失先人工核实。独立任务使用新 UUID。
- 成功只报结果、目标、必要耗时、任务 ID 及所需输出。失败保留原因、风险、恢复标识与待选项。分析耗时或验收须提前加 `--timing`，并行阶段不能直接相加。
