"""Message persistence: memory for tests, SQLite for real deployments.

The SQLite backend is the default: message history is a durable record, not a cache.
WAL keeps concurrent reads cheap while the event loop writes one row per message.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Protocol

from .config import RuntimeConfig
from .protocol.message import Message

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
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
    stored_at    INTEGER NOT NULL DEFAULT 0,
    account      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_type, chat_id, time);
CREATE INDEX IF NOT EXISTS idx_messages_time ON messages(time);
CREATE INDEX IF NOT EXISTS idx_messages_stored ON messages(stored_at);
"""

#: 媒体标识反查用的 FTS5 索引：trigram 支持任意子串（等价于 LIKE '%x%'），
#: 但走倒排表而不是逐行扫描 `elements`。老库首次启动时建表并 rebuild 一次。
_MEDIA_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_elements_fts USING fts5(
    elements,
    content='messages',
    content_rowid='message_id',
    tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS messages_elements_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_elements_fts(rowid, elements) VALUES (new.message_id, new.elements);
END;
CREATE TRIGGER IF NOT EXISTS messages_elements_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_elements_fts(messages_elements_fts, rowid, elements)
    VALUES ('delete', old.message_id, old.elements);
END;
CREATE TRIGGER IF NOT EXISTS messages_elements_au AFTER UPDATE ON messages
WHEN old.elements IS NOT new.elements BEGIN
    INSERT INTO messages_elements_fts(messages_elements_fts, rowid, elements)
    VALUES ('delete', old.message_id, old.elements);
    INSERT INTO messages_elements_fts(rowid, elements) VALUES (new.message_id, new.elements);
END;
"""


#: Persistent forward-card context: a forward resource ID does not contain
#: the conversation, but the native `getMultiMsg` call does. The messages
#: table already stores the card, so this compact table is only a lookup
#: index that survives restarts and cache-window trimming.
_FORWARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS forward_contexts (
    forward_id TEXT    NOT NULL,
    chat_type  TEXT    NOT NULL,
    chat_id    INTEGER NOT NULL,
    message_id TEXT    NOT NULL,
    account      TEXT    NOT NULL DEFAULT '',
    seen_at      INTEGER NOT NULL DEFAULT 0,
    context_kind TEXT    NOT NULL DEFAULT 'forward',
    PRIMARY KEY (forward_id, chat_type, chat_id, message_id, account)
);
CREATE INDEX IF NOT EXISTS idx_forward_contexts_lookup
ON forward_contexts(context_kind, forward_id, account, seen_at);
"""

_FORWARD_KEYS = ("id", "res_id", "forward_id")


def forward_context_rows_from_elements(elements: Any, *, chat_type: str, chat_id: Any,
                                      message_id: Any, account: str = "", time: Any = 0
                                      ) -> list[tuple[str, str, int, str, str, int]]:
    """Extract forward-card contexts from parsed or raw element dicts."""
    if not isinstance(elements, list):
        return []
    out: list[tuple[str, str, int, str, str, int]] = []
    for element in elements:
        if isinstance(element, dict):
            kind, data = element.get("type"), element.get("data")
        else:
            kind, data = getattr(element, "type", None), getattr(element, "data", None)
        if kind != "forward" or not isinstance(data, dict):
            continue
        values: list[str] = []
        for key in _FORWARD_KEYS:
            value = str(data.get(key) or "").strip()
            if value and value not in values:
                values.append(value)
        # A sent card has `res_id=""`; its forward identity is the card's own
        # message id. Index that too so a restart can still resolve it.
        own_id = str(message_id or "").strip()
        if own_id and own_id not in values:
            values.append(own_id)
        for value in values:
            out.append((value, str(chat_type or ""), int(chat_id or 0),
                        str(message_id), str(account or ""), int(time or 0)))
    return out


def forward_context_rows(message: Any) -> list[tuple[str, str, int, str, str, int]]:
    """Extract `(forward_id, chat_type, chat_id, message_id, account, time)`."""
    return forward_context_rows_from_elements(
        getattr(message, "elements", None), chat_type=getattr(message, "chat_type", ""),
        chat_id=getattr(message, "chat_id", 0), message_id=getattr(message, "message_id", ""),
        account=getattr(message, "account", ""), time=getattr(message, "time", 0))


#: Compact `message_id -> (chat, seq, time)` index.  The messages table already
#: carries these columns, but this table is the stable lookup path for actions
#: that only have a message id; it also keeps working if a future store prunes
#: heavy `elements`/`raw` payloads independently.
_REF_SCHEMA = """
CREATE TABLE IF NOT EXISTS message_refs (
    message_id INTEGER PRIMARY KEY,
    chat_type  TEXT    NOT NULL,
    chat_id    INTEGER NOT NULL,
    seq        INTEGER NOT NULL DEFAULT 0,
    time       INTEGER NOT NULL DEFAULT 0,
    account    TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_message_refs_chat ON message_refs(chat_type, chat_id, seq);
"""


class MessageStore(Protocol):
    backend: str

    def put(self, message: Message) -> None: ...
    def get(self, message_id: int) -> Message | None: ...
    def ref(self, message_id: int) -> dict[str, Any] | None: ...
    def forward_contexts(self, forward_id: str, *, account: str = "") -> list[dict[str, Any]]: ...
    def recent(self, limit: int = 50, *, account: str = "") -> list[Message]: ...
    def search(self, query: str = "", offset: int = 0, limit: int = 50) -> list[Message]: ...
    def count_matching(self, query: str = "") -> int: ...
    def count(self) -> int: ...
    def counts_by_bucket(self, start: int, end: int, bucket_seconds: int) -> dict[int, int]: ...
    def counts_by_bucket_and_account(self, start: int, end: int, bucket_seconds: int
                                     ) -> dict[int, dict[str, int]]: ...
    def prune(self) -> Any: ...
    def set_media_path(self, message_id: int, element_id: str, path: str) -> bool: ...
    def delete(self, message_id: int) -> bool: ...
    def delete_chat(self, chat_type: str, chat_id: int) -> int: ...
    def clear(self) -> int: ...
    def close(self) -> None: ...

    def search_page(self, query: str = "", *, offset: int = 0, limit: int = 50,
                    account: str = "") -> tuple[list[Message], int]:
        """一页搜索结果与命中总数。

        和 ``search`` 的区别只在于**取多少**：``search`` 返回调用方要的那一段，
        但它要求调用方先知道总数；而页面既要知道总数、又只要一页。分开做等于把同一份
        过滤跑两遍，``search("", 0, 100_000)`` 那种写法还会把整库读进内存。
        """
        ...

    def find_media_owner(self, identifier: str, *, limit: int = 50) -> dict[str, Any] | None:
        """按媒体标识（fileUuid / 文件名 / md5 / 路径）找到它所属的那条消息。

        返回 ``{message_id, time, chat_type, chat_id, element_id, element_type}``，找不到返回
        ``None``。``chat_type``/``chat_id`` 是重点：语音地址只能通过 NTV2 富媒体取，而那个请求
        必须知道消息在哪个群/哪个私聊。
        """
        ...

    def __len__(self) -> int: ...


#: 消息页那个"合并搜索框"覆盖的字段：正文、发送者、消息号、会话号。
#: `account` 现在是独立列（老库由 `_migrate_locked` 回填），直接比这一列。
_MERGED_SEARCH = (
    "lower(COALESCE(raw, '')) LIKE ? OR CAST(message_id AS TEXT) LIKE ?"
    " OR CAST(chat_id AS TEXT) LIKE ? OR lower(COALESCE(sender_name, '')) LIKE ?"
)


def _search_clause(query: str, account: str = "") -> tuple[str | None, list[Any]]:
    """把消息页的搜索条件编译成 ``WHERE`` 子句与参数。

    参数化：``needle`` 来自 HTTP 查询参数，拼进 SQL 就是注入。
    返回 ``(None, [])`` 表示没有条件——调用方据此走索引直取，不必扫描。
    """
    needle = str(query or "").strip().lower()
    clauses: list[str] = []
    params: list[Any] = []
    if needle:
        pattern = f"%{needle}%"
        kind = {"群": "group", "私": "private"}.get(needle)
        if kind:
            clauses.append(f"({_MERGED_SEARCH} OR chat_type = ?)")
            params.extend([pattern] * 4 + [kind])
        else:
            clauses.append(f"({_MERGED_SEARCH})")
            params.extend([pattern] * 4)
    if account:
        clauses.append("account = ?")
        params.append(str(account))
    if not clauses:
        return None, []
    return " WHERE " + " AND ".join(clauses), params


class MemoryStore:
    backend = "memory"

    def __init__(self, max_messages: int = 0, max_days: int = 0) -> None:
        self.max_messages = max(0, max_messages)
        self.max_days = max(0, max_days)
        self._messages: OrderedDict[int, Message] = OrderedDict()

    def put(self, message: Message) -> None:
        self._messages[message.message_id] = message
        self._messages.move_to_end(message.message_id)

    def forward_contexts(self, forward_id: str, *, account: str = "") -> list[dict[str, Any]]:
        wanted = str(forward_id or "").strip()
        if not wanted:
            return []
        found: dict[tuple[str, int], dict[str, Any]] = {}
        for message in reversed(self._messages.values()):
            if account and str(message.account or "") != str(account):
                continue
            for fid, kind, chat_id, mid, acct, stamp in forward_context_rows(message):
                if fid != wanted:
                    continue
                key = (kind, int(chat_id))
                old = found.get(key)
                if old is None or stamp >= int(old.get("seen_at") or 0):
                    found[key] = {"forward_id": fid, "chat_type": kind, "chat_id": int(chat_id),
                                  "message_id": mid, "account": acct, "seen_at": stamp,
                                  "context_kind": "forward"}
        return sorted(found.values(), key=lambda row: row["seen_at"], reverse=True)

    def get(self, message_id: int) -> Message | None:
        return self._messages.get(message_id)

    def find_seq(self, chat_type: str, chat_id: int, seq: int) -> Message | None:
        """Find a message by its real sequence within a conversation.

        Notice events carry only a ``message_seq`` (reaction/essence tips do
        not include the target message id). Consumers such as the other reference implementation's
        adapter expect ``message_id`` there, so the mapper resolves it from
        the message cache before emitting.
        """
        if not seq:
            return None
        for message in reversed(self._messages.values()):
            if (str(message.chat_type) == str(chat_type)
                    and int(message.chat_id) == int(chat_id)
                    and int(message.seq) == int(seq)):
                return message
        return None

    def ref(self, message_id: int) -> dict[str, Any] | None:
        message = self._messages.get(int(message_id))
        if message is None:
            return None
        return {
            "message_id": int(message.message_id),
            "chat_type": str(message.chat_type or ""),
            "chat_id": int(message.chat_id or 0),
            "seq": int(message.seq or 0),
            "time": int(message.time or 0),
            "account": str(message.account or ""),
        }

    def recent(self, limit: int = 50, *, account: str = "") -> list[Message]:
        rows = list(self._messages.values())
        if account:
            rows = [message for message in rows if str(message.account) == str(account)]
        return rows[-limit:]

    def search(self, query: str = "", offset: int = 0, limit: int = 50) -> list[Message]:
        needle = query.strip().lower()
        rows = [
            message for message in self._messages.values()
            if not needle or needle in (message.text or "").lower() or needle in str(message.chat_id)
        ]
        rows.sort(key=lambda message: (message.time, message.message_id))
        return rows[offset : offset + max(1, limit)]

    def count_matching(self, query: str = "") -> int:
        needle = query.strip().lower()
        if not needle:
            return len(self._messages)
        return sum(
            1 for message in self._messages.values()
            if needle in (message.text or "").lower() or needle in str(message.chat_id)
        )

    def search_page(self, query: str = "", *, offset: int = 0, limit: int = 50,
                    account: str = "") -> tuple[list[Message], int]:
        """一页搜索结果 + 命中总数，语义与 :meth:`SqliteStore.search_page` 一致。"""
        needle = str(query or "").strip().lower()
        rows = list(self._messages.values())
        if account:
            rows = [message for message in rows if str(message.account) == str(account)]
        if needle:
            kind = {"群": "group", "私": "private"}.get(needle)

            def hit(message: Message) -> bool:
                fields = (str(message.message_id), str(message.account), str(message.chat_id),
                          message.sender_name, message.sender_label, message.text or "")
                if any(needle in str(field).lower() for field in fields):
                    return True
                return bool(kind) and message.chat_type == kind

            rows = [message for message in rows if hit(message)]
        rows.sort(key=lambda message: (message.time, message.message_id), reverse=True)
        start = max(0, int(offset))
        return rows[start: start + max(1, int(limit))], len(rows)

    def accounts(self) -> list[str]:
        return sorted({str(message.account) for message in self._messages.values() if str(message.account)})

    def counts_by_bucket(self, start: int, end: int, bucket_seconds: int) -> dict[int, int]:
        """See :meth:`SqliteStore.counts_by_bucket`; the in-memory store answers the same question."""
        width = max(1, int(bucket_seconds))
        found: dict[int, int] = {}
        for message in self._messages.values():
            stamp = int(getattr(message, "time", 0) or 0)
            if not stamp or stamp < start or stamp >= end:
                continue
            slot = int(start) + ((stamp - int(start)) // width) * width
            found[slot] = found.get(slot, 0) + 1
        return found

    def counts_by_bucket_and_account(self, start: int, end: int, bucket_seconds: int
                                     ) -> dict[int, dict[str, int]]:
        """See :meth:`SqliteStore.counts_by_bucket_and_account`."""
        width = max(1, int(bucket_seconds))
        out: dict[int, dict[str, int]] = {}
        for message in self._messages.values():
            stamp = int(getattr(message, "time", 0) or 0)
            if not stamp or stamp < start or stamp >= end:
                continue
            bucket = int(start) + ((stamp - int(start)) // width) * width
            account = str(getattr(message, "account", "") or "") or "unknown"
            slot = out.setdefault(bucket, {})
            slot[account] = slot.get(account, 0) + 1
        return out

    def clear(self) -> int:
        """Drop every message. Returns how many were removed."""
        removed = len(self._messages)
        self._messages.clear()
        return removed

    def clear_account(self, account: str) -> int:
        """Drop one account's messages from this cache."""
        wanted = str(account or "")
        doomed = [key for key, message in self._messages.items()
                  if str(getattr(message, "account", "") or "") == wanted]
        for key in doomed:
            self._messages.pop(key, None)
        return len(doomed)

    def count(self) -> int:
        return len(self._messages)

    def find_media_owner(self, identifier: str, *, limit: int = 50) -> dict[str, Any] | None:
        """按媒体标识反查它所属的那条消息（内存版，语义同 :meth:`SqliteStore.find_media_owner`）。"""
        wanted = str(identifier or "").strip()
        if not wanted:
            return None
        ordered = sorted(self._messages.values(),
                         key=lambda message: (message.time, message.message_id), reverse=True)
        for message in ordered[: max(1, int(limit))]:
            for element in message.elements or []:
                data = element.data or {}
                for field in _MEDIA_ID_FIELDS:
                    value = data.get(field)
                    if value in (None, ""):
                        continue
                    text = str(value)
                    if text == wanted or text.replace("\\", "/").rsplit("/", 1)[-1] == wanted:
                        return {
                            "message_id": int(message.message_id),
                            "time": int(message.time or 0),
                            "chat_type": str(message.chat_type or ""),
                            "chat_id": int(message.chat_id or 0),
                            "element_id": str(data.get("element_id") or ""),
                            "element_type": str(element.type or ""),
                        }
        return None

    def set_media_path(self, message_id: int, element_id: str, path: str) -> bool:
        message = self._messages.get(message_id)
        if message is None:
            return False
        for element in message.elements:
            if str(element.data.get("element_id", "")) == str(element_id):
                element.data["local_path"] = path
                return True
        return False

    def delete(self, message_id: int) -> bool:
        return self._messages.pop(message_id, None) is not None

    def delete_chat(self, chat_type: str, chat_id: int) -> int:
        doomed = [key for key, message in self._messages.items()
                  if message.chat_type == chat_type and message.chat_id == chat_id]
        for key in doomed:
            self._messages.pop(key, None)
        return len(doomed)

    def prune(self) -> None:
        if self.max_messages and len(self._messages) > self.max_messages:
            for _ in range(len(self._messages) - self.max_messages):
                self._messages.popitem(last=False)
        if self.max_days:
            cutoff = int(time.time()) - self.max_days * 86400
            for message_id in [mid for mid, msg in self._messages.items() if msg.time and msg.time < cutoff]:
                self._messages.pop(message_id, None)

    def prune_placeholders(self) -> int:
        doomed = [key for key, message in self._messages.items()
                  if message.time == 0 and not message.elements]
        for key in doomed:
            self._messages.pop(key, None)
        return len(doomed)

    def close(self) -> None:
        self._messages.clear()

    def __len__(self) -> int:
        return len(self._messages)


class SqliteStore:
    backend = "sqlite"

    def __init__(self, path: Path, max_messages: int = 0, max_days: int = 0) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_messages = max(0, max_messages)
        self.max_days = max(0, max_days)
        self._lock = threading.Lock()
        self._fts = False
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._migrate_locked()
            self._db.commit()

    def _migrate_locked(self) -> None:
        """保证 `account` 列与它的索引存在，老库顺带回填。

        为什么值得一次迁移：账号原来只存在 `raw` 载荷里，于是"按账号分桶"的图表查询要对窗口内
        每一行做 `json_extract`——实测 3.6 万行 7 天窗口 126 ms，而同样的分桶只读 `time` 列是
        4.4 ms，差 28 倍。这一下就是 `/api/charts` 和每次页面渲染里最贵的一段。

        索引建在这里而不是 `SCHEMA` 里：老库先跑 `executescript(SCHEMA)`，那时 `account` 列还
        不存在，`CREATE INDEX ... (account, time)` 会直接报 "no such column"。
        """
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(messages)")}
        if "account" not in columns:
            self._db.execute("ALTER TABLE messages ADD COLUMN account TEXT NOT NULL DEFAULT ''")
            self._db.execute(
                "UPDATE messages SET account = COALESCE(json_extract(raw, '$.account'), '')"
            )
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_messages_account ON messages(account, time)")
        # 按时间窗口 + 账号分桶的查询要两列都从索引里拿到，才不用回表取行。
        # `(account, time)` 那个索引的前导列是账号，`WHERE time >= ?` 用不上它。
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_time_account ON messages(time, account)"
        )
        self._ensure_refs_locked()
        self._ensure_forward_contexts_locked()
        self._ensure_media_fts_locked()

    def _ensure_refs_locked(self) -> None:
        """Keep the compact message-id lookup table in sync with messages."""
        self._db.executescript(_REF_SCHEMA)
        self._db.execute(
            "INSERT OR REPLACE INTO message_refs "
            "(message_id, chat_type, chat_id, seq, time, account) "
            "SELECT message_id, chat_type, chat_id, seq, time, account FROM messages"
        )
        self._db.execute(
            "DELETE FROM message_refs WHERE message_id NOT IN (SELECT message_id FROM messages)"
        )
        self._db.executescript("""
        CREATE TRIGGER IF NOT EXISTS message_refs_ai AFTER INSERT ON messages BEGIN
            DELETE FROM message_refs WHERE message_id = new.message_id;
            INSERT INTO message_refs
                (message_id, chat_type, chat_id, seq, time, account)
            VALUES (new.message_id, new.chat_type, new.chat_id, new.seq, new.time, new.account);
        END;
        CREATE TRIGGER IF NOT EXISTS message_refs_au AFTER UPDATE ON messages BEGIN
            DELETE FROM message_refs WHERE message_id = new.message_id;
            INSERT INTO message_refs
                (message_id, chat_type, chat_id, seq, time, account)
            VALUES (new.message_id, new.chat_type, new.chat_id, new.seq, new.time, new.account);
        END;
        CREATE TRIGGER IF NOT EXISTS message_refs_ad AFTER DELETE ON messages BEGIN
            DELETE FROM message_refs WHERE message_id = old.message_id;
        END;
        """)

    def _ensure_forward_contexts_locked(self) -> None:
        """Create/backfill the persistent forward-card context index."""
        self._db.executescript(_FORWARD_SCHEMA)
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(forward_contexts)")}
        if "context_kind" not in columns:
            self._db.execute(
                "ALTER TABLE forward_contexts ADD COLUMN context_kind TEXT NOT NULL DEFAULT 'forward'")
        rows = self._db.execute(
            "SELECT message_id, time, chat_type, chat_id, elements, account "
            "FROM messages WHERE elements LIKE '%\"type\": \"forward\"%'"
        ).fetchall()
        for row in rows:
            try:
                elements = json.loads(row["elements"] or "[]")
            except (TypeError, ValueError):
                continue
            for values in forward_context_rows_from_elements(
                    elements, chat_type=row["chat_type"], chat_id=row["chat_id"],
                    message_id=row["message_id"], account=row["account"],
                    time=row["time"]):
                self._db.execute(
                    "INSERT OR REPLACE INTO forward_contexts "
                    "(forward_id, chat_type, chat_id, message_id, account, seen_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", values)

    def _record_forward_contexts(self, message: Message) -> None:
        for values in forward_context_rows(message):
            self._db.execute(
                "INSERT OR REPLACE INTO forward_contexts "
                "(forward_id, chat_type, chat_id, message_id, account, seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", values)

    def forward_contexts(self, forward_id: str, *, account: str = "") -> list[dict[str, Any]]:
        wanted = str(forward_id or "").strip()
        if not wanted:
            return []
        clauses = ["context_kind = 'forward'", "forward_id = ?"]
        params: list[Any] = [wanted]
        if account:
            clauses.append("(account = ? OR account = '')")
            params.append(str(account))
        rows = self._db.execute(
            "SELECT forward_id, chat_type, chat_id, message_id, account, seen_at, context_kind "
            "FROM forward_contexts WHERE " + " AND ".join(clauses)
            + " ORDER BY seen_at DESC", tuple(params)
        ).fetchall()
        return [dict(row) for row in rows]

    def _ensure_media_fts_locked(self) -> None:
        """建媒体反查的 FTS5 索引；SQLite 没有 FTS5/trigram 时退回 LIKE。"""
        try:
            table = self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_elements_fts'"
            ).fetchone()
            trigger = self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='messages_elements_ai'"
            ).fetchone()
            fresh = table is None
            if fresh:
                self._db.execute(
                    "CREATE VIRTUAL TABLE messages_elements_fts USING fts5("
                    "elements, content='messages', content_rowid='message_id', tokenize='trigram')"
                )
            self._db.executescript(_MEDIA_FTS_SCHEMA)
            # 新表（或触发器缺失，说明索引可能没跟上）时重建一次，之后由触发器维护。
            if fresh or trigger is None:
                self._db.execute(
                    "INSERT INTO messages_elements_fts(messages_elements_fts) VALUES('rebuild')"
                )
            self._fts = True
        except sqlite3.OperationalError:
            # 极端情况下（老 SQLite、未编译 FTS5）不影响主功能，反查继续走 LIKE。
            self._fts = False

    def put(self, message: Message) -> None:
        payload = message.to_dict()
        with self._lock:
            self._db.execute(
                """
                INSERT INTO messages (
                    message_id, seq, time, chat_type, chat_id, sender_uin, sender_uid,
                    sender_name, card, role, elements, raw, stored_at, account
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    seq=excluded.seq, time=excluded.time, chat_type=excluded.chat_type,
                    chat_id=excluded.chat_id, sender_uin=excluded.sender_uin,
                    sender_uid=excluded.sender_uid, sender_name=excluded.sender_name,
                    card=excluded.card, role=excluded.role, elements=excluded.elements,
                    raw=excluded.raw, stored_at=excluded.stored_at, account=excluded.account
                """,
                (
                    _sqlite_message_key(message.message_id),
                    message.seq if -(1 << 63) <= message.seq < (1 << 63) else str(message.seq),
                    message.time,
                    message.chat_type,
                    message.chat_id,
                    message.sender_uin,
                    message.sender_uid,
                    message.sender_name,
                    message.card,
                    message.role,
                    json.dumps(payload["elements"], ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                    int(time.time()),
                    str(message.account or ""),
                ),
            )
            self._record_forward_contexts(message)
            self._db.commit()

    def ref(self, message_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT message_id, chat_type, chat_id, seq, time, account "
                "FROM message_refs WHERE message_id = ?",
                (_sqlite_message_key(message_id),),
            ).fetchone()
        return dict(row) if row else None

    def get(self, message_id: int) -> Message | None:
        with self._lock:
            row = self._db.execute("SELECT raw FROM messages WHERE message_id = ?", (_sqlite_message_key(message_id),)).fetchone()
        return _message_from_raw(row["raw"]) if row else None

    def find_seq(self, chat_type: str, chat_id: int, seq: int) -> Message | None:
        """Find a cached message by its real sequence in one conversation."""
        if not seq:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT raw FROM messages WHERE chat_type = ? AND chat_id = ? AND seq = ? "
                "ORDER BY time DESC LIMIT 1",
                (str(chat_type), int(chat_id), int(seq)),
            ).fetchone()
            return _message_from_raw(row["raw"]) if row else None

    def recent(self, limit: int = 50, *, account: str = "") -> list[Message]:
        """最新的一页，可按账号收窄。

        `account` 不是锦上添花：两个号共用这一个库时，忙的那个会把窗口占满——实测最新 2000 条
        里一个号占 1921、另一个只剩 79，于是"取最近 N 条再按账号筛"对安静的号几乎等于空集。
        按账号在 SQL 里过滤，每个号都有自己的窗口。
        """
        sql = "SELECT raw FROM messages"
        params: list[Any] = []
        if account:
            sql += " WHERE account = ?"
            params.append(str(account))
        sql += " ORDER BY stored_at DESC, message_id DESC LIMIT ?"
        params.append(max(1, limit))
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return [message for message in (_message_from_raw(row["raw"]) for row in reversed(rows)) if message]

    def page_after(self, chat_type: str, chat_id: Any, *, after_id: int, limit: int = 80,
                   account: str = "") -> list[Message]:
        """取比 ``after_id`` 更新的消息（时间正序），供聊天栏增量轮询。"""
        params: list[Any] = [chat_type, int(chat_id), _sqlite_message_key(int(after_id))]
        clauses = " AND account = ?" if account else ""
        if account:
            params.append(str(account))
        sql = ("SELECT raw FROM messages WHERE chat_type = ? AND chat_id = ? AND message_id > ?"
               + clauses + " ORDER BY time ASC, message_id ASC LIMIT ?")
        params.append(max(1, limit))
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return [message for message in (_message_from_raw(row["raw"]) for row in rows) if message]

    def page(self, chat_type: str, chat_id: Any, *, limit: int = 80,
             before: Any = None, account: str = "") -> list[Message]:
        """按会话取一页历史（时间正序），走 ``(chat_type, chat_id, time)`` 索引。

        ``before`` 是排他游标（message_id）。没有它时取最新的一页；有它时取它
        之前的一页。``account`` 非空时只取该账号的消息——升级前的主库里混着
        多个账号，不在 SQL 里过滤就只能靠"多取几页再筛"，窗口会被别人的消息
        占满。
        """
        params: list[Any] = [chat_type, int(chat_id)]
        clauses = ""
        if account:
            # 账号有独立列（`idx_messages_account`），不必再解析 raw。
            clauses += " AND account = ?"
            params.append(str(account))
        if before is not None:
            key = _sqlite_message_key(int(before))
            # 用 (time, message_id) 一起比较：同一秒内的多条消息只比时间会漏行。
            clauses += (" AND (time < (SELECT time FROM messages WHERE message_id = ?)"
                        " OR (time = (SELECT time FROM messages WHERE message_id = ?)"
                        " AND message_id < ?))")
            params.extend([key, key, key])
        sql = ("SELECT raw FROM messages WHERE chat_type = ? AND chat_id = ?" + clauses
               + " ORDER BY time DESC, message_id DESC LIMIT ?")
        params.append(max(1, limit))
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return [message for message in (_message_from_raw(row["raw"]) for row in reversed(rows)) if message]

    def search(self, query: str = "", offset: int = 0, limit: int = 50) -> list[Message]:
        needle = f"%{query.strip()}%"
        with self._lock:
            rows = self._db.execute(
                """
                SELECT raw FROM messages
                WHERE (? = '%%') OR raw LIKE ? OR CAST(chat_id AS TEXT) LIKE ?
                ORDER BY stored_at DESC, message_id DESC LIMIT ? OFFSET ?
                """,
                (needle, needle, needle, max(1, limit), max(0, offset)),
            ).fetchall()
        return [message for message in (_message_from_raw(row["raw"]) for row in rows) if message]

    def count_matching(self, query: str = "") -> int:
        needle = f"%{query.strip()}%"
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS total FROM messages WHERE (? = '%%') OR raw LIKE ? OR CAST(chat_id AS TEXT) LIKE ?",
                (needle, needle, needle),
            ).fetchone()
        return int(row["total"]) if row else 0

    def search_page(self, query: str = "", *, offset: int = 0, limit: int = 50,
                    account: str = "") -> tuple[list[Message], int]:
        """一页搜索结果 + 命中总数，由 **一条** SQL 完成。

        调用方以前是 ``search("", 0, 100_000)``：把整库取出来、逐条 ``_message_from_raw``
        解析、再在 Python 里排序切页。库大之后这条路径每次要几秒，而它跑在事件循环上，
        期间状态轮询、图表、日志流全部排队——看上去就是整个 WebUI 卡死。

        这里把过滤、排序、分页交给 SQLite，``COUNT(*) OVER ()`` 顺带带回总数，省掉第二趟扫描。
        ``limit`` 是页大小。
        """
        limit = max(1, int(limit))
        offset = max(0, int(offset))
        where, params = _search_clause(query, account)
        if where is None:
            # 没有过滤条件时不要用 `COUNT(*) OVER ()`：窗口函数会为了数总数把每一行都读出来
            # （`raw` 平均几 KB，三万多行就是几百 MB）。没有 WHERE 时总数就是表行数，单独 COUNT 即可。
            with self._lock:
                rows = self._db.execute(
                    "SELECT raw FROM messages ORDER BY stored_at DESC, message_id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                counted = self._db.execute("SELECT COUNT(*) AS total FROM messages").fetchone()
            total = int(counted["total"]) if counted else 0
            return [message for message in (_message_from_raw(row["raw"]) for row in rows) if message], total

        with self._lock:
            rows = self._db.execute(
                "SELECT raw, COUNT(*) OVER () AS total FROM messages" + where
                + " ORDER BY stored_at DESC, message_id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            total = int(rows[0]["total"]) if rows else 0
            if not rows:
                # 空页（offset 越界）拿不到窗口值，只能补一次 COUNT——总页数仍要准确。
                counted = self._db.execute(
                    "SELECT COUNT(*) AS total FROM messages" + where, tuple(params)).fetchone()
                total = int(counted["total"]) if counted else 0
        return [message for message in (_message_from_raw(row["raw"]) for row in rows) if message], total

    def accounts(self) -> list[str]:
        """库里出现过的账号，供消息页的账号下拉。

        读 `account` 列（`idx_messages_account` 覆盖），不再解析每一行的 raw。
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT account FROM messages WHERE account <> ''"
            ).fetchall()
        return sorted(str(row["account"]) for row in rows if row["account"])

    def find_media_owner(self, identifier: str, *, limit: int = 50) -> dict[str, Any] | None:
        """按媒体标识（fileUuid、文件名或 md5）找到它所属的那条消息。

        为什么需要：调用方（例如 MaiBot 的 下游适配器）调 ``get_record`` 时只带
        ``file``/``file_id``，不带会话。而语音地址只能通过 NTV2 富媒体取，那个请求**必须**
        知道消息在哪个群/哪个私聊——没有会话信息，载荷连请求都发不出去。

        消息缓存里存着整条消息的元素，所以从标识反查会话是可行的。命中多条时取最新的那条：
        同一段语音被转发多次时，最近一次所在的会话才是调用方大概率关心的。

        匹配是"解析后精确比对"，不是子串命中——``LIKE`` 只用来缩小候选，避免把正文里恰好
        出现同样字符的消息算进来。
        """
        needle = str(identifier or "").strip()
        if not needle:
            return None
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        wanted = max(1, int(limit))
        rows = None
        # trigram 至少 3 个字符；更短的标识仍走 LIKE。
        if self._fts and len(needle) >= 3:
            phrase = '"' + needle.replace('"', '""') + '"'
            try:
                with self._lock:
                    rows = self._db.execute(
                        "SELECT message_id, time, chat_type, chat_id, elements FROM messages"
                        " WHERE message_id IN ("
                        "   SELECT rowid FROM messages_elements_fts WHERE elements MATCH ?)"
                        " ORDER BY time DESC, message_id DESC LIMIT ?",
                        (phrase, wanted),
                    ).fetchall()
            except sqlite3.OperationalError:
                rows = None
        if rows is None:
            with self._lock:
                rows = self._db.execute(
                    "SELECT message_id, time, chat_type, chat_id, elements FROM messages"
                    " WHERE elements LIKE ? ESCAPE '\\'"
                    " ORDER BY time DESC, message_id DESC LIMIT ?",
                    (pattern, wanted),
                ).fetchall()
        for row in rows:
            element = _element_matching(row["elements"], needle)
            if element is None:
                continue
            return {
                "message_id": int(row["message_id"]),
                "time": int(row["time"] or 0),
                "chat_type": str(row["chat_type"] or ""),
                "chat_id": int(row["chat_id"] or 0),
                "element_id": str(element.get("element_id") or ""),
                "element_type": str(element.get("type") or ""),
            }
        if self._fts and len(needle) >= 3:
            # 索引可能落后（旧库、手工写入）：候选不精确时再走一次 LIKE，保证结果不丢。
            with self._lock:
                rows = self._db.execute(
                    "SELECT message_id, time, chat_type, chat_id, elements FROM messages"
                    " WHERE elements LIKE ? ESCAPE '\\'"
                    " ORDER BY time DESC, message_id DESC LIMIT ?",
                    (pattern, wanted),
                ).fetchall()
            for row in rows:
                element = _element_matching(row["elements"], needle)
                if element is None:
                    continue
                return {
                    "message_id": int(row["message_id"]),
                    "time": int(row["time"] or 0),
                    "chat_type": str(row["chat_type"] or ""),
                    "chat_id": int(row["chat_id"] or 0),
                    "element_id": str(element.get("element_id") or ""),
                    "element_type": str(element.get("type") or ""),
                }
        return None

    def count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) AS total FROM messages").fetchone()
        return int(row["total"]) if row else 0

    def counts_by_bucket(self, start: int, end: int, bucket_seconds: int) -> dict[int, int]:
        """Message counts per `bucket_seconds` window between `start` and `end`, keyed by bucket start.

        Buckets are aligned to `start` so they do not shift between renders. Rows with no timestamp (`time = 0`)
        are left out: they cannot be placed on a time axis, and inventing a position for them would draw a spike
        that never happened. The grouping is integer arithmetic rather than a date function so it behaves the same
        whatever SQLite build is bundled.
        """
        width = max(1, int(bucket_seconds))
        with self._lock:
            rows = self._db.execute(
                """
                SELECT CAST((time - ?) / ? AS INTEGER) AS slot, COUNT(*) AS total
                FROM messages
                WHERE time >= ? AND time < ?
                GROUP BY slot
                """,
                (int(start), width, int(start), int(end)),
            ).fetchall()
        return {int(start) + int(row["slot"]) * width: int(row["total"]) for row in rows}

    def counts_by_bucket_and_account(self, start: int, end: int, bucket_seconds: int
                                     ) -> dict[int, dict[str, int]]:
        """Same buckets as :meth:`counts_by_bucket`, split one level further by account.

        账号有独立的列（`put` 写入，老库由 `_migrate_locked` 回填）。以前这里对窗口内每一行做
        `json_extract(raw, '$.account')`：3.6 万行 / 七天窗口实测 126 ms，而只读 `time` 列的同一
        条分桶是 4.4 ms。`/api/charts` 里最贵的就是这一段，也正是"点导航固定等一下"的那笔钱。
        """
        width = max(1, int(bucket_seconds))
        with self._lock:
            rows = self._db.execute(
                """
                SELECT CAST((time - ?) / ? AS INTEGER) AS slot,
                       account AS account,
                       COUNT(*) AS total
                FROM messages
                WHERE time >= ? AND time < ?
                GROUP BY slot, account
                """,
                (int(start), width, int(start), int(end)),
            ).fetchall()
        out: dict[int, dict[str, int]] = {}
        for row in rows:
            bucket = int(start) + int(row["slot"]) * width
            account = str(row["account"] or "") or "unknown"
            out.setdefault(bucket, {})[account] = int(row["total"])
        return out

    def _prune_locked(self) -> int:
        """Drop whatever the retention limits say is over, and report how many rows went.

        Called once at startup rather than after every insert. Pruning inside `put` made the limit a hard ceiling
        that quietly ate history as it was written; as a startup pass it means "the cache is trimmed when QSICK
        starts", and a session that runs for a week keeps what it recorded until the next restart.
        """
        removed = 0
        if self.max_messages:
            cursor = self._db.execute(
                """
                DELETE FROM messages WHERE message_id IN (
                    SELECT message_id FROM messages ORDER BY stored_at ASC, message_id ASC
                    LIMIT (SELECT MAX(COUNT(*) - ?, 0) FROM messages)
                )
                """,
                (self.max_messages,),
            )
            removed += max(0, cursor.rowcount or 0)
        if self.max_days:
            cutoff = int(time.time()) - self.max_days * 86400
            cursor = self._db.execute("DELETE FROM messages WHERE time > 0 AND time < ?", (cutoff,))
            removed += max(0, cursor.rowcount or 0)
        self._db.commit()
        return removed

    def prune(self) -> int:
        with self._lock:
            return self._prune_locked()

    def prune_placeholders(self) -> int:
        """Delete empty cache placeholders left by incomplete events.

        A message event that carried only message_id/seq/chat used to be
        backfilled into an all-zero Message (no elements, time 0). Those rows
        are not messages: they have no content, sender or timestamp. New ones
        are rejected in `Runtime._cache_pipeline`; this removes the old ones.
        """
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM messages WHERE time = 0 AND elements = '[]'"
            )
            self._db.commit()
            return max(0, cursor.rowcount or 0)

    def set_media_path(self, message_id: int, element_id: str, path: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT raw FROM messages WHERE message_id = ?", (_sqlite_message_key(message_id),)).fetchone()
            if row is None:
                return False
            try:
                payload = json.loads(row["raw"])
            except (TypeError, ValueError):
                return False
            changed = False
            for element in payload.get("elements") or []:
                if str((element.get("data") or {}).get("element_id", "")) == str(element_id):
                    element["data"]["local_path"] = path
                    changed = True
            if not changed:
                return False
            self._db.execute("UPDATE messages SET raw = ? WHERE message_id = ?",
                             (json.dumps(payload, ensure_ascii=False), _sqlite_message_key(message_id)))
            self._db.commit()
            return True

    def delete(self, message_id: int) -> bool:
        with self._lock:
            cursor = self._db.execute("DELETE FROM messages WHERE message_id = ?", (_sqlite_message_key(message_id),))
            self._db.execute("DELETE FROM forward_contexts WHERE message_id = ?", (str(message_id),))
            self._db.commit()
            return cursor.rowcount > 0

    def delete_chat(self, chat_type: str, chat_id: int) -> int:
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM messages WHERE chat_type = ? AND chat_id = ?", (chat_type, int(chat_id))
            )
            self._db.commit()
            return cursor.rowcount

    def clear(self) -> int:
        """Drop every message and give the space back.

        VACUUM is what actually shrinks the file -- a DELETE alone leaves the pages allocated, so the cache would
        still report its old size, which reads as the clear having failed. It needs an exclusive lock, so a failure
        is tolerated: the rows are gone either way and the next clear will reclaim the file.
        """
        with self._lock:
            cursor = self._db.execute("DELETE FROM messages")
            # `forward_contexts` is a separate table, not covered by the message
            # delete triggers. Leaving it behind keeps the database large and makes
            # "clear" look like it freed almost nothing.
            self._db.execute("DELETE FROM forward_contexts")
            self._db.execute("DELETE FROM message_refs")
            self._db.commit()
            removed = cursor.rowcount
            self._rebuild_fts_locked()
            self._vacuum_locked()
            return removed

    def clear_account(self, account: str) -> int:
        """Drop one account's messages and give the pages back."""
        wanted = str(account or "")
        with self._lock:
            cursor = self._db.execute("DELETE FROM messages WHERE account = ?", (wanted,))
            self._db.execute("DELETE FROM forward_contexts WHERE account = ?", (wanted,))
            self._db.execute("DELETE FROM message_refs WHERE account = ?", (wanted,))
            self._db.commit()
            removed = cursor.rowcount
            self._rebuild_fts_locked()
            self._vacuum_locked()
            return removed

    def _rebuild_fts_locked(self) -> None:
        """Rebuild the FTS index after a bulk delete.

        Per-row delete triggers only mark FTS rows deleted; the old segment
        blobs stay in the shadow tables. Without a rebuild they keep hundreds
        of MB on disk even when the messages table is empty.
        """
        if not self._fts:
            return
        try:
            self._db.execute(
                "INSERT INTO messages_elements_fts(messages_elements_fts) VALUES('rebuild')")
            self._db.commit()
        except sqlite3.Error:
            pass

    def _vacuum_locked(self) -> None:
        """Reclaim pages and truncate the WAL after deleting rows.

        The checkpoint has to happen *after* VACUUM: VACUUM writes the compacted
        database through the WAL, so a checkpoint before it leaves the old WAL
        (and its size) in place -- the panel then shows a cache that grew after
        clearing.
        """
        for statement in ("VACUUM", "PRAGMA wal_checkpoint(TRUNCATE)"):
            try:
                self._db.execute(statement)
                self._db.commit()
            except sqlite3.Error:
                continue

    def close(self) -> None:
        with self._lock:
            try:
                self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._db.close()

    def __len__(self) -> int:
        return self.count()


#: 元素里能标识一段媒体的字段。`file` 是 fileUuid 或文件名，`name`/`file_name` 是文件名；
#: `path` 让"调用方直接把本地路径当 file 传进来"也能查到归属（按 basename 比）。
_MEDIA_ID_FIELDS = ("file_id", "file", "name", "file_name", "md5", "path")


def _element_matching(elements_json: Any, needle: str) -> dict[str, Any] | None:
    """在一串元素里找到媒体标识等于 ``needle`` 的那个（解析后精确比对）。

    ``LIKE`` 只用来缩小候选行；这里再逐字段精确比一次，避免把正文里恰好出现同样字符的
    消息算成"这段语音的归属"。比较时也接受 basename：调用方可能传路径或带目录的名字。
    """
    try:
        elements = json.loads(elements_json or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(elements, list):
        return None
    wanted = str(needle or "").strip()
    if not wanted:
        return None
    for element in elements:
        if not isinstance(element, dict):
            continue
        data = element.get("data")
        if not isinstance(data, dict):
            continue
        for field in _MEDIA_ID_FIELDS:
            value = data.get(field)
            if value in (None, ""):
                continue
            text = str(value)
            if text == wanted or text.replace("\\", "/").rsplit("/", 1)[-1] == wanted:
                return {**data, "type": str(element.get("type") or "")}
    return None


def _sqlite_message_key(value: int) -> int:
    """Bijective uint64-to-signed key; public ID stays exact in the JSON envelope."""
    value = int(value)
    if value < 0 or value >= 1 << 64:
        raise ValueError("message ID is outside uint64 range")
    return value if value < 1 << 63 else value - (1 << 64)


def _message_from_raw(raw: str) -> Message | None:
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return Message.from_payload(payload)


def create_store(config: RuntimeConfig) -> MessageStore:
    limits = (config.rotation.max_messages, config.rotation.max_days)
    if config.storage.backend.lower() == "memory":
        return MemoryStore(*limits)
    path = Path(config.storage.path).expanduser() if config.storage.path else config.path("messages.db")
    return SqliteStore(path, *limits)


def store_info(store: MessageStore) -> dict[str, Any]:
    info: dict[str, Any] = {"backend": store.backend, "messages": len(store)}
    path = getattr(store, "path", None)
    if path is not None:
        info["path"] = str(path)
    return info
