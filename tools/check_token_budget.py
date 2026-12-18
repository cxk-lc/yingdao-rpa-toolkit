"""用固定时钟和模拟 HTTP 测量实际 CLI 输出。仅开发环境需要 tiktoken。"""
from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import tiktoken

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from yingdao_rpa import cli, output
from yingdao_rpa.client import TOKEN_PATH
from yingdao_rpa.commands.account import ACCOUNT_LIST_PATH
from yingdao_rpa.commands.app import APP_LIST_PATH
from yingdao_rpa.commands.job import START_PATH, QUERY_PATH
from yingdao_rpa.config import Config
from yingdao_rpa.scheduling import ROBOT_QUERY_PATH
from yingdao_rpa.transport import HttpTransport, RawResponse

APP = "bd7a0bc1-23da-45c6-bfa4-4840eb4df819"
ACCOUNT = "robot7@example"
KEY = "3eb73a8b-72f9-4db6-b436-5b1a763ed1a8"
JOB = "87dc9c44-e5b9-4ba0-91b7-e41cda620e90"
NOW = "2026-12-18T10:00:00+08:00"
COMMANDS = {
    "job prepare": ["--app-name", "示例应用", "--robot-name", "7号", "--parallel-lookups",
                    "--idempotent-uuid", KEY],
    "job start": ["--app-id", APP, "--account-name", ACCOUNT, "--idempotent-uuid", KEY,
                  "--wait", "--first-query-delay", "5"],
    "job query": ["--job-uuid", JOB],
    "robot info": ["--name", ACCOUNT],
    "auth check": [],
}
BUDGETS = {"SKILL.md": 1800, "job prepare": 150, "job start": 200, "job query": 200,
           "robot info": 120, "auth check": 100, "两条响应": 350, "固定文本": 2300,
           "示例命令与回复": 600, "首次估算": 3000}


def mock_http(self, method, url, **kwargs):
    data = {
        TOKEN_PATH: {"accessToken": "<mock>", "expiresIn": 7200},
        APP_LIST_PATH: [{"appId": APP, "appName": "示例应用", "version": "1.0", "supportParam": True}],
        ACCOUNT_LIST_PATH: [{"name": "机器人7号", "loginAccount": ACCOUNT}],
        ROBOT_QUERY_PATH: {"robotClientName": ACCOUNT, "status": "idle",
                           "robotClientUuid": "a3577a71-c637-437b-a87c-dbbac0cfc30b"},
        START_PATH: {"jobUuid": JOB, "idempotentFlag": False},
        QUERY_PATH: {"jobUuid": JOB, "robotName": "示例应用", "robotClientName": ACCOUNT,
                     "status": "finish", "statusName": "完成", "outputs": {},
                     "createTime": "2026-12-18 10:00:00", "startTime": "2026-12-18 10:00:01",
                     "endTime": "2026-12-18 10:00:04"},
    }[urlsplit(url).path]
    payload = {"success": True, "code": 200, "requestId": "mock-request", "data": data}
    return RawResponse(status=200, headers={}, elapsed_ms=0, text=json.dumps(payload))


def sample(command, fmt, timing=False):
    config = Config(base_url="https://example.test", access_key_id="test-ak-id",
                    access_key_secret="test-ak-secret", source="project")
    argv = [*command.split(), *COMMANDS[command], "--format", fmt]
    if timing:
        argv.append("--timing")
    out = io.StringIO()
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    with (patch.object(cli, "load_config", return_value=config),
          patch.object(cli, "os", SimpleNamespace(environ={})),
          patch.object(HttpTransport, "request", mock_http),
          patch.object(cli, "now_iso", return_value=NOW),
          patch.object(output, "now_iso", return_value=NOW),
          patch("yingdao_rpa.commands.auth._iso", return_value="2026-12-18T11:59:30+08:00"),
          patch("time.perf_counter", lambda: clock[0]),
          patch("time.sleep", sleep), redirect_stdout(out)):
        code = cli.main(argv)
    raw = out.getvalue().removesuffix("\n")
    if code or not json.loads(raw)["ok"]:
        raise RuntimeError(f"{command} 样例执行失败 (exit={code})")
    return raw


def count(text):
    return len(tiktoken.get_encoding("o200k_base").encode_ordinary(text))


def measure(fmt, timing):
    return {cmd: count(sample(cmd, fmt, timing)) for cmd in COMMANDS}


def example_exchange():
    commands = [
        "python scripts/yd.py " + " ".join([name, *COMMANDS[name], "--format", "compact"])
        for name in ("job prepare", "job start")
    ]
    reply = f"示例应用已在 7 号机器人执行成功，运行耗时 3 秒。任务 ID 为 {JOB}。"
    return sum(count(s) for s in [*commands, reply])


def report(values):
    failed = False
    for name, limit in BUDGETS.items():
        used = values[name]
        status = "PASS" if used <= limit else f"FAIL 超出 {used - limit}"
        print(f"{name:18} {used:5} / {limit:4}  {status}")
        failed |= used > limit
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="只测量完整 JSON，不检查预算")
    args = parser.parse_args()
    skill = count((ROOT / "SKILL.md").read_text(encoding="utf-8"))
    print(f"o200k_base | SKILL.md {skill} | CLI stdout 不含行尾换行")
    samples = {}
    for fmt in (["json"] if args.baseline else ["json", "compact"]):
        for timing in (True, False):
            samples[fmt, timing] = measure(fmt, timing)
            print(fmt, "timing" if timing else "日常", samples[fmt, timing])
    if args.baseline:
        return 0
    measured = samples["compact", False]
    pair = measured["job prepare"] + measured["job start"]
    fixed = skill + pair
    return report({"SKILL.md": skill, **measured, "两条响应": pair, "固定文本": fixed,
                   "示例命令与回复": example_exchange(), "首次估算": fixed + 50 + 600})


if __name__ == "__main__":
    sys.exit(main())
