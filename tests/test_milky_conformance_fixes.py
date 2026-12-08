"""Milky conformance regressions found in the protocol audit."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)


def test_friend_nudge_reports_the_friend_when_self_sends():
    from protocols.milky.events import convert

    event = convert({
        "time": 1, "self_id": 1, "post_type": "notice",
        "notice_type": "notify", "sub_type": "poke",
        "user_id": 1, "target_id": 2,
    })
    assert event["event_type"] == "friend_nudge"
    assert event["data"]["user_id"] == 2
    assert event["data"]["is_self_send"] is True
    assert event["data"]["is_self_receive"] is False


def test_friend_nudge_still_reports_the_friend_when_received():
    from protocols.milky.events import convert

    event = convert({
        "time": 1, "self_id": 1, "post_type": "notice",
        "notice_type": "notify", "sub_type": "poke",
        "user_id": 2, "target_id": 1,
    })
    assert event["data"]["user_id"] == 2
    assert event["data"]["is_self_receive"] is True


def test_group_reaction_keeps_emoji_type():
    from protocols.milky.events import convert

    event = convert({
        "time": 1, "self_id": 1, "post_type": "notice",
        "notice_type": "group_msg_emoji_like",
        "group_id": 3, "user_id": 2, "message_seq": 7,
        "likes": [{"emoji_id": "128"}],
        "reaction_type": "emoji",
    })
    assert event["data"]["reaction_type"] == "emoji"


def test_face_segment_has_the_required_is_large_field():
    from protocols.milky.codec import part_to_segment

    segment = part_to_segment({"kind": "emotion", "emotion": {"id": "14"}})
    assert segment == {"type": "face", "face_id": "14", "is_large": False}


def test_essence_api_passes_pagination_only_for_milky():
    from protocols.milky.actions import resolve

    name, body = resolve("get_group_essence_messages", {
        "group_id": 1, "page_index": 2, "page_size": 10,
    })
    assert name == "get_essence_msg_list"
    assert body == {
        "group_id": 1, "page_index": 2, "page_size": 10, "_milky_page": True,
    }


def test_essence_action_returns_the_requested_page(monkeypatch):
    from qsick.onebot.actions.extended import get_essence_msg_list as module

    rows = [{"message_seq": index, "message_time": index} for index in range(1, 8)]

    async def fake(_ctx, _group_id):
        return rows

    monkeypatch.setattr(module, "get_essence_list", fake)
    action = module.GetEssenceMsgListAction()
    result = asyncio.run(action.run(
        object(), group_id=1, page_index=1, page_size=3, _milky_page=True))

    assert result == {"messages": rows[3:6], "is_end": False}


def test_essence_action_keeps_onebot_list_shape(monkeypatch):
    from qsick.onebot.actions.extended import get_essence_msg_list as module

    rows = [{"message_seq": 1, "message_time": 1}]

    async def fake(_ctx, _group_id):
        return rows

    monkeypatch.setattr(module, "get_essence_list", fake)
    action = module.GetEssenceMsgListAction()
    result = asyncio.run(action.run(object(), group_id=1))
    assert result == rows


def test_group_notifications_cover_the_full_union():
    from types import SimpleNamespace
    from qsick.onebot.milky_bridge import MilkyBridge

    bridge = MilkyBridge(SimpleNamespace(_uid_to_uin={"u_applicant": 100, "u_operator": 200}))
    result = {"status": "ok", "data": {"notifies": [
        {"type": 7, "flag": "11", "group_id": 3, "status": 1,
         "user_id_uid": "u_applicant", "comment": "hi", "doubt": False},
        {"type": 1, "flag": "12", "group_id": 3, "status": 1,
         "user_id_uid": "u_applicant", "inviter_uid": "u_operator"},
        {"type": 8, "flag": "13", "group_id": 3, "status": 1,
         "user_id_uid": "u_applicant", "inviter_uid": "u_operator"},
        {"type": 9, "flag": "14", "group_id": 3, "status": 1,
         "user_id_uid": "u_applicant", "inviter_uid": "u_operator"},
        {"type": 11, "flag": "15", "group_id": 3, "status": 1,
         "user_id_uid": "u_applicant"},
    ]}}
    out = bridge.group_notifications(result, {"limit": 20})
    notifications = out["data"]["notifications"]
    # The spec requires notification_seq descending.
    assert [item["type"] for item in notifications] == [
        "quit", "kick", "admin_change", "invited_join_request", "join_request",
    ]
    by_type = {item["type"]: item for item in notifications}
    assert by_type["join_request"]["initiator_id"] == 100
    assert by_type["invited_join_request"]["target_user_id"] == 100
    assert by_type["invited_join_request"]["initiator_id"] == 200
    assert by_type["admin_change"]["is_set"] is True
    assert by_type["admin_change"]["operator_id"] == 200
    assert by_type["kick"]["target_user_id"] == 100
    assert by_type["quit"]["target_user_id"] == 100


def test_user_profile_contains_the_required_schema_fields():
    from protocols.milky.replies import convert

    data = convert("get_user_profile", {"nickname": "name"})
    for key in ("qid", "age", "sex", "remark", "bio", "level", "country", "city", "school"):
        assert key in data
    assert data["sex"] == "unknown"


def test_persist_group_file_uses_oidb_0x6d9_0():
    from types import SimpleNamespace
    from qsick.onebot.actions.group_file.persist_group_file import PersistGroupFileAction

    calls = []

    class Ctx:
        account = "1"
        async def call(self, op, params, timeout=None):
            calls.append((op, dict(params)))
            return SimpleNamespace(ok=True, data={"error_code": 0}, message="")

    result = asyncio.run(PersistGroupFileAction().run(Ctx(), group_id=7, file_id="f1"))
    assert result == {}
    assert calls[0][0] == "oidb.call"
    params = calls[0][1]
    assert params["command"] == 0x6D9
    assert params["sub_command"] == 0
    # body: field 1 -> {1 groupUin, 3 busiType=102, 4 fileId}
    assert bytes.fromhex(params["body_hex"]).hex().startswith("0a")


def test_group_invited_join_request_uses_the_correlated_sequence():
    from protocols.milky.events import convert

    out = convert({
        "post_type": "request", "request_type": "group", "sub_type": "invite",
        "time": 1, "self_id": 1, "group_id": 3, "user_id": 4,
        "target_user_id": 2, "notification_seq": 55,
    })
    assert out["event_type"] == "group_invited_join_request"
    assert out["data"] == {
        "group_id": 3, "notification_seq": 55, "initiator_id": 4, "target_user_id": 2,
    }


def test_group_invited_join_request_without_a_sequence_is_not_emitted():
    from protocols.milky.events import convert

    out = convert({
        "post_type": "request", "request_type": "group", "sub_type": "invite",
        "time": 1, "self_id": 1, "group_id": 3, "user_id": 4, "target_user_id": 2,
    })
    assert out["event_type"] != "group_invited_join_request"


def test_resource_temp_url_decodes_the_file_id_and_download_response():
    import base64
    from types import SimpleNamespace
    from qsick.onebot.actions.system.get_resource_temp_url import GetResourceTempUrlAction
    from qsick.protocol import pb

    file_id = pb.message({3: pb.varint_field(3, 1), 4: pb.varint_field(4, 1406),
                          10: pb.varint_field(10, 60)})
    resource = base64.urlsafe_b64encode(file_id).decode().rstrip("=")
    download = pb.message({
        1: pb.string_field(1, "?rkey=abc"),
        3: pb.message_field(3, pb.message({
            1: pb.string_field(1, "multimedia.example"),
            2: pb.string_field(2, "/download"),
        })),
    })
    response = pb.message({3: pb.message_field(3, download)})

    class Ctx:
        account = "1"
        self_id = 1
        runtime = SimpleNamespace(_uid_to_uin={"u_self": "1"})
        async def call(self, op, params, timeout=None):
            assert op == "oidb.call"
            assert params["command"] == 0x11C5
            return SimpleNamespace(ok=True, data={
                "error_code": 0, "body_hex": response.hex(),
            }, message="")

    result = asyncio.run(GetResourceTempUrlAction().run(Ctx(), resource_id=resource))
    assert result["url"] == "https://multimedia.example/download?rkey=abc"


def test_runtime_correlates_an_invite_with_its_pending_notification():
    from qsick.runtime import Runtime

    runtime = object.__new__(Runtime)

    async def invoke(action, params=None):
        assert action == "get_group_notices"
        assert params["include_all"] is True
        return {"data": {"notifies": [
            {"type": 22, "flag": "77", "group_id": 3,
             "user_id_uid": "u_target", "inviter_uid": "u_inviter"},
        ]}}

    runtime.invoke = invoke  # type: ignore[method-assign]
    seq = asyncio.run(runtime._group_request_seq("1", {
        "sub_type": "invite", "self_id": 1, "target_user_id": 2,
        "group_id": 3, "user_id_uid": "u_inviter",
        "target_user_uid": "u_target",
    }))
    assert seq == "77"


def test_runtime_correlates_a_join_request_with_its_pending_notification():
    from qsick.runtime import Runtime

    runtime = object.__new__(Runtime)

    async def invoke(action, params=None):
        return {"data": {"notifies": [
            {"type": 7, "flag": "88", "group_id": 3, "user_id_uid": "u_applicant"},
        ]}}

    runtime.invoke = invoke  # type: ignore[method-assign]
    seq = asyncio.run(runtime._group_request_seq("1", {
        "sub_type": "add", "self_id": 1, "group_id": 3,
        "user_id_uid": "u_applicant",
    }))
    assert seq == "88"


def test_history_limit_is_bounded_like_the_spec():
    from protocols.milky.actions import resolve

    try:
        resolve("get_history_messages", {"message_scene": "group", "peer_id": 1, "limit": 31})
    except Exception as exc:
        assert "between 1 and 30" in str(exc)
    else:
        raise AssertionError("limit above 30 was accepted")


def test_get_msg_can_fall_back_to_anchored_history(monkeypatch):
    from types import SimpleNamespace
    from qsick.onebot.actions.message import get_msg as module

    async def fake_call(ctx, op, params, what=""):
        assert op == "history.group"
        assert params["message_seq"] == 7
        return {"messages": [{
            "message_id": 99, "message_seq": 7, "time": 1,
            "message_type": "group", "group_id": 22,
            "sender": {"user_id": 33, "nickname": "x"}, "elements": [],
        }]}

    monkeypatch.setattr(module, "call", fake_call)
    ctx = SimpleNamespace(store=None, runtime=SimpleNamespace())
    got = asyncio.run(module._handle(ctx, message_id=0, message_seq=7, group_id=22))
    assert got["message_id"] == 99
    assert got["message_seq"] == 7


def test_message_ref_index_tracks_put_update_and_delete(tmp_path):
    from qsick.protocol.message import Message
    from qsick.storage import SqliteStore

    store = SqliteStore(tmp_path / "messages.db")
    message = Message(123, 9, 1700000000, "group", 456, 789,
                      elements=[], account="1")
    store.put(message)
    assert store.ref(123) == {
        "message_id": 123, "chat_type": "group", "chat_id": 456,
        "seq": 9, "time": 1700000000, "account": "1",
    }
    message.seq = 10
    message.time = 1700000001
    store.put(message)
    assert store.ref(123)["seq"] == 10
    assert store.ref(123)["time"] == 1700000001
    store.delete(123)
    assert store.ref(123) is None
    store.close()


def test_get_forward_msg_without_chat_uses_longmsg(monkeypatch):
    from types import SimpleNamespace
    from qsick.onebot.actions.message import get_forward_msg as module

    async def fake_call(ctx, op, params, where=""):
        assert op == "forward.get.by_resid"
        assert params["res_id"] == "resource123"
        return {"message": [{"type": "node", "data": {
            "user_id": 2, "nickname": "n", "time": 1,
            "content": [{"type": "text", "data": {"text": "x"}}],
        }}]}

    monkeypatch.setattr(module, "call", fake_call)
    got = asyncio.run(module._handle(SimpleNamespace(), id="resource123"))
    assert got["message"][0]["data"]["nickname"] == "n"


def test_forward_contexts_are_persisted_with_a_special_marker(tmp_path):
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.storage import SqliteStore

    store = SqliteStore(tmp_path / "messages.db")
    message = Message(321, 1, 1700000000, "group", 456, 789, account="3905548034",
                      elements=[Element("forward", {"res_id": "forward-resource"})])
    store.put(message)
    rows = store.forward_contexts("forward-resource", account="3905548034")
    assert rows and rows[0]["chat_type"] == "group"
    assert rows[0]["chat_id"] == 456
    assert rows[0]["context_kind"] == "forward"
    store.close()


def test_forward_contexts_survive_a_new_store_instance(tmp_path):
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.storage import SqliteStore

    path = tmp_path / "messages.db"
    first = SqliteStore(path)
    first.put(Message(322, 2, 1700000001, "private", 789, 456, account="3905548034",
                      elements=[Element("forward", {"id": "forward-2"})]))
    first.close()
    second = SqliteStore(path)
    rows = second.forward_contexts("forward-2", account="3905548034")
    assert rows and rows[0]["chat_type"] == "private"
    assert rows[0]["chat_id"] == 789
    second.close()


def test_raw_store_forward_context_survives_restart(tmp_path):
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.raw_store import RawMessageStore

    path = tmp_path / "instance.db"
    first = RawMessageStore(path)
    first.put(Message(323, 3, 1700000002, "group", 1057604000, 456,
                      account="3905548034",
                      elements=[Element("forward", {"res_id": "raw-forward"})]))
    first.close()
    second = RawMessageStore(path)
    rows = second.forward_contexts("raw-forward", account="3905548034")
    assert rows and rows[0]["chat_type"] == "group"
    assert rows[0]["chat_id"] == 1057604000
    second.close()


def test_forward_card_without_res_id_is_indexed_by_its_message_id(tmp_path):
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.storage import SqliteStore

    store = SqliteStore(tmp_path / "messages.db")
    store.put(Message(324, 4, 1700000003, "group", 456, 789, account="3905548034",
                      elements=[Element("forward", {"res_id": "", "summary": "x"})]))
    rows = store.forward_contexts("324", account="3905548034")
    assert rows and rows[0]["message_id"] == "324"
    assert rows[0]["context_kind"] == "forward"
    store.close()


def test_group_invitation_uses_the_invite_notification_type():
    from protocols.milky.actions import _group_decision

    action, params = _group_decision({
        "group_id": 1, "invitation_seq": 2, "notification_type": "invited_join_request",
    }, approve=True)
    assert action == "set_group_add_request"
    assert params["type"] == 1


def test_friend_list_uses_native_categories():
    from types import SimpleNamespace
    from qsick.onebot.actions.friend import get_friend_list as module

    async def fake_call(ctx, op, params, what=""):
        assert op == "friend.categories"
        return [{
            "categoryId": 7, "categoryName": "friends",
            "buddyList": [{"uin": 2, "user_id": 2, "nickname": "n", "remark": ""}],
        }]

    original = module.call
    module.call = fake_call
    try:
        ctx = SimpleNamespace(config=SimpleNamespace(onebot=SimpleNamespace(cache_seconds=0)))
        rows = asyncio.run(module._handle(ctx))
    finally:
        module.call = original
    assert rows[0]["category_id"] == 7
    assert rows[0]["category_name"] == "friends"


def test_friend_info_requests_category_enrichment():
    from protocols.milky import actions

    action, params = actions.resolve("get_friend_info", {"user_id": 2})
    assert action == "get_stranger_info"
    assert params["include_category"] is True


def test_accept_group_invitation_supplies_the_invite_type():
    from protocols.milky.actions import resolve

    action, params = resolve("accept_group_invitation", {"group_id": 1, "invitation_seq": 2})
    assert action == "set_group_add_request"
    assert params["type"] == 1
    assert params["approve"] is True


def test_resource_temp_url_uses_ntv2_reserved_zero():
    from types import SimpleNamespace
    from qsick.onebot.actions.system import get_resource_temp_url as module

    captured = {}
    async def fake_call(ctx, op, params, what=""):
        assert op == "oidb.call"
        captured.update(params)
        return {"error_code": 1, "body_hex": ""}

    original = module.call
    module.call = fake_call
    try:
        ctx = SimpleNamespace(runtime=SimpleNamespace(_uid_to_uin={"u_self": "1"}),
                              self_id=1, account="1")
        # Base64url of a tiny protobuf FileId with appId 1407.
        import base64
        from qsick.protocol import pb
        raw = pb.message({3: pb.varint_field(3, 1), 4: pb.varint_field(4, 1407)})
        resource = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        try:
            asyncio.run(module.GetResourceTempUrlAction().run(ctx, resource_id=resource))
        except Exception:
            pass
    finally:
        module.call = original
    assert captured["reserved"] == 0
    assert captured["command"] == 0x11C4


def test_full_profile_parses_oidb_fe1_properties():
    from types import SimpleNamespace
    from qsick.onebot.actions.friend import get_stranger_info as module
    from qsick.protocol import pb

    def number(key, value):
        return pb.message({1: pb.varint_field(1, key), 2: pb.varint_field(2, value)})

    def text(key, value):
        return pb.message({1: pb.varint_field(1, key), 2: pb.string_field(2, value)})

    props = pb.message({
        1: b"".join(pb.message_field(1, number(key, value))
                    for key, value in ((105, 32), (20009, 2), (20037, 24))),
        2: b"".join(pb.message_field(2, text(key, value))
                    for key, value in ((102, "sign"), (103, "remark"),
                                       (20003, "CN"), (20004, "Shanghai"),
                                       (20021, "school"), (27394, "qid"))),
    })
    answer = pb.message_field(1, pb.message_field(2, props))

    async def fake_call(ctx, op, params, what=""):
        assert op == "oidb.call"
        assert params["command"] == 0xFE1
        return {"error_code": 0, "body_hex": answer.hex()}

    original = module.call
    module.call = fake_call
    try:
        out = asyncio.run(module._full_profile(SimpleNamespace(), 2))
    finally:
        module.call = original
    assert out["level"] == 32
    assert out["sex"] == "female"
    assert out["age"] == 24
    assert out["bio"] == "sign"
    assert out["country"] == "CN"
    assert out["city"] == "Shanghai"
    assert out["school"] == "school"
    assert out["qid"] == "qid"


def test_resource_temp_url_reuses_cached_element_url():
    from types import SimpleNamespace
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.storage import MemoryStore
    from qsick.onebot.actions.system.get_resource_temp_url import _cached_url

    store = MemoryStore()
    store.put(Message(1, 1, 1, "group", 2, 3,
                      elements=[Element("image", {
                          "file_id": "resource", "url": "https://example.invalid/image",
                      })]))
    ctx = SimpleNamespace(store=store, runtime=SimpleNamespace(store=None, cache_store=None),
                          account="3")
    assert asyncio.run(_cached_url(ctx, "resource")) == "https://example.invalid/image"



def test_group_invitation_uses_napcat_synthetic_type():
    from protocols.milky.actions import _accept_group_invitation

    action, body = _accept_group_invitation({"invitation_seq": 123})
    assert action == "set_group_add_request"
    assert body["type"] == 1
    assert body["doubt"] is False
    assert body["approve"] is True
