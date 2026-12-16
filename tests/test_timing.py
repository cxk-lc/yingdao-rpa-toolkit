"""以模拟传输和时钟验证计时边界。"""
import json
import time

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.errors import NetworkError
from yingdao_rpa.transport import HttpTransport


@pytest.fixture
def timed_cli(monkeypatch, isolated_user_config, tmp_path, response_factory, capsys, fake_config):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("yingdao_rpa.cli.load_config", lambda args: fake_config)
    monkeypatch.delenv("YD_ACCESS_TOKEN", raising=False)
    clock = [0.]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    monkeypatch.setattr(time, "perf_counter", lambda: clock[0])

    def advance(seconds):
        clock[0] += seconds
    monkeypatch.setattr(time, "sleep", advance)

    def run(argv, *responses):
        remaining = list(responses)

        def send(self, method, url, **kwargs):
            delay, result = remaining.pop(0)
            advance(delay)
            if isinstance(result, BaseException):
                raise result
            if result == 429:
                return response_factory(429, {"code": 429}, {"Retry-After": "2"})
            return response_factory(200, {"success": True, "data": result})
        monkeypatch.setattr(HttpTransport, "request", send)
        code = main(argv + ["--timing"])
        out = json.loads(capsys.readouterr().out)
        assert not remaining
        return code, out, out["timings"]
    return run


AUTH = (.25, {"accessToken": "fake", "expiresIn": 600})
START = ["job", "start", "--app-id", "a", "--robot-group-uuid", "g", "--wait"]


def test_http_retry_and_server_times_are_separate(timed_cli):
    code, payload, times = timed_cli(
        START, AUTH, (.125, {"jobUuid": "id"}), (.125, 429),
        (.25, {"status": "finish", "createTime": "2026-01-01 00:00:00",
               "startTime": "2026-01-01 00:00:01", "endTime": "2026-01-01 00:00:04"}))
    assert code == 0
    assert times["http_request_count"] == 4 and times["poll_count"] == 1
    assert times["auth_ms"] == 250 and times["submit_ms"] == 125
    assert times["query_ms"] == 375 and times["retry_wait_ms"] == 2000
    assert times["total_ms"] == payload["elapsed_ms"] == 2750
    assert times["robot_queue_ms"] == 1000 and times["robot_run_ms"] == 3000


@pytest.mark.parametrize("error", [KeyboardInterrupt(), NetworkError("failed")])
def test_failed_transport_is_counted(timed_cli, error):
    code, payload, times = timed_cli(START, AUTH, (.125, error))
    assert code == 4 and payload["data"]["submissionStatus"] == "unknown"
    assert times["http_request_count"] == 2 and times["submit_ms"] == 125
    assert times["robot_run_ms"] is None and times["robot_queue_ms"] is None


def test_no_traffic_on_preview_and_invalid_args(timed_cli):
    for argv, expected in [(START + ["--dry-run"], 0), (["job", "query"], 2)]:
        code, _, times = timed_cli(argv)
        assert code == expected and times["http_request_count"] == 0


def test_first_check_skips_unnecessary_poll(timed_cli):
    code, _, times = timed_cli(
        START + ["--first-query-delay", "5"], AUTH,
        (.125, {"jobUuid": "id"}), (.125, {"status": "finish"}))
    assert code == 0 and times["poll_count"] == 1
    assert times["first_query_delay_ms"] == 5000 and times["poll_sleep_ms"] == 0
    assert times["total_ms"] == 5500


def test_delayed_first_query_shares_deadline(timed_cli):
    code, out, times = timed_cli(
        START + ["--first-query-delay", "5", "--max-wait", "7"], AUTH,
        (.125, {"jobUuid": "id"}), (.125, {"status": "running"}))
    assert code == 4 and out["data"]["jobUuid"] == "id"
    assert out["data"]["submissionStatus"] == "submitted"
    assert times["poll_count"] == 1 and times["poll_sleep_ms"] == 1875
    assert times["total_ms"] == 7375


@pytest.mark.parametrize("args", [
    START + ["--first-query-delay", "-1"],
    START[:-1] + ["--first-query-delay", "1"],
    START + ["--first-query-delay", "5", "--max-wait", "5"],
])
def test_delay_fails_before_submission(timed_cli, args):
    code, out, times = timed_cli(args)
    assert code == 2 and times["http_request_count"] == 0
    assert out["data"]["submissionStatus"] == "not_submitted"


def test_short_run_comparison_under_same_simulated_conditions(timed_cli):
    # 模拟一个在第 3 秒结束的任务，比较立即查询和第 5 秒首次查询。
    submit = (.125, {"jobUuid": "comparison"})
    finished = (.125, {"status": "finish"})
    first = (.125, {"status": "running"})
    old = timed_cli(START, AUTH, submit, first, finished)[2]
    new = timed_cli(START + ["--first-query-delay", "5"], AUTH, submit, finished)[2]
    assert (old["poll_count"], new["poll_count"]) == (2, 1)
    assert old["total_ms"] - new["total_ms"] == 25125
