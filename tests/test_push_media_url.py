"""推送格式回归：CQ 码由段渲染（`file` 是身份、地址在 `url`）；Milky 段是 `{type, data}`。"""

from __future__ import annotations

from identities import ACCOUNTS

import asyncio
from pathlib import Path

from qsick.protocol import elements as el
from protocols.milky import codec
#: OB11 事件 -> Milky 事件；`convert` 在 `protocols.milky.events` 里。
from protocols.milky.events import convert

ROOT = Path(__file__).resolve().parents[1]


def _image(**data):
    return el.Element(type="image", data=data)


def test_cq_renders_every_segment_field():
    """NapCat 的 `encodeCQCode` 渲染段的全部 data 字段，`file` 不再是地址的容器。"""
    item = _image(file="ABC.jpg", url="https://gchat.qpic.cn/x?rkey=1")
    assert el.to_cq_string([item]) == \
        "[CQ:image,file=ABC.jpg,url=https://gchat.qpic.cn/x?rkey=1]"


def test_cq_file_falls_back_to_file_id_without_url():
    assert el.to_cq_string([_image(file_id="ABC.jpg")]) == "[CQ:image,file=ABC.jpg]"


def test_cq_url_with_comma_is_escaped():
    out = el.to_cq_string([_image(file="ABC.jpg", url="https://h/a,b")])
    assert out == "[CQ:image,file=ABC.jpg,url=https://h/a&#44;b]"


def test_host_relative_gchatpic_path_gets_host_without_resolver():
    item = _image(url="/gchatpic_new/1/2-3/0")

    async def never(_):
        raise AssertionError("resolver must not be called")

    asyncio.run(el.resolve_media([item], None))
    assert item.data["url"] == "https://gchat.qpic.cn/gchatpic_new/1/2-3/0"


def test_rkeyless_download_path_is_resolved():
    item = _image(url="/download?appid=1407&fileid=X")

    async def resolver(_):
        return "https://multimedia.nt.qq.com.cn/download?fileid=X&rkey=K"

    asyncio.run(el.resolve_media([item], resolver))
    assert item.data["url"].endswith("rkey=K")


def test_milky_segments_are_type_data_shaped():
    out = codec.parts_to_segments([{"kind": "text", "text": "hi"}])
    assert out == [{"type": "text", "data": {"text": "hi"}}]


def test_milky_decode_accepts_both_shapes():
    nested = codec.segments_to_parts([{"type": "text", "data": {"text": "a"}}])
    flat = codec.segments_to_parts([{"type": "text", "text": "a"}])
    assert nested == flat


# ------------------------------------------- 事件路径端到端（图片重铸 / 表情）

STALE = "https://gchat.qpic.cn/download?appid=1407&fileid=FID&rkey=OLDRKEY"


class _NoPayloadTransport:
    """图片和表情的地址本地就能拼；问载荷只会换来一次注定失败的往返。"""

    def __init__(self) -> None:
        self.ops: list[str] = []

    async def send(self, op, params):
        self.ops.append(op)

        class Result:
            ok = False
            data: dict = {}
            message = "UNSUPPORTED"

        return Result()


class _FreshRKey:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    async def get(self, scope, account=""):
        self.scopes.append(scope)
        return "FRESH"


def _mapped_event(elements):
    from qsick.config import RuntimeConfig
    from qsick.onebot.events import EventMapper
    from qsick.protocol.media import MediaResolver
    from qsick.protocol.message import Message
    from qsick.storage import MemoryStore

    transport, rkey = _NoPayloadTransport(), _FreshRKey()
    mapper = EventMapper(RuntimeConfig(data_dir=str(ROOT / "temp" / "push-media-test")),
                         MemoryStore(), MediaResolver(transport, rkey), self_id=int(ACCOUNTS.account))
    message = Message.from_payload({
        "account": ACCOUNTS.account, "message_id": "7712042647111528014", "seq": "249965",
        "time": "1795599853", "chat": {"type": "group", "id": 1057604000},
        "sender": {"uin": "3889042293", "uid": "u_x", "nickname": "x", "card": "", "role": "member"},
        "elements": elements,
        "native": {"msgSeq": "249965"},
    })
    return asyncio.run(mapper.message(message, sent=False)), transport, rkey


def test_an_event_republishes_an_image_with_a_fresh_rkey():
    """实测：载荷塞进来的 `originImageUrl` 那枚 rkey 对下载方一律 400，事件里必须是新签的。"""
    event, transport, rkey = _mapped_event([
        {"type": "image", "data": {"file_id": "FID", "url": STALE, "summary": "[图片]"}},
    ])
    [image] = event["message"]
    assert image["data"]["url"] == \
        "https://gchat.qpic.cn/download?appid=1407&fileid=FID&rkey=FRESH&spec=0"
    assert rkey.scopes == ["group"]
    assert transport.ops == [], "图片不该问载荷"


def test_an_event_publishes_a_market_face_as_an_image_segment():
    """纯元数据的 mface 段会被下游整段丢弃；发成 image 段才到得了。"""
    event, transport, _ = _mapped_event([
        {"type": "mface", "data": {"emoji_id": "68e61e0ad5c5eef223eb31ae5e1ed020",
                                   "emoji_package_id": 239344, "key": "k1",
                                   "summary": "[委屈]"}},
    ])
    [segment] = event["message"]
    assert segment["type"] == "image"
    assert segment["data"]["summary"] == "[委屈]"
    assert segment["data"]["url"].startswith("https://gxh.vip.qq.com/club/item/parcel/item/68/")
    assert transport.ops == []
    assert "[动画表情:委屈]" in event["raw_message"]


def test_the_market_face_reaches_milky_as_an_image_segment():
    event, _, _ = _mapped_event([
        {"type": "mface", "data": {"emoji_id": "68e61e0ad5c5eef223eb31ae5e1ed020", "summary": "[委屈]"}},
    ])
    [segment] = convert(event)["data"]["segments"]
    assert segment["type"] == "image"
    assert segment["data"]["temp_url"].startswith("https://gxh.vip.qq.com/")
