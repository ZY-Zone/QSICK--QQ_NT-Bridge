"""The message cache has its own ingress, and the fan-out feeds it a copy.

Two properties matter, and both are about not letting a cache problem become a messaging problem:

  * the ingress stores what it is given, and treats a repeat as an update -- `put` upserts on `message_id`, which
    is what makes "forward a copy" safe rather than duplicating every row
  * the fan-out never fails because the cache is unreachable; a missing copy is the cost, not a lost event
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from qsick.cache_server import create_app  # noqa: E402
from qsick.config import RuntimeConfig  # noqa: E402
from qsick.runtime import Runtime  # noqa: E402

import pytest
from identities import ACCOUNTS, AVAILABLE, SKIP_REASON

ACCOUNT = ACCOUNTS.account
GROUP = ACCOUNTS.group


def payload(**overrides) -> dict:
    body = {
        "message_id": 7710930000000000001,
        "seq": 7,
        "time": 1795340000,
        "chat": {"type": "group", "id": GROUP},
        "sender": {"uin": int(ACCOUNTS.other), "nickname": "星辰宿念", "role": "member"},
        "elements": [{"type": "text", "data": {"text": "hello"}}],
        "account": ACCOUNT,
    }
    body.update(overrides)
    return body


@pytest.fixture()
async def runtime(tmp_path: Path):
    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    config.transport.mode = "mock"
    config.log.level = "WARN"
    config.message_cache.enabled = False  # the tests drive the app directly
    instance = Runtime(config)
    await instance.start(serve=False)
    try:
        yield instance
    finally:
        await instance.stop()


class TestIngress:
    def test_a_message_is_stored(self, runtime):
        client = TestClient(create_app(runtime))
        response = client.post("/message", json=payload())
        assert response.status_code == 200
        assert response.json()["ok"] is True
        stored = runtime.cache_store.recent(limit=5)
        assert [item.message_id for item in stored] == [7710930000000000001]

    def test_a_repeat_updates_instead_of_duplicating(self, runtime):
        client = TestClient(create_app(runtime))
        client.post("/message", json=payload())
        client.post("/message", json=payload(elements=[{"type": "text", "data": {"text": "edited"}}]))
        stored = runtime.cache_store.recent(limit=10)
        assert len(stored) == 1, "同一条消息的副本必须覆盖，而不是新增一行"
        assert "edited" in stored[0].text

    def test_a_message_without_an_id_is_rejected(self, runtime):
        client = TestClient(create_app(runtime))
        assert client.post("/message", json=payload(message_id=0)).status_code == 400

    def test_a_body_that_is_not_json_is_rejected(self, runtime):
        client = TestClient(create_app(runtime))
        assert client.post("/message", content=b"not json",
                           headers={"Content-Type": "application/json"}).status_code == 400

    def test_an_array_body_is_rejected(self, runtime):
        client = TestClient(create_app(runtime))
        assert client.post("/message", json=[payload()]).status_code == 400

    def test_health_answers(self, runtime):
        client = TestClient(create_app(runtime))
        body = client.get("/health").json()
        assert body["status"] == "ok"

    def test_recent_entries_are_readable(self, runtime):
        client = TestClient(create_app(runtime))
        client.post("/message", json=payload())
        listed = client.get("/messages?limit=5").json()
        assert listed["ok"] is True
        assert len(listed["messages"]) == 1


class TestFanOutCopy:
    async def test_the_copy_is_skipped_when_disabled(self, runtime):
        # Nothing is attempted when the cache is switched off, so a disabled cache cannot fill up.
        runtime.config.message_cache.enabled = False
        await runtime._cache_pipeline({"post_type": "message", "message_type": "group",
                                   "self_id": ACCOUNT, "user_id": 1, "group_id": GROUP,
                                   "message_id": 777, "message": []})
        assert runtime.cache_store.recent(limit=5) == []

    async def test_a_message_is_recorded(self, runtime):
        runtime.config.message_cache.enabled = True
        await runtime._cache_pipeline({"post_type": "message", "message_type": "group",
                                   "self_id": ACCOUNT, "user_id": int(ACCOUNTS.other), "group_id": GROUP,
                                   "message_id": 42, "message_seq": 1, "time": 1795340000,
                                   "message": [{"type": "text", "data": {"text": "hi"}}],
                                   "sender": {"uin": int(ACCOUNTS.other), "nickname": "A"}})
        stored = runtime.cache_store.recent(limit=5)
        assert [item.message_id for item in stored] == [42], "转发的事件必须自己落到缓存库里"
        assert stored[0].account == ACCOUNT
        assert stored[0].is_group

    async def test_a_repeat_does_not_duplicate(self, runtime):
        runtime.config.message_cache.enabled = True
        event = {"post_type": "message", "message_type": "group",
                 "self_id": ACCOUNT, "user_id": int(ACCOUNTS.other), "group_id": GROUP,
                 "message_id": 43, "message": [{"type": "text", "data": {"text": "one"}}],
                 "sender": {"uin": int(ACCOUNTS.other)}}
        await runtime._cache_pipeline(event)
        event["message"] = [{"type": "text", "data": {"text": "two"}}]
        await runtime._cache_pipeline(event)
        stored = runtime.cache_store.recent(limit=10)
        assert len(stored) == 1
        assert "two" in stored[0].text

    async def test_non_message_events_are_not_recorded(self, runtime):
        runtime.config.message_cache.enabled = True
        for event in ({"post_type": "meta_event"}, {"post_type": "notice"},
                      {"post_type": "request"}):
            await runtime._cache_pipeline(event)
        assert runtime.cache_store.recent(limit=5) == []

    async def test_a_message_without_an_id_is_ignored(self, runtime):
        runtime.config.message_cache.enabled = True
        await runtime._cache_pipeline({"post_type": "message", "message_type": "group",
                                   "self_id": ACCOUNT, "user_id": 1, "group_id": GROUP,
                                   "message_id": 0, "message": []})
        assert runtime.cache_store.recent(limit=5) == []

    async def test_a_message_without_elements_is_not_recorded(self, runtime):
        """登录/历史边界上出现过只有 id/seq/chat 的事件；不能把它落成一条空白消息。"""
        runtime.config.message_cache.enabled = True
        await runtime._cache_pipeline({"post_type": "message", "message_type": "group",
                                   "self_id": ACCOUNT, "user_id": 1, "group_id": GROUP,
                                   "message_id": 46, "message_seq": 9, "time": 0,
                                   "message": []})
        assert runtime.cache_store.recent(limit=5) == []

    async def test_old_empty_placeholders_are_removed(self, runtime):
        from qsick.protocol.message import Message

        empty = Message.from_payload({
            "message_id": 47,
            "seq": 10,
            "time": 0,
            "chat": {"type": "group", "id": GROUP},
            "elements": [],
        })
        runtime.cache_store.put(empty)
        assert runtime.cache_store.get(47) is not None
        assert runtime.cache_store.prune_placeholders() == 1
        assert runtime.cache_store.get(47) is None

    async def test_the_copy_keeps_fields_the_event_never_carries(self, runtime):
        """缓存要存**内部**元素，不是事件里那份段。

        实测同一条私聊文件：实例库里的元素有 7 个键（含 `file_id`、`file_10m_md5`），全局缓存
        只剩段上那 6 个、两者都没有。后果不是"少一点信息"，而是**取不出文件地址**——私聊取地址
        要的就是 fileUuid（`file_id`）和 `file_10m_md5`，两个都不在段上。
        """
        runtime.config.message_cache.enabled = True
        from qsick.protocol.message import Message

        internal = Message.from_payload(payload(elements=[{
            "type": "file",
            "data": {"file_id": "uuid-1", "file_name": "a.png", "file_size": "1324800",
                     "file_10m_md5": "e3f2b02ce06e79ac6d4c02530aebed6b", "element_id": "77"},
        }]))
        event = {"post_type": "message", "message_type": "group", "self_id": ACCOUNT,
                 "user_id": int(ACCOUNTS.other), "group_id": GROUP, "message_id": 44,
                 # 事件里是裁剪过的段：没有 file_id、没有 file_10m_md5
                 "message": [{"type": "file", "data": {"file": "a.png", "file_name": "a.png",
                                                       "file_size": "1324800", "name": "a.png"}}],
                 "sender": {"uin": int(ACCOUNTS.other)}}
        await runtime._cache_pipeline(event, internal)
        [stored] = runtime.cache_store.recent(limit=5)
        data = stored.elements[0].data
        assert data.get("file_id") == "uuid-1"
        assert data.get("file_10m_md5") == "e3f2b02ce06e79ac6d4c02530aebed6b"

    async def test_without_an_internal_message_it_still_falls_back_to_the_event(self, runtime):
        """没有内部消息时退回段回填：这条路径会丢字段，但不能因此不存。"""
        runtime.config.message_cache.enabled = True
        await runtime._cache_pipeline({"post_type": "message", "message_type": "group",
                                       "self_id": ACCOUNT, "user_id": 1, "group_id": GROUP,
                                       "message_id": 45, "message_seq": 1, "time": 1795340000,
                                       "message": [{"type": "file", "data": {"file": "a.png"}}],
                                       "sender": {"uin": 1}})
        [stored] = runtime.cache_store.recent(limit=5)
        assert stored.message_id == 45
        assert stored.elements[0].data.get("file") == "a.png"


def test_the_message_path_hands_the_internal_message_to_the_cache():
    """`_publish` 必须把内部消息传下去——否则缓存又退回"从段回填"。"""
    source = (REPO / "src" / "qsick" / "runtime.py").read_text(encoding="utf-8")
    assert "await self._publish(ob_event, message=message)" in source
    assert "async def _publish(self, event: dict[str, Any], *, message:" in source
    assert "async def _cache_pipeline(self, event: dict[str, Any]," in source

pytestmark = pytest.mark.skipif(not AVAILABLE, reason=SKIP_REASON)
