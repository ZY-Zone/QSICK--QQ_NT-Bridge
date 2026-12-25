"""获取语音 (OneBot v11).

标准的 ``get_record`` 返回的是"能拿到语音内容的东西"：参考实现的实现把元素下载到本地，
给出 ``file``（本地路径）、``url`` 与可选的 ``base64``；调用方指定 ``out_format`` 时再用
ffmpeg 转码。

QSICK 的对应实现分两条路，都尽力给出**本地路径 + base64**：

* 带 ``message_id``+``element_id``+``chat`` 时走 ``media.download``，宿主确认下载完成；
* 只给 ``file``/``file_id`` 时走 ``media.url`` 问到地址，再自己取回本地。

下游（例如 MaiBot 的 下游适配器）只认 ``base64`` 和本地路径，拿不到字节就把整条语音
降级成 ``[voice]`` 占位文本，所以这两个字段是必需的。

``out_format`` 会真的转码：QQ 的语音是 SILK_V3（文件名却叫 .amr），FFmpeg 解不了它，
所以先由 ``silk-python`` 解成 PCM，再用 PyAV（或外部 ffmpeg）编成目标格式。转码不可用时
保留原生字节并在 ``note`` 里写明原因——不给调用方一个读不了的文件，也不假装转成功。
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

from qsick import tempdir
from qsick.onebot import audio
from qsick.onebot.actions.base import Action, ActionError, call, media_info
from qsick.onebot.actions.media_descriptor import cached_media_descriptor
from qsick.onebot import media_lookup
from qsick.onebot.media_fetch import (MediaFetchError, download_target,
                                     download_to_temp, read_base64)

WHERE = "get record"
KIND = "record"

#: 与参考实现的 ``out_format_list`` 对齐。
SUPPORTED_OUT_FORMATS = audio.SUPPORTED_FORMATS

#: 下载与转码产物都放这里，便于按类别整体清理。
DOWNLOAD_CATEGORY = "downloads"
DOWNLOAD_PREFIX = "record-"


async def _base64_of(path: Any) -> str:
    """读本地文件的 base64；读不到就返回空串（不因为附带字段失败而整条失败）。"""
    text = str(path or "").strip()
    if not text:
        return ""
    try:
        return await asyncio.to_thread(read_base64, text)
    except MediaFetchError:
        return ""


def _write_temp(data: bytes, suffix: str) -> Path:
    """把转码结果落盘，返回路径。"""
    handle = tempdir.make_file(prefix=DOWNLOAD_PREFIX, suffix=f".{suffix}",
                               category=DOWNLOAD_CATEGORY)
    with handle:
        handle.write(data)
    return Path(handle.name)


async def _apply_out_format(result: dict[str, Any], binary: bytes, out_format: str) -> dict[str, Any]:
    """把 ``result`` 里的音频换成 ``out_format`` 的版本；转不了就如实说明。"""
    wanted = out_format.strip().lower()
    native = audio.format_of(binary)

    if wanted == "silk" or native == wanted:
        # 已经是目标格式（或调用方要的就是原生 SILK），不必过一遍编码器。
        result["format"] = native
        return result

    try:
        converted = await asyncio.to_thread(audio.transcode, binary, wanted)
    except audio.AudioTranscodeError as exc:
        result["format"] = native
        result["note"] = "; ".join(filter(None, [
            result.get("note", ""),
            f"out_format={wanted} 转码不可用（{exc}），返回原生 {native}",
        ]))
        return result

    path = _write_temp(converted, wanted)
    result["file"] = str(path)
    result["file_path"] = str(path)
    result["file_size"] = len(converted)
    result["base64"] = base64.b64encode(converted).decode("ascii")
    result["format"] = audio.format_of(converted) or wanted
    return result


async def _owner_of(ctx: Any, identifier: str) -> dict[str, Any] | None:
    """查这段媒体属于哪个会话。

    查的是**所有**相关库，不只是 `ctx.store`：多账号运行时语音落在各自的实例库或全局消息
    缓存里，而 `ctx.store` 是"默认实例"的库——实测它只有一条消息，一条语音都没有，于是
    `media.url` 缺会话、报 `group_id must be a positive canonical decimal ID`。
    具体的候选顺序见 `media_lookup.candidate_stores`。

    查不到不算错误：`media.url` 会按老样子只带 file_id，载荷会给出它自己的错误，那比我们
    编一个会话更准确。
    """
    return await media_lookup.find_owner(ctx, identifier)


async def _handle(
    ctx: Any,
    file: str = "",
    file_id: str = "",
    out_format: str = "",
    message_id: Any = None,
    element_id: str = "",
    chat_type: str = "",
    chat_id: Any = None,
    **_: Any,
) -> dict[str, Any]:
    if out_format and out_format not in SUPPORTED_OUT_FORMATS:
        raise ActionError(
            f"{WHERE}: unsupported out_format {out_format!r} "
            f"(supported: {', '.join(SUPPORTED_OUT_FORMATS)})")

    # 一、已知消息元素：让宿主把它下载到本地，这条路径能确认下载完成。
    if (message_id not in (None, "") and element_id and chat_type in ("group", "private")
            and chat_id not in (None, "")):
        payload = {
            "message_id": str(message_id),
            "element_id": element_id,
            "chat": {"type": chat_type, "id": str(chat_id)},
            # 注入端的 `media.download` 要求非空路径（`text(p.file_path, 'file_path', false)`），
            # 传空串会被拒：`file_path must be a non-empty string without NUL`。
            "file_path": download_target("record-", ".amr"),
        }
        descriptor = cached_media_descriptor(ctx, message_id, element_id)
        if descriptor is not None:
            payload["element"] = descriptor
        data = await call(ctx, "media.download", payload, WHERE)
        path = str(data["file_path"])
        result: dict[str, Any] = {
            "file": path,
            "file_path": path,
            # 参考实现在拿不到远端 URL 时把本地路径同时填进 `url`。
            "url": path,
            "file_size": data.get("file_size", 0),
        }
        encoded = await _base64_of(path)
        if encoded:
            result["base64"] = encoded
        elif out_format:
            result["note"] = "本地文件读不到，无法转码"
        if out_format:
            try:
                binary = await asyncio.to_thread(Path(path).read_bytes)
            except OSError:
                binary = b""
            if binary:
                return await _apply_out_format(result, binary, out_format)
            return result
        return result

    # 二、只给了 file / file_id：先问到地址，再自己取回来。
    identifier = str(file_id or file or "").strip()
    if not identifier:
        raise ActionError(f"{WHERE}: requires file/file_id, or message_id+element_id+chat")

    # 语音地址**每次都要重新问**：地址里带 rkey，有有效期，事件里那份可能早就过期了。
    # 但问地址必须先知道消息在哪个会话（NTV2 富媒体按群/私聊寻址），所以从消息缓存里反查
    # 一次归属——调用方（例如 下游适配器）只传 file/file_id，不会带会话。
    owner = await _owner_of(ctx, identifier)
    scope = str(owner["chat_type"]) if owner else ""
    peer = owner["chat_id"] if owner else None
    info = await media_info(ctx, KIND, identifier, scope=scope, peer=peer)
    url = str(info.get("url") or "")
    result = {
        "file": identifier,
        "file_id": identifier,
        "url": url,
    }
    if info.get("expires_in"):
        result["expires_in"] = info["expires_in"]

    binary = b""
    if url.lower().startswith(("http://", "https://")):
        try:
            # 下载是阻塞的，放到线程池：一次语音几百 KB，但目标地址可能很慢。
            path = await asyncio.to_thread(
                lambda: download_to_temp(url, prefix=DOWNLOAD_PREFIX,
                                         category=DOWNLOAD_CATEGORY))
        except MediaFetchError as exc:
            result["note"] = f"remote URL only; media download failed: {exc}"
            return result
        result["file"] = str(path)
        result["file_path"] = str(path)
        try:
            binary = await asyncio.to_thread(Path(path).read_bytes)
            result["file_size"] = len(binary)
        except OSError:
            result["file_size"] = 0
        encoded = await _base64_of(path)
        if encoded:
            result["base64"] = encoded
    else:
        result["note"] = "remote URL only; the payload returned no http(s) URL"
        return result

    if out_format and binary:
        return await _apply_out_format(result, binary, out_format)
    return result


class GetRecordAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
