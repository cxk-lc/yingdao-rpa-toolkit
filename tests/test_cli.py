# -*- coding: utf-8 -*-
"""CLI 契约：stdout 永远是合法 JSON，退出码与异常类型一一对应。"""

from __future__ import annotations

import json
import time

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.client import TokenInfo
from yingdao_rpa.utils import parse_timestamp

ENV_KEYS = (
    "YD_BASE_URL",
    "YD_ACCESS_KEY_ID",
    "YD_ACCESS_KEY_SECRET",
    "YD_ACCESS_TOKEN",
    "YD_TIMEOUT",
    "YD_POLL_INTERVAL",
    "YD_MAX_POLL_SECONDS",
    "YD_DEFAULT_ACCOUNT_NAME",
    "YD_DEFAULT_ROBOT_GROUP_UUID",
)


@pytest.fixture
def cli_workspace(tmp_path, monkeypatch, isolated_user_config):
    monkeypatch.chdir(tmp_path)
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def run_json(capsys, argv):
    code = main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])

    assert excinfo.value.code == 0
    assert "0.1.4" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["api", "invalid-json", "unexpected"])
def test_diagnostics_hide_secrets_across_outputs(cli_workspace, capsys, monkeypatch, kind):
    from yingdao_rpa.transport import HttpTransport, RawResponse
    from yingdao_rpa.logging_setup import setup_logging

    monkeypatch.setenv("YD_ACCESS_TOKEN", "hidden-auth")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "hidden-secret")
    text = "echo hidden-auth hidden-secret password=hidden-pass 令牌：hidden-key"

    def fake_request(*args, **kwargs):
        if kind == "unexpected":
            raise RuntimeError(text)
        if kind == "invalid-json":
            return RawResponse(502, text)
        return RawResponse(400, json.dumps({"code": 400, "msg": text, "success": False}))

    monkeypatch.setattr(HttpTransport, "request", fake_request)
    code = main(["job", "query", "--job-uuid", "demo", "--debug",
                 "--save", "report.json", "--log-file", "output.log"])
    captured = capsys.readouterr()
    setup_logging()
    assert code != 0
    for output in [captured.out, captured.err, *(p.read_text(encoding="utf-8") for p in
                                               (cli_workspace / "report.json", cli_workspace / "output.log"))]:
        assert "hidden" not in output


def test_invalid_cli_does_not_echo_values(cli_workspace, capsys):
    for args in (["job", "start", "--app-id", "a", "--param", "hidden"],
                 ["auth", "check", "--invalid", "hidden"], ["auth", "hidden"]):
        assert main(args) == 2
        captured = capsys.readouterr()
        assert "hidden" not in captured.out + captured.err


@pytest.mark.parametrize("target", [[], ["--account-name", "a@corp"], ["--robot-group-uuid", "g"]])
@pytest.mark.parametrize("fmt", ["json", "text"])
def test_preview_masks_named_params_and_param_files(cli_workspace, capsys, target, fmt):
    source = cli_workspace / "params.json"
    source.write_text(json.dumps({"用户密码": "hidden1", "配置": {"api_key": "hidden2"}}), encoding="utf-8")
    code = main(["job", "start", "--app-id", "demo", "--dry-run", "--format", fmt, *target,
                 "--param", "accessToken=hidden3", "--param", "月份=visible", "--params-file", str(source)])
    captured = capsys.readouterr()
    assert code == 0 and "visible" in captured.out
    assert "hidden" not in captured.out + captured.err
    assert captured.out.count("***") >= 3


@pytest.mark.parametrize("flag", ["--log-file", "--save"])
@pytest.mark.parametrize("cmd", [["config", "init"], ["auth", "check"], ["job", "start", "--app-id", "a"]])
def test_dry_run_never_writes_files(cli_workspace, capsys, flag, cmd):
    code, data, _ = run_json(capsys, [*cmd, "--dry-run", "--show-secrets", flag, "output/data"])
    assert code == 2 and data["error"]["type"] == "ParamError"
    assert not (cli_workspace / "output").exists()


def test_config_show_outputs_single_json(cli_workspace, capsys):
    code, payload, _ = run_json(capsys, ["config", "show"])

    assert code == 0
    assert payload["schema_version"] == 1
    assert payload["ok"] is True
    assert payload["command"] == "config show"
    assert payload["data"]["base_url"] == "https://api.yingdao.com"
    assert payload["data"]["access_key_secret"] == ""


def test_auth_check_without_credentials_returns_2(cli_workspace, capsys):
    code, payload, stderr = run_json(capsys, ["auth", "check"])

    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ConfigError"
    assert "accessKeyId" in payload["error"]["message"]
    assert "提示" in stderr


def test_job_start_without_target_defaults_to_auto_robot(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(capsys, ["job", "start", "--app-id", "app-1", "--dry-run"])

    assert code == 0
    assert payload["data"]["resolution"] == "auto-robot"
    assert payload["data"]["followup"]["body"]["accountName"] == "<selected-account>"


def test_job_start_dry_run_never_sends_request(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        [
            "job",
            "start",
            "--app-id",
            "app-1",
            "--account-name",
            "robot@corp",
            "--param",
            "月份=2026-10",
            "--param",
            "页数=10:int",
            "--dry-run",
        ],
    )

    assert code == 0
    request = payload["data"]["request"]
    assert request["method"] == "POST"
    assert request["url"].endswith("/oapi/dispatch/v2/job/start")
    assert request["body"]["accountName"] == "robot@corp"
    assert request["body"]["params"][1] == {"name": "页数", "value": "10", "type": "int"}
    assert payload["meta"]["dry_run"] is True


def test_job_start_auto_robot_dry_run_previews_lookup(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        ["job", "start", "--app-id", "app-1", "--auto-robot", "--dry-run"],
    )

    assert code == 0
    data = payload["data"]
    assert data["resolution"] == "auto-robot"
    assert data["request"]["url"].endswith("/oapi/dispatch/v2/client/list")
    assert data["request"]["body"] == {"status": "idle", "page": 1, "size": 100}
    assert data["followup"]["body"]["accountName"] == "<selected-account>"


def test_job_start_auto_robot_conflicts_with_account(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        [
            "job",
            "start",
            "--app-id",
            "app-1",
            "--auto-robot",
            "--account-name",
            "robot@corp",
            "--dry-run",
        ],
    )

    assert code == 2
    assert payload["error"]["type"] == "ParamError"


def test_job_start_queue_if_busy_with_group_is_rejected(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        [
            "job",
            "start",
            "--app-id",
            "app-1",
            "--robot-group-uuid",
            "group-1",
            "--queue-if-busy",
            "--dry-run",
        ],
    )

    assert code == 2
    assert payload["error"]["type"] == "ParamError"


def test_dry_run_meta_keeps_full_contract_keys(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        ["job", "start", "--app-id", "app-1", "--account-name", "robot@corp", "--dry-run"],
    )

    meta = payload["meta"]
    assert code == 0
    assert meta["base_url"] == "https://api.yingdao.com"
    assert meta["api_code"] is None
    assert meta["api_success"] is None
    assert meta["request_id"] is None
    assert meta["dry_run"] is True


def test_job_query_requires_job_uuid(cli_workspace, capsys):
    code, payload, _ = run_json(capsys, ["job", "query"])

    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ParamError"


def test_auth_check_dry_run_masks_credentials(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "9wncDaPR2gkErHd1@platform")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk-live-value")

    code, payload, _ = run_json(capsys, ["auth", "check", "--dry-run"])

    query = payload["data"]["request"]["query"]
    assert code == 0
    assert payload["meta"]["dry_run"] is True
    assert query["accessKeyId"] == "9wnc****form"
    assert query["accessKeySecret"] == "***"


def test_auth_check_dry_run_show_secrets_is_opt_in(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "9wncDaPR2gkErHd1@platform")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk-live-value")

    code, payload, _ = run_json(capsys, ["auth", "check", "--dry-run", "--show-secrets"])

    query = payload["data"]["request"]["query"]
    assert code == 0
    assert query["accessKeyId"] == "9wncDaPR2gkErHd1@platform"
    assert query["accessKeySecret"] == "sk-live-value"


def test_auth_check_dry_run_text_reports_preview_not_success(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "9wncDaPR2gkErHd1@platform")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk-live-value")

    code = main(["auth", "check", "--dry-run", "--format", "text"])
    out = capsys.readouterr().out

    assert code == 0
    assert out.startswith("[预览]")
    assert "未发送请求" in out
    assert "鉴权成功" not in out
    assert "Nones" not in out


def test_auth_token_dry_run_text_prints_preview_instead_of_empty_line(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code = main(["auth", "token", "--dry-run", "--format", "text"])
    out = capsys.readouterr().out

    assert code == 0
    assert out.strip()
    assert out.startswith("[预览]")


def test_config_init_creates_template_and_refuses_second_run(cli_workspace, capsys):
    code, payload, _ = run_json(capsys, ["config", "init", "--scope", "project"])
    assert code == 0
    assert (cli_workspace / ".yingdao" / "config.json").is_file()

    code, payload, _ = run_json(capsys, ["config", "init", "--scope", "project"])
    assert code == 2
    assert payload["error"]["type"] == "ConfigError"


def test_config_init_dry_run_does_not_write_file(cli_workspace, capsys):
    code, payload, _ = run_json(capsys, ["config", "init", "--scope", "project", "--dry-run"])

    assert code == 0
    request = payload["data"]["request"]
    assert payload["data"]["kind"] == "request_preview"
    assert request["method"] == "WRITE"
    assert request["body"]["scope"] == "project"
    assert request["body"]["exists"] is False
    assert not (cli_workspace / ".yingdao" / "config.json").exists()


def test_config_init_dry_run_reports_existing_file_without_touching_it(cli_workspace, capsys):
    run_json(capsys, ["config", "init", "--scope", "project"])
    target = cli_workspace / ".yingdao" / "config.json"
    before = target.read_text(encoding="utf-8")

    code, payload, _ = run_json(capsys, ["config", "init", "--scope", "project", "--dry-run"])

    assert code == 0
    assert payload["data"]["request"]["body"]["exists"] is True
    assert target.read_text(encoding="utf-8") == before


def test_text_format_stays_human_readable(cli_workspace, capsys):
    code = main(["config", "show", "--format", "text"])
    out = capsys.readouterr().out

    assert code == 0
    assert "base_url=https://api.yingdao.com" in out


class FakeTokenClient:
    def __init__(self, config, access_token="", **kwargs):
        self.config = config
        self.access_token = access_token

    def token_info(self):
        return TokenInfo(
            access_token="tok-full-123456",
            expires_in=7199,
            expires_at=time.time() + 7199,
            source="fetched",
        )


def test_auth_token_outputs_full_token_without_persisting(cli_workspace, capsys, monkeypatch):
    monkeypatch.setattr("yingdao_rpa.cli.YingDaoClient", FakeTokenClient)

    code, payload, _ = run_json(capsys, ["auth", "token"])

    assert code == 0
    assert payload["data"]["access_token"] == "tok-full-123456"
    assert payload["data"]["token_type"] == "Bearer"
    assert payload["data"]["persisted"] is False
    assert payload["data"]["source"] == "fetched"
    assert payload["data"]["expires_at"]


def test_auth_token_text_mode_prints_raw_token(cli_workspace, capsys, monkeypatch):
    monkeypatch.setattr("yingdao_rpa.cli.YingDaoClient", FakeTokenClient)

    code = main(["auth", "token", "--format", "text"])
    out = capsys.readouterr().out

    assert code == 0
    assert out.strip() == "tok-full-123456"


def test_auth_token_rejects_save(cli_workspace, capsys):
    code, payload, _ = run_json(capsys, ["auth", "token", "--save", "token.json"])

    assert code == 2
    assert "不落盘" in payload["error"]["message"]
    assert not (cli_workspace / "token.json").exists()


def test_access_token_flag_is_forwarded_to_client(cli_workspace, capsys, monkeypatch):
    captured = {}

    class CapturingClient(FakeTokenClient):
        def __init__(self, config, access_token="", **kwargs):
            super().__init__(config, access_token, **kwargs)
            captured["token"] = access_token

    monkeypatch.setattr("yingdao_rpa.cli.YingDaoClient", CapturingClient)
    monkeypatch.setenv("YD_ACCESS_TOKEN", "env-token")

    run_json(capsys, ["auth", "token", "--access-token", "flag-token"])

    assert captured["token"] == "flag-token"


def test_access_token_env_is_used_when_flag_absent(cli_workspace, capsys, monkeypatch):
    captured = {}

    class CapturingClient(FakeTokenClient):
        def __init__(self, config, access_token="", **kwargs):
            super().__init__(config, access_token, **kwargs)
            captured["token"] = access_token

    monkeypatch.setattr("yingdao_rpa.cli.YingDaoClient", CapturingClient)
    monkeypatch.setenv("YD_ACCESS_TOKEN", "env-token")

    run_json(capsys, ["auth", "token"])

    assert captured["token"] == "env-token"


def test_private_project_cannot_redirect_environment_token(cli_workspace, capsys, monkeypatch):
    from yingdao_rpa.transport import HttpTransport

    target = cli_workspace / ".yingdao/config.json"
    target.parent.mkdir()
    target.write_text('{"baseUrl": "https://private.example"}')
    monkeypatch.setenv("YD_ACCESS_TOKEN", "example-only")
    monkeypatch.setattr(HttpTransport, "request", lambda *a, **kw: pytest.fail("must not send"))
    code, payload, _ = run_json(capsys, ["job", "query", "--job-uuid", "j"])
    assert code == 2 and "跨地址" in payload["error"]["message"]
    monkeypatch.setenv("YD_BASE_URL", "https://private.example")
    code, payload, _ = run_json(capsys, ["config", "show"])
    assert code == 0 and payload["data"]["sources"]["accessToken"] == "env"
    assert not payload["data"]["blocked_fields"]
    assert "example-only" not in json.dumps(payload)


def test_robot_info_without_suffix_previews_account_lookup(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(capsys, ["robot", "info", "--name", "ceshi1", "--dry-run"])

    assert code == 0
    data = payload["data"]
    assert data["resolution"] == "account-lookup"
    assert data["request"]["url"].endswith("/oapi/rpa/user/v1/list")
    assert data["request"]["query"]["accountKeyword"] == "ceshi1"
    assert data["followup"]["body"] == {"accountName": "<loginAccount>"}


def test_robot_info_dry_run_applies_suffix(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        ["robot", "info", "--name", "ceshi1", "--suffix", "@csqy1", "--dry-run"],
    )

    assert code == 0
    assert payload["data"]["request"]["body"] == {"accountName": "ceshi1@csqy1"}
    assert payload["data"]["requested"]["suffixApplied"] is True


def test_robot_info_uuid_dry_run_keeps_requested_shape(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys, ["robot", "info", "--uuid", "robot-uuid-1", "--dry-run"]
    )

    data = payload["data"]
    requested = data["requested"]
    assert code == 0
    assert requested["resolvedBy"] == "uuid"
    assert requested["inputName"] is None
    assert requested["accountName"] is None
    assert requested["suffixApplied"] is False
    assert requested["robotClientUuid"] == "robot-uuid-1"
    assert data["request"]["headers"]["Authorization"] == "Bearer <accessToken>"


def test_account_list_dry_run_builds_query(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        [
            "account",
            "list",
            "--keyword",
            "张三",
            "--account-type",
            "basic,senior",
            "--page",
            "2",
            "--size",
            "50",
            "--latest-login-begin",
            "2026-01-01",
            "--dry-run",
        ],
    )

    assert code == 0
    query = payload["data"]["request"]["query"]
    assert query["accountKeyword"] == "张三"
    assert query["accountTypes"] == ["basic", "senior"]
    assert query["page"] == 2
    assert query["size"] == 50
    assert query["latestLoginTimeBegin"] == parse_timestamp("2026-01-01")


@pytest.mark.parametrize(
    "extra",
    [
        ["--size", "200"],
        ["--page", "0"],
        ["--account-type", "vip"],
        ["--all", "--max-pages", "0"],
    ],
)
def test_account_list_rejects_invalid_arguments(cli_workspace, capsys, monkeypatch, extra):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(capsys, ["account", "list", "--dry-run", *extra])

    assert code == 2
    assert payload["error"]["type"] == "ParamError"


def test_app_list_dry_run_builds_body(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        ["app", "list", "--app-name", "测试", "--page", "2", "--size", "50", "--dry-run"],
    )

    assert code == 0
    body = payload["data"]["request"]["body"]
    assert body == {"page": "2", "size": "50", "appName": "测试"}


def test_app_list_dry_run_text_shows_preview_instead_of_empty_list(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code = main(["app", "list", "--app-name", "订单", "--dry-run", "--format", "text"])
    out = capsys.readouterr().out

    assert code == 0
    assert out.startswith("[预览]")
    assert "订单" in out
    assert "（无应用）" not in out


def test_app_runs_requires_app_or_time(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(capsys, ["app", "runs", "--dry-run"])

    assert code == 2
    assert payload["error"]["type"] == "ParamError"


def test_app_runs_dry_run_builds_body(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        ["app", "runs", "--app-id", "app-1", "--begin-date", "2026-01-01", "--dry-run"],
    )

    assert code == 0
    body = payload["data"]["request"]["body"]
    assert body["appId"] == "app-1"
    assert body["minId"] == 0
    assert body["beginDate"] == "2026-01-01 00:00:00"


def test_robot_tasks_dry_run_builds_body(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys,
        [
            "robot",
            "tasks",
            "--app-id",
            "app-1",
            "--status",
            "error,finish",
            "--size",
            "50",
            "--dry-run",
        ],
    )

    assert code == 0
    body = payload["data"]["request"]["body"]
    assert body["robotUuid"] == "app-1"
    assert body["statusList"] == ["error", "finish"]
    assert body["size"] == 50
    assert body["cursorDirection"] == "next"


def test_robot_tasks_pre_direction_requires_cursor(cli_workspace, capsys, monkeypatch):
    monkeypatch.setenv("YD_ACCESS_KEY_ID", "ak")
    monkeypatch.setenv("YD_ACCESS_KEY_SECRET", "sk")

    code, payload, _ = run_json(
        capsys, ["robot", "tasks", "--direction", "pre", "--dry-run"]
    )

    assert code == 2
    assert payload["error"]["type"] == "ParamError"
