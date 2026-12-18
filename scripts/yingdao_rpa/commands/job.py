# -*- coding: utf-8 -*-
"""`job` 子命令：启动应用运行、查询运行结果。

两个高频约定写在最前面：
1. `robotUuid` 是 **应用 uuid（appId）**，不是机器人 uuid；
2. 接口成功（success=true）不等于任务成功，任务成功看终态 `finish`。
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from ..errors import (
    ApiError, JobFailedError, NetworkError, ParamError, PollTimeoutError,
    PreconditionError, ToolError,
)
from ..logging_setup import get_logger
from ..runtime import Runtime
from ..timing import measure
from ..scheduling import ROBOT_LIST_PATH, select_robot

START_PATH = "/oapi/dispatch/v2/job/start"
QUERY_PATH = "/oapi/dispatch/v2/job/query"

logger = get_logger("job")

TERMINAL_STATUSES = frozenset({"finish", "stopped", "error", "skipped", "cancel"})
APP_STATUS_NAMES = {
    "created": "已创建",
    "waiting": "等待调度",
    "running": "运行中",
    "finish": "完成",
    "stopping": "停止中",
    "stopped": "已停止",
    "error": "异常",
    "skipped": "已跳过",
    "cancel": "已取消",
}
APP_STATUS_CODES = tuple(APP_STATUS_NAMES)
PARAM_TYPES = frozenset({"str", "int", "float", "bool", "file"})
MAX_PARAMS_CHARS = 8000
PRIORITIES = ("high", "middle", "low")
EXECUTE_SCOPES = ("any", "all")


def _add_body_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--robot-group-uuid", help="机器人分组 uuid（与 --account-name 二选一）")
    parser.add_argument(
        "--auto-robot",
        action="store_true",
        help="显式强制自动选择机器人（未指定账号/分组时默认就是自动）",
    )
    parser.add_argument(
        "--queue-if-busy",
        action="store_true",
        help="指定机器人非空闲时允许排队；默认返回决策请求，由调用方询问用户",
    )
    parser.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="NAME=VALUE[:TYPE]",
        help="应用参数，可重复；TYPE 取 str/int/float/bool/file，默认 str",
    )
    parser.add_argument("--params-file", help="参数 JSON 文件（对象或 {name,value,type} 数组）")
    parser.add_argument("--idempotent-uuid", help="幂等 uuid（最多 36 位），默认生成；同次提交重试须复用")
    parser.add_argument("--priority", choices=PRIORITIES, help="排队优先级，默认 middle")
    parser.add_argument("--wait-timeout-seconds", type=int, help="排队等待超时（60~950400 秒）")
    parser.add_argument("--run-timeout", type=int, help="运行超时（60~950400 秒，需客户端 5.10+）")
    parser.add_argument("--execute-scope", choices=EXECUTE_SCOPES, help="分组执行范围 any / all")


def register(subparsers: argparse._SubParsersAction, common: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("job", help="应用运行（启动 / 查询）")
    actions = parser.add_subparsers(dest="job_action", required=True, metavar="<动作>")

    from .prepare import run_prepare

    prepare = actions.add_parser("prepare", parents=[common], help="只读解析调度目标并预览启动请求")
    identity = prepare.add_mutually_exclusive_group(required=True)
    identity.add_argument("--app-name", help="应用完整名称")
    identity.add_argument("--app-id", "--robot-uuid", help="已知应用 ID，跳过名称查询")
    prepare.add_argument("--robot-name", "--account-name", dest="account_name", help="编号、名称或完整账号")
    prepare.add_argument("--parallel-lookups", action="store_true", help="并行查询应用和企业账号")
    _add_body_options(prepare)
    prepare.set_defaults(handler=run_prepare, command="job prepare")

    start = actions.add_parser("start", parents=[common], help="启动一次应用运行")
    start.add_argument(
        "--app-id",
        "--robot-uuid",
        dest="app_id",
        required=True,
        help="应用 uuid（即接口的 robotUuid，不是机器人 uuid）",
    )
    start.add_argument("--account-name", help="机器人完整账号")
    _add_body_options(start)
    start.add_argument("--wait", action="store_true", help="启动后轮询到终态")
    start.add_argument("--first-query-delay", type=int, default=0, help="启动后首次查询前等待的秒数，仅配合 --wait")
    start.add_argument("--interval", type=int, help="轮询间隔秒数，默认取配置 pollIntervalSeconds")
    start.add_argument("--max-wait", type=int, help="最长等待秒数，默认取配置 maxPollSeconds")
    start.set_defaults(handler=run_start, command="job start")

    query = actions.add_parser("query", parents=[common], help="按 jobUuid 查询运行结果")
    query.add_argument("--job-uuid", required=True, help="启动接口返回的 jobUuid")
    query.add_argument("--wait", action="store_true", help="轮询到终态再返回")
    query.add_argument("--interval", type=int, help="轮询间隔秒数，默认取配置 pollIntervalSeconds")
    query.add_argument("--max-wait", type=int, help="最长等待秒数，默认取配置 maxPollSeconds")
    query.set_defaults(handler=run_query, command="job query")


# ---------------------------------------------------------------- 参数解析
def _parse_param(raw: str) -> dict[str, str]:
    name, sep, rest = raw.partition("=")
    if not sep or not name.strip():
        raise ParamError(
            "应用参数格式应为 NAME=VALUE[:TYPE]",
            hint='例如 --param 月份=2026-10 或 --param 页数=10:int。',
        )
    value = rest
    value_type = "str"
    tail, sep2, candidate = rest.rpartition(":")
    if sep2 and candidate in PARAM_TYPES:
        value, value_type = tail, candidate
    return {"name": name.strip(), "value": value, "type": value_type}


def _stringify(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else str(value)


def _load_params_file(path: str) -> list[dict[str, str]]:
    target = Path(path).expanduser()
    if not target.is_file():
        raise ParamError(f"参数文件不存在：{target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ParamError(f"参数文件无法解析：{target}", hint=str(exc)) from exc

    if isinstance(data, dict):
        return [{"name": str(key), "value": _stringify(value), "type": "str"} for key, value in data.items()]
    if not isinstance(data, list):
        raise ParamError("参数文件顶层必须是对象或数组", hint='数组元素形如 {"name":"月份","value":"2026-10"}。')

    params: list[dict[str, str]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ParamError(f"参数文件第 {index + 1} 项缺少 name")
        value_type = str(item.get("type") or "str")
        if value_type not in PARAM_TYPES:
            raise ParamError(f"参数文件第 {index + 1} 项 type 非法：{value_type}")
        params.append(
            {
                "name": item["name"].strip(),
                "value": _stringify(item.get("value")),
                "type": value_type,
            }
        )
    return params


def build_params(args: argparse.Namespace) -> list[dict[str, str]]:
    params = [_parse_param(raw) for raw in (args.param or [])]
    if args.params_file is not None:
        params.extend(_load_params_file(args.params_file))
    if not params:
        return []

    names = [item["name"] for item in params]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise ParamError(f"参数名重复：{', '.join(duplicated)}")

    encoded = json.dumps(params, ensure_ascii=False)
    if len(encoded) > MAX_PARAMS_CHARS:
        raise ParamError(
            f"参数总长度 {len(encoded)} 字符，超过 {MAX_PARAMS_CHARS} 字符上限",
            hint="请拆批调用，或把长文本转成文件类型（type=file）后传 URL。",
        )
    return params


def _check_range(value: int | None, name: str, minimum: int = 60, maximum: int = 950400) -> None:
    if value is None:
        return
    if not (minimum <= value <= maximum):
        raise ParamError(f"{name} 必须在 {minimum}~{maximum} 之间，当前为：{value}")


def _poll_settings(args: argparse.Namespace, config: Config) -> tuple[int, int]:
    interval = args.interval if args.interval is not None else config.poll_interval_seconds
    max_wait = args.max_wait if args.max_wait is not None else config.max_poll_seconds
    if interval < 5:
        raise ParamError(f"--interval 不能小于 5 秒，当前为：{interval}")
    if max_wait < 1:
        raise ParamError(f"--max-wait 必须大于 0 秒，当前为：{max_wait}")
    delay = getattr(args, "first_query_delay", 0)
    if delay < 0 or delay >= max_wait:
        raise ParamError("--first-query-delay 应大于等于 0 并小于最大等待秒数")
    if delay and not args.wait:
        raise ParamError("--first-query-delay 需要同时指定 --wait")
    return interval, max_wait


def _resolve_target(args: argparse.Namespace, config: Config) -> tuple[str, str]:
    for option, value in (("--account-name", args.account_name), ("--robot-group-uuid", args.robot_group_uuid)):
        if value is not None and not value.strip():
            raise ParamError(f"{option} 不能为空")
    auto = bool(getattr(args, "auto_robot", False))
    if auto:
        if args.account_name or args.robot_group_uuid:
            raise ParamError(
                "--auto-robot 不能与 --account-name / --robot-group-uuid 同时使用",
                hint="自动模式会自行选择空闲机器人；如需指定目标，请去掉 --auto-robot。",
            )
        return "", ""

    if args.account_name and args.robot_group_uuid:
        raise ParamError(
            "--account-name 与 --robot-group-uuid 互斥，只能提供一个",
            hint="去掉其中一个后重试。",
        )
    if args.account_name and args.account_name.strip():
        return args.account_name.strip(), ""
    if args.robot_group_uuid and args.robot_group_uuid.strip():
        return "", args.robot_group_uuid.strip()

    account = (config.default_account_name or "").strip()
    group = (config.default_robot_client_group_uuid or "").strip()
    if account and group:
        raise ParamError(
            "配置里的 defaultAccountName 与 defaultRobotClientGroupUuid 互斥",
            hint="清掉其中一个，或用 --account-name / --robot-group-uuid / --auto-robot 显式指定。",
        )
    return account, group


def build_start_body(
    args: argparse.Namespace,
    config: Config,
) -> dict[str, Any]:
    account, group = _resolve_target(args, config)
    if not args.app_id.strip():
        raise ParamError("--app-id 不能为空")
    _check_range(args.wait_timeout_seconds, "--wait-timeout-seconds")
    _check_range(args.run_timeout, "--run-timeout")

    body: dict[str, Any] = {"robotUuid": args.app_id}
    if account:
        body["accountName"] = account
    elif group:
        body["robotClientGroupUuid"] = group

    if args.idempotent_uuid is not None:
        if not args.idempotent_uuid.strip():
            raise ParamError("idempotentUuid 不能为空")
        if len(args.idempotent_uuid) > 36:
            raise ParamError("idempotentUuid 长度不能超过 36 位")
        body["idempotentUuid"] = args.idempotent_uuid
    if args.priority:
        body["priority"] = args.priority
    if args.wait_timeout_seconds is not None:
        body["waitTimeoutSeconds"] = args.wait_timeout_seconds
    if args.run_timeout is not None:
        body["runTimeout"] = args.run_timeout
    if args.execute_scope:
        body["executeScope"] = args.execute_scope

    params = build_params(args)
    if params:
        body["params"] = params
    return body


# ---------------------------------------------------------------- 查询与轮询
def query_once(client: Any, job_uuid: str, *, deadline: float | None = None) -> dict[str, Any]:
    if getattr(client, "timing", None):
        client.timing.values["poll_count"] += 1
    payload = client.request("POST", QUERY_PATH, body={"jobUuid": job_uuid}, deadline=deadline)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise JobFailedError(
            "查询接口未返回任务数据",
            request_id=payload.get("requestId"),
            hint="确认 jobUuid 是否属于当前企业、当前环境。",
        )
    return data


def poll_job(
    client: Any,
    job_uuid: str,
    *,
    interval: int,
    max_wait: int,
    sleep: Callable[[float], None] | None = None,
    first_query_delay: int = 0,
) -> dict[str, Any]:
    deadline = time.monotonic() + max_wait
    sleep = sleep or time.sleep
    if first_query_delay:
        with measure(client, "first_query_delay_ms"):
            sleep(min(first_query_delay, max(0, deadline - time.monotonic())))
    attempts = 0
    job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        attempts += 1
        try:
            job = query_once(client, job_uuid, deadline=deadline)
        except (NetworkError, PollTimeoutError):
            if time.monotonic() < deadline:
                raise
            break
        status = str(job.get("status") or "")
        logger.info("轮询任务第 %d 次，状态=%s", attempts, status if status in APP_STATUS_NAMES else "unknown")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if status in TERMINAL_STATUSES:
            return job
        with measure(client, "poll_sleep_ms"):
            sleep(min(interval, remaining))
    raise PollTimeoutError(
        f"等待已达 {max_wait} 秒（最后状态 {job.get('status') or '未知'}）",
        data={"jobUuid": job_uuid, "job": job, "attempts": attempts},
        hint="可稍后用 `job query --job-uuid ...` 再查，或检查机器人是否离线。",
    )


def _split_failure(job: dict[str, Any], job_uuid: str) -> None:
    status = str(job.get("status") or "")
    if status in TERMINAL_STATUSES and status != "finish":
        raise JobFailedError(
            f"应用运行结束，状态：{status}（{job.get('statusName') or '-'}）",
            request_id=None,
            data={"kind": "job", "jobUuid": job_uuid, "job": job},
            hint="查看 remark 与 screenshotUrl 定位失败原因。",
        )


# ------------------------------------------------------------------ 命令体
def _preview_start(body: dict[str, Any], runtime: Runtime) -> dict:
    return {
        "data": {
            "kind": "request_preview",
            "request": runtime.client.preview(
                "POST", START_PATH, body=body, show_secrets=runtime.show_secrets
            ),
        },
        "meta": {"base_url": runtime.config.base_url, "dry_run": True},
    }


def _preview_auto_start(base_body: dict[str, Any], runtime: Runtime) -> dict:
    followup_body = dict(base_body)
    followup_body["accountName"] = "<selected-account>"
    return {
        "data": {
            "kind": "request_preview",
            "resolution": "auto-robot",
            "request": runtime.client.preview(
                "POST",
                ROBOT_LIST_PATH,
                body={"status": "idle", "page": 1, "size": 100},
                show_secrets=runtime.show_secrets,
            ),
            "followup": runtime.client.preview(
                "POST", START_PATH, body=followup_body, show_secrets=runtime.show_secrets
            ),
            "requested": {"mode": "auto", "queueIfBusy": False},
        },
        "meta": {"base_url": runtime.config.base_url, "dry_run": True},
    }


def _validate_queue(queue_if_busy: bool, auto: bool, account: str | None) -> None:
    if queue_if_busy:
        if auto:
            raise ParamError(
                "--queue-if-busy 不能用于自动选择模式",
                hint="自动模式只选择空闲机器人；如需排队，请指定 --account-name 并加 --queue-if-busy。",
            )
        if not account:
            raise ParamError("--queue-if-busy 只能与 --account-name 一起使用")


def run_start(args: argparse.Namespace, runtime: Runtime) -> dict:
    # 预览与提交只构造一次，避免调度查询后重读参数文件或发现本地错误。
    interval, max_wait = _poll_settings(args, runtime.config)
    with measure(runtime.client, "prepare_ms"):
        body = build_start_body(args, runtime.config)
    if "idempotentUuid" not in body:
        body["idempotentUuid"] = str(uuid.uuid4())
    account = body.get("accountName")
    auto = not (account or body.get("robotClientGroupUuid"))
    queue_if_busy = bool(getattr(args, "queue_if_busy", False))

    _validate_queue(queue_if_busy, auto, account)

    if runtime.dry_run:
        if auto:
            return _preview_auto_start(body, runtime)
        return _preview_start(body, runtime)

    dispatch: dict[str, Any] | None = None
    if auto:
        dispatch = select_robot(runtime.client, args.app_id)
        account = dispatch["accountName"]
    elif account:
        dispatch = select_robot(
            runtime.client,
            args.app_id,
            account_name=account,
            queue_if_busy=queue_if_busy,
        )
        account = dispatch["accountName"]

    if dispatch:
        if not account:
            raise PreconditionError("调度结果缺少机器人账号，已停止启动")
        body["accountName"] = account
    result: dict[str, Any] = {
        "kind": "job_start",
        "submissionStatus": "not_submitted",
        "idempotentUuid": body["idempotentUuid"],
    }
    if dispatch:
        result["dispatch"] = dispatch
    elif getattr(args, "format", None) == "compact":
        result["robotGroupUuid"] = body["robotClientGroupUuid"]
        if "executeScope" in body:
            result["executeScope"] = body["executeScope"]

    def mark_sending() -> None:
        # 仅标记启动请求，不包含在此之前的鉴权和调度查询。
        result["submissionStatus"] = "unknown"

    try:
        payload = runtime.client.request("POST", START_PATH, body=body, before_send=mark_sending)
        result["submissionStatus"] = "unknown"
        result["request_id"] = payload.get("requestId")
        data = payload.get("data")
        job_uuid = data.get("jobUuid") if isinstance(data, dict) else None
        if not isinstance(job_uuid, str) or not job_uuid.strip():
            raise ApiError("启动响应缺少有效的 jobUuid", request_id=result["request_id"])
        result.update(submissionStatus="submitted", jobUuid=job_uuid, idempotentFlag=data.get("idempotentFlag"))

        if args.wait:
            job = poll_job(
                runtime.client, job_uuid, interval=interval, max_wait=max_wait,
                first_query_delay=getattr(args, "first_query_delay", 0),
            )
            result["job"] = job
            _split_failure(job, job_uuid)
        return {"data": result, "meta": runtime.client.last_meta.to_dict()}
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, ToolError):
            error = exc
        elif isinstance(exc, KeyboardInterrupt):
            error = NetworkError("操作已被用户中断")
        else:
            error = ApiError(f"处理启动结果时发生异常（{type(exc).__name__}）")

        if result["submissionStatus"] == "submitted":
            recovery = "任务已提交，请用 job query --job-uuid 查询原任务，不要重复启动。"
        elif result["submissionStatus"] == "not_submitted":
            recovery = "未发送启动请求。"
        else:
            recovery = "提交结果未知，请先核对运行记录，禁止自动重发。确认需要重试时复用原 idempotentUuid。"
        error.data = {**(error.data or {}), **result}
        if result["submissionStatus"] != "unknown" and error.hint:
            recovery += error.hint
        error.hint = recovery
        if error is exc:
            raise
        raise error from exc


def run_query(args: argparse.Namespace, runtime: Runtime) -> dict:
    interval, max_wait = _poll_settings(args, runtime.config)
    if not args.job_uuid.strip():
        raise ParamError("--job-uuid 不能为空")
    if runtime.dry_run:
        return {
            "data": {
                "kind": "request_preview",
                "request": runtime.client.preview(
                    "POST",
                    QUERY_PATH,
                    body={"jobUuid": args.job_uuid},
                    show_secrets=runtime.show_secrets,
                ),
            },
            "meta": {"base_url": runtime.config.base_url, "dry_run": True},
        }

    if args.wait:
        job = poll_job(
            runtime.client,
            args.job_uuid,
            interval=interval,
            max_wait=max_wait,
        )
    else:
        job = query_once(runtime.client, args.job_uuid)

    data = {"kind": "job", "jobUuid": args.job_uuid, "job": job}
    _split_failure(job, args.job_uuid)
    return {"data": data, "meta": runtime.client.last_meta.to_dict()}
