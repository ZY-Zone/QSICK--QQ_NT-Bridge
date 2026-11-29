"""推送格式回归：CQ 码由段渲染（`file` 是身份、地址在 `url`）；Milky 段是 `{type, data}`。"""

from __future__ import annotations

import asyncio

from qsick.protocol import elements as el
from protocols.milky import codec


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
