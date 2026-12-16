# -*- coding: utf-8 -*-
"""客户端：鉴权头、业务错误映射、401 刷新、429 退避、外部 token。

全部使用假传输层，不触网。
"""

from __future__ import annotations

import json

import pytest

from yingdao_rpa.client import YingDaoClient
from yingdao_rpa.errors import ApiError, AuthError, NetworkError
from yingdao_rpa.transport import RawResponse

TOKEN_PAYLOAD = {
    "success": True,
    "code": 200,
    "data": {"accessToken": "tok-1", "expiresIn": 7200},
}


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, headers=None, body=None, timeout=None):
        self.calls.append(
            {"method": method, "url": url, "headers": headers or {}, "body": body, "timeout": timeout}
        )
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(fake_config, responses, sleeps=None, access_token=""):
    transport = FakeTransport(responses)
    captured = sleeps if sleeps is not None else []

    def fake_sleep(seconds):
        captured.append(seconds)

    client = YingDaoClient(
        fake_config,
        transport=transport,
        access_token=access_token,
        sleep=fake_sleep,
    )
    return client, transport, captured


def test_request_adds_bearer_and_returns_payload(fake_config, response_factory):
    client, transport, _ = make_client(
        fake_config,
        [
            response_factory(200, TOKEN_PAYLOAD),
            response_factory(200, {"success": True, "code": 200, "data": {"jobUuid": "j-1"}}),
        ],
    )

    payload = client.request("POST", "/oapi/dispatch/v2/job/query", body={"jobUuid": "j-1"})

    assert payload["data"]["jobUuid"] == "j-1"
    assert transport.calls[0]["url"].startswith("https://example.test/oapi/token/v2/token/create?")
    assert transport.calls[1]["headers"]["Authorization"] == "Bearer tok-1"
    assert json.loads(transport.calls[1]["body"]) == {"jobUuid": "j-1"}
    assert client.last_meta.api_code == 200
    assert client.last_meta.api_success is True


def test_business_failure_maps_to_api_error(fake_config, response_factory):
    client, _, _ = make_client(
        fake_config,
        [
            response_factory(200, TOKEN_PAYLOAD),
            response_factory(200, {"success": False, "code": 500, "msg": "机器人不存在", "requestId": "r-9"}),
        ],
    )

    with pytest.raises(ApiError) as excinfo:
        client.request("POST", "/x", body={})

    assert excinfo.value.code == 500
    assert excinfo.value.request_id == "r-9"


def test_401_refreshes_token_once(fake_config, response_factory):
    client, transport, _ = make_client(
        fake_config,
        [
            response_factory(200, TOKEN_PAYLOAD),
            response_factory(401, {"success": False, "code": 401, "msg": "token expired"}),
            response_factory(200, {**TOKEN_PAYLOAD, "data": {"accessToken": "tok-2", "expiresIn": 7200}}),
            response_factory(200, {"success": True, "code": 200, "data": {"ok": True}}),
        ],
    )

    payload = client.request("POST", "/x", body={})

    assert payload["data"]["ok"] is True
    assert len(transport.calls) == 4
    assert transport.calls[3]["headers"]["Authorization"] == "Bearer tok-2"


def test_401_without_token_is_auth_error(fake_config, response_factory):
    client, _, _ = make_client(
        fake_config,
        [response_factory(401, {"success": False, "code": 401, "msg": "bad accessKey"})],
    )

    with pytest.raises(AuthError):
        client.request("GET", "/oapi/token/v2/token/create", need_token=False)


def test_429_uses_retry_after_header(fake_config, response_factory):
    client, transport, sleeps = make_client(
        fake_config,
        [
            response_factory(200, TOKEN_PAYLOAD),
            response_factory(429, {"success": False, "code": 429, "msg": "too many"}, {"Retry-After": "2"}),
            response_factory(200, {"success": True, "code": 200, "data": {"ok": True}}),
        ],
    )

    payload = client.request("POST", "/x", body={})

    assert payload["success"] is True
    assert sleeps == [2.0]
    assert len(transport.calls) == 3


def test_non_json_response_maps_to_network_error(fake_config):
    client, _, _ = make_client(
        fake_config,
        [RawResponse(status=502, text="<html>bad gateway</html>")],
    )

    with pytest.raises(NetworkError, match="不是合法 JSON"):
        client.request("GET", "/x", need_token=False)


def test_transport_rejects_redirect_before_following(monkeypatch):
    from urllib.error import HTTPError
    from unittest.mock import Mock
    from yingdao_rpa.transport import HttpTransport, _NoRedirect

    transport = HttpTransport()
    handler = next(h for h in transport._opener.handlers if isinstance(h, _NoRedirect))
    assert handler.redirect_request(None, None, 302, "", {}, "https://other.example") is None
    send = Mock(side_effect=HTTPError("https://example.test", 302, "redirect", {}, None))
    monkeypatch.setattr(transport._opener, "open", send)
    with pytest.raises(NetworkError, match="重定向"):
        transport.request("GET", "https://example.test")
    assert send.call_count == 1


def test_external_token_is_used_without_fetching_a_new_one(fake_config, response_factory):
    client, transport, _ = make_client(
        fake_config,
        [response_factory(200, {"success": True, "code": 200, "data": {"ok": True}})],
        access_token="passed-in-token",
    )

    client.request("POST", "/x", body={})

    assert len(transport.calls) == 1
    assert transport.calls[0]["headers"]["Authorization"] == "Bearer passed-in-token"


def test_expired_external_token_is_not_silently_replaced(fake_config, response_factory):
    client, transport, _ = make_client(
        fake_config,
        [response_factory(401, {"success": False, "code": 401, "msg": "token expired"})],
        access_token="expired-token",
    )

    with pytest.raises(AuthError, match="已失效") as excinfo:
        client.request("POST", "/x", body={})

    assert "auth token" in (excinfo.value.hint or "")
    assert len(transport.calls) == 1


def test_token_info_reports_external_source(fake_config):
    client, transport, _ = make_client(fake_config, [], access_token="passed-in-token")

    info = client.token_info()

    assert info.access_token == "passed-in-token"
    assert info.source == "external"
    assert info.expires_in == 0
    assert transport.calls == []


def test_create_token_does_not_touch_disk(fake_config, response_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    client, _, _ = make_client(fake_config, [response_factory(200, TOKEN_PAYLOAD)])

    info = client.create_token()

    assert info.source == "fetched"
    assert list(tmp_path.iterdir()) == []


def test_query_list_is_encoded_as_repeated_params(fake_config, response_factory):
    client, transport, _ = make_client(
        fake_config,
        [
            response_factory(200, TOKEN_PAYLOAD),
            response_factory(200, {"success": True, "code": 200, "data": []}),
        ],
    )

    client.request(
        "GET",
        "/oapi/rpa/user/v1/list",
        query={"accountTypes": ["basic", "senior"], "page": 1},
    )

    url = transport.calls[1]["url"]
    assert "accountTypes=basic" in url
    assert "accountTypes=senior" in url


def test_preview_masks_secret_query(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview("GET", "/token", query={"accessKeySecret": "secret", "id": "1"})

    assert preview["query"]["accessKeySecret"] == "***"
    assert preview["query"]["id"] == "1"


def test_preview_masks_access_key_id_by_default(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview(
        "GET",
        "/token",
        query={"accessKeyId": "9wncDaPR2gkErHd1@platform", "accessKeySecret": "sk-live-value"},
    )

    assert preview["query"]["accessKeyId"] == "9wnc****form"
    assert preview["query"]["accessKeySecret"] == "***"


def test_preview_masks_nested_body(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview(
        "POST",
        "/job",
        body={
            "accountName": "robot",
            "auth": {"accessKeyId": "ak-12345678", "accessKeySecret": "sk", "accessToken": "tok"},
            "items": [{"password": "p"}],
        },
    )

    assert preview["body"]["accountName"] == "robot"
    assert preview["body"]["auth"]["accessKeyId"] == "ak-1****5678"
    assert preview["body"]["auth"]["accessKeySecret"] == "***"
    assert preview["body"]["auth"]["accessToken"] == "***"
    assert preview["body"]["items"][0]["password"] == "***"


def test_preview_show_secrets_returns_raw_values(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview(
        "GET",
        "/token",
        query={"accessKeyId": "9wncDaPR2gkErHd1@platform", "accessKeySecret": "sk-live-value"},
        body={"accessToken": "tok"},
        show_secrets=True,
    )

    assert preview["query"]["accessKeyId"] == "9wncDaPR2gkErHd1@platform"
    assert preview["query"]["accessKeySecret"] == "sk-live-value"
    assert preview["body"]["accessToken"] == "tok"


def test_preview_without_query_keeps_null_body(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview("POST", "/job", body=None)

    assert preview["query"] == {}
    assert preview["body"] is None


def test_preview_headers_present_without_token(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview(
        "GET",
        "/token",
        query={"accessKeyId": "ak-12345678"},
        need_token=False,
    )

    assert preview["headers"] == {"Accept": "application/json"}


def test_preview_headers_include_content_type_and_authorization(fake_config):
    client = YingDaoClient(fake_config)

    preview = client.preview("POST", "/job", body={"robotUuid": "app-1"})

    assert preview["headers"]["Accept"] == "application/json"
    assert preview["headers"]["Content-Type"] == "application/json"
    assert preview["headers"]["Authorization"] == "Bearer <accessToken>"
