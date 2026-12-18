"""列表字段白名单、页内续查和本地汇总。只对脱敏后的条目做展示变换。"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .errors import ParamError

LIST_FIELDS = {
    "account list": ("loginAccount", "name", "accountType"),
    "app list": ("appId", "appName", "version", "supportParam"),
    "app runs": ("id", "runRecordId", "appName", "runStatus", "startTime", "endTime",
                 "runningTime", "remark", "result", "outputs"),
    "robot tasks": ("id", "jobUuid", "robotName", "taskName", "robotClientName", "status",
                    "triggerTime", "startTime", "endTime", "remark", "outputs"),
}
EXTRA_FIELDS = {
    "account list": ("userUuid", "accountTypeName", "role", "roleName", "latestLoginTime", "expiredTime"),
    "app list": ("appType", "appTypeName", "ownerName", "ownerAccount", "updateTime"),
    "app runs": ("appId", "runStatusName", "statusName", "startMode", "startModeName", "updateTime"),
    "robot tasks": ("robotUuid", "robotClientUuid", "statusName", "scheduleUuid"),
}
POSITION = {"app list": "page", "account list": "page", "app runs": "minId", "robot tasks": "cursorId"}


def add_options(parser: argparse.ArgumentParser, command: str, default_size: int):
    parser.set_defaults(default_size=default_size)
    selectors = parser.add_mutually_exclusive_group()
    selectors.add_argument("--fields", help="逗号分隔，可选 " + ",".join(LIST_FIELDS[command] + EXTRA_FIELDS[command]))
    selectors.add_argument("--summary", action="store_true", help="仅统计已拉取记录，不受 --limit 限制")
    parser.add_argument("--limit", type=int, help="最多返回的明细条数，不修改接口页大小")
    parser.add_argument("--offset", type=int, default=0, help="按 resume.offset 跳过起始页已读记录")


def validate(args):
    if args.command not in LIST_FIELDS:
        return
    if args.limit is not None and args.limit < 1:
        raise ParamError("--limit 必须大于等于 1")
    if args.offset < 0 or args.offset >= (args.size or args.default_size):
        raise ParamError("--offset 必须非负且小于页大小")
    if args.fields is not None:
        fields = tuple(key.strip() for key in args.fields.split(","))
        allowed = LIST_FIELDS[args.command] + EXTRA_FIELDS[args.command]
        if not all(key in allowed for key in fields):
            raise ParamError("--fields 包含不支持的字段", hint="可选字段 " + ",".join(allowed))
        args.fields = fields


def enabled(args):
    return args.command in LIST_FIELDS and not args.dry_run and (
        args.format == "compact" or args.fields or args.summary or args.limit is not None or args.offset
    )


@dataclass
class Window:
    """最后一页的请求位置和去重前的下标，用于从第一条未展示的记录续读。"""
    position: int | None
    before: int
    size: int
    indices: list[int]
    stop: str | None = None

    @classmethod
    def collect(cls, position, items, rows, *, seen=None, fallback=None, view=None):
        window = cls(position, len(items), len(rows), [])
        # 下标相对于按相同 --all 选项重取本页后的结果。
        # 页间重叠要计入偏移，页内重复会再次去重，不能计入偏移。
        local_ids = set()
        index = -1
        for row in rows:
            if not isinstance(row, dict):
                continue
            if seen is not None:
                key = row.get("id")
                if key is None:
                    key = row.get(fallback)
                if key is not None:
                    key = str(key)
                    if key in local_ids:
                        continue
                    local_ids.add(key)
                    if key in seen:
                        index += 1
                        continue
                    seen.add(key)
            index += 1
            window.indices.append(index)
            items.append(view(row) if view else row)
        return window

    def reached_limit(self, args):
        limit = getattr(args, "limit", None)
        return limit is not None and not args.summary and self.before + len(self.indices) >= args.offset + limit


def _number(value):
    try:
        return int(value) if value is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def more_pages(page, current, count, size, covered):
    """优先参考接口页数，其次参考总数，最后才用短页判断。"""
    pages = _number(page.get("pages"))
    total = _number(page.get("total"))
    if pages is not None and current is not None:
        return current < pages
    if total is not None and covered is not None:
        return covered < total
    return count >= size


def _continuation(command, data, window):
    """返回下一页位置或无法证明完整的原因。缺失的总量不按当前页计数。"""
    req = data["requested"]
    page = data.get("page", {})
    size = req["size"]
    if command == "robot tasks":
        cursor = data["cursor"]
        if cursor["hasData"] is False:
            return None, None
        next_pos = _number(cursor["nextId" if req["direction"] == "next" else "preId"])
        if cursor["hasData"] is not True and next_pos is None:
            return None, "unknown_has_data"
    elif command == "app runs":
        current = _number(page.get("page"))
        covered = len(data["items"]) if req["minId"] == 0 else None
        if not more_pages(page, current, window.size, size, covered):
            return None, None
        next_pos = _number(data["nextMinId"]) or None
    else:
        covered = (req["page"] - 1) * size + len(data["items"])
        if not more_pages(page, window.position, window.size, size, covered):
            return None, None
        next_pos = window.position + 1
    if next_pos is None:
        return None, "missing_cursor"
    if next_pos == window.position or window.stop == "cursor_stalled":
        return None, "cursor_stalled"
    return next_pos, window.stop or "more_pages"


def _counts(command, rows):
    if command == "app list":
        return Counter("supported" if row.get("supportParam") is True else
                       "unsupported" if row.get("supportParam") is False else "unknown" for row in rows)
    if command == "account list":
        key, allowed = "accountType", ("basic", "senior")
    else:
        from .commands.job import APP_STATUS_CODES
        key = "runStatus" if command == "app runs" else "status"
        allowed = APP_STATUS_CODES
    # 只允许已知枚举成为 JSON 键，避免未知状态覆盖 complete、total 等元数据。
    return Counter(row[key] if row.get(key) in allowed else "unknown" for row in rows)


def project(args, data: dict[str, Any], window: Window | None):
    command, req, rows = args.command, data["requested"], data["items"]
    key = POSITION[command]
    start = req[key]
    if window is None:
        window = Window(start, 0, len(rows), list(range(len(rows))))
    total = _number(data.get("page", {}).get("total"))
    next_pos, reason = _continuation(command, data, window)
    from_start = start == {"page": 1, "minId": 0, "cursorId": None}[key]
    if from_start and reason is None:
        if total is not None and total != len(rows):
            reason = "inconsistent_total"
        elif total is None:
            total = len(rows)

    if args.offset > len(rows) or args.offset >= req["size"]:
        raise ParamError("--offset 超出本次可读取的范围，请核对起点和页大小")
    end = len(rows) if args.summary or args.limit is None else min(len(rows), args.offset + args.limit)
    shown = rows[args.offset:end]
    resume = {}
    if end < len(rows):
        # 页中截断必须重取该页，不能直接用服务端页尾游标。
        resume = {key: window.position, "offset": window.indices[end - window.before]}
        reason = "limit"
    elif next_pos is not None:
        resume = {key: next_pos}
    if not reason and (not from_start or args.offset):
        reason = "partial_start"

    result = {"total": total, "complete": reason is None, "truncated": reason is not None}
    if reason:
        result["reason"] = reason
    if resume:
        resume["size"] = req["size"]
        if key == "cursorId":
            resume["direction"] = req["direction"]
        result["resume"] = resume
        if key == "page":
            result["nextPage"] = resume[key]
        if key == "minId":
            result["nextMinId"] = resume[key]
    if key == "cursorId":
        result["cursor"] = data["cursor"]
    if args.summary:
        result.update(counted=len(shown), **_counts(command, shown))
        result["scope"] = {key: start, "size": req["size"], "pages": req.get("fetchedPages", 1)}
        if args.offset:
            result["scope"]["offset"] = args.offset
        if key == "cursorId":
            result["scope"]["direction"] = req["direction"]
        if args.limit is not None:
            result["limitIgnored"] = True
    else:
        fields = args.fields or (LIST_FIELDS[command] if args.format == "compact" else None)
        result["returned"] = len(shown)
        result["items"] = [{k: row[k] for k in fields if k in row} for row in shown] if fields else shown
    return result
