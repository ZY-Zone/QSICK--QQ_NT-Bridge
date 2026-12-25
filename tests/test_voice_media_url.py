"""语音段的形状与参考实现的 `pttElement` 对齐：`{file, path, url, file_size}`。

现象：语音元素在事件里只有本地 `path` 与 `fileUuid`，没有任何地址——它是唯一一个「收到却取不到」
的类型。地址来自 NTV2 富媒体：群聊 OIDB 0x126E_200、私聊 0x126D_200，应答里 `{domain,
urlPath, rKeyParam}` 三段拼成地址；取它的是 `MediaResolver.url_for`（`EventMapper` 通过
`E.resolve_media` 调用）。

关键一条：**地址放 `url`，不放 `file`**。参考实现的 `file` 是身份标识（它那边是
`文件标识编码器` 编码），`url` 才是地址，取不到地址时 `url` 回落到本地路径。
把地址写进 `file` 会破坏回传——`from_onebot` 反向转换时把段的 `file` 当成 `file_id`，
重发时就会把一串 URL 当 `fileUuid` 递上去。
"""

from __future__ import annotations

from identities import ACCOUNTS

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

def test_record_file_is_the_file_name_like_napcats():
    """参考实现的 `file` 是文件名——实测一条真实消息：

    ``[CQ:record,file=a97889b7...amr,path=D:\\...\\a97889b7...amr,url=https://...&amp;...,file_size=2686]``

    它用文件标识编码器把回退名写进 `file`；回退名就是原文件名，文件名为空时才用随机 UUID。
    """
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(url=URL))["data"]
    assert data["file"] == "x.amr"
    assert data["url"] == URL
    # fileUuid 不能丢：参考实现只把它放在 24 小时的内存缓存里，QSICK 的缓存要跨重启可用。
    assert data["file_id"] == FILE_UUID


def test_the_napcat_fields_come_first_in_napcat_order():
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(url=URL, path="D:/x/a.amr"))["data"]
    assert list(data)[:4] == ["file", "path", "url", "file_size"]


def test_without_a_url_the_url_falls_back_to_the_local_path():
    """参考实现取不到地址时把 `element.filePath` 放进 `url`，不是留空。"""
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(path="D:/x/a.amr"))["data"]
    assert data["file"] == "x.amr"
    assert data["url"] == "D:/x/a.amr"


def test_a_record_without_a_name_falls_back_to_the_file_uuid():
    """名字缺失时参考实现回落随机 UUID；QSICK 用载荷给的 fileUuid，比随机值有用。"""
    from qsick.protocol.elements import Element, to_onebot

    data = to_onebot(Element(type="record", data={"file": FILE_UUID}))["data"]
    assert data["file"] == FILE_UUID


def test_without_url_or_path_there_is_no_url_key():
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record())["data"]
    assert data["file"] == "x.amr"
    assert "url" not in data


def test_the_segment_carries_every_field_napcat_carries():
    """参考实现的 `pttElement` 输出这四个键；少任何一个都是消费者要额外兜底的分支。"""
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(url=URL, path="D:/x/a.amr"))["data"]
    for key in ("file", "path", "url", "file_size"):
        assert key in data, f"缺 NapCat 会有的 {key}"
    # `file` 排在最前面：CQ 串按字段顺序渲染，先把身份写出来读起来才顺。
    assert next(iter(data)) == "file"


def test_file_size_is_a_number_like_napcats():
    """载荷把 `fileSize` 传成字符串（实测 `"2336"`），而参考实现透传的是数字。

    差一个类型不会报错，但 `size > limit` 会变成字符串比较、JSON Schema 校验会判失败。
    """
    from qsick.protocol.elements import to_onebot

    data = to_onebot(_record(file_size="25902"))["data"]
    assert data["file_size"] == 25902
    assert isinstance(data["file_size"], int)


def test_a_size_that_is_not_a_number_is_left_alone():
    """编一个数字出来比留着原值更糟：认不出来就原样带过。"""
    from qsick.protocol.elements import to_onebot

    assert to_onebot(_record(file_size="12 KB"))["data"]["file_size"] == "12 KB"
    assert to_onebot(_record(file_size=0))["data"]["file_size"] == 0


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
    asyncio.run(resolver.url_for(element, scope="group", account=ACCOUNTS.account,
                                 peer=ACCOUNTS.group))
    op, params = recorder.calls[0]
    assert op == "media.url"
    assert params["account"] == ACCOUNTS.account
    assert params["group_id"] == ACCOUNTS.group
    assert params["kind"] == "record"


def test_both_callers_supply_the_peer():
    events = (ROOT / "src" / "qsick" / "onebot" / "events.py").read_text(encoding="utf-8")
    app = (ROOT / "src" / "qsick" / "webui" / "app.py").read_text(encoding="utf-8")
    assert "peer=message.chat_id" in events
    assert 'peer=getattr(target, "chat_id", None)' in app


# ------------------------------------------------- 图片与表情不问载荷

class _NoPayload:
    """图片 / 表情的地址本地就能拼，问载荷只会换来一次注定失败的往返。"""

    async def send(self, op, params):
        raise AssertionError(f"不该问载荷：{op}")


class _RecordingRKey:
    def __init__(self, token: str | None = "FRESH") -> None:
        self.token = token
        self.scopes: list[str] = []

    async def get(self, scope, account=""):
        self.scopes.append(scope)
        return self.token


def test_an_image_is_signed_locally_instead_of_asking_the_payload():
    """日志里那行 `media.url rejected kind=image` 是白问：载荷的 media.url 只实现语音。"""
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    element = Element(type="image", data={
        "file_id": "FID",
        "url": "https://gchat.qpic.cn/download?appid=1407&fileid=FID&rkey=OLD"})
    url = asyncio.run(resolver.url_for(element, scope="group", account=ACCOUNTS.account))
    assert url == "https://gchat.qpic.cn/download?appid=1407&fileid=FID&rkey=FRESH&spec=0"
    assert rkey.scopes == ["group"]


def test_a_private_image_signs_with_the_private_key_even_inside_a_group():
    """一张从私聊转发进群的图片仍写着 appid=1406，拿群 rkey 去签服务器会拒。"""
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    element = Element(type="image", data={
        "file_id": "FID",
        "url": "https://gchat.qpic.cn/download?appid=1406&fileid=FID&rkey=OLD"})
    url = asyncio.run(resolver.url_for(element, scope="group", account=ACCOUNTS.account))
    assert "appid=1406" in url
    assert rkey.scopes == ["private"], "该按地址里的 appid 选 rkey，不是按消息所在会话"


def test_a_market_face_uses_the_public_cdn_and_no_token():
    import asyncio

    from qsick.protocol.elements import Element, mface_url
    from qsick.protocol.media import MediaResolver

    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    element = Element(type="mface", data={"emoji_id": "68e61e0ad5c5eef223eb31ae5e1ed020"})
    url = asyncio.run(resolver.url_for(element, scope="group"))
    assert url == mface_url("68e61e0ad5c5eef223eb31ae5e1ed020")
    assert rkey.scopes == [], "表情包的 GIF 不需要签名"


def test_a_market_face_without_an_id_has_no_url():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    resolver = MediaResolver(_NoPayload(), _RecordingRKey())
    assert asyncio.run(resolver.url_for(Element(type="mface", data={}), scope="group")) is None


# --------------------------------------------------- 文件：群有、私聊没有

class _FileTransport:
    """`group.file.download` 的替身：记下参数，按需成功或拒绝。"""

    def __init__(self, url: str = "https://gzc-download.ftn.qq.com/x/?fname=a.zip",
                 ok: bool = True) -> None:
        self.url = url
        self.ok = ok
        self.calls: list[tuple[str, dict]] = []

    async def send(self, op, params):
        self.calls.append((op, dict(params)))
        transport = self

        class Result:
            ok = transport.ok
            data = {"url": transport.url}
            message = "" if transport.ok else "NO_BUFFER"

        return Result()


def test_a_group_file_gets_its_download_url():
    """参考实现在事件路径上就地取（`api/msg.ts:fileElement` → OIDB），这里照做。

    下游确实拿事件里的 `url` 渲染链接：没有它，文件段只剩 `[文件] 名字，大小: N`。
    """
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    transport = _FileTransport()
    resolver = MediaResolver(transport, _RecordingRKey())
    element = Element(type="file", data={"file_id": "/62bf9517-e946", "file_size": 2738187,
                                         "file_name": "filament-web.zip"})
    url = asyncio.run(resolver.url_for(element, scope="group", peer=1057604000,
                                       account=ACCOUNTS.account))
    assert url == "https://gzc-download.ftn.qq.com/x/?fname=a.zip"
    [(op, params)] = transport.calls
    assert op == "group.file.download"
    assert params == {"group_id": 1057604000, "file_id": "/62bf9517-e946",
                      "file_name": "filament-web.zip", "account": ACCOUNTS.account}


def test_a_private_file_asks_the_private_command_with_its_10m_md5():
    """私聊文件走 OIDB 0xE37_1200（参考实现 `DownloadPrivateFile`），不是群那条。

    `fileHash` 要的是元素的 `file10MMd5`，不是 `fileMd5`/`md5HexStr`——参考实现传给
    `GetPrivateFileUrl` 的就是 `element.file10MMd5`（`参考实现`）。
    旧实现以为这条命令没有布局，实测是子命令用错了（800 从不回答下载地址）。
    """
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    transport = _FileTransport(url="http://1.2.3.4:8080/ftn_handler/x?fname=a.png&isthumb=0")
    resolver = MediaResolver(transport, _RecordingRKey())
    element = Element(type="file", data={
        "file_id": "81e2a983f95b09df_x", "file_size": 2315046, "file_name": "a.png",
        "file_10m_md5": "fd04ad4f415f1d0a33745eee238f83ad"})
    url = asyncio.run(resolver.url_for(element, scope="private", peer=int(ACCOUNTS.other),
                                       account=ACCOUNTS.account))
    assert url.startswith("http://1.2.3.4:8080/ftn_handler/")
    [(op, params)] = transport.calls
    assert op == "private.file.download_url"
    assert params == {"user_id": int(ACCOUNTS.other), "file_id": "81e2a983f95b09df_x",
                      "file_hash": "fd04ad4f415f1d0a33745eee238f83ad",
                      "account": ACCOUNTS.account}


def test_a_private_file_falls_back_to_plain_md5_when_that_is_all_there_is():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    transport = _FileTransport()
    resolver = MediaResolver(transport, _RecordingRKey())
    element = Element(type="file", data={"file_id": "X", "md5": "fallback"})
    asyncio.run(resolver.url_for(element, scope="private", peer=1))
    assert transport.calls[0][1]["file_hash"] == "fallback"


def test_a_refused_group_file_url_leaves_the_segment_without_one():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    resolver = MediaResolver(_FileTransport(ok=False), _RecordingRKey())
    element = Element(type="file", data={"file_id": "/x"})
    assert asyncio.run(resolver.url_for(element, scope="group", peer=1)) is None


def test_a_file_that_already_carries_a_download_url_costs_nothing():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    transport = _FileTransport()
    resolver = MediaResolver(transport, _RecordingRKey())
    element = Element(type="file", data={"file_id": "/x",
                                         "download_url": "https://known/a.zip"})
    assert asyncio.run(resolver.url_for(element, scope="group", peer=1)) == "https://known/a.zip"
    assert transport.calls == []


def test_an_image_without_a_file_id_falls_back_to_the_md5_route():
    """没有 file_id、也没有可解析地址时才走 md5 直链。

    注意反过来不成立：`file_id` 长得像 md5 **不能**当作"不可用"——实测这批群图的
    `fileid` 本来就是 md5 形态，是服务器签发的标识，丢掉它等于丢掉唯一能用的身份。
    """
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    md5 = "9167cf0a4005a0428f11f0bd7f751ebe"
    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    url = asyncio.run(resolver.url_for(Element(type="image", data={"md5": md5}),
                                       scope="group", account="3905548034"))
    assert url == f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5.upper()}/0"
    assert rkey.scopes == [], "没有 fileid 可签，md5 直链不需要 rkey"


def test_an_md5_shaped_file_id_uses_the_md5_route_instead_of_download():
    """`fileid` 是 md5 时 `/download` 一律 400，只能走 md5 直链。

    实测矩阵（两枚 rkey × 有无 `spec=0` 都试过）：
        fileid=Eh…（NTV2）  /download+spec=0 -> 200，字节与 file_size 一致
        fileid=<md5>        /download+spec=0 -> 400
        fileid=<md5>        gchatpic_new     -> 命中 200，未命中 404
    所以 md5 形态不是"不可用"，而是"要换一条路"。
    """
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    md5ish = "9167cf0a4005a0428f11f0bd7f751ebe"
    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    url = asyncio.run(resolver.url_for(Element(type="image", data={"file_id": md5ish}),
                                       scope="group", account="3905548034"))
    assert url == f"https://gchat.qpic.cn/gchatpic_new/0/0-0-{md5ish.upper()}/0"
    assert rkey.scopes == [], "md5 直链不需要 rkey"


def test_an_image_with_neither_a_file_id_nor_an_md5_has_no_url():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    resolver = MediaResolver(_NoPayload(), _RecordingRKey())
    assert asyncio.run(resolver.url_for(Element(type="image", data={}), scope="group")) is None


def test_an_ntv2_image_still_prefers_the_rkey_route():
    import asyncio

    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    ntv2 = ("EhSiJMS6ssbGco3xp0GaEFNXjUclqBiVEiD_Ciif5ZSSjLSYAzIEcHJvZFCAvaMB"
            "WhACs0Kg9rKz7KDuVMWUImJKegJDHIIBAm5q")
    rkey = _RecordingRKey()
    resolver = MediaResolver(_NoPayload(), rkey)
    url = asyncio.run(resolver.url_for(Element(type="image", data={"file_id": ntv2}),
                                       scope="group", account="3905548034"))
    assert url == f"https://gchat.qpic.cn/download?appid=1407&fileid={ntv2}&rkey=FRESH&spec=0"
    assert rkey.scopes == ["group"]


def test_a_stored_ntv2_url_survives_when_no_fresh_rkey_is_available():
    """A failed rkey refresh must not replace a received NTV2 URL with the old MD5 route.

    Signature mode gets NTV2 ``commonElem`` images straight from the push.  If
    its OIDB rkey request fails transiently, the resolver should leave the
    freshly received URL in place instead of rewriting it to
    ``gchatpic_new/<md5>``, which is a 404 for those file ids.
    """

    import asyncio

    from qsick.protocol import elements as E
    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    ntv2 = (
        "EhSiJMS6ssbGco3xp0GaEFNXjUclqBiVEiD_Ciif5ZSSjLSYAzIEcHJvZFCAvaMB"
        "WhACs0Kg9rKz7KDuVMWUImJKegJDHIIBAm5q"
    )
    stored = f"https://gchat.qpic.cn/download?appid=1407&fileid={ntv2}&rkey=KEEP&spec=0"
    element = Element(type="image", data={"file_id": ntv2, "url": stored})
    resolver = MediaResolver(_NoPayload(), _RecordingRKey(token=None))
    asyncio.run(E.resolve_media(
        [element],
        lambda item: resolver.url_for(item, scope="group", account="3905548034"),
    ))
    assert element.data["url"] == stored
