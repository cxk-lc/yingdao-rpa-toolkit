# -*- coding: utf-8 -*-
"""CLI 装配层：解析参数 → 组装配置与客户端 → 执行命令 → 统一输出。

这一层只做编排与兜底：任何异常都必须收敛成一条 JSON + 固定退出码，
保证调用方（人或 AI）拿到的永远是可解析的结果。
"""

from __future__ import annotations

from contextlib import nullcontext
import argparse
import os
import re
import sys
import time
from typing import Any, Sequence

from . import __version__, projection
from .client import YingDaoClient
from .commands import register_all
from .commands.common import build_common
from .config import load_config
from .errors import ApiError, NetworkError, ParamError, ToolError
from .logging_setup import get_logger, setup_logging
from .output import emit, make_error, make_success, normalize_meta, now_iso
from .runtime import Runtime
from .timing import Timings
from .utils import redact_diagnostics

logger = get_logger("cli")


class JsonArgumentParser(argparse.ArgumentParser):
    """参数错误也走统一 JSON 输出，而不是 argparse 默认的纯文本退出。"""

    def error(self, message: str) -> None:  # type: ignore[override]
        # argparse 的原始报错可能包含用户输入的完整参数值。
        option = re.search(r"--[a-z][a-z-]*", message)
        name = option.group() if option and option.group() in self._option_string_actions else ""
        raise ParamError(
            f"命令参数无效或缺失 {name}".strip(),
            hint="运行 `python scripts/yd.py <命令> --help` 查看可用参数。",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(
        prog="yd.py",
        description="影刀 RPA 开放 API 命令行工具（Skill + Python CLI）",
    )
    parser.add_argument("--version", action="version", version=f"yingdao-rpa-toolkit {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<命令>")
    register_all(subparsers, build_common())
    return parser


def _guess_command(argv: Sequence[str], args: argparse.Namespace | None) -> str:
    if args is not None and getattr(args, "command", None):
        return str(args.command)
    command = " ".join(argv[:2])
    known = {
        "auth token", "auth check", "config show", "config init", "robot info",
        "robot tasks", "robot recommend", "account list", "app list", "app runs",
        "job prepare", "job start", "job query",
    }
    return command if command in known else ""


def main(argv: list[str] | None = None) -> int:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()

    started_at = now_iso()
    started = time.perf_counter()
    args: argparse.Namespace | None = None
    clean = redact_diagnostics
    # 参数解析失败时仍遵守显式指定的单行 JSON 格式。
    fmt = "compact" if "--format=compact" in argv_list or any(
        pair == ("--format", "compact") for pair in zip(argv_list, argv_list[1:])
    ) else "json"
    timing = Timings() if "--timing" in argv_list else None

    try:
        args = parser.parse_args(argv_list)
        fmt = args.format
        projection.validate(args)
        if args.dry_run and (args.save is not None or args.log_file is not None):
            raise ParamError("--dry-run 不写盘，不能与 --save 或 --log-file 同用")
        if args.command == "auth token" and args.save:
            # 在发请求前拦截，且后续错误输出也不落盘
            raise ParamError(
                "auth token 不允许 --save：accessToken 不落盘",
                hint="请把 stdout 中的 access_token 直接传给下一条命令的 --access-token，"
                "或写入进程环境变量 YD_ACCESS_TOKEN。",
            )
        setup_logging(
            level="debug" if args.debug else "warning",
            log_file=args.log_file,
        )
        with timing.stage("config_ms") if timing else nullcontext():
            config = load_config(args)
        access_token = (args.access_token or os.environ.get("YD_ACCESS_TOKEN", "")).strip()
        if access_token:
            logger.debug("使用调用方传入的 accessToken（仅内存，不落盘）")
        client = YingDaoClient(config, access_token=access_token)
        if timing:
            client.timing = timing
        clean = getattr(client, "clean_diagnostics", redact_diagnostics)
        runtime = Runtime(
            config=config,
            client=client,
            dry_run=args.dry_run,
            quiet=args.quiet,
            show_secrets=bool(args.show_secrets and fmt != "compact"),
        )
        logger.debug("生效配置：%r", config)

        result: dict[str, Any] = args.handler(args, runtime) or {}
        exit_code = int(result.get("exit_code", 0))
        if projection.enabled(args):
            result["data"] = projection.project(args, clean(result["data"]), result.get("window"))
        elif fmt == "compact" and args.dry_run and result.get("data", {}).get("kind") == "request_preview":
            result["data"] = clean(result["data"])
        payload = make_success(
            command=str(args.command),
            data=result.get("data"),
            warnings=[] if args.quiet and fmt != "compact" else list(result.get("warnings") or []),
            meta=normalize_meta(result.get("meta") or client.last_meta.to_dict()),
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
    except ToolError as exc:
        exit_code = exc.exit_code
        payload = make_error(
            command=_guess_command(argv_list, args),
            error=exc,
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
    except KeyboardInterrupt:
        error = NetworkError("操作已被用户中断", hint="先核对操作状态。启动任务请查询运行记录，避免重复提交。")
        exit_code = error.exit_code
        payload = make_error(
            command=_guess_command(argv_list, args),
            error=error,
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:  # 兜底：保证 stdout 仍是可解析的 JSON
        error = ApiError(
            f"未预期错误：{type(exc).__name__}",
            hint="请记录命令名称、退出码及 request_id，不要提交完整命令或敏感参数。",
        )
        exit_code = error.exit_code
        payload = make_error(
            command=_guess_command(argv_list, args),
            error=error,
            started_at=started_at,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    if timing:
        payload["timings"] = timing.snapshot(payload, compact=fmt == "compact")
    if not payload["ok"]:
        if fmt == "compact" and args and args.command == "job query" and args.job_uuid.strip():
            payload["data"] = {"jobUuid": args.job_uuid, **(payload["data"] or {})}
        if fmt == "compact" and args and args.command == "job start" and args.idempotent_uuid:
            payload["data"].setdefault("idempotentUuid", args.idempotent_uuid)
        payload["error"] = clean(payload["error"])
        payload["data"] = clean(payload["data"])
        info = payload["error"]
        print(f"✗ [{info['type']}] {info['message']}", file=sys.stderr)
        if info["hint"]:
            print(f"  提示：{info['hint']}", file=sys.stderr)
    elif args.command not in ("config show", "config init", "auth token", "auth check") and not args.dry_run:
        # 列表、备注和业务输出都可能回显凭据，在筛选和保存之前清理。
        if not projection.enabled(args):
            payload["data"] = clean(payload["data"])
        payload["warnings"] = clean(payload["warnings"])
        payload["meta"] = clean(payload["meta"])

    save_path = getattr(args, "save", None) if args is not None else None
    if getattr(args, "command", "") == "auth token" or getattr(args, "dry_run", False):
        save_path = None
    try:
        emit(payload, fmt=fmt, save_path=save_path)
    except OSError as exc:
        print(f"✗ 结果写出失败：{type(exc).__name__}", file=sys.stderr)
        return 1
    return exit_code
