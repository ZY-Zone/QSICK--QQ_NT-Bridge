from __future__ import annotations

import pytest

from qsick.onebot.actions import message_to_elements
from qsick.protocol import elements as E


def test_unknown_element_is_preserved_not_dropped():
    element = E.normalize({"type": "giphy", "data": {"id": "abc"}})
    assert element.type == "unknown"
    segment = E.to_onebot(element)
    assert segment["type"] == "unknown"
    assert segment["data"]["original_type"] == "giphy"
    assert segment["data"]["data"]["id"] == "abc"


def test_known_element_roundtrip():
    for segment in (
        {"type": "text", "data": {"text": "hi"}},
        {"type": "at", "data": {"qq": "10001"}},
        {"type": "face", "data": {"id": "14"}},
        {"type": "reply", "data": {"id": "9"}},
        {"type": "image", "data": {"file": "abc"}},
    ):
        element = E.from_onebot(segment)
        assert element.type == segment["type"]
        out = E.to_onebot(element)
        assert out["type"] == segment["type"]


def test_image_send_keeps_sticker_summary_and_subtype():
    """A MaiBot/Yunzai animated image must not turn into a plain picture.

    The OneBot adapter sends ``sub_type: 1`` plus ``summary: "[动画表情]"``
    inline.  Both fields have to survive QSICK's from-OneBot normalization so
    the signature layer can build the NTV2 image element with the same
    presentation.
    """

    element = E.from_onebot(
        {
            "type": "image",
            "data": {
                "file": "base64://iVBORw0KGgo=",
                "sub_type": 1,
                "summary": "[动画表情]",
            },
        }
    )
    assert element.type == "image"
    assert element.data["file_id"] == "base64://iVBORw0KGgo="
    assert element.data["sub_type"] == 1
    assert element.data["summary"] == "[动画表情]"
    out = E.to_onebot(element)
    assert out["data"]["sub_type"] == 1
    assert out["data"]["summary"] == "[动画表情]"


def test_flash_file_keeps_identity_fields():
    element = E.normalize(
        {"type": "flash_file", "data": {"title": "打包", "file_set_id": "FS1", "scene_type": 2, "thumb": "u"}}
    )
    segment = E.to_onebot(element)
    # Emitted under the reference implementation's name, not QSICK's old one.
    #
    # `flashtransfer` is what `OB11MessageDataType.flashtransfer` declares, and a consumer switches on the
    # segment type string -- `flash_file` reached it as an unrecognised segment and was dropped silently.
    assert segment == {
        "type": "flashtransfer",
        "data": {"title": "打包", "file_set_id": "FS1", "scene_type": 2, "thumb": "u"},
    }


def test_flash_transfer_is_accepted_under_either_spelling():
    # Old payloads and hand-built Elements must keep working; only the emitted name is canonical.
    for spelling in ("flash_file", "flashtransfer"):
        element = E.normalize({"type": spelling, "data": {"file_set_id": "FS1"}})
        assert element.type == "flashtransfer", spelling
        assert E.to_onebot(element)["type"] == "flashtransfer", spelling
        assert E.to_onebot(E.Element(spelling, {"file_set_id": "FS1"}))["type"] == "flashtransfer", spelling


def test_cq_string_escapes_brackets():
    elements = [
        E.normalize({"type": "text", "data": {"text": "a[b]c"}}),
        E.normalize({"type": "at", "data": {"user_id": 10001}}),
    ]
    text = E.to_cq_string(elements)
    assert "a&#91;b&#93;c" in text
    assert "[CQ:at,qq=10001]" in text


def test_forward_summary_falls_back_to_card_xml():
    element = E.Element("forward", {
        "res_id": "res-1",
        "summary": "",
        "content": [],
        "xml": '<msg brief="[聊天记录]"><item><summary>查看61条转发消息</summary></item></msg>',
    })
    data = E.to_onebot(element)["data"]
    assert data["summary"] == "查看61条转发消息"
    assert data["content"] == []


def test_cq_string_keeps_forward_and_markdown_content():
    """A merged forward used to render as `[QSICK:forward]` -- an ID-less placeholder.

    Both shapes now use the CQ form the reference implementation emits, and the attribute escaping matches its
    rules, so the same text parses back unchanged.
    """
    forward, markdown = E.to_cq_string([
        E.Element("forward", {"res_id": "res-1", "content": []}),
        E.Element("markdown", {"content": "# t, [b]\nline"}),
    ]).split("][CQ:")
    assert forward == "[CQ:forward,id=res-1"
    assert markdown == "markdown,content=# t&#44; &#91;b&#93;\nline]"

    from protocols.onebotv11 import codec as v11

    parsed = v11.parse_cq_string(
        E.to_cq_string([
            E.Element("forward", {"res_id": "res-1", "content": []}),
            E.Element("markdown", {"content": "# t, [b]"}),
        ]))
    assert parsed == [
        {"type": "forward", "data": {"id": "res-1"}},
        {"type": "markdown", "data": {"content": "# t, [b]"}},
    ]


async def test_resolve_media_fills_url_only_when_missing():
    filled = E.normalize({"type": "image", "data": {"file_id": "f1"}})
    kept = E.normalize({"type": "image", "data": {"file_id": "f2", "url": "https://x"}})

    async def resolver(element: E.Element) -> str:
        return f"https://cdn/{element.data['file_id']}"

    await E.resolve_media([filled, kept], resolver)
    assert filled.data["url"] == "https://cdn/f1"
    assert kept.data["url"] == "https://x"


async def test_resolve_media_survives_a_broken_resolver():
    element = E.normalize({"type": "image", "data": {"file_id": "f1"}})

    async def boom(_: E.Element) -> str:
        raise RuntimeError("rkey service down")

    await E.resolve_media([element], boom)
    assert "url" not in element.data


# ------------------------------------------------ 图片的 rkey 必须重铸

STALE_IMAGE_URL = "https://gchat.qpic.cn/download?appid=1407&fileid=EhQw87Mm&rkey=OLDRKEY"


def test_image_identity_reads_appid_and_fileid_from_the_url():
    assert E.image_identity(STALE_IMAGE_URL) == ("1407", "EhQw87Mm")
    assert E.image_identity("https://gchat.qpic.cn/download?appid=1406&fileid=X&rkey=K") == ("1406", "X")
    # 语音走的是 appid=1403，不能被当成图片去重铸
    assert E.image_identity("https://multimedia.nt.qq.com.cn/download?appid=1403&fileid=X&rkey=K") is None
    assert E.image_identity("/gchatpic_new/0/0-0-X") is None
    assert E.image_identity("") is None


async def test_an_image_url_is_rebuilt_because_its_embedded_rkey_is_stale():
    """实测：载荷塞进来的 `originImageUrl` 那枚 rkey 对下载方一律 400。

    `_fetchable_url` 只检查"有没有 rkey"，会把这种死链判成可用并跳过重建——
    所以判定必须按元素类型分开，图片的 NTV2 地址一律重铸。
    """
    element = E.normalize({"type": "image", "data": {"file_id": "X", "url": STALE_IMAGE_URL}})

    async def resolver(_: E.Element) -> str:
        return "https://gchat.qpic.cn/download?appid=1407&fileid=EhQw87Mm&rkey=NEWRKEY"

    await E.resolve_media([element], resolver)
    assert element.data["url"].endswith("rkey=NEWRKEY")
    assert "OLDRKEY" not in element.data["url"]


async def test_a_stale_image_url_is_kept_when_the_rkey_cannot_be_had():
    """取不到新签名时保留旧地址：它可能已经 400，但比空 url 更接近可用。"""
    element = E.normalize({"type": "image", "data": {"file_id": "X", "url": STALE_IMAGE_URL}})

    async def resolver(_: E.Element) -> None:
        return None

    await E.resolve_media([element], resolver)
    assert element.data["url"] == STALE_IMAGE_URL


async def test_a_voice_url_with_a_token_is_left_alone():
    """语音地址是 media.url 现铸的，不能按图片的规则重铸。"""
    voice_url = "https://multimedia.nt.qq.com.cn/download?appid=1403&fileid=X&rkey=FRESH"
    element = E.normalize({"type": "record", "data": {"file_id": "X", "url": voice_url}})

    async def resolver(_: E.Element) -> str:
        raise AssertionError("语音地址是现铸的，不该再问一次")

    await E.resolve_media([element], resolver)
    assert element.data["url"] == voice_url


# -------------------------------------------- 商城表情（mface）发成 image 段

MFACE = E.normalize({
    "type": "mface",
    "data": {"emoji_id": "68e61e0ad5c5eef223eb31ae5e1ed020", "emoji_package_id": 239344,
             "key": "1d182b964a61af48", "summary": "[委屈]"},
})


def test_a_market_face_is_published_as_an_image_segment():
    """参考实现的转换器不输出 `mface`：它把表情包变成一张有公网地址的 GIF，type 写 image。

    照抄这个形状是因为下游必须认得出来：实测 下游适配器 的分派里没有 `mface`
    分支也没有兜底，纯元数据的 mface 段会被整段丢掉，连占位文本都没有。
    """
    segment = E.to_onebot(MFACE)
    assert segment["type"] == "image"
    data = segment["data"]
    assert data["url"] == ("https://gxh.vip.qq.com/club/item/parcel/item/68/"
                           "68e61e0ad5c5eef223eb31ae5e1ed020/raw300.gif")
    assert data["file"] == "68-68e61e0ad5c5eef223eb31ae5e1ed020.gif"


def test_a_market_face_keeps_every_identity_field():
    """type 变了，但"这是哪个表情包"必须还在：下游靠 summary 认出它是表情而不是图片。"""
    data = E.to_onebot(MFACE)["data"]
    assert data["summary"] == "[委屈]"
    assert data["emoji_id"] == "68e61e0ad5c5eef223eb31ae5e1ed020"
    assert data["emoji_package_id"] == 239344
    assert data["key"] == "1d182b964a61af48"


def test_an_animated_sticker_keeps_its_label_in_the_text_form():
    """`raw_message` / 预览里的可读标签；结构化形态仍是 image 段。"""
    assert E.to_cq_string([MFACE]) == "[动画表情:委屈]"
    assert E.preview([MFACE]) == "[动画表情:委屈]"


def test_a_market_face_without_an_id_does_not_invent_a_url():
    """没有 emoji_id 就没有地址可拼——不编造，免得把一条死链交给下游。"""
    bare = E.normalize({"type": "mface", "data": {"summary": ""}})
    data = E.to_onebot(bare)["data"]
    assert "url" not in data and "file" not in data
    assert data["summary"] == ""
    assert E.to_cq_string([bare]) == "[动画表情]"


def test_a_market_face_survives_a_forward_node():
    """合并转发的节点内容走同一个 to_onebot，所以里面同样是 image 段 + 表情字段。"""
    from qsick.onebot.actions.base import forward_node_json

    for elements in ([MFACE], [MFACE.to_dict()]):
        node = forward_node_json({"sender": {"uin": 10001, "nickname": "t"}, "time": 1,
                                  "elements": elements})
        [segment] = node["message"]
        assert segment["type"] == "image"
        assert segment["data"]["summary"] == "[委屈]"
        assert segment["data"]["emoji_id"] == "68e61e0ad5c5eef223eb31ae5e1ed020"


def test_normalize_passes_an_element_through_unchanged():
    """节点内容既可能是载荷的 dict，也可能是缓存里的 Element；后者不能退化成 unknown。"""
    assert E.normalize(MFACE) is MFACE


def test_cq_parser_handles_multiple_segments():
    elements = message_to_elements("hi [CQ:at,qq=10001] there")
    assert [item["type"] for item in elements] == ["text", "at", "text"]
    assert elements[1]["data"]["user_id"] == 10001


def test_unsupported_send_segment_is_a_clear_error():
    with pytest.raises(Exception) as excinfo:
        message_to_elements([{"type": "hologram", "data": {}}])
    assert "unsupported" in str(excinfo.value)


def test_extended_segment_types_roundtrip():
    cases = [
        {"type": "dice", "data": {"result": 3}},
        {"type": "rps", "data": {"result": 2}},
        {"type": "contact", "data": {"type": "group", "id": "30001"}},
        {"type": "location", "data": {"lat": 31.2, "lon": 121.4, "title": "here"}},
        {"type": "music", "data": {"type": "163", "id": "123"}},
        {"type": "miniapp", "data": {"data": '{"app":"x"}'}},
    ]
    for segment in cases:
        element = E.from_onebot(segment)
        assert element.type == segment["type"], segment
        out = E.to_onebot(element)
        assert out["type"] == segment["type"]


def test_extended_types_render_in_cq_and_preserve_unknown():
    elements = [E.normalize({"type": "dice", "data": {"result": 6}})]
    assert "[CQ:dice,result=6]" in E.to_cq_string(elements)
    weird = E.normalize({"type": "hologram", "data": {"x": 1}})
    assert E.to_onebot(weird)["type"] == "unknown"


# ------------------------------------------------- 富卡片：json / xml / 在线文件 / 闪传

def test_a_json_card_renders_napcats_json_cq_form():
    """群在线文档、小程序、分享卡片都是 `json` 元素。

    `to_onebot` 一直把它们作为 `{"type":"json","data":{"data":…}}` 发出去；但 `raw_message`
    走的是 `to_cq_string`，此前那里没有 json 分支，落到 `[QSICK:json]` —— 一句没有内容的占位符。
    参考实现发的是 `[CQ:json,data=…]`，这里钉住同一形态。
    """
    import json as _json

    card = {
        "app": "com.tencent.tuwen.lua",
        "bizsrc": "tdocs.sharedoc_h5",
        "prompt": "星辰宿念 分享文档《空白文档》",
        "meta": {"news": {"title": "空白文档",
                          "jumpUrl": "https://docs.qq.com/doc/DQkJMZ1VYa0hqYVNJ"}},
    }
    element = E.Element("json", {"data": _json.dumps(card, ensure_ascii=False)})
    text = E.to_cq_string([element])
    assert text.startswith("[CQ:json,data=")
    assert "docs.qq.com" in text
    assert "空白文档" in text
    # 属性里的逗号必须转义，否则按 `,` 扫描的解析器会把一个属性切成两个。
    assert "&#44;" in text

    # 反向：OneBot 段形态与参考实现一致
    assert E.to_onebot(element) == {"type": "json", "data": {"data": _json.dumps(card, ensure_ascii=False)}}


def test_xml_cards_use_the_same_cq_shape():
    element = E.Element("xml", {"data": "<msg serviceID=\"1\"/>"})
    assert E.to_cq_string([element]).startswith("[CQ:xml,data=")


def test_online_file_and_flash_use_napcat_segment_names():
    """参考实现的段名就是 CQ 标签（`encodeCQCode` 走 `segment.type`）。

    此前发的是 `[QSICK:onlinefile,…]` / `[QSICK:flashtransfer,…]`：只有 QSICK 自己认得，
    按参考实现段名写的调用方看到的是无法识别的标签。
    """
    online = E.Element("onlinefile", {"msg_id": "m1", "element_id": "e1", "file_name": "a.zip",
                                      "file_size": "12", "is_dir": False, "url": ""})
    assert E.to_cq_string([online]).startswith("[CQ:onlinefile,msg_id=m1,element_id=e1")

    flash = E.Element("flashtransfer", {"title": "包", "file_set_id": "fs-1", "scene_type": 1, "thumb": ""})
    assert E.to_cq_string([flash]).startswith("[CQ:flashtransfer,title=包,file_set_id=fs-1")
