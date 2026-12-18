"""双阶段调度契约。所有 HTTP 调用都由测试接管。"""
import json
import uuid
from urllib.parse import urlsplit, parse_qs

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.commands.account import ACCOUNT_LIST_PATH
from yingdao_rpa.commands.app import APP_LIST_PATH
from yingdao_rpa.commands.job import START_PATH, QUERY_PATH
from yingdao_rpa.client import TOKEN_PATH
from yingdao_rpa.scheduling import ROBOT_QUERY_PATH
from yingdao_rpa.transport import HttpTransport

APP = {"appId": "a", "appName": "测试", "version": "1", "supportParam": True}
ROBOT = {"name": "机器人22号", "loginAccount": "r22@corp", "phone": "private-value"}
BASE = ["job", "prepare", "--app-name", "测试", "--robot-name", "22号"]


@pytest.fixture
def prepare(monkeypatch, fake_config, capsys, response_factory):
    monkeypatch.setattr("yingdao_rpa.cli.load_config", lambda args: fake_config)
    monkeypatch.delenv("YD_ACCESS_TOKEN", raising=False)
    calls = []
    data = {
        TOKEN_PATH: {"accessToken": "mock-bearer", "expiresIn": 7200},
        APP_LIST_PATH: [APP], ACCOUNT_LIST_PATH: [ROBOT],
        ROBOT_QUERY_PATH: {"robotClientName": "r22@corp", "status": "idle", "robotClientUuid": "r"},
        START_PATH: {"jobUuid": "demo"}, QUERY_PATH: {"status": "finish"},
    }

    def send(self, method, url, **kwargs):
        parts = urlsplit(url)
        body = json.loads(kwargs["body"]) if kwargs["body"] else {}
        query = parse_qs(parts.query) if parts.path == ACCOUNT_LIST_PATH else {}
        calls.append((parts.path, body, query))
        result = data[parts.path]
        if callable(result):
            return response_factory(200, result(len(calls)))
        return response_factory(200, {"success": True, "data": result})

    monkeypatch.setattr(HttpTransport, "request", send)

    def run(argv=BASE):
        code = main(argv + ["--timing"])
        out = capsys.readouterr()
        assert "private-value" not in out.out + out.err
        assert "mock-bearer" not in out.out + out.err
        return code, json.loads(out.out)
    return run, data, calls


@pytest.mark.parametrize("name", ["22号机器人", "机器人22号", "22号", "机器人22", "22 号"])
def test_number_and_one_lookup_per_target(prepare, name):
    run, data, calls = prepare
    data[ACCOUNT_LIST_PATH] += [{"loginAccount": "机器人122号@corp"}, {"name": "机器人220号"}]
    code, out = run(BASE[:-1] + [name])
    assert code == 0 and out["data"]["ready"]
    assert [x[0] for x in calls] == [TOKEN_PATH, APP_LIST_PATH, ACCOUNT_LIST_PATH]
    assert calls[-1][2]["accountKeyword"] == ["22"]
    assert out["data"]["robot"]["accountName"] == "r22@corp"
    assert out["data"]["submissionStatus"] == "not_submitted"
    assert out["timings"]["http_request_count"] == 3
    assert uuid.UUID(out["data"]["idempotentUuid"]).version == 4


def test_prepare_to_start_preserves_body_and_only_checks_once(prepare):
    run, _, calls = prepare
    options = ["--param", "月份=1:int", "--priority", "high"]
    code, out = run(BASE + options)
    assert code == 0
    body = out["data"]["request"]["body"]
    code, out = run(["job", "start", "--app-id", body["robotUuid"], "--account-name",
                     body["accountName"], "--idempotent-uuid", body["idempotentUuid"],
                     "--wait", *options])
    assert code == 0 and out["data"]["job"]["status"] == "finish"
    assert [c[0] for c in calls[3:]] == [TOKEN_PATH, ROBOT_QUERY_PATH, START_PATH, QUERY_PATH]
    assert calls[-2][1] == body


@pytest.mark.parametrize("path,rows,reason", [
    (APP_LIST_PATH, [dict(APP, appName="测试2")], "app_not_found"),
    (APP_LIST_PATH, [APP, dict(APP, appId="b")], "ambiguous_app"),
    (ACCOUNT_LIST_PATH, [{"loginAccount": "机器人122号@corp"}], "robot_not_found"),
    (ACCOUNT_LIST_PATH, [ROBOT, dict(ROBOT, loginAccount="other@corp")], "ambiguous_robot"),
])
def test_no_guessing(prepare, path, rows, reason):
    run, data, calls = prepare
    data[path] = rows
    code, out = run()
    assert code == 6 and out["data"]["reason"] == reason
    assert out["data"]["submissionStatus"] == "not_submitted"
    assert START_PATH not in [c[0] for c in calls]


def test_later_page_duplicate_and_truncation(prepare):
    run, data, calls = prepare
    data[APP_LIST_PATH] = lambda n: {
        "success": True, "data": [dict(APP, appId=str(n))], "page": {"pages": 2}}
    assert run()[1]["data"]["reason"] == "ambiguous_app"
    data[APP_LIST_PATH] = [APP]
    data[ACCOUNT_LIST_PATH] = lambda n: {
        "success": True, "data": [ROBOT], "page": {"pages": 4}}
    assert run()[0] == 2 and len([x for x in calls if x[0] == ACCOUNT_LIST_PATH]) == 3


@pytest.mark.parametrize("extra", [
    ["--auto-robot"], ["--robot-group-uuid", "group"], ["--param", "bad"],
    ["--execute-scope", "all"], ["--param", "a=b", "--param", "a=c"],
    ["--app-id", "id"], ["--robot-name", "x@"], ["--robot-name", "x@y@z"],
])
def test_invalid_stops_locally(prepare, extra):
    run, _, calls = prepare
    assert run(BASE + extra)[0] == 2 and not calls


def test_unsupported_params(prepare):
    run, data, calls = prepare
    data[APP_LIST_PATH] = [dict(APP, supportParam=False)]
    assert run(BASE + ["--param", "a=b"])[0] == 6
    assert len(calls) == 2


def test_secrets_and_local_preview(prepare):
    run, _, calls = prepare
    for extra in [["--dry-run"], ["--show-secrets"]]:
        code, out = run(BASE + ["--param", "密码=hidden-value", *extra])
        assert code == 0 and "hidden-value" not in json.dumps(out)
        if "--dry-run" in extra:
            assert not calls and not out["data"]["ready"] and len(out["data"]["lookups"]) == 2


@pytest.mark.parametrize("options,mode", [
    (["--account-name", "known@corp"], "specified"),
    (["--auto-robot"], "auto"),
    (["--robot-group-uuid", "g", "--execute-scope", "all"], "group"),
])
def test_explicit_ids_need_no_http(prepare, options, mode):
    run, _, calls = prepare
    code, out = run(["job", "prepare", "--app-id", "a", *options])
    assert not calls and code == 0 and out["data"]["robot"]["mode"] == mode
    assert out["meta"]["api_success"] is None


def test_conflicting_number_or_preflight_identity_never_dispatches(prepare):
    run, data, calls = prepare
    data[ACCOUNT_LIST_PATH] = [dict(ROBOT, loginAccount="机器人122号@corp")]
    assert run()[0] == 6
    data[ROBOT_QUERY_PATH]["robotClientName"] = "other@corp"
    code, out = run(["job", "start", "--app-id", "a", "--account-name", "r22@corp"])
    assert code == 6 and out["data"]["reason"] == "robot_mismatch"
    assert out["data"]["submissionStatus"] == "not_submitted"
    assert all(c[0] != START_PATH for c in calls)


def test_parallel_reads_share_auth_but_not_request_metadata(prepare):
    from threading import Barrier

    run, data, calls = prepare
    both = Barrier(2, timeout=3)

    def reply(value, request_id):
        both.wait()
        return {"success": True, "data": [value], "requestId": request_id}
    data[APP_LIST_PATH] = lambda _: reply(APP, "application")
    data[ACCOUNT_LIST_PATH] = lambda _: reply(ROBOT, "account")
    code, out = run(BASE + ["--parallel-lookups"])
    assert code == 0 and out["data"]["parallelLookups"]
    assert out["meta"]["request_id"] == "application"
    assert out["timings"]["http_request_count"] == 3
    assert [c[0] for c in calls].count(TOKEN_PATH) == 1
    assert out["data"]["robot"]["accountName"] == "r22@corp"


def test_parallel_missing_account_keeps_failure_timings(prepare):
    run, data, calls = prepare
    data[ACCOUNT_LIST_PATH] = []
    code, out = run(BASE + ["--parallel-lookups"])
    assert code == 6 and out["data"]["reason"] == "robot_not_found"
    assert out["timings"]["http_request_count"] == len(calls) == 3
    assert out["data"]["submissionStatus"] == "not_submitted"
    calls.clear()
    assert run(BASE + ["--parallel-lookups", "--dry-run"])[0] == 0 and not calls


@pytest.mark.parametrize("path,row", [(APP_LIST_PATH, APP), (ACCOUNT_LIST_PATH, ROBOT)])
def test_inconsistent_total_blocks_prepare(prepare, path, row):
    run, data, calls = prepare
    data[path] = lambda n: {"success": True, "data": [row], "page": {"pages": 1, "total": 2}}
    code, out = run(BASE + ["--format", "compact"])
    assert code in (2, 6) and out["data"]["submissionStatus"] == "not_submitted"
    assert not any(c[0] == START_PATH for c in calls)
