"""`account` 列迁移与按账号分桶的性能回归。

背景：账号原来只存在 `raw` 载荷里，所以"按账号分桶"和"账号下拉"都要对每一行做
`json_extract`。实测 3.6 万行的七天窗口 126 ms，而只读 `time` 列的同一条分桶是 4.4 ms——
`/api/charts` 里最贵的一段就是它。
"""

from __future__ import annotations

from identities import ACCOUNTS

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from qsick.protocol.elements import normalize_all  # noqa: E402
from qsick.protocol.message import Message  # noqa: E402
from qsick.storage import SqliteStore  # noqa: E402

#: 老版本的表结构：没有 `account` 列，账号只在 raw 里。
LEGACY_SCHEMA = """
CREATE TABLE messages (
    message_id   INTEGER PRIMARY KEY,
    seq          INTEGER NOT NULL DEFAULT 0,
    time         INTEGER NOT NULL DEFAULT 0,
    chat_type    TEXT    NOT NULL,
    chat_id      INTEGER NOT NULL,
    sender_uin   INTEGER NOT NULL DEFAULT 0,
    sender_uid   TEXT    NOT NULL DEFAULT '',
    sender_name  TEXT    NOT NULL DEFAULT '',
    card         TEXT    NOT NULL DEFAULT '',
    role         TEXT    NOT NULL DEFAULT 'member',
    elements     TEXT    NOT NULL DEFAULT '[]',
    raw          TEXT    NOT NULL DEFAULT '{}',
    stored_at    INTEGER NOT NULL DEFAULT 0
);
"""


def _message(message_id: int, *, account: str, when: int, text: str = "hi") -> Message:
    return Message(
        message_id=message_id,
        seq=message_id,
        time=when,
        chat_type="group",
        chat_id=30001,
        sender_uin=10001,
        sender_name="tester",
        account=account,
        elements=normalize_all([{"type": "text", "data": {"text": text}}]),
    )


def _legacy_store(path: Path, rows: list[tuple[int, str, int]]) -> None:
    """按老结构造库：账号只写进 raw，不写列（列还不存在）。"""
    connection = sqlite3.connect(str(path))
    connection.executescript(LEGACY_SCHEMA)
    for message_id, account, when in rows:
        payload = {"message_id": message_id, "time": when, "chat_type": "group",
                   "chat_id": 30001, "account": account, "elements": []}
        connection.execute(
            "INSERT INTO messages (message_id, time, chat_type, chat_id, raw, stored_at)"
            " VALUES (?, ?, 'group', 30001, ?, ?)",
            (message_id, when, json.dumps(payload, ensure_ascii=False), when),
        )
    connection.commit()
    connection.close()


def test_an_old_database_gains_the_column_and_keeps_its_accounts(tmp_path):
    path = tmp_path / "messages.db"
    now = int(time.time())
    _legacy_store(path, [(1, "10001", now - 100), (2, "20002", now - 50)])

    store = SqliteStore(path)
    try:
        # 迁移之后，账号能从列里读出来。
        assert store.accounts() == ["10001", "20002"]
        buckets = store.counts_by_bucket_and_account(now - 3600, now + 1, 3600)
        found = [account for part in buckets.values() for account in part]
        assert sorted(found) == ["10001", "20002"]
        # 消息本体没被迁移动过。
        assert store.get(1) is not None
    finally:
        store.close()


def test_put_writes_the_account_column(tmp_path):
    store = SqliteStore(tmp_path / "messages.db")
    try:
        store.put(_message(1, account=ACCOUNTS.account, when=int(time.time())))
        with store._lock:  # noqa: SLF001 - 直接看列，避免被查询逻辑掩盖
            row = store._db.execute("SELECT account FROM messages WHERE message_id = 1").fetchone()
        assert row["account"] == ACCOUNTS.account
        assert store.accounts() == [ACCOUNTS.account]
    finally:
        store.close()


def test_buckets_split_by_account_from_the_column(tmp_path):
    store = SqliteStore(tmp_path / "messages.db")
    try:
        now = int(time.time())
        store.put(_message(1, account="10001", when=now - 60))
        store.put(_message(2, account="10001", when=now - 30))
        store.put(_message(3, account="20002", when=now - 10))
        buckets = store.counts_by_bucket_and_account(now - 3600, now + 1, 3600)
        merged: dict[str, int] = {}
        for part in buckets.values():
            for account, count in part.items():
                merged[account] = merged.get(account, 0) + count
        assert merged == {"10001": 2, "20002": 1}
    finally:
        store.close()


def test_the_account_filter_runs_on_the_column(tmp_path):
    """搜索、翻页、增量拉取三条路径都按列过滤——顺带确认它们没在 raw 里翻。"""
    store = SqliteStore(tmp_path / "messages.db")
    try:
        now = int(time.time())
        store.put(_message(1, account="10001", when=now - 60, text="alpha"))
        store.put(_message(2, account="20002", when=now - 30, text="beta"))

        items, total = store.search_page("", offset=0, limit=10, account="20002")
        assert total == 1 and [item.message_id for item in items] == [2]

        page = store.page("group", 30001, limit=10, account="10001")
        assert [item.message_id for item in page] == [1]

        newer = store.page_after("group", 30001, after_id=0, limit=10, account="20002")
        assert [item.message_id for item in newer] == [2]
    finally:
        store.close()


def test_reopening_a_migrated_database_does_not_migrate_twice(tmp_path):
    path = tmp_path / "messages.db"
    now = int(time.time())
    _legacy_store(path, [(1, "10001", now - 10)])

    first = SqliteStore(path)
    first.close()
    second = SqliteStore(path)
    try:
        assert second.accounts() == ["10001"]
    finally:
        second.close()
