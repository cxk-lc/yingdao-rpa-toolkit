# -*- coding: utf-8 -*-
"""命令层公共设施：全局参数与子命令注册约定。

每个命令模块约定实现：
    register(subparsers, common) -> None
    run(args, runtime) -> dict
"""

from __future__ import annotations

import argparse


def build_common() -> argparse.ArgumentParser:
    """所有叶子命令共享的全局参数。"""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="指定配置文件路径（默认向上查找 .yingdao/config.json）")
    common.add_argument("--base-url", help="API 域名，默认 https://api.yingdao.com")
    common.add_argument("--access-key-id", help="覆盖 YD_ACCESS_KEY_ID（不建议写在脚本里）")
    common.add_argument("--access-key-secret", help="覆盖 YD_ACCESS_KEY_SECRET（不建议写在脚本里）")
    common.add_argument(
        "--access-token",
        help="直接使用已有 accessToken（优先于凭据；也可用 YD_ACCESS_TOKEN 传入，token 不落盘）",
    )
    common.add_argument("--timeout", type=float, help="单次 HTTP 超时秒数，默认 30")
    common.add_argument("--format", choices=["json", "text", "compact"], default="json", help="输出格式，默认 json")
    common.add_argument(
        "--dry-run",
        action="store_true",
        help="只预览，不发请求、不写盘，不能搭配 --save 或 --log-file",
    )
    common.add_argument(
        "--show-secrets",
        action="store_true",
        help="预览中输出密钥原文（仅 json/text 且明确核对时使用，compact 始终掩码）",
    )
    common.add_argument("--save", help="将当前结果另存为 JSON（auth token 禁用）")
    common.add_argument("--log-file", help="把 DEBUG 级日志追加写入指定文件")
    common.add_argument("--debug", action="store_true", help="在 stderr 输出调试日志")
    common.add_argument("--timing", action="store_true", help="在结果中附带分阶段耗时和请求次数")
    common.add_argument("--quiet", action="store_true", help="隐藏常规警告，compact 保留决策警告")
    return common
