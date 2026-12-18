"""只读调度准备。复用列表翻页、参数校验和客户端预览，不选择或预占机器人。"""
from __future__ import annotations

import argparse
import uuid
from dataclasses import replace
from typing import Any

from ..accounts import resolve_account_name, robot_number
from ..errors import ParamError, PreconditionError
from ..runtime import Runtime
from ..timing import measure
from . import app
from .account import ACCOUNT_LIST_PATH, match_accounts, query_accounts
from .job import START_PATH, _validate_queue, build_start_body


def _application(name: str, runtime: Runtime) -> dict[str, Any]:
    options = argparse.Namespace(app_name=name, app_id=None, owner=None, page=1,
                                 size=100, all=True, max_pages=app.DEFAULT_MAX_PAGES)
    result = app.run_list(options, runtime)
    if result.get("warnings"):
        raise PreconditionError("应用结果超过查询上限，请提供应用 ID")
    total = app._to_int(result["data"]["page"].get("total"))
    if total is not None and total != result["data"]["count"]:
        raise PreconditionError("应用结果不完整，请提供应用 ID")
    candidates = {}
    for row in result["data"]["items"]:
        if row.get("appName") != name:
            continue
        identity = row.get("appId")
        if not isinstance(identity, str) or not identity.strip():
            raise PreconditionError("匹配应用缺少有效的应用 ID")
        candidates[identity] = {k: row.get(k) for k in ("appId", "appName", "version", "supportParam")}
    if len(candidates) != 1:
        raise PreconditionError(
            "应用名称不唯一，请指定应用 ID" if candidates else "未找到名称完全一致的应用",
            data={"reason": "ambiguous_app" if candidates else "app_not_found",
                  "candidates": list(candidates.values())[:20]},
        )
    return next(iter(candidates.values()))


def _complete(login: str) -> str:
    try:
        if login.count("@") > 1:
            raise ValueError("机器人账号包含多个 @")
        return resolve_account_name(login)
    except ValueError as exc:
        raise ParamError(str(exc)) from exc


def _account(name: str, runtime: Runtime) -> str:
    number = robot_number(name)
    rows = query_accounts(runtime.client, number or name, require_complete=True)
    if number:
        matches = []
        for row in rows:
            labels = (str(row.get("name") or ""), str(row.get("loginAccount") or "").partition("@")[0])
            numbers = {robot_number(value) for value in labels} - {None}
            if number in numbers:
                if len(numbers) > 1:
                    raise PreconditionError("账号与显示名称的机器人编号冲突，请提供完整账号")
                matches.append(row)
    else:
        matches = match_accounts(rows, name)
    accounts = sorted({str(row.get("loginAccount") or "").strip() for row in matches})
    if len(accounts) != 1 or not accounts[0]:
        raise PreconditionError(
            "机器人匹配不唯一，请指定完整账号" if accounts else "未找到匹配的机器人账号",
            data={"reason": "ambiguous_robot" if accounts else "robot_not_found",
                  "candidates": accounts[:20]},
        )
    return _complete(accounts[0])


def _parallel(name: str, account: str, runtime: Runtime):
    from concurrent.futures import ThreadPoolExecutor

    worker = runtime.client.lookup_client()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_account, account, replace(runtime, client=worker))
            application = _application(name, runtime)
            return application, future.result()
    finally:
        # 离开线程池后再合并，失败时同样保留已发生的请求和耗时。
        if runtime.client.timing and worker.timing:
            runtime.client.timing.merge(worker.timing)


def run_prepare(args: argparse.Namespace, runtime: Runtime) -> dict:
    client = runtime.client
    with measure(client, "prepare_ms"):
        name = (args.app_name or "").strip()
        if args.app_name is not None and not name:
            raise ParamError("--app-name 不能为空")
        local = argparse.Namespace(**vars(args))
        local.app_id = "<appId>" if name else args.app_id.strip()
        body = build_start_body(local, runtime.config)
        body.setdefault("idempotentUuid", str(uuid.uuid4()))
        account = body.get("accountName", "")
        group = body.get("robotClientGroupUuid")
        auto = not (account or group)
        _validate_queue(args.queue_if_busy, auto, account)
        if args.execute_scope and not group:
            raise ParamError("--execute-scope 仅适用于分组")
        needs_account = bool(account and "@" not in account)
        if account and not needs_account:
            body["accountName"] = _complete(account)

    if runtime.dry_run:
        lookups = []
        if name:
            lookups.append(client.preview("POST", app.APP_LIST_PATH,
                                          body={"appName": name, "page": "1", "size": "100"}))
        if needs_account:
            lookups.append(client.preview("GET", ACCOUNT_LIST_PATH,
                                          query={"accountKeyword": robot_number(account) or account,
                                                 "page": 1, "size": 100}))
            body["accountName"] = "<loginAccount>"
        if auto:
            body["accountName"] = "<selected-account>"
        return {
            "data": {"kind": "request_preview", "lookups": lookups, "ready": False,
                     "submissionStatus": "not_submitted",
                     "request": client.preview("POST", START_PATH, body=body,
                                               show_secrets=runtime.show_secrets)},
            "meta": {"base_url": runtime.config.base_url, "dry_run": True},
        }

    parallel = bool(args.parallel_lookups and name and needs_account)
    if parallel:
        application, account = _parallel(name, account, runtime)
    else:
        application = _application(name, runtime) if name else {"appId": body["robotUuid"]}
    if body.get("params") and application.get("supportParam") is False:
        raise PreconditionError("此应用不支持传参，请核对应用或移除参数")
    if needs_account and not parallel:
        account = _account(account, runtime)

    with measure(client, "prepare_ms"):
        body["robotUuid"] = application["appId"]
        if account:
            body["accountName"] = account
        if auto:
            body["accountName"] = "<selected-account>"
        request = client.preview("POST", START_PATH, body=body)
        return {
            "data": {
                "kind": "job_prepare", "ready": True, "submissionStatus": "not_submitted",
                "application": application, "parallelLookups": parallel,
                "robot": {"mode": "auto" if auto else "group" if group else "specified",
                          "accountName": account or None, "robotGroupUuid": group,
                          "queueIfBusy": args.queue_if_busy},
                "params": request["body"].get("params", []),
                "idempotentUuid": body["idempotentUuid"], "request": request,
            },
            "meta": client.last_meta.to_dict() if name or needs_account else {
                "base_url": runtime.config.base_url, "dry_run": False,
            },
        }
