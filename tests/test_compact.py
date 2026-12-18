"""通过真实 argparse、命令处理与模拟 HTTP 验证单行输出和恢复路径。"""
import json
import os
from urllib.parse import urlsplit

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.errors import NetworkError, PollTimeoutError
from yingdao_rpa.logging_setup import setup_logging
from yingdao_rpa.transport import HttpTransport

PREPARE = ["job", "prepare", "--app-id", "demo"]
START = ["job", "start", "--app-id", "demo"]
ACCOUNT = ["--account-name", "r7@corp"]
GROUP = ["--robot-group-uuid", "sample", "--execute-scope", "all"]
IDLE = {"robotClientName": "r7@corp", "status": "idle"}
ACCEPTED = {"jobUuid": "job-1", "idempotentFlag": False}


@pytest.fixture
def compact(monkeypatch, tmp_path, isolated_user_config, response_factory, capsys):
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("YD_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("YD_ACCESS_TOKEN", "hidden-auth")
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "mock-id")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "hidden-key")
    calls = []

    def invoke(argv, *responses, code=0):
        queue = list(responses)

        def send(self, method, url, **kwargs):
            calls.append((urlsplit(url).path, json.loads(kwargs["body"] or b"{}")))
            reply = queue.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return response_factory(200, {"success": True, "data": reply})

        monkeypatch.setattr(HttpTransport, "request", send)
        assert main([*argv, "--format", "compact"]) == code
        out = capsys.readouterr()
        assert not queue
        assert "hidden" not in out.out + out.err
        assert len(out.out.splitlines()) == 1
        payload = json.loads(out.out)
        assert payload["schema_version"] == 1 and payload["ok"] == (code == 0)
        assert "meta" not in payload
        return payload
    return invoke, calls


@pytest.mark.parametrize("target", [ACCOUNT, GROUP, ["--auto-robot"]])
def test_prepare_to_start(compact, target):
    run, calls = compact
    options = [*target, "--priority", "low", "--wait-timeout-seconds", "60", "--run-timeout",
               "120", "--param", "密码=hidden-input", "--param", "数量=0:int"]
    preview = run(PREPARE + options)["data"]
    assert not calls and preview["ready"] and preview["base_url"] == "https://api.yingdao.com"
    assert preview["queueIfBusy"] is False and preview["submissionStatus"] == "not_submitted"
    assert preview["params"][0]["value"] == "***" and preview["params"][1]["value"] == "0"
    key = preview["idempotentUuid"]
    responses = [] if target == GROUP else [IDLE] if target == ACCOUNT else [[IDLE], {"dataList": []}]
    result = run(START + options + ["--idempotent-uuid", key, "--wait"], *responses,
                 ACCEPTED, {"status": "finish", "robotParams": {"outputs": [False, 0, "", None]}})["data"]
    body = calls[-2][1]
    assert body["params"][0]["value"] == "hidden-input"
    assert body["robotUuid"] == preview["appId"]
    assert result["jobUuid"] == "job-1" and result["idempotentFlag"] is False
    assert result["outputs"] == [False, 0, "", None] and result["status"] == "finish"
    assert result["idempotentUuid"] == key and result["submissionStatus"] == "submitted"
    for field in ("priority", "waitTimeoutSeconds", "runTimeout", "idempotentUuid"):
        assert body[field] == preview[field]
    if target == GROUP:
        assert body["robotClientGroupUuid"] == preview["robotGroupUuid"] == result["robotGroupUuid"]
        assert result["executeScope"] == body["executeScope"] == preview["executeScope"] == "all"
    else:
        assert result["accountName"] == body["accountName"] == "r7@corp"


def test_busy_preserves_decision_and_zero_counts(compact):
    run, calls = compact
    busy = dict(IDLE, status="running")
    idle = dict(IDLE, robotClientName="other@corp", clientIp="private")
    result = run(START + ACCOUNT, busy, [idle], {"dataList": []}, code=6)["data"]
    assert result["reason"] == "specified_robot_busy" and result["submissionStatus"] == "not_submitted"
    assert result["queueOption"]["flag"] == "--queue-if-busy"
    assert result["requestedRobot"]["status"] == "running"
    assert result["idleCandidates"] == [{"accountName": "other@corp", "successCount": 0, "status": "idle"}]
    assert all(not path.endswith("/start") for path, _ in calls)
    recommendation = run(["robot", "recommend", "--app-id", "demo", "--quiet"],
                         [idle, busy], NetworkError("offline"))
    assert recommendation["data"]["recommendation"]["reason"] == "auto_only_idle"
    assert recommendation["warnings"] and recommendation["data"]["busyCandidates"]


@pytest.mark.parametrize("failure", [NetworkError("offline"), PollTimeoutError("timeout"),
                                     KeyboardInterrupt(), {"status": "error", "remark": "异常"}])
def test_recovery(compact, failure):
    run, calls = compact
    result = run(START + GROUP + ["--wait"], ACCEPTED, failure, code=5 if isinstance(failure, dict) else 4)
    assert result["data"]["jobUuid"] == "job-1" and "job query" in result["error"]["hint"]
    assert result["data"]["submissionStatus"] == "submitted"
    if isinstance(failure, dict):
        assert result["data"]["job"]["remark"] == "异常"
    unknown = run(START + GROUP, NetworkError("offline"), code=4)
    assert unknown["data"]["submissionStatus"] == "unknown"
    assert unknown["data"]["idempotentUuid"] == calls[-1][1]["idempotentUuid"]
    assert "禁止自动重发" in unknown["error"]["hint"] and len(calls) == 3


def test_dry_run_config_and_token(compact, tmp_path):
    run, calls = compact
    for command in (PREPARE + ACCOUNT, START + GROUP, ["auth", "token"], ["config", "init"]):
        out = run(command + ["--dry-run", "--show-secrets", "--timing"])
        assert out["dry_run"] and out["timings"]["http_request_count"] == 0
        assert "submit_ms" not in out["timings"]
        run(command + ["--dry-run", "--save", "forbidden"], code=2)
    run(["job", "query"], code=2)
    run(["auth", "token", "--save", "forbidden"], code=2)
    assert "access_token" not in run(["auth", "token"])["data"]
    assert run(["config", "show"])["data"]["credentialsConfigured"]
    assert not calls and not (tmp_path / "forbidden").exists()
    assert run(["config", "init", "--scope", "project"])["data"]["created"]


def test_outputs_and_redaction_across_channels(compact, tmp_path):
    run, _ = compact
    outputs = {"reason": "hidden-auth", "status": "password=hidden-pass", "type": "hidden-key",
               "nested": [{"name": "密码", "value": "hidden-pass"}], "token": "hidden-token",
               "remark": "hidden-auth Bearer hidden-bearer", "value": "文" * 12000}
    result = run(["job", "query", "--job-uuid", "job-1", "--save", "saved", "--debug",
                  "--log-file", "log"], {"status": "finish", "robotParams": {"outputs": outputs}})
    setup_logging()
    assert "hidden" not in (tmp_path / "log").read_text(encoding="utf-8")
    assert result == json.loads((tmp_path / "saved").read_text(encoding="utf-8"))
    assert result["data"]["outputs"]["value"] == outputs["value"]


def test_timing_measured_zero_and_absent(compact, monkeypatch):
    run, _ = compact
    monkeypatch.setattr("time.perf_counter", lambda: 0)
    result = run(START + ACCOUNT + ["--timing", "--wait"], IDLE, ACCEPTED,
                 {"status": "finish", "startTime": "2026-01-01", "endTime": "2026-01-01"})
    times = result["timings"]
    assert times["submit_ms"] == times["query_ms"] == times["robot_run_ms"] == 0
    assert times["poll_count"] == 1 and times["http_request_count"] == 3
    assert not {"first_query_delay_ms", "retry_wait_ms", "poll_sleep_ms", "robot_queue_ms"} & times.keys()
    assert "timings" not in run(["robot", "info", "--name", "r7@corp"], IDLE)


def test_compact_dry_run_free_text_and_save_guards(compact):
    run, calls = compact
    data = run(PREPARE + ACCOUNT + ["--param", "备注=Bearer hidden-bearer", "--dry-run"])["data"]
    assert not data["ready"] and not calls
    assert "hidden" not in data["request"]["body"]["params"][0]["value"]


def test_query_error_still_identifies_job(compact):
    run, _ = compact
    result = run(["job", "query", "--job-uuid", "existing"], NetworkError("offline"), code=4)
    assert result["data"]["jobUuid"] == "existing"
