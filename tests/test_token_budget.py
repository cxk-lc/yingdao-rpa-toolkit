"""在开发机复测固定样例和预算门槛。"""
import json
import re
import sys

from tools import check_token_budget as budget


def test_budget_and_legacy_serialization(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["check_token_budget.py"])
    assert budget.main() == 0
    assert 0 < budget.example_exchange() <= 600
    for timing, expected in [(True, [628, 640]), (False, [465, 467])]:
        results = budget.measure("json", timing)
        assert [results["job prepare"], results["job start"]] == expected
    for cmd in budget.COMMANDS:
        raw = budget.sample(cmd, "compact")
        assert len(raw.splitlines()) == 1 and "timings" not in json.loads(raw)


def test_skill_routes_and_safety():
    skill = (budget.ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert budget.count(skill) <= budget.BUDGETS["SKILL.md"]
    for path in (budget.ROOT / "references").glob("*.md"):
        assert f"(references/{path.name})" in skill
    for link in re.findall(r"\((references/[^)]+)\)", skill):
        assert (budget.ROOT / link).is_file()
    for rule in ("--dry-run", "--queue-if-busy", "禁止自动重发", "禁止跨环境", "仅 `finish`",
                 "job query --job-uuid", "--execute-scope all", "常规任务直接调用"):
        assert rule in skill


def test_budget_reports_overrun(capsys):
    assert budget.report(budget.BUDGETS) == 0
    assert budget.report(dict(budget.BUDGETS, **{"job prepare": 151})) == 1
    assert "FAIL 超出 1" in capsys.readouterr().out


def test_fixed_inputs(monkeypatch):
    monkeypatch.setenv("YD_ACCESS_TOKEN", "unused")
    for cmd in budget.COMMANDS:
        raw = budget.sample(cmd, "json", True)
        assert budget.sample(cmd, "json", True) == raw
        payload = json.loads(raw)
        assert payload["command"] == cmd
        assert payload["timings"]["http_request_count"] > 0
        assert "unused" not in raw
