"""通过真实 CLI 和模拟 HTTP 验证启动恢复路径。"""
import json
import uuid

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.errors import NetworkError
from yingdao_rpa.transport import HttpTransport

START = ["job", "start", "--app-id", "demo", "--robot-group-uuid", "group"]
ACCEPTED = {"jobUuid": "job-123", "idempotentFlag": False}


@pytest.fixture
def simulate(tmp_path, isolated_user_config, monkeypatch, response_factory, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YD_ACCESS_TOKEN", "mock-value")
    monkeypatch.setenv("YD_BASE_URL", "https://example.test")
    calls = []

    def run(args, *responses):
        queue = iter(responses)

        def request(self, method, url, **kwargs):
            calls.append((url.rsplit("/", 1)[-1], json.loads(kwargs["body"])))
            reply = next(queue)
            if isinstance(reply, BaseException):
                raise reply
            if isinstance(reply, tuple):
                return response_factory(*reply)
            return response_factory(200, {"success": True, "data": reply, "requestId": "request-1"})

        monkeypatch.setattr(HttpTransport, "request", request)
        code = main(args)
        captured = capsys.readouterr()
        return code, captured.out if "text" in args else json.loads(captured.out)

    return run, calls


@pytest.mark.parametrize("failure", [NetworkError("offline"), KeyboardInterrupt(), RuntimeError("internal"),
                                     (401, {"code": 401}), {"status": "error"}])
def test_wait_error_preserves_accepted_job(simulate, failure):
    run, calls = simulate
    code, payload = run(START + ["--wait"], ACCEPTED, failure)
    assert code != 0
    assert [p for p, _ in calls] == ["start", "query"]
    assert payload["data"]["jobUuid"] == "job-123"
    assert payload["data"]["submissionStatus"] == "submitted"
    assert payload["data"]["idempotentUuid"] == calls[0][1]["idempotentUuid"]
    assert "job query" in payload["error"]["hint"]


@pytest.mark.parametrize("failure", [NetworkError("offline"), KeyboardInterrupt(), {}, [],
                                     {"jobUuid": " "}, {"jobUuid": 42}])
def test_unknown_submission_cannot_be_reported_as_success(simulate, failure):
    run, calls = simulate
    code, payload = run(START, failure)
    assert code != 0
    assert len(calls) == 1
    assert payload["data"]["submissionStatus"] == "unknown"
    assert "禁止自动重发" in payload["error"]["hint"]
    assert payload["data"]["idempotentUuid"] == calls[0][1]["idempotentUuid"]


def test_idempotency_across_retries_and_independent_jobs(simulate, monkeypatch):
    run, calls = simulate
    monkeypatch.setattr("yingdao_rpa.client.time.sleep", lambda _: None)
    code, first = run(START, (429, {"code": 429}), NetworkError("offline"))
    key = first["data"]["idempotentUuid"]
    assert uuid.UUID(key).version == 4
    assert code == 4
    code, retry = run(START + ["--idempotent-uuid", key], ACCEPTED)
    assert code == 0
    assert len(calls) == 3 and all(body["idempotentUuid"] == key for _, body in calls)
    assert retry["data"]["idempotentUuid"] == key
    assert run(START, ACCEPTED)[1]["data"]["idempotentUuid"] != key


def test_preflight_status_and_text_recovery(simulate):
    run, calls = simulate
    code, err = run(START + ["--wait", "--interval", "1"])
    assert code == 2 and not calls
    assert err["data"]["submissionStatus"] == "not_submitted"
    code, text = run(START + ["--wait", "--format", "text"], ACCEPTED, KeyboardInterrupt())
    assert code == 4 and "job-123" in text and calls[0][1]["idempotentUuid"] in text


def test_authentication_failure_before_group_submission(tmp_path, isolated_user_config, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YD_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "mock-id")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "mock-secret")
    calls = []

    def fail_auth(self, method, url, **kwargs):
        calls.append(method)
        raise NetworkError("offline")

    monkeypatch.setattr(HttpTransport, "request", fail_auth)
    assert main(START) == 4
    result = json.loads(capsys.readouterr().out)
    assert calls == ["GET"]
    assert result["data"]["submissionStatus"] == "not_submitted"


def test_failed_wait_in_text_mode_keeps_both_ids(simulate):
    run, calls = simulate
    code, text = run(START + ["--wait", "--format", "text"], ACCEPTED, {"status": "error"})
    assert code == 5
    assert "job-123" in text and calls[0][1]["idempotentUuid"] in text


@pytest.mark.parametrize("status", ["finish", "error"])
def test_sensitive_job_data_is_cleaned_before_save(simulate, status, tmp_path):
    run, _ = simulate
    args = START + ["--wait", "--param", "令牌=hidden-input", "--save", "result.json"]
    _, output = run(args, ACCEPTED, {
        "status": status, "remark": "echo hidden-input Bearer hidden-auth",
        "robotParams": {"inputs": [{"name": "密码", "value": "hidden-value"}]},
    })
    assert "hidden" not in json.dumps(output)
    assert "hidden" not in (tmp_path / "result.json").read_text(encoding="utf-8")
    assert output["data"]["jobUuid"] == "job-123"
