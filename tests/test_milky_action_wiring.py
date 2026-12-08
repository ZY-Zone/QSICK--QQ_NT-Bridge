"""Milky parameter wiring through real Python adapters, without QQ or network."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from protocols.milky.actions import UnknownAction, resolve
from qsick.onebot.actions.loader import build_registry, load_catalog


def dispatch(api, params):
    action, body = resolve(api, params)
    catalog = load_catalog()
    registry = build_registry({"actions": [entry for entry in catalog["actions"]
                                           if entry["name"] == action]})
    calls = []

    async def call(op, params=None, **kwargs):
        calls.append((op, dict(params or {})))
        return SimpleNamespace(ok=True, data={}, message="")

    reply = asyncio.run(registry.dispatch(action, body, SimpleNamespace(call=call, protocol="milky")))
    assert reply["status"] == "ok", reply
    assert calls
    return calls[-1]


@pytest.mark.parametrize("api,params,expected", [
    ("set_group_name", {"group_id": 1, "new_group_name": "new"}, {"group_name": "new"}),
    ("set_group_member_admin", {"group_id": 1, "user_id": 2, "is_set": False}, {"enable": False}),
    ("set_group_whole_mute", {"group_id": 1, "is_mute": False}, {"enable": False}),
    ("send_profile_like", {"user_id": 2, "count": 7}, {"times": 7}),
    ("rename_group_file", {"group_id": 1, "file_id": "f", "parent_folder_id": "d", "new_file_name": "new"},
     {"folder_id": "d", "file_name": "new"}),
    ("rename_group_folder", {"group_id": 1, "folder_id": "d", "new_folder_name": "new"},
     {"folder_id": "d", "folder_name": "new"}),
    ("set_group_member_mute", {"group_id": 1, "user_id": 2}, {"duration": 0}),
])
def test_real_adapter_receives_fields(api, params, expected):
    original = dict(params)
    _, received = dispatch(api, params)
    for field, value in expected.items():
        assert received[field] == value
    assert params == original


@pytest.mark.parametrize("folder,action", [(None, "get_group_root_files"), ("/", "get_group_root_files"),
                                           ("", "get_group_root_files"), ("child", "get_group_files_by_folder")])
def test_group_file_directory_selection(folder, action):
    params = {"group_id": 1}
    if folder is not None:
        params["parent_folder_id"] = folder
    name, body = resolve("get_group_files", params)
    assert name == action
    op, received = dispatch("get_group_files", params)
    if folder == "child":
        assert op == "group.files.folder"
        assert received["folder_id"] == "child"
    else:
        assert "folder_id" not in body


@pytest.mark.parametrize("is_set,action", [(True, "set_essence_msg"), (False, "delete_essence_msg")])
def test_essence_selects_real_operation_without_forging_message_id(is_set, action):
    name, body = resolve("set_group_essence_message", {"group_id": 1, "message_seq": 42, "is_set": is_set})
    assert name == action
    assert body == {"group_id": 1, "message_seq": 42}


def test_upload_parameter_translation_without_io():
    action, body = resolve("upload_group_file", {
        "group_id": 1, "file_uri": "file:///C:/test.txt", "file_name": "test.txt", "parent_folder_id": "d"})
    assert action == "upload_group_file"
    assert body == {"group_id": 1, "file": "file:///C:/test.txt", "name": "test.txt", "folder_id": "d"}


@pytest.mark.parametrize("api", ["get_history_messages", "get_resource_temp_url", "mark_message_as_read",
                                 "get_group_files", "set_group_essence_message"])
def test_every_dynamic_resolver_preserves_account(api):
    from protocols.milky.actions import DYNAMIC
    params = {"account": "selected-account", "group_id": 1, "peer_id": 1, "message_seq": 42}
    assert DYNAMIC[api](params)[1]["account"] == "selected-account"
    assert resolve(api, params)[1]["account"] == "selected-account"


def test_dynamic_reverse_names_remain_available():
    from protocols.milky.actions import api_for
    assert api_for("get_group_root_files") == "get_group_files"
    assert api_for("get_group_files_by_folder") == "get_group_files"
    assert api_for("set_essence_msg") == "set_group_essence_message"
    assert api_for("delete_essence_msg") == "set_group_essence_message"


def test_avatar_uses_standard_image_uri():
    assert resolve("set_group_avatar", {"group_id": 1, "image_uri": "file:///avatar.png"}) == (
        "set_group_portrait", {"group_id": 1, "file": "file:///avatar.png"})


def test_mark_read_does_not_relabel_sequence():
    _, body = resolve("mark_message_as_read", {"message_scene": "group", "peer_id": 1, "message_seq": 42})
    assert "message_id" not in body
    assert body["message_seq"] == 42


def test_persist_group_file_maps_to_the_oidb_action():
    assert resolve("persist_group_file", {"group_id": 1, "file_id": "f"}) == (
        "persist_group_file", {"group_id": 1, "file_id": "f"})


def test_peer_pin_maps_to_the_real_action():
    assert resolve("set_peer_pin", {
        "message_scene": "group", "peer_id": 7, "is_pinned": False,
    }) == ("set_peer_pin", {"message_scene": "group", "peer_id": 7, "is_pinned": False})
    assert resolve("get_peer_pins", {}) == ("get_peer_pins", {})


def test_group_request_decisions_use_notification_seq_as_flag():
    # `notification_seq` 就是内核的 `seq`（OneBot 的 `flag`），不需要换算。
    name, body = resolve("accept_group_request",
                         {"account": "1", "notification_seq": 42, "group_id": 7, "is_filtered": True,
                          "notification_type": "join_request"})
    assert (name, body) == ("set_group_add_request",
                            {"flag": "42", "approve": True, "type": 7, "group_id": 7, "doubt": True,
                             "account": "1"})

    name, body = resolve("reject_group_request",
                         {"account": "1", "notification_seq": 42, "group_id": 7, "reason": "no"})
    assert name == "set_group_add_request"
    assert body["approve"] is False
    assert body["reason"] == "no"


def test_group_invitation_decisions_read_invitation_seq():
    name, body = resolve("accept_group_invitation", {"account": "1", "group_id": 7, "invitation_seq": 9})
    assert (name, body["flag"], body["approve"]) == ("set_group_add_request", "9", True)

    name, body = resolve("reject_group_invitation", {"account": "1", "group_id": 7, "invitation_seq": 9})
    assert body["approve"] is False


def test_group_request_decision_requires_a_sequence():
    with pytest.raises(Exception):
        resolve("accept_group_request", {"account": "1", "group_id": 7})


def test_group_notifications_pin_the_bucket_and_carry_the_limit():
    name, body = resolve("get_group_notifications", {"account": "1", "is_filtered": True, "limit": 5})
    assert (name, body) == ("get_group_notices", {"doubt": True, "include_all": True, "count": 5, "account": "1"})


def test_group_notifications_default_to_the_unfiltered_bucket():
    _, body = resolve("get_group_notifications", {"account": "1"})
    assert body["doubt"] is False
    assert body["count"] == 20


def test_friend_request_decisions_map_initiator_uid_without_translation():
    name, body = resolve("accept_friend_request", {"account": "1", "initiator_uid": "u_x"})
    assert (name, body) == ("set_friend_add_request", {"account": "1", "user_id_uid": "u_x", "approve": True})

    name, body = resolve("accept_friend_request", {"account": "1", "initiator_uid": "u_x", "is_filtered": True})
    assert (name, body) == ("set_doubt_friends_add_request", {"account": "1", "user_id_uid": "u_x"})

    name, body = resolve("reject_friend_request", {"account": "1", "initiator_uid": "u_x", "reason": "no"})
    assert (name, body) == ("set_friend_add_request", {"account": "1", "user_id_uid": "u_x", "approve": False})


def test_filtered_reject_fails_rather_than_claiming_success():
    with pytest.raises(UnknownAction):
        resolve("reject_friend_request", {"initiator_uid": "u_x", "is_filtered": True})


def test_friend_request_list_selects_the_bucket_and_keeps_the_limit():
    name, body = resolve("get_friend_requests", {"account": "1", "limit": 5, "is_filtered": True})
    assert name == "get_doubt_friends_add_request"
    assert (body["count"], body["limit"]) == (5, 5)
    name, body = resolve("get_friend_requests", {"account": "1"})
    assert name == "get_friend_requests"
    assert body["count"] == 20


def test_missing_initiator_uid_is_a_bad_request_not_a_guess():
    from protocols.base import PartError
    with pytest.raises(PartError):
        resolve("accept_friend_request", {"account": "1"})


def _notice(flag, status, doubt=True, uid="u_x", group=555):
    return {"flag": flag, "seq": flag, "type": 7, "status": status, "group_id": group,
            "group_name": "G", "user_id_uid": uid, "nickname": "n", "inviter_uid": "",
            "inviter_nickname": "", "comment": "hi", "action_time": "", "doubt": doubt}


def test_group_notifications_are_reshaped_for_milky():
    from qsick.onebot.milky_bridge import MilkyBridge

    bridge = MilkyBridge(SimpleNamespace(_uid_to_uin={"u_x": 12345}))
    result = {"status": "ok", "data": {"count": 2, "doubt": True,
                                       "notifies": [_notice("110", 0), _notice("120", 3, uid="u_unknown")]}}
    out = bridge.group_notifications(result, {"limit": 1})
    page = out["data"]["notifications"]
    # 序号降序：120 在前，切片只取第一条，并给出续页游标。
    assert [row["notification_seq"] for row in page] == [120]
    assert out["data"]["next_notification_seq"] == 120
    assert page[0]["type"] == "join_request"
    assert page[0]["state"] == "rejected"
    assert page[0]["is_filtered"] is True
    assert page[0]["group_id"] == 555
    # uid 解析不到时给 0，而不是拿 uid 冒充 QQ 号。
    assert page[0]["initiator_id"] == 0

    full = bridge.group_notifications(result, {"limit": 20})["data"]["notifications"]
    assert [row["notification_seq"] for row in full] == [120, 110]
    assert full[1]["initiator_id"] == 12345
    assert full[1]["state"] == "pending"
    assert bridge.group_notifications(result, {"limit": 20})["data"]["next_notification_seq"] is None

    # start_notification_seq 是"只看更旧的"，所以 110 那条还在，120 被跳过。
    older = bridge.group_notifications(result, {"start_notification_seq": 120, "limit": 20})["data"]["notifications"]
    assert [row["notification_seq"] for row in older] == [110]


def _decision_runtime(rows):
    calls = []

    class Runtime:
        _uid_to_uin = {}

        async def invoke(self, name, params):
            calls.append((name, dict(params)))
            if name == "get_group_notices":
                return {"status": "ok", "data": {"notifies": rows}}
            return {"status": "ok", "data": {}}

    return Runtime(), calls


def test_group_decision_uses_the_notification_type_from_the_row():
    """类型码必须取自通知行：实机里同一类入群申请既有 type=7 也有 type=11。"""
    from qsick.onebot.milky_bridge import MilkyBridge

    runtime, calls = _decision_runtime([
        {"flag": "77", "type": 7, "group_id": 9, "doubt": True, "user_id_uid": "u_x", "user_id": 5},
    ])
    name, params = asyncio.run(MilkyBridge(runtime).prepare(
        "reject_group_request",
        {"account": "1", "notification_seq": 77, "is_filtered": True, "reason": "no"}))
    assert name == "set_group_add_request"
    assert params == {"account": "1", "flag": "77", "approve": False, "type": 7,
                      "group_id": 9, "doubt": True, "reason": "no"}
    assert calls[0][0] == "get_group_notices"


def test_a_notification_that_is_not_a_join_request_is_refused_with_a_reason():
    """11 = 成员退群、12 = 取消管理员：只是通知，不是可以审批的请求。"""
    from qsick.onebot.milky_bridge import BridgeError, MilkyBridge

    runtime, _ = _decision_runtime([
        {"flag": "88", "type": 11, "group_id": 9, "doubt": False, "user_id_uid": "u_x"},
    ])
    with pytest.raises(BridgeError) as caught:
        asyncio.run(MilkyBridge(runtime).prepare(
            "accept_group_request", {"account": "1", "notification_seq": 88}))
    assert "not a join request or invitation" in str(caught.value)


def test_group_decision_refuses_when_the_notification_is_gone():
    from qsick.onebot.milky_bridge import BridgeError, MilkyBridge

    runtime, _ = _decision_runtime([])
    with pytest.raises(BridgeError):
        asyncio.run(MilkyBridge(runtime).prepare(
            "accept_group_request", {"account": "1", "notification_seq": 77}))


def _decision_runtime(rows):
    calls = []

    class Runtime:
        _uid_to_uin = {}

        async def invoke(self, name, params):
            calls.append((name, dict(params)))
            if name == "get_group_notices":
                return {"status": "ok", "data": {"notifies": rows}}
            return {"status": "ok", "data": {}}

    return Runtime(), calls


def test_group_decision_uses_the_notification_type_from_the_row():
    """类型码必须取自通知行：实机里同一类入群申请既有 type=7 也有 type=11。"""
    from qsick.onebot.milky_bridge import MilkyBridge

    runtime, calls = _decision_runtime([
        {"flag": "77", "type": 7, "group_id": 9, "doubt": True, "user_id_uid": "u_x", "user_id": 5},
    ])
    name, params = asyncio.run(MilkyBridge(runtime).prepare(
        "reject_group_request",
        {"account": "1", "notification_seq": 77, "is_filtered": True, "reason": "no"}))
    assert name == "set_group_add_request"
    assert params == {"account": "1", "flag": "77", "approve": False, "type": 7,
                      "group_id": 9, "doubt": True, "reason": "no"}
    assert calls[0][0] == "get_group_notices"


def test_a_notification_that_is_not_a_join_request_is_refused_with_a_reason():
    """11 = 成员退群、12 = 取消管理员：只是通知，不是可以审批的请求。"""
    from qsick.onebot.milky_bridge import BridgeError, MilkyBridge

    runtime, _ = _decision_runtime([
        {"flag": "88", "type": 11, "group_id": 9, "doubt": False, "user_id_uid": "u_x"},
    ])
    with pytest.raises(BridgeError) as caught:
        asyncio.run(MilkyBridge(runtime).prepare(
            "accept_group_request", {"account": "1", "notification_seq": 88}))
    assert "not a join request" in str(caught.value)


def test_group_decision_refuses_when_the_notification_is_gone():
    from qsick.onebot.milky_bridge import BridgeError, MilkyBridge

    runtime, _ = _decision_runtime([])
    with pytest.raises(BridgeError):
        asyncio.run(MilkyBridge(runtime).prepare(
            "accept_group_request", {"account": "1", "notification_seq": 77}))
