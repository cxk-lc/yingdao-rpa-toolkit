# -*- coding: utf-8 -*-
"""发布包只包含 Skill 运行所需文件。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_package_skill_is_lean(tmp_path):
    output = tmp_path / "yingdao-rpa-toolkit.zip"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "package_skill.py"),
            "--ref",
            "HEAD",
            "--output",
            str(output),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    with zipfile.ZipFile(output) as archive:
        names = [
            name.split("yingdao-rpa-toolkit/", 1)[1]
            for name in archive.namelist()
            if "yingdao-rpa-toolkit/" in name and not name.endswith("/")
        ]

    relative = set(names)
    assert "SKILL.md" in relative
    assert "scripts/yd.py" in relative
    assert "references/auth.md" in relative
    assert {"scripts/yingdao_rpa/compact.py", "scripts/yingdao_rpa/projection.py",
            "references/job-dispatch.md"} <= relative
    assert not any("tiktoken" in name for name in names)
    with zipfile.ZipFile(output) as archive:
        requirements = archive.read("yingdao-rpa-toolkit/requirements.txt").decode("utf-8")
    assert all(not line.strip() or line.lstrip().startswith("#") for line in requirements.splitlines())
    assert "config.example.json" in relative

    top_level = {name.split("/")[0] for name in relative}
    assert top_level == {
        "SKILL.md",
        "LICENSE",
        "config.example.json",
        ".env.example",
        "requirements.txt",
        "scripts",
        "references",
    }

    for forbidden in (
        "README.md",
        "USAGE.md",
        "AGENTS.md",
        "pyproject.toml",
        "requirements-dev.txt",
        ".gitignore",
        "影刀RPA开放API接口文档.md",
    ):
        assert forbidden not in relative
    assert not any(name.startswith(("docs/", "tests/", "tools/")) for name in relative)
    assert not any(name.endswith(".pyc") or "__pycache__" in name for name in relative)

    # 使用压缩包里的脚本，隔离用户配置与调用方凭据。
    with zipfile.ZipFile(output) as archive:
        archive.extractall(tmp_path)
    install = tmp_path / "yingdao-rpa-toolkit"
    env = {key: value for key, value in os.environ.items() if not key.startswith("YD_")}
    env.update(USERPROFILE=str(tmp_path), HOME=str(tmp_path), PYTHONUTF8="1")

    def invoke(*args):
        return subprocess.run(
            [sys.executable, "-S", str(install / "scripts/yd.py"), *args],
            cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    before = set(tmp_path.rglob("*"))
    preview = invoke("app", "list", "--fields", "appId,appName", "--limit", "2",
                     "--dry-run", "--format", "compact", "--timing")
    assert preview.returncode == 0 and len(preview.stdout.splitlines()) == 1
    assert json.loads(preview.stdout)["timings"]["http_request_count"] == 0
    assert before == set(tmp_path.rglob("*"))
    version = invoke("--version").stdout.strip().split()[-1]
    assert f'version: "{version}"' in (install / "SKILL.md").read_text(encoding="utf-8")
    preview = invoke("robot", "recommend", "--app-id", "demo", "--dry-run")
    assert preview.returncode == 0
    assert json.loads(preview.stdout)["data"]["request"]["url"].endswith("/client/list")
    assert "/job/start" not in preview.stdout
    start = ["job", "start", "--app-id", "demo", "--dry-run"]
    invalid = invoke(*start, "--wait", "--interval", "1")
    assert invalid.returncode == 2
    assert json.loads(invalid.stdout)["data"]["submissionStatus"] == "not_submitted"
    masked = invoke(*start, "--param", "密码=hidden")
    assert masked.returncode == 0 and "hidden" not in masked.stdout
    body = json.loads(masked.stdout)["data"]["followup"]["body"]
    assert body["params"][0]["value"] == "***" and body["idempotentUuid"]
    assert not (tmp_path / ".yingdao").exists()

    prepared = invoke("job", "prepare", "--app-name", "示例", "--robot-name", "7号",
                      "--parallel-lookups", "--dry-run", "--timing")
    assert prepared.returncode == 0
    payload = json.loads(prepared.stdout)
    assert not payload["data"]["ready"] and payload["timings"]["http_request_count"] == 0
    assert len(payload["data"]["lookups"]) == 2
    delayed = invoke(*start, "--wait", "--first-query-delay", "5", "--timing")
    assert delayed.returncode == 0 and json.loads(delayed.stdout)["timings"]["poll_count"] == 0
    assert not (tmp_path / ".yingdao").exists()


def test_packaging_rejects_nested_local_files(tmp_path):
    import pytest
    from tools.package_skill import REQUIRED, _verify

    output = tmp_path / "invalid.zip"
    for invalid in ("scripts/.env.local", "scripts/.yingdao/config.json", "references/tests/test.md",
                    "scripts/yingdao_rpa/config.json", "references/notes.log"):
        with zipfile.ZipFile(output, "w") as bundle:
            for name in [*REQUIRED, invalid]:
                bundle.writestr("yingdao-rpa-toolkit/" + name, "")
        with pytest.raises(SystemExit):
            _verify(output, "yingdao-rpa-toolkit")
