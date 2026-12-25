"""`get_record` 要给得出字节：本地路径 + base64。

背景：MaiBot 的 下游适配器 拿到 ``record`` 段后调 ``get_record``，只认两样东西——
响应里的 ``base64``，或者 ``file`` 指向一个可读的本地文件。QSICK 过去两条都拿不到
（`file` 是 fileUuid、没有 `base64`），于是整条语音被降级成 ``[voice]`` 占位文本。
"""

from __future__ import annotations

from identities import ACCOUNTS

import base64
import io
import math
import shutil
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from qsick.onebot import audio  # noqa: E402
from qsick.onebot.actions.base import ActionError  # noqa: E402
from qsick.onebot.actions.system import get_record as record_module  # noqa: E402
from qsick.onebot.actions.system.get_record import _handle as record_handle  # noqa: E402
from qsick.onebot.media_fetch import (  # noqa: E402
    MediaFetchError,
    download_to_temp,
    read_base64,
)
from qsick.transport.base import SendResult  # noqa: E402


def ok(data):
    return SendResult(ok=True, status=0, data=data)


@pytest.fixture(autouse=True)
def isolated_temp(tmp_path, monkeypatch):
    """所有下载与转码产物都落到测试自己的目录，不往仓库的 temp/ 里丢文件。"""
    monkeypatch.setenv("QSICK_TEMP_DIR", str(tmp_path / "temp"))
    yield


@pytest.fixture()
def sample_amr(tmp_path):
    """一段"足够像语音"的字节：SILK 头 + 少量负载。"""
    path = tmp_path / "voice.amr"
    path.write_bytes(b"\x02#!SILK_V3" + bytes(range(64)))
    return path


@pytest.fixture()
def sample_silk(tmp_path):
    """**真的** SILK：用 pysilk 把一段正弦波编码出来，不往仓库里塞二进制样本。"""
    pysilk = pytest.importorskip("pysilk", reason="语音转码依赖 silk-python")
    rate = audio.PCM_SAMPLE_RATE
    pcm = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * index / rate)))
        for index in range(int(rate * 0.4))
    )
    buffer = io.BytesIO()
    pysilk.encode(io.BytesIO(pcm), buffer, rate, 24000)
    payload = buffer.getvalue()
    assert audio.is_silk(payload), "编码出来的应当带 SILK magic 头"
    path = tmp_path / "voice.amr"
    path.write_bytes(payload)
    return path


# ------------------------------------------------------------------ 元素路径

async def test_the_element_path_returns_base64_of_the_downloaded_file(sample_amr):
    async def download(op, params, *, timeout=None):
        assert op == "media.download"
        return ok({"file_path": str(sample_amr), "file_size": sample_amr.stat().st_size})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1)
    assert result["file"] == str(sample_amr)
    assert result["file_path"] == str(sample_amr)
    assert result["file_size"] == sample_amr.stat().st_size
    assert base64.b64decode(result["base64"]) == sample_amr.read_bytes()


async def test_a_missing_local_file_does_not_fail_the_whole_action(tmp_path):
    """宿主说下载好了、文件却读不到：照给路径，只是没有 base64。"""
    missing = tmp_path / "gone.amr"

    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(missing), "file_size": 1})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1)
    assert result["file_path"] == str(missing)
    assert "base64" not in result


# ------------------------------------------------------------------ 标识符路径

async def test_the_identifier_path_downloads_the_url_and_hands_back_bytes(monkeypatch, sample_amr):
    async def media(op, params, *, timeout=None):
        assert op == "media.url"
        assert params["file_id"] == "abc123"
        return ok({"url": "https://example.invalid/voice.amr", "expires_in": 600})

    calls: list[str] = []

    def fake_download(url, *, prefix="", category="", **_):
        calls.append(url)
        target = Path(sample_amr).with_name("fetched.amr")
        shutil.copy2(sample_amr, target)
        return target

    monkeypatch.setattr(record_module, "download_to_temp", fake_download)

    result = await record_handle(SimpleNamespace(call=media), file_id="abc123")
    assert calls == ["https://example.invalid/voice.amr"]
    assert Path(result["file"]).is_file()
    assert result["file_path"] == result["file"]
    assert result["url"] == "https://example.invalid/voice.amr"
    assert result["file_size"] == sample_amr.stat().st_size
    assert base64.b64decode(result["base64"]) == sample_amr.read_bytes()


async def test_a_failed_download_falls_back_to_the_url_and_says_why(monkeypatch):
    async def media(op, params, *, timeout=None):
        return ok({"url": "https://example.invalid/voice.amr"})

    def boom(url, **_):
        raise MediaFetchError("HTTPError: 403")

    monkeypatch.setattr(record_module, "download_to_temp", boom)

    result = await record_handle(SimpleNamespace(call=media), file_id="abc123")
    assert result["file"] == "abc123", "下载失败时不能编一个本地路径"
    assert result["url"] == "https://example.invalid/voice.amr"
    assert "download failed" in result["note"]
    assert "base64" not in result


async def test_no_url_at_all_is_reported_not_invented():
    async def media(op, params, *, timeout=None):
        return ok({"url": ""})

    result = await record_handle(SimpleNamespace(call=media), file_id="abc123")
    assert result["file"] == "abc123"
    assert "no http(s) URL" in result["note"]


async def test_out_format_actually_transcodes_silk(sample_silk):
    """`out_format` 不再是"接受但拒绝"：SILK 会被真的转成目标格式。"""
    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(sample_silk), "file_size": sample_silk.stat().st_size})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1, out_format="mp3")
    assert result["format"] == "mp3"
    assert str(result["file"]).endswith(".mp3")
    converted = base64.b64decode(result["base64"])
    assert converted[:3] == b"ID3" or (converted[0] == 0xFF and (converted[1] & 0xE0) == 0xE0)
    assert result["file_size"] == len(converted)
    assert Path(result["file"]).read_bytes() == converted


async def test_out_format_wav_is_playable(sample_silk):
    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(sample_silk), "file_size": sample_silk.stat().st_size})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1, out_format="wav")
    assert result["format"] == "wav"
    converted = base64.b64decode(result["base64"])
    assert converted[:4] == b"RIFF"


def test_pcm_to_silk_and_to_pcm_round_trip():
    pytest.importorskip("pysilk", reason="语音编码依赖 silk-python")
    rate = audio.PCM_SAMPLE_RATE
    pcm = b"".join(
        struct.pack("<h", int(10000 * math.sin(2 * math.pi * 330 * index / rate)))
        for index in range(int(rate * 0.6))
    )
    silk = audio.pcm_to_silk(pcm)
    assert audio.is_silk(silk)
    decoded = audio.to_pcm(silk)
    assert audio.pcm_duration_seconds(decoded) == pytest.approx(0.6, abs=0.05)
    assert audio.pcm_duration_seconds(pcm) == pytest.approx(0.6, abs=0.01)


def test_to_pcm_decodes_wav_through_ffmpeg():
    if not audio.ffmpeg_path():
        pytest.skip("需要 ffmpeg 或 imageio-ffmpeg")
    rate = audio.PCM_SAMPLE_RATE
    pcm = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * index / rate)))
        for index in range(int(rate * 0.4))
    )
    wav = audio.pcm_to_wav(pcm)
    decoded = audio.to_pcm(wav)
    assert audio.pcm_duration_seconds(decoded) == pytest.approx(0.4, abs=0.05)


async def test_asking_for_silk_returns_the_native_bytes(sample_silk):
    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(sample_silk), "file_size": sample_silk.stat().st_size})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1, out_format="silk")
    assert result["format"] == "silk"
    assert base64.b64decode(result["base64"]) == sample_silk.read_bytes()


async def test_a_failed_transcode_keeps_the_native_bytes_and_says_so(sample_silk, monkeypatch):
    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(sample_silk), "file_size": sample_silk.stat().st_size})

    def boom(_data, _fmt):
        raise record_module.audio.AudioTranscodeError("no encoder")

    monkeypatch.setattr(record_module.audio, "transcode", boom)

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1, out_format="amr")
    assert result["format"] == "silk"
    assert "转码不可用" in result["note"]
    assert base64.b64decode(result["base64"]) == sample_silk.read_bytes()


async def test_a_bad_out_format_is_still_rejected(sample_silk):
    with pytest.raises(ActionError):
        await record_handle(SimpleNamespace(call=None), message_id=7, element_id="e",
                            chat_type="group", chat_id=1, out_format="exe")


# ------------------------------------------------------------------ 工具函数

def test_read_base64_round_trips(sample_amr):
    assert base64.b64decode(read_base64(sample_amr)) == sample_amr.read_bytes()


def test_read_base64_rejects_a_missing_file(tmp_path):
    with pytest.raises(MediaFetchError):
        read_base64(tmp_path / "nope.amr")


def test_download_to_temp_writes_into_the_project_temp_dir(sample_amr):
    payload = sample_amr.read_bytes()

    class Response:
        def __init__(self):
            self.headers = {"Content-Length": str(len(payload))}
            self._done = False

        def geturl(self):
            return "https://example.invalid/voice.amr"

        def read(self, _size=-1):
            if self._done:
                return b""
            self._done = True
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class Opener:
        def open(self, request, timeout=None):
            return Response()

    path = download_to_temp("https://example.invalid/voice.amr", opener=Opener())
    try:
        assert path.read_bytes() == payload
        assert "temp" in str(path).replace("\\", "/")
        assert "downloads" in str(path).replace("\\", "/")
    finally:
        path.unlink(missing_ok=True)


def test_download_to_temp_rejects_a_non_http_url():
    with pytest.raises(MediaFetchError):
        download_to_temp("file:///etc/passwd")


# ------------------------------------------------------------------ 转码器

def test_format_of_recognises_the_formats_we_produce(sample_silk):
    assert audio.format_of(sample_silk.read_bytes()) == "silk"
    wav = audio.transcode(sample_silk.read_bytes(), "wav")
    assert audio.format_of(wav) == "wav"
    mp3 = audio.transcode(sample_silk.read_bytes(), "mp3")
    assert audio.format_of(mp3) == "mp3"
    assert audio.format_of(audio.transcode(sample_silk.read_bytes(), "flac")) == "flac"
    assert audio.format_of(audio.transcode(sample_silk.read_bytes(), "amr")) == "amr"


def test_silk_decodes_to_pcm_of_the_declared_rate(sample_silk):
    pcm = audio.silk_to_pcm(sample_silk.read_bytes())
    assert len(pcm) % 2 == 0
    # 0.4 秒 @ 24 kHz 单声道 16 bit
    expected = int(audio.PCM_SAMPLE_RATE * 0.4) * 2
    assert abs(len(pcm) - expected) <= 4096


def test_pcm_to_wav_is_a_valid_riff_header():
    import wave

    pcm = b"\x00\x00" * 2400
    wav = audio.pcm_to_wav(pcm)
    with wave.open(io.BytesIO(wav), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == audio.PCM_SAMPLE_RATE
        assert len(handle.readframes(handle.getnframes())) == len(pcm)


def test_a_non_audio_payload_is_refused():
    with pytest.raises(audio.AudioTranscodeError):
        audio.transcode(b"not audio at all", "mp3")


def test_an_unknown_format_is_refused(sample_silk):
    with pytest.raises(audio.AudioTranscodeError):
        audio.transcode(sample_silk.read_bytes(), "exe")


def test_the_bundled_ffmpeg_is_preferred_over_the_system_one():
    """`imageio-ffmpeg` 打包的那份优先：版本确定、带 AMR 编码器、不依赖用户装没装 ffmpeg。"""
    pytest.importorskip("imageio_ffmpeg", reason="AMR 等格式依赖它打包的 ffmpeg")
    found = audio.ffmpeg_path()
    assert found, "装了 imageio-ffmpeg 就应当解析出二进制"
    assert "imageio_ffmpeg" in found.replace("\\", "/"), f"优先用了系统 ffmpeg：{found}"


def test_amr_is_reachable_without_a_system_ffmpeg(sample_silk):
    """AMR 只需要 uv 装的那份 ffmpeg——这正是它值得进依赖的理由。"""
    if not audio.ffmpeg_path():
        pytest.skip("环境里没有可用的 ffmpeg")
    converted = audio.transcode(sample_silk.read_bytes(), "amr")
    assert audio.format_of(converted) == "amr"


# ------------------------------------------------------ 从缓存反查会话（语音地址必填）

def _record_message(message_id: int, *, chat_type: str, chat_id: int, file_id: str = "UUID-ABC",
                    name: str = "abc.amr") -> "Message":
    from qsick.protocol.elements import normalize_all
    from qsick.protocol.message import Message

    return Message(
        message_id=message_id, seq=message_id, time=1_700_000_000 + message_id,
        chat_type=chat_type, chat_id=chat_id, sender_uin=10001, sender_name="tester",
        elements=normalize_all([{"type": "record", "data": {
            "file": file_id, "file_id": file_id, "name": name, "file_size": "2686",
            "path": f"D:/x/{name}"}}]),
    )


def _store_with(message):
    from qsick.storage import MemoryStore

    store = MemoryStore()
    store.put(message)
    return store


async def test_media_url_gets_the_group_from_the_message_cache():
    """调用方只给 file/file_id 时，会话要从消息缓存里反查——语音地址没有会话就问不出来。"""
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"url": "https://example.invalid/voice.amr", "expires_in": 600})

    ctx = SimpleNamespace(call=fake_call, store=_store_with(
        _record_message(9001, chat_type="group", chat_id=30001)))
    await record_handle(ctx, file="abc.amr", file_id="UUID-ABC")

    sent = seen["media.url"]
    assert sent["kind"] == "record"
    assert sent["scope"] == "group"
    assert sent["group_id"] == 30001


async def test_a_private_voice_uses_user_id():
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"url": "https://example.invalid/voice.amr"})

    ctx = SimpleNamespace(call=fake_call, store=_store_with(
        _record_message(9002, chat_type="private", chat_id=int(ACCOUNTS.other))))
    await record_handle(ctx, file_id="UUID-ABC")
    assert seen["media.url"]["scope"] == "private"
    assert seen["media.url"]["user_id"] == int(ACCOUNTS.other)


async def test_an_unknown_identifier_still_asks_without_chat():
    """缓存里查不到就不编会话：让载荷给出它自己的错误，比我们猜一个更准确。"""
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"url": "https://example.invalid/voice.amr"})

    ctx = SimpleNamespace(call=fake_call, store=_store_with(
        _record_message(9003, chat_type="group", chat_id=30001)))
    await record_handle(ctx, file_id="UNKNOWN")
    assert "scope" not in seen["media.url"]
    assert "group_id" not in seen["media.url"]


def test_find_media_owner_matches_by_uuid_name_and_path(tmp_path):
    from qsick.storage import SqliteStore

    store = SqliteStore(tmp_path / "messages.db")
    try:
        store.put(_record_message(1, chat_type="group", chat_id=30001, file_id="UUID-XYZ",
                                  name="xyz.amr"))
        for needle in ("UUID-XYZ", "xyz.amr", "D:/x/xyz.amr"):
            owner = store.find_media_owner(needle)
            assert owner is not None, needle
            assert owner["chat_type"] == "group" and owner["chat_id"] == 30001
            assert owner["message_id"] == 1
        assert store.find_media_owner("nothing-like-this") is None
    finally:
        store.close()


def test_media_owner_uses_fts_and_stays_in_sync(tmp_path):
    """反查走 FTS5 trigram；更新/删除消息后索引要跟着变，不能留旧命中。"""
    from qsick.storage import SqliteStore

    store = SqliteStore(tmp_path / "messages.db")
    try:
        store.put(_record_message(1, chat_type="group", chat_id=30001, file_id="UUID-FTS"))
        assert store._fts is True
        table = store._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_elements_fts'"
        ).fetchone()
        assert table is not None
        assert store.find_media_owner("UUID-FTS") is not None
        # 命中候选后仍按元素字段精确比对，大小写不同不算命中（与旧 LIKE 行为一致）。
        assert store.find_media_owner("uuid-fts") is None
        assert store.find_media_owner("UUID-FTSX") is None

        # 覆盖同一条消息：旧 uuid 必须从索引里消失。
        store.put(_record_message(1, chat_type="group", chat_id=30001, file_id="UUID-NEW"))
        assert store.find_media_owner("UUID-FTS") is None
        assert store.find_media_owner("UUID-NEW") is not None

        store.delete(1)
        assert store.find_media_owner("UUID-NEW") is None

        # 索引不可用时仍要能退回 LIKE。
        store._fts = False
        store.put(_record_message(2, chat_type="group", chat_id=30002, file_id="UUID-FALLBACK"))
        assert store.find_media_owner("UUID-FALLBACK") is not None
    finally:
        store.close()


def test_find_media_owner_prefers_the_newest_message():
    """同一段语音被转发多次时，最近一次所在的会话才是调用方大概率关心的。"""
    store = _store_with(_record_message(10, chat_type="group", chat_id=111))
    store.put(_record_message(20, chat_type="group", chat_id=222))
    owner = store.find_media_owner("UUID-ABC")
    assert owner is not None
    assert owner["chat_id"] == 222
    assert owner["message_id"] == 20


# ------------------------------------------------ 跨库反查（多账号 / 全局缓存）

def _hub(*contexts):
    """最小的实例登记表替身：names()/get()。"""
    class Hub:
        def __init__(self, items):
            self._items = {item[0]: item[1] for item in items}

        def names(self):
            return list(self._items)

        def get(self, name):
            return self._items.get(name)

    return Hub(contexts)


def _ctx_with(call, *, store=None, cache=None, hub=None, account="", main=None):
    runtime = SimpleNamespace(cache_store=cache, instances=hub, store=main)
    return SimpleNamespace(call=call, store=store, runtime=runtime, account=account)


async def test_the_conversation_is_found_in_the_global_cache_when_ctx_store_is_empty():
    """实测失败点：ctx.store 是默认实例库，一条语音都没有；语音在全局缓存里。"""
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"url": "https://example.invalid/voice.amr"})

    from qsick.storage import MemoryStore

    ctx = _ctx_with(fake_call, store=MemoryStore(),
                    cache=_store_with(_record_message(9001, chat_type="group", chat_id=30001)))
    await record_handle(ctx, file_id="UUID-ABC")
    assert seen["media.url"]["group_id"] == 30001


async def test_the_request_accounts_own_instance_store_wins():
    """同一条语音被两个号看到时，优先请求账号自己那份。"""
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"url": "https://example.invalid/voice.amr"})

    own = SimpleNamespace(account=ACCOUNTS.account,
                          store=_store_with(_record_message(1, chat_type="group", chat_id=1111)))
    other = SimpleNamespace(account=ACCOUNTS.other,
                            store=_store_with(_record_message(2, chat_type="group", chat_id=2222)))
    from qsick.storage import MemoryStore

    ctx = _ctx_with(fake_call, store=MemoryStore(), hub=_hub(("a", own), ("b", other)),
                    account=ACCOUNTS.account)
    await record_handle(ctx, file_id="UUID-ABC")
    assert seen["media.url"]["group_id"] == 1111


async def test_the_instance_maxstore_can_answer_too(tmp_path):
    """实例库是 maxStore 结构（elements_json），也得能反查到归属。"""
    from qsick.raw_store import RawMessageStore

    store = RawMessageStore(tmp_path / "inst.db")
    try:
        store.put(_record_message(9001, chat_type="group", chat_id=30001))
        owner = store.find_media_owner("UUID-ABC")
        assert owner is not None
        assert owner["chat_type"] == "group" and owner["chat_id"] == 30001
        assert store.find_media_owner("abc.amr") is not None
        assert store.find_media_owner("not-there") is None
    finally:
        store.close()


# ------------------------------------------------ media.download 的 file_path

async def test_media_download_gets_a_non_empty_path(sample_silk):
    """注入端要求 file_path 非空；传空串会让整条下载失败。"""
    seen: dict = {}

    async def fake_call(op, params, *, timeout=None):
        seen[op] = dict(params)
        return ok({"file_path": str(sample_silk), "file_size": sample_silk.stat().st_size})

    ctx = _ctx_with(fake_call, store=MemoryStoreForTests())
    await record_handle(ctx, message_id=7, element_id="e", chat_type="group", chat_id=1)
    path = seen["media.download"]["file_path"]
    assert isinstance(path, str) and path.strip(), "file_path 不能是空串"
    assert "\x00" not in path


def MemoryStoreForTests():
    from qsick.storage import MemoryStore

    return MemoryStore()


def test_download_target_is_a_path_but_not_a_file():
    from qsick.onebot.media_fetch import download_target

    target = Path(download_target("record-", ".amr"))
    assert target.suffix == ".amr"
    assert not target.exists(), "只给路径，不预先建空文件"
    assert "downloads" in str(target).replace("\\", "/")


# ------------------------------------------------ 输入不止 SILK（实测有 AMR）

def test_an_amr_input_is_transcoded_not_passed_through(sample_silk):
    """实测：有整段语音就是 AMR（URL 写着 format=amr，内容也真是 #!AMR）。

    以前只接受 SILK/WAV，遇到 AMR 抛错 → 动作层原样返回 → 下游认不出 AMR，放不出来。
    """
    amr = audio.transcode(sample_silk.read_bytes(), "amr")
    assert audio.format_of(amr) == "amr"
    assert audio.format_of(audio.transcode(amr, "wav")) == "wav"
    assert audio.format_of(audio.transcode(amr, "mp3")) == "mp3"


def test_asking_for_the_native_format_returns_it_untouched(sample_silk):
    amr = audio.transcode(sample_silk.read_bytes(), "amr")
    assert audio.transcode(amr, "amr") == amr


def test_wav_output_is_mono(sample_silk):
    """单声道：不指定布局时 pcm_s16le 会升成双声道，语音大小凭空翻倍。"""
    import wave

    wav = audio.transcode(sample_silk.read_bytes(), "wav")
    with wave.open(io.BytesIO(wav), "rb") as handle:
        assert handle.getnchannels() == 1


async def test_get_record_turns_amr_into_the_requested_format(sample_silk, monkeypatch):
    """端到端：get_record 拿到的字节是 AMR，也要按 out_format 交出 WAV。"""
    amr_path = Path(sample_silk).with_name("voice.amr.bin")
    amr_path.write_bytes(audio.transcode(sample_silk.read_bytes(), "amr"))

    async def download(op, params, *, timeout=None):
        return ok({"file_path": str(amr_path), "file_size": amr_path.stat().st_size})

    result = await record_handle(SimpleNamespace(call=download), message_id=7, element_id="e",
                                 chat_type="group", chat_id=1, out_format="wav")
    assert result["format"] == "wav"
    converted = base64.b64decode(result["base64"])
    assert converted[:4] == b"RIFF"
