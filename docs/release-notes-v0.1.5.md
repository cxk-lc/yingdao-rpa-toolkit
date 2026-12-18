# 影刀 RPA 工具包 v0.1.5 变更说明

本地候选版本，基于 v0.1.4。使用 Python 3.10+，无需迁移配置，运行时仍只依赖标准库。

- 常规任务直接按技能主文件执行，复杂调度、凭据配置和故障恢复按需查阅对应文档。
- 新增 `--format compact`，输出单行 JSON。默认 JSON、既有 text 和退出码继续可用。完整令牌仅沿用原有 json/text 管道。
- 应用、账号、运行记录和任务历史新增 `--fields`、`--limit`、`--summary`。需续读时按 resume 使用页码、游标及 `--offset`。统计未覆盖全部数据时明确返回原因。
- 精简计时保留实测零值，省略未发生阶段。分析耗时前加 `--timing`。轮询间隔、忙碌处理和提交恢复规则不变。
- 开发环境新增 `tools/check_token_budget.py`。同关计时的固定调度文本从 6726 降至 1613 token，实际会话受上下文与缓存影响。

安装时将 ZIP 中同名目录放入技能目录，保留用户原有配置。在用户项目目录运行 `python "<技能目录>/scripts/yd.py" --version` 应显示 0.1.5。用 `job prepare --app-name "示例应用" --robot-name "7号" --dry-run --format compact --timing` 验证预览，预期 ready=false 且 http_request_count=0。

详见[使用说明](../USAGE.md)和[输出契约](../references/output-contract.md)。
