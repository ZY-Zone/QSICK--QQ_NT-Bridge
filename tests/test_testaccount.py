"""`tests/testaccount.json` 与 `tests/inittest.py` 的契约。

这里只验证"身份文件本身可用"，不碰网络：真实账号的取值由 `tests/inittest.py` 生成，
测试断言的是形状（纯数字、两号不同、两群不同），换号后不需要改这里。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import identities

TESTS = Path(__file__).resolve().parent
needs_file = pytest.mark.skipif(not identities.AVAILABLE, reason=identities.SKIP_REASON)


@needs_file
def test_shipped_file_is_complete():
    accounts = identities.load()
    for value in (accounts.account, accounts.other):
        assert value.isdigit() and len(value) >= 5
    for value in (accounts.group, accounts.member_group, accounts.peer):
        assert value > 0
    assert accounts.account != accounts.other
    assert accounts.group != accounts.member_group


@needs_file
def test_text_forms_match_the_numbers():
    accounts = identities.load()
    assert accounts.group_text == str(accounts.group)
    assert accounts.member_group_text == str(accounts.member_group)


def test_loader_explains_a_missing_file(tmp_path):
    with pytest.raises(identities.MissingTestAccount, match="inittest"):
        identities.load(tmp_path / "absent.json")


def test_loader_rejects_missing_fields(tmp_path):
    path = tmp_path / "partial.json"
    path.write_text(json.dumps({"account": "10001"}), encoding="utf-8")
    with pytest.raises(identities.MissingTestAccount, match="缺少字段"):
        identities.load(path)


def test_generator_dry_run_emits_the_schema():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, str(TESTS / "inittest.py"), "--dry-run",
         "--account", "10001", "--other", "10002", "--group", "20001",
         "--member-group", "20002", "--peer", "30001"],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=True, env=env,
    )
    payload = json.loads(result.stdout)
    assert payload["account"] == "10001"
    assert payload["other"] == "10002"
    assert payload["group"] == 20001
    assert payload["member_group"] == 20002
    assert payload["peer"] == 30001
    assert "generated_at" in payload


def test_generator_refuses_to_overwrite(tmp_path):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    target = tmp_path / "testaccount.json"
    target.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(TESTS / "inittest.py"), "--out", str(target)],
        capture_output=True, text=True, encoding="utf-8", timeout=30, env=env,
    )
    assert result.returncode != 0
    assert "已存在" in (result.stderr + result.stdout)
    assert target.read_text(encoding="utf-8") == "{}"
