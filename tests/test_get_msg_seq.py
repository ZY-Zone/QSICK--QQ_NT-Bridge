from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions.message.get_msg import _handle
from qsick.protocol.elements import Element
from qsick.protocol.message import Message
from qsick.raw_store import RawMessageStore
from qsick.storage import MemoryStore


def _ctx(store: MemoryStore) -> SimpleNamespace:
    return SimpleNamespace(
        store=store,
        runtime=SimpleNamespace(instances=None, cache_store=store, store=store),
        account="10001",
        protocol="onebotv11",
    )


def test_get_msg_finds_face_by_sequence_in_cached_store() -> None:
    store = MemoryStore()
    message = Message(7001, 17, 1700000000, "group", 22, 33, account="10001",
                      elements=[Element("face", {"id": "312"})])
    store.put(message)
    out = asyncio.run(_handle(_ctx(store), message_seq=17, group_id=22))
    assert out["message_id"] == 7001
    assert out["message_seq"] == 17
    assert out["message"] == [{"type": "face", "data": {"id": "312"}}]


def test_get_msg_does_not_require_message_id_when_sequence_is_cached() -> None:
    store = MemoryStore()
    message = Message(7002, 18, 1700000000, "private", 44, 33, account="10001",
                      elements=[Element("image", {"url": "https://img.test/a.png"})])
    store.put(message)
    out = asyncio.run(_handle(_ctx(store), message_seq=18, user_id=44))
    assert out["message_id"] == 7002
    assert out["message_type"] == "private"
    assert out["message"][0]["type"] == "image"


def test_raw_message_store_exposes_sequence_lookup(tmp_path) -> None:
    store = RawMessageStore(tmp_path / "messages.db")
    try:
        store.put(Message(7003, 19, 1700000000, "group", 55, 66, account="10001",
                          elements=[Element("face", {"id": "312"})]))
        found = store.find_seq("group", 55, 19)
        assert found is not None
        assert found.message_id == 7003
        assert found.elements[0].type == "face"
        assert store.find_seq("group", 55, 20) is None
    finally:
        store.close()

