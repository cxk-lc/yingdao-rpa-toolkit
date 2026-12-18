"""按命令整理已脱敏的结果。不得将精简预览当作启动请求。"""
from __future__ import annotations

from typing import Any

Record = dict[str, Any]


def _pick(row: Record, *fields: str) -> Record:
    # 按键是否存在筛选，保留业务上的 false、0、空容器和 null。
    return {k: row[k] for k in fields if k in row}


def _candidate(row: Record) -> Record:
    return _pick(row, "accountName", "status", "successCount", "reason", "remark")


def _prepare(data: Record, meta: Record) -> Record:
    robot = data["robot"]
    result = {
        **_pick(data, "ready", "submissionStatus"),
        "base_url": meta["base_url"],
        **_pick(data["application"], "appId", "appName"),
        **_pick(robot, "mode", "queueIfBusy"),
        **_pick(data, "params", "idempotentUuid"),
        **_pick(data["request"]["body"], "priority", "waitTimeoutSeconds", "runTimeout", "executeScope"),
    }
    if robot["mode"] == "specified":
        result["accountName"] = robot["accountName"]
    elif robot["mode"] == "group":
        result["robotGroupUuid"] = robot["robotGroupUuid"]
    return result


def _job(data: Record) -> Record:
    result = _pick(data, "submissionStatus", "idempotentUuid", "idempotentFlag", "jobUuid",
                   "robotGroupUuid", "executeScope")
    dispatch = data.get("dispatch") or {}
    if dispatch:
        result.update(_pick(dispatch, "accountName", "reason"))
        if dispatch.get("warnings"):
            result["warnings"] = dispatch["warnings"]
    job = data.get("job") or {}
    result.update(_pick(job, "status", "robotName", "startTime", "endTime", "outputs",
                        "result", "errorMessage", "remark", "screenshotUrl"))
    if job.get("robotClientName"):
        if "accountName" in result and result["accountName"] != job["robotClientName"]:
            result["robotClientName"] = job["robotClientName"]
        else:
            result["accountName"] = job["robotClientName"]
    params = job.get("robotParams")
    if isinstance(params, dict) and "outputs" in params:
        if "outputs" in job and params["outputs"] != job["outputs"]:
            result["robotParams"] = {"outputs": params["outputs"]}
        else:
            result["outputs"] = params["outputs"]
    return result


def _success(command: str, data: Record, meta: Record) -> Record:
    if data.get("kind") == "request_preview":
        return data
    if command == "job prepare":
        return _prepare(data, meta)
    if command in ("job start", "job query"):
        return _job(data)
    if command == "config init":
        return {**_pick(data, "path", "scope"), "created": True}
    if command == "config show":
        return {
            **_pick(data, "base_url", "source", "sources", "blocked_fields", "default_account_name",
                    "default_robot_client_group_uuid", "enterprise_suffix"),
            "credentialsConfigured": bool(data["access_key_id"] and data["access_key_secret"]),
        }
    if command in ("auth check", "auth token"):
        # 完整令牌只通过原有 json / text 管道传递。
        return _pick(data, "base_url", "expires_in", "expires_at", "source", "config_source", "persisted")
    if command == "robot info":
        robot, requested = data["robot"], data["requested"]
        return {
            "accountName": robot.get("robotClientName") or requested.get("accountName"),
            **_pick(robot, "robotClientUuid", "status", "online", "idle", "description", "remark"),
            **_pick(requested, "fallback"),
        }
    if command == "robot recommend":
        selected = data.get("recommendation")
        return {
            "appId": data["appId"],
            "recommendation": _candidate(selected) if selected else None,
            "idleCandidates": [_candidate(r) for r in data["idleCandidates"]],
            "busyCandidates": [_candidate(r) for r in data["busyCandidates"]],
        }
    # 列表已在统一脱敏之后由 projection 处理，不能再次裁剪显式指定的字段。
    return data


def compact_payload(payload: Record) -> Record:
    result = _pick(payload, "schema_version", "ok", "command", "timings")
    data = payload["data"]
    if payload["ok"]:
        result["data"] = _success(payload["command"], data, payload["meta"])
        if payload["meta"].get("dry_run"):
            result["dry_run"] = True
    else:
        result["error"] = {k: v for k, v in payload["error"].items() if v is not None}
        # 故障保留原任务、诊断、建议及恢复信息，仅去掉决策中的设备详情。
        if isinstance(data, dict) and data.get("kind") == "dispatch_decision":
            data = dict(data)
            for key in ("idleCandidates", "onlineCandidates", "robots"):
                if key in data:
                    data[key] = [_candidate(r) for r in data[key]]
            if "requestedRobot" in data:
                data["requestedRobot"] = _candidate(data["requestedRobot"])
        result["data"] = data
    if payload["warnings"]:
        result["warnings"] = payload["warnings"]
    return result
