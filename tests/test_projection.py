"""分页、游标、在页内截断后续查及完整性语义。"""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from yingdao_rpa.cli import main
from yingdao_rpa.logging_setup import setup_logging
from yingdao_rpa.transport import HttpTransport

APPS = ["app", "list"]
ACCOUNTS = ["account", "list"]
RUNS = ["app", "runs", "--app-id", "demo"]
TASKS = ["robot", "tasks"]


def page(rows, **info):
    return {"data": rows, "page": info}


def tasks(rows, more=False, after=10, before=20):
    return {"data": {"dataList": rows, "hasData": more, "nextId": after, "preId": before}}


@pytest.fixture
def listing(monkeypatch, capsys, fake_config, tmp_path, response_factory):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("yingdao_rpa.cli.load_config", lambda args: fake_config)
    monkeypatch.setenv("YD_ACCESS_TOKEN", "hidden-auth")
    calls = []

    def run(command, *pages, code=0, fmt="compact"):
        pending = list(pages)

        def send(self, method, url, **kwargs):
            calls.append(json.loads(kwargs["body"]) if kwargs["body"] else parse_qs(urlsplit(url).query))
            return response_factory(200, {"success": True, **pending.pop(0)})

        monkeypatch.setattr(HttpTransport, "request", send)
        assert main([*command, "--format", fmt]) == code
        out = capsys.readouterr()
        assert not pending
        assert "hidden" not in out.out + out.err
        if fmt == "compact":
            assert len(out.out.splitlines()) == 1
        result = json.loads(out.out)
        return result if fmt == "text" else result["data"]
    return run, calls


@pytest.mark.parametrize("command,options", [
    (APPS, ["--fields", "phone"]), (ACCOUNTS, ["--fields", "loginAccount,accessToken"]),
    (RUNS, ["--fields", "appId,"]), (TASKS, ["--fields", "runStatus"]),
    (APPS, ["--limit", "0"]), (TASKS, ["--limit", "-1"]), (RUNS, ["--offset", "-1"]),
    (APPS, ["--fields", "appId", "--summary"]), (TASKS, ["--offset", "2", "--size", "2"]),
    (["job", "start", "--app-id", "test"], ["--summary"]),
])
def test_invalid_before_network(listing, command, options):
    run, calls = listing
    run(command + options, code=2)
    assert not calls


@pytest.mark.parametrize("fmt", ["json", "compact", "text"])
def test_fields_limit_resume_and_false(listing, fmt):
    run, calls = listing
    rows = [{"appId": str(i), "appName": "sample", "version": 0, "supportParam": False,
             "password": "hidden-password"} for i in range(4)]
    query = APPS + ["--size", "3", "--fields", "appId, version,supportParam", "--limit", "2"]
    result = run(query, page(rows[:3], pages=2, total=4), fmt=fmt)
    assert result["total"] == 4 and result["returned"] == 2 and result["truncated"]
    assert result["items"][0] == {"version": 0, "appId": "0", "supportParam": False}
    assert result["resume"] == {"page": 1, "offset": 2, "size": 3}
    second = run(query + ["--page", "1", "--offset", "2", "--all"],
                 page(rows[:3], pages=2, total=4), page(rows[3:], pages=2, total=4), fmt=fmt)
    assert [x["appId"] for x in result["items"] + second["items"]] == ["0", "1", "2", "3"]
    assert second["reason"] == "partial_start" and "resume" not in second
    assert [c["page"] for c in calls] == ["1", "1", "2"]
    assert all(c["size"] == "3" and "limit" not in c for c in calls)


def test_page_boundary_and_unknown_total(listing):
    run, _ = listing
    response = page([{"appId": "1"}, {"appId": "2"}])
    result = run(APPS + ["--limit", "2", "--size", "2"], response)
    assert result["total"] is None and result["nextPage"] == 2
    assert result["resume"] == {"page": 2, "size": 2} and not result["complete"]
    cut = run(APPS + ["--limit", "2", "--size", "2", "--all"], response)
    assert cut["resume"] == result["resume"]
    empty = run(APPS + ["--summary"], page([]))
    assert empty["complete"] and empty["total"] == empty["counted"] == 0


def test_summary_scope_and_ignored_limit(listing):
    run, calls = listing
    many = [{"id": i, "status": "finish" if i % 2 else "error"} for i in range(100)]
    summary = run(TASKS + ["--summary", "--all", "--limit", "1", "--size", "100"],
                  tasks(many, True), tasks([many[-1], {"id": 101, "status": "complete"}]))
    assert summary["finish"] == summary["error"] == 50 and summary["unknown"] == 1
    assert summary["total"] == summary["counted"] == 101 and "items" not in summary
    assert summary["complete"] and summary["limitIgnored"] and summary["scope"]["pages"] == 2
    assert len(calls) == 2
    partial = run(TASKS + ["--summary", "--all", "--max-pages", "1", "--quiet"],
                  tasks([{"status": "error"}, {"status": "waiting"}], True))
    assert partial["counted"] == 2 and partial["total"] is None and not partial["complete"]
    assert partial["reason"] == "max_pages" and partial["resume"]["cursorId"] == 10


def test_account_summary_and_safe_projection(listing):
    run, calls = listing
    rows = [{"loginAccount": "r@corp", "name": "sample", "phone": "hidden-number",
             "accountType": "basic", "role": "staff", "accessToken": "hidden-token"}]
    assert run(ACCOUNTS, page(rows))["items"] == [
        {"loginAccount": "r@corp", "name": "sample", "accountType": "basic"}]
    assert run(ACCOUNTS + ["--fields", "role"], page(rows))["items"] == [{"role": "staff"}]
    data = run(ACCOUNTS + ["--summary", "--all", "--size", "1", "--max-pages", "1"],
               page(rows, total=10, pages=10))
    assert data["reason"] == "max_pages" and data["total"] == 10
    assert data["basic"] == 1 and data["nextPage"] == 2
    assert calls[-1]["size"] == ["1"]


def test_reverse_cursor_and_mid_page_resume(listing):
    run, calls = listing
    query = TASKS + ["--direction", "pre", "--cursor-id", "25", "--limit", "3",
                     "--all", "--size", "3", "--fields", "jobUuid"]
    rows = [{"jobUuid": str(i)} for i in range(4)]
    result = run(query, tasks(rows[:2], True), tasks(rows[1:], True, before=30))
    assert result["resume"] == {"direction": "pre", "cursorId": 20, "offset": 2, "size": 3}
    assert result["cursor"]["preId"] == 30
    assert [c["cursorId"] for c in calls] == [25, 20]
    tail = run(TASKS + ["--direction", "pre", "--cursor-id", "20", "--size", "3", "--offset", "2"],
               tasks(rows[1:]))
    assert result["items"] + tail["items"] == rows


def test_app_runs_resume_and_summary(listing):
    run, calls = listing
    rows = [{"id": i, "runStatus": "finish", "runningTime": 0} for i in range(1, 5)]
    first = run(RUNS + ["--limit", "1", "--size", "2"], page(rows[:2]))
    assert first["nextMinId"] == 0 and first["resume"] == {"minId": 0, "offset": 1, "size": 2}
    assert first["items"][0]["runningTime"] == 0
    other = run(RUNS + ["--summary", "--all", "--size", "2"],
                page(rows[:2], page=1, pages=2), page(rows[2:], page=2, pages=2))
    assert other["counted"] == other["finish"] == 4 and other["complete"]
    assert calls[-1]["minId"] == 2
    cut = run(RUNS + ["--size", "2"], page(rows[:2]))
    assert cut["nextMinId"] == 2 and cut["total"] is None


def test_incomplete_and_missing_cursor(listing):
    run, _ = listing
    stuck = run(TASKS + ["--summary", "--all", "--cursor-id", "10"],
                tasks([{"id": 1, "status": "running"}], True))
    assert not stuck["complete"] and stuck["reason"] == "cursor_stalled"
    missing = run(RUNS + ["--summary", "--size", "1"], page([{"runStatus": "error"}]))
    assert missing["reason"] == "missing_cursor" and missing["total"] is None
    unknown = run(TASKS + ["--summary"], {"data": {"dataList": []}})
    assert not unknown["complete"] and unknown["total"] is None


def test_saved_and_logged_projection(listing, tmp_path):
    run, _ = listing
    data = run(RUNS + ["--fields", "remark,outputs", "--save", "saved.json", "--log-file", "log", "--debug"],
               page([{"remark": "hidden-auth Bearer hidden-token", "outputs": {"密码": "hidden-pass",
                       "reason": "hidden-auth"}}]))
    setup_logging()
    assert json.loads((tmp_path / "saved.json").read_text(encoding="utf-8"))["data"] == data
    assert "hidden" not in (tmp_path / "log").read_text(encoding="utf-8")
    assert data["items"][0]["outputs"]["密码"] == "***"


def test_total_without_page_count_and_short_page(listing):
    run, calls = listing
    summary = run(APPS + ["--all", "--summary"], page([{"supportParam": True}], total=2),
                  page([{"supportParam": False}], total=2))
    assert len(calls) == 2 and summary["complete"]
    assert summary["supported"] == summary["unsupported"] == 1
    assert summary["total"] == 2
    conflict = run(APPS + ["--summary"], page([{}], pages=1, total=2))
    assert not conflict["complete"] and conflict["reason"] == "inconsistent_total"


def test_invalid_offset_default_size(listing):
    run, calls = listing
    run(TASKS + ["--offset", "20"], code=2)
    assert not calls


def test_overlap_and_duplicate_on_same_page(listing):
    run, _ = listing
    a, b, c = ({"jobUuid": str(i)} for i in range(3))
    args = TASKS + ["--all", "--limit", "2", "--fields", "jobUuid"]
    result = run(args, tasks([a], True), tasks([a, b, b, c]))
    assert result["resume"]["offset"] == 2
    tail = run(args + ["--cursor-id", "10", "--offset", "2"], tasks([a, b, b, c]))
    assert result["items"] + tail["items"] == [a, b, c]


def test_cursor_cycle_stops_without_false_completion(listing):
    run, calls = listing
    result = run(TASKS + ["--summary", "--all"], *[
        tasks([{"id": i, "status": "finish"}], True, after=after) for i, after in enumerate((5, 6, 5))
    ])
    assert len(calls) == 3 and result["reason"] == "cursor_stalled"
    assert not result["complete"] and "resume" not in result
