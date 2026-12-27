"""Standard-API behaviour that must not fabricate success. No native/runtime use."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from qsick.onebot.actions.base import ActionError, member_json
from qsick.onebot.actions.extended.rename_flash_file import RenameFlashFileAction
from qsick.onebot.actions.friend.delete_friend import _handle as delete_friend_handle
from qsick.onebot.actions.message.get_forward_msg import _handle as forward_handle
from qsick.onebot.actions.system.get_image import _handle as image_handle
from qsick.onebot.actions.system.get_record import _handle as record_handle
from qsick.protocol import elements as E
from qsick.transport.base import SendResult


def ok(data):
    return SendResult(ok=True, status=0, data=data)


def test_member_json_keeps_standard_optional_fields_without_inventing_them():
    full = member_json(1, {
        "uin": 2, "nickname": "n", "card": "c", "role": "admin", "join_time": 3, "last_sent_time": 4,
        "level": 5, "sex": "male", "age": 20, "area": "x", "unfriendly": False, "title": "t",
        "title_expire_time": 9, "card_changeable": True,
    })
    for key in ("sex", "age", "area", "unfriendly", "title", "title_expire_time", "card_changeable"):
        assert key in full
    assert full["level"] == "5"
    minimal = member_json(1, {"uin": 2})
    for key in ("sex", "age", "area", "title"):
        assert key not in minimal


def test_new_standard_segments_round_trip():
    for segment in (
        {"type": "share", "data": {"url": "u", "title": "t", "content": "c", "image": "i"}},
        {"type": "node", "data": {"user_id": 1, "nickname": "n", "content": []}},
        {"type": "shake", "data": {}},
    ):
        assert E.to_onebot(E.from_onebot(segment)) == segment


async def test_forward_action_reports_empty_forwards():
    async def fake_call(op, params, *, timeout=None):
        assert op in {"forward.get", "forward.get.by_resid"}
        return ok({"message": []})

    ctx = SimpleNamespace(call=fake_call, store=None)
    with pytest.raises(ActionError):
        await forward_handle(ctx, id="resid_abcdefgh")
    with pytest.raises(ActionError):
        await forward_handle(ctx, id="resid_abcdefgh", chat_type="group", chat_id=1)


async def test_forward_action_returns_standard_node_array():
    nodes = [{"type": "node", "data": {"user_id": 9, "nickname": "bob", "time": 5, "content": [{"type": "text", "data": {"text": "hi"}}]}}]

    async def fake_call(op, params, *, timeout=None):
        return ok({"message": nodes})

    result = await forward_handle(SimpleNamespace(call=fake_call, store=None), id="resid_abcdefgh", chat_type="group", chat_id=1)
    assert result["message"] == nodes
    assert result["messages"][0]["sender"]["user_id"] == 9


async def test_get_image_prefers_downloaded_path_and_never_fakes_a_transcode():
    async def download(op, params, *, timeout=None):
        assert op == "media.download"
        assert params["message_id"] == "7" and params["element_id"] == "e"
        return ok({"file_path": "/tmp/a.png", "file_size": 3})

    ctx = SimpleNamespace(call=download)
    image = await image_handle(ctx, message_id=7, element_id="e", chat_type="group", chat_id=1)
    assert image["file"] == "/tmp/a.png" and image["file_path"] == "/tmp/a.png"

    ctx2 = SimpleNamespace(call=download)
    record = await record_handle(ctx2, message_id=7, element_id="e", chat_type="group", chat_id=1, out_format="mp3")
    # 路径照给，但本地文件根本不存在——不能假装转码成功，note 里要说明。
    assert record["file_path"] == "/tmp/a.png"
    assert "无法转码" in record["note"]
    assert "base64" not in record

    with pytest.raises(ActionError):
        await record_handle(ctx2, message_id=7, element_id="e", chat_type="group", chat_id=1, out_format="exe")


async def test_get_image_without_element_falls_back_to_url_and_says_so():
    # 以前这条断言的是"回退去调载荷的 media.url"，而那个 op 只实现语音 —— 假的 media.url
    # 让它看起来能用，真机上只会得到 `media.url handles voice only`。现在回退走本地取址
    # （跨库反查会话 + rkey 重铸），所以 ctx 需要 media 解析器。
    class Resolver:
        async def url_for(self, element, *, scope="group", account="", peer=None):
            assert element.data["file_id"] == "abc"
            assert scope == "group" and peer == 2169010946
            return "https://example.invalid/x"

    class Store:
        def __len__(self):
            return 0

        def find_media_owner(self, identifier, *, limit=50):
            return None

    ctx = SimpleNamespace(call=None, media=Resolver(), store=Store(), account="3905548034")
    result = await image_handle(ctx, file_id="abc", chat_type="group", chat_id=2169010946)
    assert result["url"] == "https://example.invalid/x"
    assert "no local element was downloaded" in result["note"]

    # 反查不到、又没给会话时不能猜：明确要求 chat_type + chat_id
    with pytest.raises(ActionError) as caught:
        await image_handle(SimpleNamespace(call=None, media=Resolver(), store=Store()),
                           file_id="abc")
    assert "chat_type and chat_id" in str(caught.value)

    # 有会话但没有解析器（旧式 ctx）时也要明确失败，而不是抛 AttributeError
    with pytest.raises(ActionError) as caught:
        await image_handle(SimpleNamespace(call=None), file_id="abc",
                           chat_type="group", chat_id=1)
    assert "media resolver" in str(caught.value)


async def test_delete_friend_routes_block_through_oidb_and_falls_back():
    calls: list[tuple[str, dict]] = []

    async def fallback_call(op, params, *, timeout=None):
        calls.append((op, dict(params)))
        if op == "friend.delete":
            return SendResult.failure("native delete unavailable")
        return SendResult(ok=True, data={})

    await delete_friend_handle(
        SimpleNamespace(account="10000", call=fallback_call),
        user_id=20002,
    )
    assert [op for op, _ in calls] == ["friend.delete", "friend.delete.oidb"]
    assert calls[1][1]["block"] is False
    assert calls[1][1]["account"] == "10000"

    calls.clear()

    async def block_call(op, params, *, timeout=None):
        calls.append((op, dict(params)))
        return SendResult(ok=True, data={})

    await delete_friend_handle(
        SimpleNamespace(account="10000", call=block_call),
        user_id=20002,
        block=True,
    )
    assert [op for op, _ in calls] == ["friend.delete.oidb"]
    assert calls[0][1]["block"] is True


async def test_rename_flash_file_accepts_new_name_and_legacy_fields():
    calls: list[tuple[str, dict]] = []

    async def fake_call(op, params, *, timeout=None):
        calls.append((op, dict(params)))
        return ok({})

    ctx = SimpleNamespace(call=fake_call, account="")
    action = RenameFlashFileAction()
    await action.run(ctx, fileset_id="fileset-1", new_name="New name")
    await action.run(
        ctx,
        fileset_id="fileset-1",
        name="Old name",
        file_id="file-1",
    )
    assert calls == [
        ("flash.rename", {"fileset_id": "fileset-1", "name": "New name"}),
        (
            "flash.rename",
            {
                "fileset_id": "fileset-1",
                "name": "Old name",
                "file_id": "file-1",
            },
        ),
    ]
    with pytest.raises(ActionError):
        await action.run(ctx, fileset_id="fileset-1")
