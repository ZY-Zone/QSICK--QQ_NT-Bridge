"""语音段的形状与 NapCat 的 `pttElement` 对齐：`{file, path, url, file_size}`。

现象：语音元素在事件里只有本地 `path` 与 `fileUuid`，没有任何地址——它是唯一一个「收到却取不到」
的类型。地址来自 NTV2 富媒体：群聊 OIDB 0x126E_200、私聊 0x126D_200，应答里 `{domain,
urlPath, rKeyParam}` 三段拼成地址；取它的是 `MediaResolver.url_for`（`EventMapper` 通过
`E.resolve_media` 调用）。

关键一条：**地址放 `url`，不放 `file`**。NapCat 的 `file` 是身份标识（它那边是
`FileNapCatOneBotUUID` 编码），`url` 才是地址，取不到地址时 `url` 回落到本地路径。
把地址写进 `file` 会破坏回传——`from_onebot` 反向转换时把段的 `file` 当成 `file_id`，
重发时就会把一串 URL 当 `fileUuid` 递上去。
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "protocols")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

PAYLOAD = ROOT / "src" / "qsick" / "headless_actions.cjs"
FILE_UUID = ("EhS6WuLNPt8y5lPkSIP3TzLzZLdB4BiuygEg-woouO3c9KemmAMyBHByb2RQgPUkWhDPMeWu3LqS"
             "_uDgBUsvw-6segLcGIIBAmd6")
URL = ("https://multimedia.nt.qq.com.cn/download?appid=1403&fileid=" + FILE_UUID
       + "&rkey=CAISMDLyT")


def _record(**overrides):
    from qsick.protocol.elements import Element

    data = {"file": FILE_UUID, "name": "x.amr", "file_size": "25902",
            "element_id": "7", "md5": "b21b41758ec62034ede3f440879a26cf", "duration": 8}
    data.update(overrides)
    return Element(type="record", data=data)


# ------------------------------------------------------------------ 段形状

def test_record_file_stays_the_identity_and_the_url_goes_to_url():
    """NapCat 的 `file` 是 fileCode，地址在 `url`——两者的位置不能互换。"""
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(url=URL))["data"]
    assert data["file"] == FILE_UUID
    assert data["url"] == URL
    assert "file_id" not in data, "NapCat 没有这个键；`file` 本身就是身份"


def test_without_a_url_the_url_falls_back_to_the_local_path():
    """NapCat 取不到地址时把 `element.filePath` 放进 `url`，不是留空。"""
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(path="D:/x/a.amr"))["data"]
    assert data["file"] == FILE_UUID
    assert data["url"] == "D:/x/a.amr"


def test_without_url_or_path_there_is_no_url_key():
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record())["data"]
    assert data["file"] == FILE_UUID
    assert "url" not in data


def test_the_segment_round_trips_back_to_the_file_uuid():
    """回传时 `file` 会成为 `file_id`；它必须是 uuid，不能是 URL。"""
    from qsick.protocol.elements import from_onebot, to_onebot

    segment = to_onebot(_record(url=URL))
    element = from_onebot(segment)
    assert element.data["file_id"] == FILE_UUID


def test_other_media_kinds_are_not_touched():
    """图片与文件各有自己的地址来源，不该被这条规则改写。"""
    from qsick.protocol.elements import Element, to_onebot

    image = to_onebot(Element(type="image", data={"file": "a.jpg", "url": URL}))["data"]
    assert image["file"] == "a.jpg"


# --------------------------------------------------------------- 载荷实现

def _media_url_branch() -> str:
    """`media.url` 那个分支的正文，到下一个 op 为止。"""
    source = PAYLOAD.read_text(encoding="utf-8")
    start = source.index("if (op === 'media.url')")
    end = source.index("if (op === 'emoji.favorites')", start)
    return source[start:end]


def test_the_payload_implements_media_url_for_voice():
    body = _media_url_branch()
    code = "\n".join(line for line in body.splitlines()
                     if not line.strip().startswith("//"))
    # 群与私聊两条命令，以及它们各自的场景字段。
    assert "0x126E" in code and "0x126D" in code
    assert "101, 1" in code and "102, 3" in code, "requestType/businessType"
    assert "202, " in code and "201, " in code, "group / c2C 两个场景分支"
    # 应答三段拼成地址。
    assert "urlPath" in code and "domain" in code and "rKeyParam" in code


def test_media_url_is_no_longer_declared_unresolved():
    source = PAYLOAD.read_text(encoding="utf-8")
    start = source.index("const UNRESOLVED = Object.freeze({")
    end = source.index("});", start)
    block = source[start:end]
    assert "'media.url':" not in block, "已经实现了，不能再列在未实现表里"


def test_media_url_is_exempt_from_the_group_id_precheck():
    """它按 `scope` 寻址：群用 group_id，私聊用 user_id。不放行的话私聊分支到不了。"""
    source = PAYLOAD.read_text(encoding="utf-8")
    start = source.index("const NO_GROUP_ID_OPS = new Set([")
    end = source.index("]);", start)
    assert "'media.url'" in source[start:end]


def test_the_inner_retcode_is_checked():
    """OIDB 外层报 0 时内层仍可能拒绝，只信外层会把失败当成功。"""
    body = _media_url_branch()
    assert "retCode" in body and "innerCode" in body


# ------------------------------------------------------------- 解析器接线

def test_the_resolver_passes_the_conversation_through():
    """语音地址要命名会话才问得到，所以 `url_for` 必须收 `peer` 并下发给载荷。"""
    media = (ROOT / "src" / "qsick" / "protocol" / "media.py").read_text(encoding="utf-8")
    assert "peer: Any = None" in media
    assert 'params["group_id" if scope == "group" else "user_id"] = peer' in media


def test_the_resolver_carries_the_account_to_the_payload():
    """实测过的缺陷：载荷请求不带 `account`，两个会话在线时整个调用被拒绝。

    `actions.base.call` 会给每个传输请求盖上 `account`；`MediaResolver` 直接调传输层，
    所以必须自己带。日志原文：

        media.url rejected  kind=image
        reason="the request does not say which account should execute it, and several sessions are running"

    图片没被这件事打死，因为它还有 rkey 一条路；语音只有这一条，于是地址整块消失。
    """
    media = (ROOT / "src" / "qsick" / "protocol" / "media.py").read_text(encoding="utf-8")
    start = media.index("async def _payload_url")
    body = media[start:media.index("async def _image_url")]
    assert 'params["account"]' in body


def test_the_payload_request_carries_the_account_end_to_end():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    class Result:
        ok = True
        data = {"url": "https://example/a.amr"}
        message = ""

    class Recorder:
        def __init__(self):
            self.calls = []

        async def send(self, op, params):
            self.calls.append((op, dict(params)))
            return Result()

    class NoRkey:
        async def get(self, *args, **kwargs):
            return None

    recorder = Recorder()
    resolver = MediaResolver(recorder, NoRkey())
    element = Element(type="record", data={"file": "UUID", "name": "a.amr"})
    asyncio.run(resolver.url_for(element, scope="group", account="3905548034",
                                 peer=2169010946))
    op, params = recorder.calls[0]
    assert op == "media.url"
    assert params["account"] == "3905548034"
    assert params["group_id"] == 2169010946
    assert params["kind"] == "record"


def test_both_callers_supply_the_peer():
    events = (ROOT / "src" / "qsick" / "onebot" / "events.py").read_text(encoding="utf-8")
    app = (ROOT / "src" / "qsick" / "webui" / "app.py").read_text(encoding="utf-8")
    assert "peer=message.chat_id" in events
    assert 'peer=getattr(target, "chat_id", None)' in app
