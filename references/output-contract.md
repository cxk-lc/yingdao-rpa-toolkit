# 输出契约与退出码

> 命令中的 `$PY` 指 Python 3.10+ 解释器，`$SKILL_DIR` 指本技能目录；不要 `cd` 到技能目录执行。

默认 json 和 compact 的 stdout 各含一条 JSON。text 供人阅读。日志、进度、人读提示一律写 stderr，避免污染机器解析。

## 精简模式

`--format compact` 返回单行 JSON，固定有 `schema_version`、`ok`、`command`、`data`。失败保留 `error`、恢复标识和原因，异常任务详情仍在 `data.job`。预览带 `dry_run=true`，保留请求结构并始终脱敏。决策警告即使传 `--quiet` 也保留。保存时写入同样的精简结果。

- `job prepare` 直接读取 data 下的 base_url、appId、可用的 appName、mode、accountName 或 robotGroupUuid、queueIfBusy、params、idempotentUuid 以及设置的优先级、超时、执行范围。
- `job start` 返回提交状态、幂等信息、jobUuid 和调度结果。等待成功或 `job query` 成功时直接读取 data.status、时间、备注和 outputs。嵌套的 robotParams.outputs 会提升到 outputs，两处值不同时同时保留。业务输出无长度限制。
- `robot info` 保留账号、设备 UUID、状态、在线、空闲和备注。推荐与忙碌候选保留账号、状态和成功次数。
- `config init` 显示路径、范围和创建结果，`config show` 显示地址、凭据是否配置、来源及隔离信息。`auth check` 和 `auth token` 精简模式仅提供有效期及来源等信息。完整令牌只用原 json 或 text 管道，禁止保存。
- 计时仅保留发生过的阶段、有效的服务端时长和计数器。实测为 0 仍显示，未开启 `--timing` 无法事后补测。下文完整结构适用于默认 json。

## 1. 成功结构

```json
{
  "schema_version": 1,
  "ok": true,
  "command": "job start",
  "started_at": "2026-11-06T09:00:00+08:00",
  "finished_at": "2026-11-06T09:00:01+08:00",
  "elapsed_ms": 1024,
  "data": {},
  "warnings": [],
  "meta": {
    "base_url": "https://api.yingdao.com",
    "api_code": 200,
    "api_success": true,
    "request_id": "601cf6274032e2cc335c97d2",
    "dry_run": false
  }
}
```

成功响应中 `meta` 的五个键恒定存在。未发出请求时（`--dry-run`，以及 `config init/show` 这类本地命令）`api_code` / `api_success` / `request_id` 显式为 `null`，`dry_run` 为 `true` 或 `false`，调用方不必做"键是否存在"的判断。

## 2. 失败结构

```json
{
  "schema_version": 1,
  "ok": false,
  "command": "job query",
  "started_at": "...",
  "finished_at": "...",
  "elapsed_ms": 120,
  "error": {
    "type": "JobFailedError",
    "code": null,
    "message": "应用运行结束，状态：error（异常）",
    "hint": "查看 remark 与 screenshotUrl 定位失败原因。",
    "request_id": null
  },
  "data": {"kind": "job", "jobUuid": "...", "job": {"status": "error"}},
  "warnings": []
}
```

失败时仍可能带 `data`（例如失败任务的最终状态、调度决策候选），方便调用方展示细节。

## 3. 各命令的 data 形态

| 命令 | `data` |
|---|---|
| `config init` | `{path, scope, config_file}`；加 `--dry-run` 时改为下方预览形态，且不写盘 |
| `config show` | 脱敏后的配置字段、逐字段来源 `sources` 及被隔离的 `blocked_fields` |
| `auth check` | `{base_url, expires_in, expires_at, source, token_masked, config_source}` |
| `auth token` | `{access_token, token_type, expires_in, expires_at, source, persisted:false, base_url}` |
| `robot info` | `{kind:"robot", requested:{inputName,accountName,resolvedBy,suffixApplied,lookup?,fallback?}, robot:{...原始字段, statusName, online, idle}}`；`--uuid` 模式下 `resolvedBy="uuid"`、`inputName/accountName` 为 `null`，另带 `robotClientUuid` |
| `robot tasks` | `{kind:"robot_task_list", items:[...statusName], count, cursor:{hasData,nextId,preId,cursorDirection}, filters, requested}` |
| `app list` | `{kind:"app_list", items:[...], count, page:{total,size,page,pages}, filters, requested}` |
| `app runs` | `{kind:"app_run_list", items:[...statusName], count, page, nextMinId, filters, requested}` |
| `account list` | `{kind:"account_list", items:[...], count, page:{total,size,page,pages}, filters, requested}` |
| `robot recommend` | `{kind:"robot_recommendation",appId,recommendation,idleCandidates,busyCandidates,warnings}`；只读，无空闲时 recommendation 为 null |
| `job start` | `{kind:"job_start", submissionStatus, jobUuid, idempotentUuid, idempotentFlag, request_id, dispatch?}`；`dispatch` 含 `accountName/statusName/reason/successCount/idleCandidates/warnings`；加 `--wait` 时多一个 `job` |
| `job query` | `{kind:"job", jobUuid, job}` |
| 任意 `--dry-run` | `{kind:"request_preview", request:{method,url,query,body,headers}}`：`headers` 恒存在（`Accept`，有 body 时加 `Content-Type`，需 token 时加 `Authorization: Bearer <accessToken>`）；`body` 无请求体时为 `null`；`query`/`body` 默认掩码。`robot info` 无 `@` 且无 `--suffix` 时返回两段式预览（`resolution:"account-lookup"` + `followup`）；`job start` 未指定目标且无配置默认值或使用 `--auto-robot` 时返回 `resolution:"auto-robot"` + 空闲机器人查询 `request` + `<selected-account>` 占位 `followup`；`config init` 为本地写盘预览（`method:"WRITE"`、`url` 为目标路径、`body.exists` 指示是否已存在），**不创建任何文件** |


## 4. 退出码

| 退出码 | 含义 | 典型 `error.type` |
|---|---|---|
| 0 | 调用成功（已提交或非终态查询也可返回 0） | — |
| 1 | 接口或业务错误 | `ApiError` |
| 2 | 参数或配置错误 | `ParamError` / `ConfigError` |
| 3 | 鉴权失败 | `AuthError` |
| 4 | 网络错误、超时、轮询超时 | `NetworkError` / `TimeoutError` |
| 5 | 任务终态为 `error/stopped/skipped/cancel` | `JobFailedError` |
| 6 | 前置条件不满足（如调度忙碌需用户决策） | `PreconditionError` |

## 5. 任务状态

`job start` 的 `data.submissionStatus` 为 `not_submitted`（本地失败、调度未通过）、`unknown`（提交结果待核实，含缺失 jobUuid）或 `submitted`（已取得 jobUuid）。预览不提交。首次启动默认生成幂等 UUID，客户端内部重试复用同一请求体。跨命令重试同次提交须显式传原 `--idempotent-uuid` 并保持目标与参数不变。结果未知先核对记录，不自动重发。已有 jobUuid 只查询原任务。

终态：`finish`、`stopped`、`error`、`skipped`、`cancel`。
非终态：`created`、`waiting`、`running`、`stopping`。

- `job query` 查到非终态时退出码为 0，表示"查询成功，任务还在跑"。
- 查到终态但非 `finish` 时退出码为 5，并在 `data.job` 中返回完整状态。
- `--wait` 超时仍未见终态时退出码为 4，`data` 中带最后一次状态。

## 6. 解析建议

- 先看 `ok` 与退出码，再看 `error.type` 决定是改参数、改配置、重试还是放弃。
- 排障时把 `meta.request_id`（失败时看 `error.request_id`） 提供给影刀；不要打印 `accessKeySecret` 或完整 token。
- `warnings` 非空不代表失败，但应在回复中转述给用户。

## 7. 唯一例外：`auth token --format text`

`auth token` 的用途就是交付 token，因此 `--format text` 只输出 token 原文（不含 JSON 包装），便于：

```bash
TOKEN=$("$PY" "$SKILL_DIR/scripts/yd.py" auth token --format text)
YD_ACCESS_TOKEN="$TOKEN" "$PY" "$SKILL_DIR/scripts/yd.py" job query --job-uuid <uuid>
```

该命令禁止 `--save`；JSON 模式下的完整 token 位于 `data.access_token`，应直接传给下一条命令的 `--access-token`。

加 `--dry-run` 时 text 模式不再输出 token，而是输出预览文本（以 `[预览]` 开头），避免把"空输出"误当成空 token。

## 调度准备与计时

`job prepare` 成功时 `data.kind=job_prepare`，`ready=true` 仅表示预览已生成。返回 `application`、`robot`、`params`、`request`、`idempotentUuid`、`parallelLookups` 和 `submissionStatus=not_submitted`。自动模式用占位账号，分组模式保留分组 ID。并行查询时 meta 对应应用查询。歧义时退出 6，最多返回 20 个候选，账号候选仅含登录名。离线预览返回 request_preview、lookups、ready=false，不访问接口。

启用 `--timing` 后 JSON 顶层增加 `timings`。文本模式将计时写入 stderr。失败、中断保留已经记录的数字，服务器时间缺失或异常时返回 null。

| 字段 | 计时口径 |
|---|---|
| total_ms | 等于 elapsed_ms，从解析参数到生成返回数据，排除进程启动、打印和 AI 交互 |
| config_ms / prepare_ms | 本地配置加载与启动请求构造 |
| auth_ms / app_lookup_ms / account_lookup_ms | 鉴权、应用列表、企业账号列表的 HTTP 传输累计值 |
| robot_check_ms / submit_ms / query_ms / other_http_ms | 单台机器人预检、提交、回查和其他 HTTP 传输，不含退避 |
| first_query_delay_ms / poll_sleep_ms / retry_wait_ms | 首查等待、后续轮询等待、429 退避 |
| http_request_count / poll_count | 实际 HTTP 尝试次数含重试、逻辑任务查询次数 |
| robot_queue_ms / robot_run_ms | 服务端创建到开始、开始到结束的时间差，受时间戳精度限制 |

各耗时单位为毫秒。并行阶段可能重叠，服务端耗时独立展示，不能直接求和。

## 列表选择与完整性

`app list`、`account list`、`app runs`、`robot tasks` 支持以下选项。精简模式默认采用各命令常用字段，默认 json 和 text 在未使用新选项时保持原结构。显式选择后 text 显示带缩进的结果数据，`--save` 保存 JSON。

| 选项 | 行为 |
|---|---|
| `--fields appId,appName` | 仅选择白名单中的顶层字段，完整名单用对应命令 `--help` 查看。与 `--summary` 互斥。字段无效在请求前退出 2。 |
| `--size N` | 接口页大小，最大 100。默认只请求一页。 |
| `--all --max-pages N` | 沿同一方向继续，最多 N 页，默认上限 50。 |
| `--limit N` | 仅返回前 N 条明细，正整数。达到上限不再主动请求下一页。 |
| `--summary` | 返回实际参与统计的 counted 及分类计数，无 items。统计全部已拉取记录，同传 limit 时标记 limitIgnored=true。 |
| `--offset N` | 续读时按 resume.offset 跳过起始页已展示的记录，0 起算，小于页大小。 |

`total` 取服务端总数，只有从头查到结尾时才能用拉取记录数推断，无法推断时为 null。明细用 `returned`。`complete=false` 和 `truncated=true` 表示当前结果未覆盖筛选范围的全部记录。汇总的 `scope` 给出查询起点、页大小、实际页数及适用的方向或偏移。`reason` 标记存在后页、达到限制、游标异常、缺失数据、总数不一致或非起始位置等原因。枚举外的值计入 unknown。切勿把部分汇总当全量。

**续读以 resume 为准**。保持相同筛选、排序、方向和页大小。`page` 对应 `--page`，`minId` 对应 `--min-id`，`cursorId` 对应 `--cursor-id`（null 时省略），`direction` 对应 `--direction`。仅当 resume 含 `offset` 时才传 `--offset`，否则从该页第一条开始。页中截断会重取当前页，原始 cursor 仅描述服务端页边界。若没有有效续查位置，检查 reason，切勿猜测游标。跨请求期间数据可能变化，核对记录 ID，完整统计优先在一次调用中使用 `--all --summary`。
