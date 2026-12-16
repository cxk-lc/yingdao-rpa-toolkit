# -*- coding: utf-8 -*-
"""配置管理：命令行 > 环境变量 > 项目级 > 用户级。

项目级配置位于从当前目录向上最近的 `.yingdao/config.json`；
用户级配置位于 `~/.yingdao/config.json`。命令行参数优先级最高，
便于一次性的临时覆盖。密钥只从这些来源读取，不写回文件。
"""

from __future__ import annotations

import json
import os
import math
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any, Mapping

from .accounts import normalize_suffix
from .errors import CONFIG_HINT, ConfigError
from .utils import mask_secret

DEFAULT_BASE_URL = "https://api.yingdao.com"
CONFIG_DIRNAME = ".yingdao"
CONFIG_FILENAME = "config.json"
MAX_UPWARD_LEVELS = 8

CONFIG_TEMPLATE: dict[str, Any] = {
    "baseUrl": DEFAULT_BASE_URL,
    "accessKeyId": "<在此填写 accessKeyId>",
    "accessKeySecret": "<在此填写 accessKeySecret>",
    "timeoutSeconds": 30,
    "pollIntervalSeconds": 30,
    "maxPollSeconds": 1800,
    "defaultAccountName": "",
    "defaultRobotClientGroupUuid": "",
    "enterpriseSuffix": "",
}


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_BASE_URL
    access_key_id: str = ""
    access_key_secret: str = ""
    timeout_seconds: float = 30.0
    poll_interval_seconds: int = 30
    max_poll_seconds: int = 1800
    default_account_name: str = ""
    default_robot_client_group_uuid: str = ""
    enterprise_suffix: str = ""
    source: str = ""
    config_path: str = ""
    sources: dict[str, str] = field(default_factory=dict)
    blocked_fields: tuple[str, ...] = ()

    def __repr__(self) -> str:
        # 避免密钥随日志或异常堆栈泄漏
        return (
            f"Config(base_url={self.base_url!r}, access_key_id={mask_secret(self.access_key_id)!r}, "
            f"access_key_secret='***', source={self.source!r})"
        )

    def public_view(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "access_key_id": mask_secret(self.access_key_id),
            "access_key_secret": "***" if self.access_key_secret else "",
            "timeout_seconds": self.timeout_seconds,
            "poll_interval_seconds": self.poll_interval_seconds,
            "max_poll_seconds": self.max_poll_seconds,
            "default_account_name": self.default_account_name,
            "default_robot_client_group_uuid": self.default_robot_client_group_uuid,
            "enterprise_suffix": self.enterprise_suffix,
            "source": self.source,
            "config_path": self.config_path,
            "sources": self.sources,
            "blocked_fields": list(self.blocked_fields),
        }


def find_project_config(start: Path | None = None) -> Path | None:
    """从 start 向上逐级查找 `.yingdao/config.json`。

    用户级配置位于 `~/.yingdao/config.json`，不能在向上查找时被误判为项目配置；
    否则从用户目录下的任意子目录执行都会把用户配置标成 project。
    """
    current = (start or Path.cwd()).resolve()
    user_path = user_config_path().resolve()
    home = Path.home().resolve()
    for _ in range(MAX_UPWARD_LEVELS):
        if current == home:
            break
        candidate = current / CONFIG_DIRNAME / CONFIG_FILENAME
        if candidate.is_file() and candidate.resolve() != user_path:
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def user_config_path() -> Path:
    return Path.home() / CONFIG_DIRNAME / CONFIG_FILENAME


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"配置文件无法解析：{path}", hint=str(exc)) from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是 JSON 对象：{path}")
    return data


def _env_layer(env: Mapping[str, str]) -> dict[str, Any]:
    return {
        "baseUrl": env.get("YD_BASE_URL"),
        "accessKeyId": env.get("YD_ACCESS_KEY_ID"),
        "accessKeySecret": env.get("YD_ACCESS_KEY_SECRET"),
        "timeoutSeconds": env.get("YD_TIMEOUT"),
        "pollIntervalSeconds": env.get("YD_POLL_INTERVAL"),
        "maxPollSeconds": env.get("YD_MAX_POLL_SECONDS"),
        "defaultAccountName": env.get("YD_DEFAULT_ACCOUNT_NAME"),
        "defaultRobotClientGroupUuid": env.get("YD_DEFAULT_ROBOT_GROUP_UUID"),
        "enterpriseSuffix": env.get("YD_ENTERPRISE_SUFFIX"),
    }


def _cli_layer(args: Any) -> dict[str, Any]:
    if args is None:
        return {}
    return {
        "baseUrl": getattr(args, "base_url", None),
        "accessKeyId": getattr(args, "access_key_id", None),
        "accessKeySecret": getattr(args, "access_key_secret", None),
        "timeoutSeconds": getattr(args, "timeout", None),
        "defaultAccountName": getattr(args, "account_name", None),
    }


def _positive_float(value: Any, field_name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{field_name} 必须是数字，当前为：{value!r}") from exc
    if not math.isfinite(number) or number <= 0:
        raise ConfigError(f"{field_name} 必须大于 0，当前为：{value!r}")
    return number


def _positive_int(value: Any, field_name: str, minimum: int = 1) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{field_name} 必须是整数，当前为：{value!r}") from exc
    if number < minimum:
        raise ConfigError(f"{field_name} 不能小于 {minimum}，当前为：{value!r}")
    return number


def _origin(raw: Any) -> str:
    """仅允许 API 源地址。错误中不回显可能带认证信息的原始 URL。"""
    text = str(raw).strip().rstrip("/")
    try:
        url = urlsplit(text)
        host, port = url.hostname, url.port
    except ValueError as exc:
        raise ConfigError("baseUrl 地址或端口无效") from exc
    if url.scheme not in ("https", "http") or not host:
        raise ConfigError("baseUrl 必须以 https:// 或 http:// 开头")
    if (url.path or url.username is not None or any(c in text for c in "?#\\%")
            or any(c.isspace() for c in text) or port == 0):
        raise ConfigError("baseUrl 只填域名和可选端口，不要带接口路径、账号或查询参数")
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if url.scheme == "https" else 80
    suffix = f":{port}" if port and port != default_port else ""
    return f"{url.scheme}://{host}{suffix}"


def load_config(
    args: Any = None,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Config:
    """按优先级合并四层配置并完成校验。"""
    env = os.environ if env is None else env
    explicit = getattr(args, "config", None) if args is not None else None

    if explicit:
        project_path: Path | None = Path(explicit).expanduser()
        if not project_path.is_file():
            raise ConfigError(f"指定的配置文件不存在：{project_path}")
        project_source = "explicit"
    else:
        project_path = find_project_config(cwd)
        project_source = "project"

    user_path = user_config_path()
    layers: list[tuple[str, dict[str, Any]]] = [
        ("cli", _cli_layer(args)),
        ("env", _env_layer(env)),
        (project_source, _read_json(project_path)),
        ("user", _read_json(user_path)),
    ]

    sources: dict[str, str] = {}
    blocked: list[str] = []

    def pick(key: str, default: Any = None) -> Any:
        for name, layer in layers:
            value = layer.get(key)
            if value is not None and value != "":
                sources[key] = name
                return value
        sources[key] = "default"
        return default

    base_url = _origin(pick("baseUrl", DEFAULT_BASE_URL))
    access_key_id = pick("accessKeyId", "")
    access_key_secret = pick("accessKeySecret", "")
    # 外部令牌只记录来源，不把值放入配置对象或文件。
    token_source = "cli" if (getattr(args, "access_token", "") or "").strip() else (
        "env" if env.get("YD_ACCESS_TOKEN", "").strip() else "default"
    )
    sources["accessToken"] = token_source
    for key in ("accessKeyId", "accessKeySecret", "accessToken"):
        source = sources[key]
        if source != "default":
            origin = _origin(dict(layers)[source].get("baseUrl") or DEFAULT_BASE_URL)
            if origin != base_url:
                blocked.append(key)

    command = getattr(args, "command", "")
    uses_token = token_source != "default" and command != "auth check"
    conflict = "accessToken" in blocked if uses_token else any(k != "accessToken" for k in blocked)
    if conflict and command not in ("config show", "config init"):
        raise ConfigError(
            "凭据来源与当前 baseUrl 不一致，已阻止跨地址使用",
            hint="使用 config show 查看来源。在凭据所在层同时指定对应的 baseUrl，专有云令牌请配套设置 YD_BASE_URL 或 --base-url。",
        )
    if "accessKeyId" in blocked:
        access_key_id = ""
    if "accessKeySecret" in blocked:
        access_key_secret = ""

    timeout = _positive_float(pick("timeoutSeconds", 30), "timeoutSeconds")
    poll_interval = _positive_int(pick("pollIntervalSeconds", 30), "pollIntervalSeconds", 5)
    max_poll = _positive_int(pick("maxPollSeconds", 1800), "maxPollSeconds", 30)

    raw_suffix = str(pick("enterpriseSuffix", "") or "").strip()
    try:
        enterprise_suffix = normalize_suffix(raw_suffix)
    except ValueError as exc:
        raise ConfigError(
            f"enterpriseSuffix 配置非法：{exc}",
            hint="只填企业标识或带 @ 的标识，例如 @csqy1（写 csqy1 会自动补 @）。",
        ) from exc

    config_path = ""
    if project_path is not None and project_path.is_file():
        config_path = str(project_path)
    elif user_path.is_file():
        config_path = str(user_path)

    return Config(
        base_url=base_url,
        access_key_id=str(access_key_id or "").strip(),
        access_key_secret=str(access_key_secret or "").strip(),
        timeout_seconds=timeout,
        poll_interval_seconds=poll_interval,
        max_poll_seconds=max_poll,
        default_account_name=str(pick("defaultAccountName", "") or "").strip(),
        default_robot_client_group_uuid=str(
            pick("defaultRobotClientGroupUuid", "") or ""
        ).strip(),
        enterprise_suffix=enterprise_suffix,
        source=sources["accessKeyId"] if access_key_id else "",
        config_path=config_path,
        sources=sources,
        blocked_fields=tuple(blocked),
    )


def require_credentials(config: Config) -> None:
    if not config.access_key_id or not config.access_key_secret:
        raise ConfigError("缺少 accessKeyId / accessKeySecret", hint=CONFIG_HINT)
    for name, value in (
        ("accessKeyId", config.access_key_id),
        ("accessKeySecret", config.access_key_secret),
    ):
        if value.startswith("<") and value.endswith(">"):
            raise ConfigError(
                f"{name} 仍是配置模板里的占位符",
                hint=f"打开 {config.config_path or '配置文件'} 填入真实密钥；或在控制台重新创建密钥对。",
            )


def resolve_config_target(
    scope: str | None = None,
    *,
    cwd: Path | None = None,
) -> tuple[Path, str]:
    """解析配置模板的目标路径与作用域，不产生任何写入。

    `--dry-run` 需要在不落盘的条件下展示目标路径，因此把解析逻辑独立出来。
    """
    if scope not in (None, "project", "user"):
        raise ConfigError(f"未知的 scope：{scope}", hint="可选值为 project 或 user。")

    cwd = cwd or Path.cwd()
    if scope is None:
        scope = "project" if (cwd / ".git").exists() else "user"

    target = cwd / CONFIG_DIRNAME / CONFIG_FILENAME if scope == "project" else user_config_path()
    return target, scope


def write_config_template(
    scope: str | None = None,
    *,
    cwd: Path | None = None,
    force: bool = False,
) -> tuple[Path, str]:
    """生成配置模板，返回 (路径, 作用域)。已有文件默认拒绝覆盖。"""
    target, scope = resolve_config_target(scope, cwd=cwd)
    if target.exists() and not force:
        raise ConfigError(
            f"配置文件已存在，未覆盖：{target}",
            hint="如需重新生成，先备份并删除该文件，或显式加 --force。",
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(CONFIG_TEMPLATE, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target, scope
