# -*- coding: utf-8 -*-
"""通用小工具：脱敏与时间格式化。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any


def mask_secret(value: str | None, keep: int = 4) -> str:
    """把密钥/令牌变成 `abcd****wxyz`，长度不足时整体隐藏。"""
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "****"
    return f"{value[:keep]}****{value[-keep:]}"


def now_iso() -> str:
    """本地时区的 ISO 时间，精确到秒。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_timestamp(value: str | int | None, *, field: str = "时间") -> int | None:
    """把秒级时间戳或常见日期写法转换成秒级时间戳。

    支持：`1710000000`、`2026-01-01`、`2026-01-01 12:30:00`、ISO 8601。
    不带时区的写法按本机时区解释。
    """
    if value is None:
        return None
    if isinstance(value, int):
        return value

    text = str(value).strip()
    if not text:
        return None
    if text.lstrip("-").isdigit():
        number = int(text)
        if abs(number) >= 10**12:
            raise ValueError(
                f"{field} 看起来是毫秒时间戳，接口需要秒级；请除以 1000 后再传"
            )
        return number

    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError as exc:
            raise ValueError(
                f"{field} 格式无法识别：{value}；"
                "支持秒级时间戳、YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS"
            ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return int(parsed.timestamp())


def parse_datetime_text(value: str | None, *, field: str = "时间") -> str | None:
    """把常见日期写法规范成接口需要的 `YYYY-MM-DD HH:MM:SS`。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            f"{field} 格式无法识别：{value}；支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS"
        ) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone()
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


# 预览默认掩码：命中这些词根的字段整体隐藏，accessKeyId 这类标识保留首尾各 4 位
FULL_MASK_WORDS = (
    "secret", "password", "passwd", "pwd", "token", "credential", "apikey",
    "密码", "口令", "密钥", "秘钥", "令牌", "凭证", "验证码",
)
PARTIAL_MASK_WORDS = ("accesskeyid", "accesskey", "appkey")

_SECRET_ASSIGNMENT = re.compile(
    r"""(?i)((?:secret|password|passwd|pwd|token|credential|api[_ -]?key|access[_ -]?key(?:id)?|"""
    r"""密码|口令|密钥|秘钥|令牌|凭证|验证码)["']?\s*[:=：]\s*|bearer\s+)"""
    r"""(?:"[^"]*"|'[^']*'|[^\s&;,，；}]+)"""
)


def redact_text(text: str, secrets: tuple[str, ...] = ()) -> str:
    """清理诊断消息中的明文回显与带标签的凭据。"""
    for secret in secrets:
        if len(secret) >= 4:
            text = text.replace(secret, "***")
        elif secret:
            text = re.sub(r"(?<!\w)" + re.escape(secret) + r"(?!\w)", "***", text)
    return _SECRET_ASSIGNMENT.sub(r"\1***", text)


def redact_diagnostics(value: Any, secrets: tuple[str, ...] = ()) -> Any:
    """同时处理结构化字段与接口备注、错误消息等自由文本。"""
    def clean(item: Any, *, business: bool = False) -> Any:
        if isinstance(item, dict):
            result = {}
            for key, v in item.items():
                # 业务输出可以任意命名，不能用 status、reason 等控制字段绕过脱敏。
                nested = business or key in {"outputs", "result", "inputs", "params", "items"}
                preserve = not nested and key in {
                    "submissionStatus", "jobUuid", "idempotentUuid", "kind", "type", "reason", "status",
                }
                result[key] = v if preserve and isinstance(v, str) else clean(v, business=nested)
            return result
        if isinstance(item, list):
            return [clean(v, business=business) for v in item]
        if isinstance(item, str):
            return redact_text(item, secrets)
        return item

    return clean(sanitize_for_preview(value))


def _mask_field(key: str, value: Any) -> Any:
    lowered = re.sub(r"[\s_-]", "", str(key).lower())
    if any(word in lowered for word in FULL_MASK_WORDS):
        return "***" if value else ""
    if any(word in lowered for word in PARTIAL_MASK_WORDS):
        return mask_secret(str(value)) if value else ""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            nested = json.loads(value)
        except (ValueError, RecursionError):
            return value
        masked = sanitize_for_preview(nested)
        if masked != nested:
            return json.dumps(masked, ensure_ascii=False)
    return sanitize_for_preview(value)


def sanitize_for_preview(value: Any, *, show_secrets: bool = False) -> Any:
    """递归掩码预览内容：默认隐藏密钥，只有显式要求原文时才原样返回。

    - `secret` / `token` 一类字段整体显示为 `***`；
    - `accessKeyId` 一类标识保留首尾各 4 位，便于核对是哪把密钥。
    """
    if show_secrets:
        return value
    if isinstance(value, dict):
        # 影刀 params、inputs、outputs 把真实参数名保存在 name 中。
        return {
            key: _mask_field(value.get("name") if key == "value" and value.get("name") else key, item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_for_preview(item) for item in value]
    return value


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """按 key 名脱敏字典中的敏感字段，用于日志与调试输出。"""
    sensitive = ("secret", "token", "password", "accesskey")
    result: dict[str, Any] = {}
    for key, value in data.items():
        if any(word in key.lower() for word in sensitive):
            result[key] = "***" if value else ""
        else:
            result[key] = value
    return result
