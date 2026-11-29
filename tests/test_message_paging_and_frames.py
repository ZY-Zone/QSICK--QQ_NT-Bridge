"""消息页取数与原始帧裁剪的回归测试。

两件事各对应一个真实故障：

* 消息页以前用 ``store.search("", 0, 100_000)`` 把整库取出来在 Python 里排序切页。3.6 万条、
  ``raw`` 平均几 KB 的库上实测 600 ms 起，而它跑在事件循环里——期间状态轮询、图表、日志流
  全部排队。``search_page`` 把过滤、排序、分页交给 SQLite，同库实测 0.3 ms。
* ``raw_frames`` 是"每个元素的原始字节"，一个 3.2 万条消息的库能攒下 1400 万行、占文件 96%。
  裁剪它不能碰消息记录本身。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from qsick.protocol.elements import normalize_all  # noqa: E402
from qsick.protocol.message import Message  # noqa: E402
from qsick.storage import MemoryStore, SqliteStore  # noqa: E402


def _message(message_id: int, text: str, *, chat_type: str = "group", chat_id: int = 30001,
             account: str = "10001", sender: str = "tester") -> Message:
    return Message(
        message_id=message_id,
        seq=message_id,
        time=1_700_000_000 + message_id,
        chat_type=chat_type,
        chat_id=chat_id,
        sender_uin=10001,
        sender_name=sender,
        account=account,
        elements=normalize_all([{"type": "text", "data": {"text": text}}]),
    )


# ------------------------------------------------------------------ 分页

@pytest.fixture(params=["sqlite", "memory"])
def store(request, tmp_path):
    if request.param == "sqlite":
        instance = SqliteStore(tmp_path / "messages.db")
    else:
        instance = MemoryStore()
    for index in range(1, 26):
        instance.put(_message(index, f"第 {index} 条 needle" if index % 5 == 0 else f"第 {index} 条"))
    instance.put(_message(99, "别的会话", chat_type="private", chat_id=888))
    try:
        yield instance
    finally:
        instance.close()


def test_a_page_is_a_page_not_the_whole_store(store):
    items, total = store.search_page("", offset=0, limit=10)
    assert total == 26
    assert len(items) == 10
    # 新的在前：最后写入的私聊消息排第一。
    assert items[0].message_id == 99


def test_paging_does_not_repeat_or_drop(store):
    first, total = store.search_page("", offset=0, limit=10)
    second, _ = store.search_page("", offset=10, limit=10)
    third, _ = store.search_page("", offset=20, limit=10)
    ids = [item.message_id for item in first + second + third]
    assert len(ids) == total == 26
    assert len(set(ids)) == 26


def test_a_search_returns_matches_and_their_count(store):
    items, total = store.search_page("needle", offset=0, limit=10)
    assert total == 5
    assert len(items) == 5
    assert all("needle" in item.text for item in items)


def test_no_match_is_zero_not_everything(store):
    items, total = store.search_page("zzz-not-there", offset=0, limit=10)
    assert (items, total) == ([], 0)


def test_an_out_of_range_page_still_reports_the_real_total(store):
    items, total = store.search_page("needle", offset=9999, limit=10)
    assert items == []
    assert total == 5


def test_the_account_filter_narrows_before_counting(store):
    store.put(_message(300, "别的号", account="20002"))
    items, total = store.search_page("", offset=0, limit=50, account="20002")
    assert total == 1
    assert [item.message_id for item in items] == [300]
    assert store.accounts() == ["10001", "20002"]


def test_the_group_and_private_words_filter_by_kind(store):
    _, groups = store.search_page("群", offset=0, limit=50)
    _, privates = store.search_page("私", offset=0, limit=50)
    assert groups == 25
    assert privates == 1


def test_paging_survives_reopening_the_database(tmp_path):
    path = tmp_path / "messages.db"
    first = SqliteStore(path)
    for index in range(1, 8):
        first.put(_message(index, f"第 {index} 条"))
    first.close()
    again = SqliteStore(path)
    try:
        items, total = again.search_page("", offset=0, limit=3)
        assert total == 7
        assert [item.message_id for item in items] == [7, 6, 5]
    finally:
        again.close()


# ------------------------------------------------------------------ 帧裁剪

def _frame_db(tmp_path: Path, *, messages: int = 10, frames_each: int = 4,
              spacing: int = 3600) -> tuple[Path, int]:
    """按 maxStore 的表结构造一个库：每个元素一帧，帧数 = 消息数 × 每条帧数。"""
    import sqlite3

    path = tmp_path / "messages.db"
    connection = sqlite3.connect(str(path))
    connection.executescript(
        """
        CREATE TABLE messages (
            message_key TEXT PRIMARY KEY, message_id INTEGER, seq INTEGER, time INTEGER,
            chat_type TEXT, chat_id INTEGER, chat_id_text TEXT, sender_uin INTEGER,
            sender_uid TEXT, sender_name TEXT, card TEXT, role TEXT, account TEXT,
            protocol TEXT, elements_json TEXT, raw_json TEXT, meta_json TEXT,
            element_count INTEGER, frame_count INTEGER, stored_at INTEGER
        );
        CREATE TABLE raw_frames (
            message_key TEXT, path TEXT, value_type TEXT, value_json TEXT, depth INTEGER
        );
        """
    )
    now = int(time.time())
    for index in range(1, messages + 1):
        key = f"m{index:03d}"
        connection.execute(
            "INSERT INTO messages (message_key, message_id, time, frame_count) VALUES (?, ?, ?, ?)",
            (key, index, now - index * spacing, frames_each),
        )
        for depth in range(frames_each):
            connection.execute(
                "INSERT INTO raw_frames (message_key, path, value_type, value_json, depth)"
                " VALUES (?, ?, ?, ?, ?)",
                (key, f"$.elements[{depth}]", "obj", json.dumps({"x": 1}), depth),
            )
    connection.commit()
    connection.close()
    return path, messages * frames_each


def _counts(path: Path) -> tuple[int, int]:
    import sqlite3

    connection = sqlite3.connect(str(path))
    try:
        frames = connection.execute("SELECT COUNT(*) FROM raw_frames").fetchone()[0]
        messages = connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        return frames, messages
    finally:
        connection.close()


def test_pruning_frames_keeps_every_message(tmp_path):
    from qsick.raw_store import prune_frames

    path, total_frames = _frame_db(tmp_path, messages=10, frames_each=4)
    result = prune_frames(path, keep_messages=3)
    assert result["ok"] is True
    assert result["deleted"] == total_frames - 3 * 4
    frames, messages = _counts(path)
    assert messages == 10, "消息记录一条都不能少"
    assert frames == 3 * 4


def test_dry_run_reports_without_deleting(tmp_path):
    from qsick.raw_store import prune_frames

    path, total_frames = _frame_db(tmp_path, messages=6, frames_each=2)
    result = prune_frames(path, keep_messages=2, dry_run=True)
    assert result["dry_run"] is True
    assert result["deleted"] == total_frames - 2 * 2
    assert _counts(path)[0] == total_frames


def test_no_policy_is_refused_rather_than_deleting_everything(tmp_path):
    from qsick.raw_store import prune_frames

    path, total_frames = _frame_db(tmp_path, messages=4, frames_each=2)
    result = prune_frames(path)
    assert result["ok"] is False
    assert _counts(path)[0] == total_frames


def test_keep_days_keeps_recent_messages_frames(tmp_path):
    from qsick.raw_store import prune_frames

    # 每条间隔 12 小时，10 条共跨 5 天；保留 1 天 → 只剩最近 3 条（0h、12h、24h 内）。
    path, total_frames = _frame_db(tmp_path, messages=10, frames_each=2, spacing=12 * 3600)
    result = prune_frames(path, keep_days=1)
    assert result["ok"] is True
    kept = _counts(path)[0]
    assert 0 < kept < total_frames, "按天数保留应当裁掉更早的帧"
    assert kept % 2 == 0, "帧是按消息成组保留的"
    assert _counts(path)[1] == 10, "消息记录一条都不能少"


def test_pruning_a_database_without_frames_table_is_reported(tmp_path):
    from qsick.raw_store import prune_frames

    path = tmp_path / "empty.db"
    import sqlite3

    sqlite3.connect(str(path)).close()
    result = prune_frames(path, keep_messages=10)
    assert result["ok"] is False
    assert "raw_frames" in result["error"]
