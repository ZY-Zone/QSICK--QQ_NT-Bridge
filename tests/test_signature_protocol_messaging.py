"""Message-layer tests against the synthetic QQ server."""

from __future__ import annotations

import asyncio
import gzip
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import (
    EngineConfig,
    MessageSendError,
    MSG_PUSH_COMMAND,
    QrLoginEngine,
)
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
    varint,
)
from qsick.signature.protocol.messaging import (
    C2C_RECALL_COMMAND,
    GROUP_RECALL_COMMAND,
    READED_REPORT_COMMAND,
    CachedMessage,
    MessageLayer,
    _quoted_source_elements,
)
from qsick.signature.protocol.sso import AppProfile

from signature_protocol_helpers import FakeQqServer

TEST_GUID = bytes(range(16))


def make_engine(
    server: FakeQqServer,
    session_path: Path,
    *,
    states: list[dict] | None = None,
    events: list[dict] | None = None,
) -> QrLoginEngine:
    config = EngineConfig(
        platform="linux",
        protocol="lagrange_v2",
        auto_login=False,
        host="127.0.0.1",
        port=server.port,
        qr_poll_interval=0.01,
        qr_timeout=5.0,
        alive_interval=3600.0,
        heartbeat_interval=3600.0,
        reconnect_attempts=0,
        sign_mode="off",
        enable_signer=False,
        ui_beacon=False,
        ui_rdt=False,
        ui_ntp=False,
        ui_emoji=False,
        server_public_key=server.public_key,
        guid=TEST_GUID,
        device_name="QSICK-TEST",
    )
    return QrLoginEngine(
        config,
        session_path,
        on_state=states.append if states is not None else None,
        on_event=events.append if events is not None else None,
    )


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "data": {"text": text}}


def _at(user_id: Any, name: str = "") -> dict[str, Any]:
    data: dict[str, Any] = {"user_id": user_id}
    if name:
        data["name"] = name
    return {"type": "at", "data": data}


def _reply(message_id: int) -> dict[str, Any]:
    return {"type": "reply", "data": {"message_id": message_id}}


def _elem_text(text: str) -> bytes:
    return pb_message(1, pb_string(1, text))


def _elem_mention(text: str, uin: int, uid: str, *, at_type: int = 2) -> bytes:
    reserve = pb_varint(3, at_type) + (pb_varint(4, uin) if uin else b"")
    if uid:
        reserve += pb_string(9, uid)
    return pb_message(1, pb_string(1, text) + pb_bytes(12, reserve))


def _elem_reply(seq: int, source_msg_id: int, sender_uin: int, sender_uid: str) -> bytes:
    reserve = pb_varint(1, 2) + pb_varint(2, source_msg_id)
    if sender_uid:
        reserve += pb_string(3, sender_uid)
    source = (
        # proto3 commonly sends repeated scalars packed.
        pb_bytes(1, varint(seq))
        + pb_varint(2, sender_uin)
        + pb_varint(3, 1700000000)
        + pb_bytes(8, reserve)
    )
    return pb_message(45, source)


def _elem_extra_info(
    *, nickname: str = "", group_card: str = "", flags: int = 0
) -> bytes:
    extra = pb_string(1, nickname) + pb_string(2, group_card)
    if flags:
        extra += pb_varint(4, flags)
    return pb_message(16, extra)


def _elem_face(face_id: int) -> bytes:
    return pb_message(2, pb_varint(1, face_id))


def _elem_common_small_face(face_id: int) -> bytes:
    common = (
        pb_varint(1, 33)
        + pb_bytes(2, pb_varint(1, face_id) + pb_string(2, "[face]"))
        + pb_varint(3, 1)
    )
    return pb_message(53, common)


def _elem_common_super_face(
    face_id: int,
    *,
    result_id: str = "",
    pack_id: str = "pack",
    sticker_id: str = "sticker",
    sticker_type: int = 3,
) -> bytes:
    face = (
        pb_string(1, pack_id)
        + pb_string(2, sticker_id)
        + pb_varint(3, face_id)
        + pb_varint(4, 1)
        + pb_varint(5, sticker_type)
    )
    if result_id:
        face += pb_string(6, result_id)
    face += pb_string(7, "[face]") + pb_varint(9, 1)
    common = pb_varint(1, 37) + pb_bytes(2, face) + pb_varint(3, 1)
    return pb_message(53, common)


def _elem_common_markdown(
    content: str,
    *,
    business_type: int = 4,
    process_msg: str = "",
    summary: str = "",
) -> bytes:
    markdown = pb_string(1, content)
    if process_msg:
        markdown += pb_string(4, process_msg)
    if summary:
        markdown += pb_string(5, summary)
    common = (
        pb_varint(1, 45)
        + pb_bytes(2, markdown)
        + pb_varint(3, business_type)
    )
    return pb_message(53, common)


def _elem_market_face(
    face_id: str,
    *,
    summary: str = "[委屈]",
    package_id: int = 239344,
    key: str = "k1",
) -> bytes:
    market = (
        pb_string(1, summary)
        + pb_varint(2, 6)
        + pb_varint(3, 1)
        + pb_bytes(4, bytes.fromhex(face_id))
        + pb_varint(5, package_id)
        + pb_varint(6, 3)
        + pb_string(7, key)
        + pb_varint(10, 200)
        + pb_varint(11, 200)
    )
    return pb_message(6, market)


def _elem_common_image(
    *,
    file_uuid: str,
    md5_hex: str,
    sha1_hex: str = "a" * 40,
    file_size: int = 4321,
    width: int = 320,
    height: int = 240,
    sub_type: int = 1,
    summary: str = "[动画表情]",
    business_type: int = 20,
    url_path: str = "/download",
    domain: str = "multimedia.nt.qq.com.cn",
    parameter: str = "?appid=1407&fileid=file-uuid-1",
) -> bytes:
    file_type = pb_varint(1, 1) + pb_varint(2, 1001)
    file_info = (
        pb_varint(1, file_size)
        + pb_string(2, md5_hex)
        + pb_string(3, sha1_hex)
        + pb_string(4, f"{md5_hex}.jpg")
        + pb_message(5, file_type)
        + pb_varint(6, width)
        + pb_varint(7, height)
        + pb_varint(8, 0)
        + pb_varint(9, 1)
    )
    index = pb_message(1, file_info) + pb_string(2, file_uuid)
    picture = (
        pb_string(1, url_path)
        + pb_message(2, pb_string(1, parameter))
        + pb_string(3, domain)
    )
    body = pb_message(1, index) + pb_message(2, picture) + pb_varint(5, 1)
    ext = pb_message(1, pb_varint(1, sub_type) + pb_string(2, summary))
    msg_info = pb_message(1, body) + pb_message(2, ext)
    common = pb_varint(1, 48) + pb_bytes(2, msg_info) + pb_varint(3, business_type)
    return pb_message(53, common)


def _elem_common_record(
    *,
    file_uuid: str,
    md5_hex: str,
    file_name: str = "voice.amr",
    file_size: int = 2686,
    sha1_hex: str = "b" * 40,
    duration: int = 8,
    business_type: int = 22,
) -> bytes:
    file_info = (
        pb_varint(1, file_size)
        + pb_string(2, md5_hex)
        + pb_string(3, sha1_hex)
        + pb_string(4, file_name)
        + pb_message(5, pb_varint(1, 2) + pb_varint(4, 1))
        + pb_varint(8, duration)
    )
    index = pb_message(1, file_info) + pb_string(2, file_uuid)
    body = pb_message(1, index) + pb_varint(5, 1)
    msg_info = pb_message(1, body)
    common = pb_varint(1, 48) + pb_bytes(2, msg_info) + pb_varint(3, business_type)
    return pb_message(53, common)


def _elem_common_video(
    *,
    file_uuid: str,
    md5_hex: str,
    file_name: str = "clip.mp4",
    file_size: int = 102400,
    sha1_hex: str = "c" * 40,
    duration: int = 12,
    width: int = 1280,
    height: int = 720,
    business_type: int = 21,
) -> bytes:
    file_info = (
        pb_varint(1, file_size)
        + pb_string(2, md5_hex)
        + pb_string(3, sha1_hex)
        + pb_string(4, file_name)
        + pb_message(5, pb_varint(1, 2) + pb_varint(3, 1))
        + pb_varint(6, width)
        + pb_varint(7, height)
        + pb_varint(8, duration)
    )
    index = pb_message(1, file_info) + pb_string(2, file_uuid)
    body = pb_message(1, index) + pb_varint(5, 1)
    msg_info = pb_message(1, body)
    common = pb_varint(1, 48) + pb_bytes(2, msg_info) + pb_varint(3, business_type)
    return pb_message(53, common)


def _elem_legacy_video(
    *,
    file_uuid: str,
    md5_bytes: bytes = b"\x01" * 16,
    file_name: str = "legacy.mp4",
    duration: int = 12,
    file_size: int = 102400,
    width: int = 1280,
    height: int = 720,
) -> bytes:
    video = (
        pb_string(1, file_uuid)
        + pb_bytes(2, md5_bytes)
        + pb_string(3, file_name)
        + pb_varint(5, duration)
        + pb_varint(6, file_size)
        + pb_varint(16, width)
        + pb_varint(17, height)
    )
    return pb_message(19, video)


def _legacy_ptt(
    *,
    file_uuid: str,
    md5_bytes: bytes = b"\x02" * 16,
    file_name: str = "legacy.amr",
    file_size: int = 2200,
    duration: int = 7,
) -> bytes:
    return (
        pb_bytes(3, file_uuid.encode("utf-8"))
        + pb_bytes(4, md5_bytes)
        + pb_string(5, file_name)
        + pb_varint(6, file_size)
        + pb_varint(19, duration)
    )


def _elem_legacy_image(
    *,
    md5_hex: str,
    file_id: int = 123456,
    file_size: int = 4321,
    width: int = 320,
    height: int = 240,
    url: str = "https://legacy.example/x",
    sub_type: int | None = None,
    summary: str = "",
    reserve_url: str = "",
) -> bytes:
    reserve = b""
    if sub_type is not None:
        reserve += pb_varint(1, sub_type)
    if summary:
        reserve += pb_string(8, summary)
    if reserve_url:
        reserve += pb_string(30, reserve_url)
    image = (
        pb_varint(2, file_size)
        + pb_bytes(7, bytes.fromhex(md5_hex))
        + pb_varint(8, height)
        + pb_varint(9, width)
        + pb_string(15, url)
        + pb_varint(23, file_id)
        + (pb_bytes(29, reserve) if reserve else b"")
    )
    return pb_message(4, image)


def _elem_custom_face(
    *,
    md5_hex: str,
    file_name: str = "legacy-group.jpg",
    file_size: int = 9876,
    width: int = 640,
    height: int = 480,
    url: str = "https://custom.example/legacy.jpg",
    sub_type: int = 1,
    summary: str = "[动画表情]",
) -> bytes:
    reserve = pb_varint(1, sub_type) + pb_string(9, summary)
    custom = (
        pb_bytes(13, bytes.fromhex(md5_hex))
        + pb_string(2, file_name)
        + pb_string(16, url)
        + pb_varint(22, width)
        + pb_varint(23, height)
        + pb_varint(25, file_size)
        + pb_bytes(34, reserve)
    )
    return pb_message(8, custom)


def _elem_unknown() -> bytes:
    # A syntactically valid Elem whose only field is not one this parser maps.
    return pb_message(3, pb_string(1, "unknown element"))


def _not_online_file(
    *,
    file_uuid: str,
    file_name: str,
    file_size: int,
    md5_bytes: bytes = b"",
    file_hash: str = "",
    file_type: int = 0,
    subcmd: int = 1,
    download_flag: int = 0,
    urls: list[str] | None = None,
) -> bytes:
    fields = (
        pb_varint(1, file_type)
        + pb_string(3, file_uuid)
        + pb_bytes(4, md5_bytes)
        + pb_string(5, file_name)
        + pb_varint(6, file_size)
        + pb_varint(9, subcmd)
        + pb_varint(12, download_flag)
    )
    if file_hash:
        fields += pb_string(57, file_hash)
    for url in urls or []:
        fields += pb_bytes(11, url.encode("utf-8"))
    return fields


def _elem_group_file(file_id: str, file_name: str, file_size: int) -> bytes:
    group_file = (
        pb_string(1, file_name)
        + pb_varint(2, file_size)
        + pb_string(3, file_id)
    )
    return pb_message(13, group_file)


def _elem_trans_group_file(
    file_id: str, file_name: str, file_size: int, md5_bytes: bytes
) -> bytes:
    info = (
        pb_string(2, file_id)
        + pb_varint(3, file_size)
        + pb_string(4, file_name)
        + pb_bytes(8, md5_bytes)
    )
    extra = pb_string(2, file_name) + pb_message(7, pb_message(2, info))
    value = b"\x01" + len(extra).to_bytes(2, "big") + extra
    return pb_message(5, pb_varint(1, 24) + pb_bytes(2, value))


def _elem_light_app(content: bytes) -> bytes:
    return pb_message(51, pb_bytes(1, content))


def _elem_rich_msg(content: bytes, *, service_id: int = 0) -> bytes:
    rich_msg = pb_bytes(1, content) + pb_varint(2, service_id)
    return pb_message(12, rich_msg)


def _olpush_notice(msg_type: int = 33) -> bytes:
    return pb_message(
        1,
        pb_message(2, pb_varint(1, msg_type))
        + pb_message(3, pb_message(2, b"\x08\x07")),
    )


def group_push(
    *,
    from_uin: int,
    from_uid: str,
    group_id: int,
    msg_uid: int,
    seq: int,
    elements: list[bytes],
    msg_content: bytes = b"",
    rich_text_extra: bytes = b"",
    card: str = "Card",
    group_name: str = "Group Name",
    msg_time: int = 1700000000,
    random: int = 7,
    client_sequence: int = 8,
) -> bytes:
    routing = (
        pb_varint(1, from_uin)
        + pb_string(2, from_uid)
        + pb_message(
            8,
            pb_varint(1, group_id)
            + pb_string(4, card)
            + pb_string(7, group_name),
        )
    )
    content = (
        pb_varint(1, 82)
        + pb_varint(4, random)
        + pb_varint(5, seq)
        + pb_varint(6, msg_time)
        + pb_varint(11, client_sequence)
        + pb_varint(12, msg_uid)
    )
    rich_text = b"".join(pb_message(2, elem) for elem in elements) + rich_text_extra
    body = pb_message(1, rich_text)
    if msg_content:
        body += pb_bytes(2, msg_content)
    common = pb_message(1, routing) + pb_message(2, content) + pb_message(3, body)
    return pb_message(1, common)


def private_push(
    *,
    from_uin: int,
    from_uid: str,
    to_uin: int,
    to_uid: str = "",
    msg_uid: int,
    seq: int,
    elements: list[bytes],
    msg_content: bytes = b"",
    rich_text_extra: bytes = b"",
    name: str = "Peer",
    msg_time: int = 1700000000,
    random: int = 9,
    client_sequence: int = 10,
) -> bytes:
    routing = (
        pb_varint(1, from_uin)
        + pb_string(2, from_uid)
        + pb_varint(5, to_uin)
        + (pb_string(6, to_uid) if to_uid else b"")
        + pb_message(7, pb_string(6, name))
    )
    content = (
        pb_varint(1, 166)
        + pb_varint(4, random)
        + pb_varint(5, seq)
        + pb_varint(6, msg_time)
        + pb_varint(11, client_sequence)
        + pb_varint(12, msg_uid)
    )
    rich_text = b"".join(pb_message(2, elem) for elem in elements) + rich_text_extra
    body = pb_message(1, rich_text)
    if msg_content:
        body += pb_bytes(2, msg_content)
    common = pb_message(1, routing) + pb_message(2, content) + pb_message(3, body)
    return pb_message(1, common)


async def _wait_envelope(events: list[dict], command: str, count: int = 1, timeout: float = 3.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        matches = [event for event in events if event.get("qsick_cmd") == command]
        if len(matches) >= count:
            return matches[-1]
        await asyncio.sleep(0.01)
    raise AssertionError(f"no {command!r} envelope received; events={events!r}")


async def _start_online(server: FakeQqServer, tmp_path: Path) -> tuple[QrLoginEngine, list[dict]]:
    events: list[dict] = []
    engine = make_engine(server, tmp_path / "session.json", events=events)
    engine.start()
    await engine.wait_online(timeout=5)
    return engine, events


def _pb_varint(fields: dict[int, list], number: int, default: int = 0) -> int:
    field = pb_first(fields, number)
    return field.as_int() if field is not None else default


async def test_receive_group_private_self_and_cache(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654321
            assert engine.message_ids == []
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=111111111111,
                    seq=10,
                    card="AliceCard",
                    group_name="Test Group",
                    elements=[
                        _elem_text("hello"),
                        _elem_mention("@Alice", 123456, "u_alice"),
                        _elem_reply(9, 999000111, 123456, "u_alice"),
                        _elem_face(14),
                        _elem_extra_info(
                            nickname="AliceNick",
                            group_card="AliceCard",
                            flags=0b10000,
                        ),
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            payload = envelope["payload"]
            assert envelope == {"qsick_cmd": "message.group", "payload": payload}
            assert payload["message_id"] == 111111111111
            assert payload["seq"] == 10
            assert payload["time"] == 1700000000
            assert payload["chat"] == {"type": "group", "id": group_id, "name": "Test Group"}
            assert payload["sender"] == {
                "uin": 123456,
                "uid": "u_alice",
                "nickname": "AliceNick",
                "card": "AliceCard",
                "role": "admin",
            }
            assert payload["elements"] == [
                {"type": "text", "data": {"text": "hello"}},
                {
                    "type": "at",
                    "data": {"user_id": "123456", "name": "@Alice", "uid": "u_alice"},
                },
                {
                    "type": "reply",
                    "data": {
                        "message_id": 999000111,
                        "seq": 9,
                        "sender_uin": 123456,
                        "sender_uid": "u_alice",
                    },
                },
                {"type": "face", "data": {"id": "14"}},
            ]
            assert payload["account"] == str(server.uin)
            assert engine.messages.uid_by_uin[123456] == "u_alice"
            assert 111111111111 in engine.message_ids
            assert engine.messages.get(111111111111).server_sequence == 10

            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    to_uid=server.credentials.uid,
                    name="Bob",
                    msg_uid=222222222222,
                    seq=20,
                    elements=[_elem_text("private hi")],
                ),
            )
            envelope = await _wait_envelope(events, "message.private")
            payload = envelope["payload"]
            assert payload["chat"] == {"type": "private", "id": 20001}
            assert payload["sender"] == {
                "uin": 20001,
                "uid": "u_bob",
                "nickname": "Bob",
                "card": "",
                "role": "member",
            }
            assert payload["elements"] == [{"type": "text", "data": {"text": "private hi"}}]
            assert engine.messages.uid_by_uin[20001] == "u_bob"

            # A message authored by this account (e.g. from another device) is
            # emitted as message.sent.
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=server.uin,
                    from_uid=server.credentials.uid,
                    to_uin=20002,
                    to_uid="u_carol",
                    msg_uid=333333333333,
                    seq=30,
                    elements=[_elem_text("from another device")],
                ),
            )
            envelope = await _wait_envelope(events, "message.sent")
            payload = envelope["payload"]
            assert payload["chat"] == {"type": "private", "id": 20002}
            assert payload["sender"]["uin"] == server.uin
            assert payload["sender"]["uid"] == server.credentials.uid
            assert payload["elements"] == [
                {"type": "text", "data": {"text": "from another device"}}
            ]
            assert engine.message_ids == [
                111111111111,
                222222222222,
                333333333333,
            ]
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_receive_common_image_deduplicates_legacy_and_keeps_legacy_fallback(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654322
            md5_common = "0123456789abcdef0123456789abcdef"
            md5_legacy = "fedcba9876543210fedcba9876543210"
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=444444444444,
                    seq=50,
                    elements=[
                        # QQ commonly sends the legacy element first and the
                        # NTV2 commonElem second for the same picture.
                        _elem_legacy_image(md5_hex=md5_common, file_id=111),
                        _elem_common_image(
                            file_uuid="file-uuid-1", md5_hex=md5_common
                        ),
                        _elem_text("caption"),
                        _elem_legacy_image(
                            md5_hex=md5_legacy,
                            file_id=222,
                            url="https://legacy.example/y",
                        ),
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            assert envelope["payload"]["elements"] == [
                {
                    "type": "image",
                    "data": {
                        "file_id": "file-uuid-1",
                        "sub_type": 1,
                        "file_name": f"{md5_common}.jpg",
                        "file_size": 4321,
                        "md5": md5_common,
                        "sha1": "a" * 40,
                        "width": 320,
                        "height": 240,
                            "summary": "[动画表情]",
                            "element_id": "sig:0",
                            "url": (
                            "https://multimedia.nt.qq.com.cn/download"
                            "?appid=1407&fileid=file-uuid-1"
                        ),
                    },
                },
                {"type": "text", "data": {"text": "caption"}},
                {
                    "type": "image",
                    "data": {
                        "file_id": "222",
                        "url": "https://legacy.example/y",
                        "file_size": 4321,
                        "width": 320,
                        "height": 240,
                            "md5": md5_legacy,
                            "element_id": "sig:2",
                    },
                },
            ]
            assert 444444444444 in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_receive_unsupported_only_message_keeps_a_cacheable_placeholder(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654323,
                    msg_uid=454545454545,
                    seq=51,
                    elements=[_elem_unknown()],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            assert envelope["payload"]["elements"] == [
                {"type": "unknown", "data": {"original_type": "signature"}}
            ]
            # The message is now delivered to the runtime's store/cache
            # pipeline instead of being discarded as "no elements".
            assert engine.messages.get(454545454545) is not None
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_common_elem_available_faces_are_decoded(tmp_path: Path) -> None:
    """Newer QQ small/super faces use CommonElem 33/37, not Elem.face."""

    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654324,
                    msg_uid=454545454546,
                    seq=52,
                    elements=[
                        _elem_common_small_face(269),
                        _elem_common_super_face(424, result_id="2"),
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            assert envelope["payload"]["elements"] == [
                {"type": "face", "data": {"id": "269"}},
                {"type": "face", "data": {"id": "424", "result_id": "2"}},
            ]
            assert engine.messages.get(454545454546) is not None
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_common_elem_bot_markdown_and_embedded_image_are_preserved(
    tmp_path: Path,
) -> None:
    """Official-bot markdown uses CommonElem 45 and carries image links."""

    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            body = "![image](https://example.invalid/bot-image.png)"
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654325,
                    msg_uid=454545454547,
                    seq=53,
                    elements=[_elem_common_markdown(body)],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            assert envelope["payload"]["elements"] == [
                {"type": "markdown", "data": {"content": body}}
            ]

            # With a sibling element the signature path must still keep the
            # markdown (and its image) while dropping the plain compatibility
            # text, matching QQNT and the headless codec.
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654325,
                    msg_uid=454545454548,
                    seq=54,
                    elements=[
                        _elem_text("bot fallback"),
                        _elem_common_markdown(body, business_type=1),
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            assert envelope["payload"]["elements"] == [
                {"type": "markdown", "data": {"content": body}}
            ]
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_receive_ntv2_image_only_message_is_emitted(tmp_path: Path) -> None:
    """An image-only modern image message must not vanish before the cache."""

    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654324,
                    msg_uid=464646464646,
                    seq=52,
                    elements=[
                        _elem_common_image(
                            file_uuid="image-only-uuid",
                            md5_hex="89abcdef0123456789abcdef01234567",
                        )
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            payload = envelope["payload"]
            assert payload["message_id"] == 464646464646
            assert [item["type"] for item in payload["elements"]] == ["image"]
            assert payload["elements"][0]["data"]["file_id"] == "image-only-uuid"
            assert payload["elements"][0]["data"]["summary"] == "[动画表情]"
            assert 464646464646 in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_receive_ntv2_record_and_video_elements(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=987654323,
                    msg_uid=464646464647,
                    seq=53,
                    elements=[
                        _elem_common_record(
                            file_uuid="voice-uuid",
                            md5_hex="00112233445566778899aabbccddeeff",
                        ),
                        _elem_common_video(
                            file_uuid="video-uuid",
                            md5_hex="ffeeddccbbaa99887766554433221100",
                        ),
                        _elem_legacy_video(file_uuid="video-uuid"),
                    ],
                ),
            )
            envelope = await _wait_envelope(events, "message.group")
            payload = envelope["payload"]
            assert [item["type"] for item in payload["elements"]] == [
                "record",
                "video",
            ]
            record = payload["elements"][0]["data"]
            assert record == {
                "file_id": "voice-uuid",
                "file_name": "voice.amr",
                "file_size": 2686,
                "md5": "00112233445566778899aabbccddeeff",
                "sha1": "b" * 40,
                "duration": 8,
                "voice_format": 1,
                "element_id": "sig:0",
            }
            video = payload["elements"][1]["data"]
            assert video == {
                "file_id": "video-uuid",
                "file_name": "clip.mp4",
                "file_size": 102400,
                "md5": "ffeeddccbbaa99887766554433221100",
                "sha1": "c" * 40,
                "duration": 12,
                "width": 1280,
                "height": 720,
                "element_id": "sig:1",
            }
            assert 464646464647 in engine.message_ids
            assert engine._messages.records[464646464647].native_msg_id == 7
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


def test_legacy_top_level_ptt_and_video_are_parsed_and_deduplicated() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda event: None)
    ptt = _legacy_ptt(file_uuid="legacy-voice-uuid")
    elements = layer._parse_elements(pb_message(4, ptt))
    assert elements == [
        {
            "type": "record",
            "data": {
                "file_id": "legacy-voice-uuid",
                "file_name": "legacy.amr",
                "file_size": 2200,
                    "md5": "02" * 16,
                    "duration": 7,
                    "element_id": "sig:0",
            },
        }
    ]
    # A modern record wins over the legacy top-level Ptt copy.
    rich = pb_message(2, _elem_common_record(
        file_uuid="modern-voice-uuid",
        md5_hex="00112233445566778899aabbccddeeff",
    )) + pb_message(4, ptt)
    elements = layer._parse_elements(rich)
    assert len(elements) == 1
    assert elements[0]["type"] == "record"
    assert elements[0]["data"]["file_id"] == "modern-voice-uuid"

    legacy_video = layer._parse_elements(
        pb_message(2, _elem_legacy_video(file_uuid="legacy-video"))
    )
    assert legacy_video == [
        {
            "type": "video",
            "data": {
                "file_id": "legacy-video",
                "file_name": "legacy.mp4",
                "file_size": 102400,
                "md5": "01" * 16,
                "duration": 12,
                "width": 1280,
                "height": 720,
                "element_id": "sig:0",
            },
        }
    ]


def test_inbound_market_face_is_mapped_to_an_mface_element() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda event: None)
    face_id = "68e61e0ad5c5eef223eb31ae5e1ed020"
    elements = layer._parse_elements(
        pb_message(2, _elem_text("[委屈]"))
        + pb_message(2, _elem_market_face(face_id, summary="[委屈]"))
    )
    assert elements == [
        {
            "type": "mface",
            "data": {
                "emoji_id": face_id,
                "emoji_package_id": 239344,
                "key": "k1",
                "summary": "[委屈]",
            },
        }
    ]


def test_inbound_legacy_image_metadata_and_custom_face() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda event: None)
    legacy_md5 = "0123456789abcdef0123456789abcdef"
    elements = layer._parse_elements(
        pb_message(
            2,
            _elem_legacy_image(
                md5_hex=legacy_md5,
                url="",
                reserve_url="https://reserve.example/legacy.jpg",
                sub_type=1,
                summary="[动画表情]",
            ),
        )
    )
    assert elements == [
        {
            "type": "image",
            "data": {
                "file_id": "123456",
                "url": "https://reserve.example/legacy.jpg",
                "file_size": 4321,
                "width": 320,
                "height": 240,
                    "md5": legacy_md5,
                    "sub_type": 1,
                    "summary": "[动画表情]",
                    "element_id": "sig:0",
            },
        }
    ]

    custom_md5 = "fedcba9876543210fedcba9876543210"
    elements = layer._parse_elements(
        pb_message(
            2,
            _elem_custom_face(
                md5_hex=custom_md5,
                url="https://custom.example/legacy.jpg",
            ),
        )
    )
    assert elements == [
        {
            "type": "image",
            "data": {
                "file_id": custom_md5,
                "url": "https://custom.example/legacy.jpg",
                "file_name": "legacy-group.jpg",
                "file_size": 9876,
                "width": 640,
                "height": 480,
                    "md5": custom_md5,
                    "sub_type": 1,
                    "summary": "[动画表情]",
                    "element_id": "sig:0",
            },
        }
    ]

    # The NT commonElem copy wins when the legacy customFace carries the same
    # picture as an extra compatibility sibling.
    shared_md5 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    elements = layer._parse_elements(
        pb_message(
            2,
            _elem_common_image(
                file_uuid="file-uuid-dedupe", md5_hex=shared_md5
            ),
        )
        + pb_message(2, _elem_custom_face(md5_hex=shared_md5))
    )
    assert len(elements) == 1
    assert elements[0]["type"] == "image"
    assert elements[0]["data"]["file_id"] == "file-uuid-dedupe"


async def test_group_reaction_resolves_anchor_from_the_message_cache(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654327
            message_id = 464646464650
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=message_id,
                    seq=55,
                    elements=[_elem_text("react to me")],
                ),
            )
            await _wait_envelope(events, "message.group")
            result = await engine.send(
                "message.emoji_like",
                {
                    "message_id": message_id,
                    "emoji_id": "76",
                    "set": True,
                },
            )
            assert result == {
                "message_id": str(message_id),
                "emoji_id": "76",
                "set": True,
                "chat_type": "group",
            }
            request = next(
                item
                for item in server.requests
                if item["command"] == "OidbSvcTrpcTcp.0x9082_1"
            )
            envelope = pb_fields(request["payload"])
            body = pb_fields(pb_first(envelope, 4).as_bytes())
            assert _pb_varint(body, 2) == group_id
            assert _pb_varint(body, 3) == 55
            assert pb_first(body, 4).as_text() == "76"
            assert _pb_varint(body, 5) == 1
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_non_message_msgpush_is_forwarded_to_the_olpush_decoder(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            raw = _olpush_notice(33)
            await server.push(MSG_PUSH_COMMAND, raw)
            envelope = await _wait_envelope(events, "olpush.push")
            assert bytes.fromhex(envelope["payload"]["data_hex"]) == raw
            assert len(
                [item for item in events if item.get("qsick_cmd") == "message.group"]
            ) == 0
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_group_text_at_reply_request_and_sent_event(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654321
            target_id = 111111111111
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=target_id,
                    seq=10,
                    card="AliceCard",
                    group_name="Test Group",
                    elements=[
                        _elem_text("original"),
                        _elem_reply(9, 999000111, 123456, "u_alice"),
                    ],
                ),
            )
            await _wait_envelope(events, "message.group")
            before_requests = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": group_id},
                    "elements": [
                        {"type": "text", "data": {"text": "reply text"}},
                        {"type": "at", "data": {"user_id": 123456}},
                        {"type": "reply", "data": {"message_id": target_id}},
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before_requests:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            routing = pb_fields(pb_first(fields, 1).as_bytes())
            group = pb_fields(pb_first(routing, 2).as_bytes())
            assert _pb_varint(group, 1) == group_id
            content_head = pb_fields(pb_first(fields, 2).as_bytes())
            assert _pb_varint(content_head, 1) == 1
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 4  # text, explicit at, source reply, reply's at
            # 1) text
            text = pb_fields(pb_first(elems[0], 1).as_bytes())
            assert pb_first(text, 1).as_text() == "reply text"
            # 2) explicit mention
            mention_text = pb_fields(pb_first(elems[1], 1).as_bytes())
            # The UIN->name cache learned the group card from the inbound push.
            assert pb_first(mention_text, 1).as_text() == "@AliceCard"
            reserve = pb_fields(pb_first(mention_text, 12).as_bytes())
            assert _pb_varint(reserve, 3) == 2
            assert _pb_varint(reserve, 4) == 123456
            assert pb_first(reserve, 9).as_text() == "u_alice"
            # 3) reply source message
            source = pb_fields(pb_first(elems[2], 45).as_bytes())
            assert _pb_varint(source, 1) == 10
            assert _pb_varint(source, 2) == 123456
            source_reserve = pb_fields(pb_first(source, 8).as_bytes())
            assert _pb_varint(source_reserve, 1) == 2
            assert _pb_varint(source_reserve, 2) == target_id
            assert pb_first(source_reserve, 3).as_text() == "u_alice"
            quoted = source.get(5, [])
            assert len(quoted) == 1
            quoted_elem = pb_fields(quoted[0].as_bytes())
            quoted_text = pb_fields(pb_first(quoted_elem, 1).as_bytes())
            assert pb_first(quoted_text, 1).as_text() == "original"
            assert pb_first(quoted_elem, 45) is None
            # 4) reply's companion mention of the original sender
            reply_mention = pb_fields(pb_first(elems[3], 1).as_bytes())
            reply_reserve = pb_fields(pb_first(reply_mention, 12).as_bytes())
            assert _pb_varint(reply_reserve, 3) == 2
            assert pb_first(reply_reserve, 9).as_text() == "u_alice"
            request_client_sequence = _pb_varint(fields, 4)
            assert request_client_sequence >= 10000
            assert _pb_varint(fields, 5) > 0

            # Fake server echoes the client sequence in field 14 and returns
            # server sequence 4242 / send_time 1700000000.
            assert result["message_seq"] == request_client_sequence
            assert result["seq"] == request_client_sequence
            assert result["time"] == server.send_time
            assert result["message_id"] > 0
            assert result["client_sequence"] == request_client_sequence
            assert engine.messages.get(result["message_id"]).raw_elements

            sent = await _wait_envelope(events, "message.sent")
            payload = sent["payload"]
            assert payload["message_id"] == result["message_id"]
            assert payload["seq"] == result["message_seq"]
            assert payload["time"] == server.send_time
            assert payload["chat"] == {"type": "group", "id": group_id}
            assert payload["sender"]["uin"] == server.uin
            assert payload["sender"]["uid"] == server.credentials.uid
            assert payload["sender"]["nickname"] == server.credentials.nickname
            assert payload["elements"][0] == {"type": "text", "data": {"text": "reply text"}}
            assert payload["elements"][1]["type"] == "at"
            assert payload["elements"][2]["type"] == "reply"
            assert payload["elements"][2]["data"]["message_id"] == target_id
            assert payload["account"] == str(server.uin)
            assert result["message_id"] in engine.message_ids
            assert engine.messages.get(result["message_id"]).self_sent is True
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_private_text_uses_cached_peer_uid(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=444444444444,
                    seq=40,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")
            before = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "private", "id": 20001},
                    "elements": [{"type": "text", "data": {"text": "private out"}}],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            routing = pb_fields(pb_first(fields, 1).as_bytes())
            c2c = pb_fields(pb_first(routing, 1).as_bytes())
            assert _pb_varint(c2c, 1) == 20001
            assert pb_first(c2c, 2).as_text() == "u_bob"
            assert pb_first(routing, 2) is None
            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["chat"] == {"type": "private", "id": 20001}
            assert sent["payload"]["message_id"] == result["message_id"]
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_private_image_and_face_uses_the_signature_media_layer(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=555555555555,
                    seq=45,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")

            captured: dict[str, Any] = {}

            async def fake_upload(client, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    msg_info=b"final-msg-info",
                    compat_qmsg=b"legacy-compat",
                    file_uuid="file-uuid-1",
                    file_name="panel.jpg",
                    file_size=5678,
                    md5_hex="0123456789abcdef0123456789abcdef",
                    width=640,
                    height=480,
                    url="https://example.invalid/image",
                    sub_type=1,
                    summary="[动画表情]",
                )

            engine.messages.media.upload_image = fake_upload
            before = len(server.requests)
            image_data = {
                "file_id": "base64://AAEC",
                "sub_type": 1,
                "summary": "[动画表情]",
            }
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "private", "id": 20001},
                    "elements": [
                        {"type": "image", "data": image_data},
                        {"type": "face", "data": {"id": 14}},
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 3
            # legacy compatNotOnlineImage, commonElem(48), face
            assert elems[0][4][0].as_bytes() == b"legacy-compat"
            common = pb_fields(pb_first(elems[1], 53).as_bytes())
            assert _pb_varint(common, 1) == 48
            assert pb_first(common, 2).as_bytes() == b"final-msg-info"
            assert _pb_varint(common, 3) == 10
            face = pb_fields(pb_first(elems[2], 2).as_bytes())
            assert _pb_varint(face, 1) == 14

            # The image upload received the resolved peer UID and the Linux
            # (unsigned) policy, and the input kept the sticker fields intact.
            assert captured["target_uid"] == "u_bob"
            assert captured["group_uin"] is None
            assert captured["is_group"] is False
            assert captured["uin"] == server.uin
            assert captured["sign"] is False
            assert captured["data"]["sub_type"] == 1
            assert captured["data"]["summary"] == "[动画表情]"

            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["message_id"] == result["message_id"]
            assert sent["payload"]["elements"] == [
                {
                    "type": "image",
                    "data": {
                        "file_id": "file-uuid-1",
                        "url": "https://example.invalid/image",
                        "file_name": "panel.jpg",
                        "file_size": 5678,
                        "md5": "0123456789abcdef0123456789abcdef",
                        "width": 640,
                        "height": 480,
                        "sub_type": 1,
                        "summary": "[动画表情]",
                    },
                },
                {"type": "face", "data": {"id": 14}},
            ]
            assert result["message_id"] in engine.message_ids
            assert (
                engine.messages.get(result["message_id"]).server_sequence
                == server.send_sequence
            )
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_new_style_face_uses_common_elem_33(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            before = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": 987654321},
                    "elements": [{"type": "face", "data": {"id": 355}}],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 1
            assert pb_first(elems[0], 2) is None
            common = pb_fields(pb_first(elems[0], 53).as_bytes())
            assert _pb_varint(common, 1) == 33
            assert _pb_varint(common, 3) == 1
            face = pb_fields(pb_first(common, 2).as_bytes())
            assert _pb_varint(face, 1) == 355
            assert result["message_id"] in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_resolves_private_and_mention_uids_through_the_resolver() -> None:
    emitted: list[dict] = []
    layer = MessageLayer(AppProfile.for_platform("linux"), emitted.append)
    layer.bind_identity(999, "u_self", "Self")
    looked_up: list[int] = []

    async def resolve(client, user_id: int) -> str:
        looked_up.append(int(user_id))
        return "u_resolved_viewer" if int(user_id) == 20002 else "u_resolved_peer"

    class Client:
        def __init__(self) -> None:
            self.requests: list[bytes] = []

        async def call(self, command, payload, **kwargs):
            self.requests.append(payload)
            return SimpleNamespace(ret_code=0, extra="", payload=b"")

    layer.uid_resolver = resolve
    client = Client()
    await layer.send(
        client,
        {
            "chat": {"type": "private", "id": 20001},
            "elements": [{"type": "text", "data": {"text": "hi"}}],
        },
    )
    routing = pb_fields(pb_first(pb_fields(client.requests[-1]), 1).as_bytes())
    c2c = pb_fields(pb_first(routing, 1).as_bytes())
    assert pb_first(c2c, 1).as_int() == 20001
    assert pb_first(c2c, 2).as_text() == "u_resolved_peer"

    await layer.send(
        client,
        {
            "chat": {"type": "group", "id": 12345},
            "elements": [{"type": "at", "data": {"user_id": 20002}}],
        },
    )
    body = pb_fields(pb_first(pb_fields(client.requests[-1]), 3).as_bytes())
    rich = pb_fields(pb_first(body, 1).as_bytes())
    elem = pb_fields(pb_first(rich, 2).as_bytes())
    text = pb_fields(pb_first(elem, 1).as_bytes())
    reserve = pb_fields(pb_first(text, 12).as_bytes())
    assert _pb_varint(reserve, 3) == 2
    assert _pb_varint(reserve, 4) == 20002
    assert pb_first(reserve, 9).as_text() == "u_resolved_viewer"
    assert looked_up == [20001, 20002]


async def test_send_rejects_unsupported_element_and_offline(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(server, tmp_path / "session.json")
        # Offline first.
        with pytest.raises(MessageSendError):
            await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": 1},
                    "elements": [{"type": "text", "data": {"text": "x"}}],
                },
            )
        engine.start()
        await engine.wait_online(timeout=5)
        try:
            with pytest.raises(MessageSendError):
                await engine.send(
                    "message.send",
                    {
                        "chat": {"type": "group", "id": 1},
                        "elements": [{"type": "image", "data": {"file": "x"}}],
                    },
                )
            with pytest.raises(MessageSendError):
                await engine.send("message.recall", {})
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


def test_media_upload_signature_policy_respects_sign_mode() -> None:
    cases = [
        ("linux", "auto", False),
        ("windows", "auto", True),
        ("linux", "required", True),
        ("windows", "off", False),
    ]
    for platform, mode, expected in cases:
        layer = MessageLayer(AppProfile.for_platform(platform), lambda event: None)
        assert layer._media_upload_needs_signature(
            SimpleNamespace(sign_mode=mode)
        ) is expected, (platform, mode)


async def test_echo_of_our_send_is_deduplicated(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 555555
            await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": group_id},
                    "elements": [{"type": "text", "data": {"text": "echo me"}}],
                },
            )
            first = await _wait_envelope(events, "message.sent")
            request = next(
                item
                for item in server.requests
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            request_random = _pb_varint(fields, 5)
            request_client_sequence = _pb_varint(fields, 4)
            before_sent = sum(
                1 for event in events if event.get("qsick_cmd") == "message.sent"
            )
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=server.uin,
                    from_uid=server.credentials.uid,
                    group_id=group_id,
                    msg_uid=777777777777,
                    seq=77,
                    random=request_random,
                    client_sequence=request_client_sequence,
                    elements=[_elem_text("echo me")],
                ),
            )
            await asyncio.sleep(0.2)
            after_sent = sum(
                1 for event in events if event.get("qsick_cmd") == "message.sent"
            )
            assert after_sent == before_sent
            assert first["payload"]["message_id"] in engine.message_ids
            assert 777777777777 not in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_echo_arriving_before_send_response_is_still_deduplicated() -> None:
    """QQ may push our self-message echo while MessageSvc.PbSendMsg is in flight."""

    uin = 3141592653
    emitted: list[dict[str, Any]] = []
    layer = MessageLayer(AppProfile.for_platform("linux"), emitted.append)
    layer.bind_identity(uin, "u_self", "Self")

    class EchoFirstClient:
        async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2") -> Any:
            fields = pb_fields(payload)
            client_sequence = _pb_varint(fields, 4)
            random = _pb_varint(fields, 5)
            echo = group_push(
                from_uin=uin,
                from_uid="u_self",
                group_id=555555,
                msg_uid=777777777777,
                seq=77,
                random=random,
                client_sequence=client_sequence,
                elements=[_elem_text("echo me")],
            )
            layer.handle_push(SimpleNamespace(command=MSG_PUSH_COMMAND, payload=echo))
            response = (
                pb_varint(1, 0)
                + pb_varint(3, 1700000000)
                + pb_varint(11, 4242)
                + pb_varint(14, client_sequence)
            )
            return SimpleNamespace(ret_code=0, extra="", payload=response)

    result = await layer.send(
        EchoFirstClient(),  # type: ignore[arg-type]
        {
            "chat": {"type": "group", "id": 555555},
            "elements": [{"type": "text", "data": {"text": "echo me"}}],
        },
    )
    sent = [event for event in emitted if event.get("qsick_cmd") == "message.sent"]
    assert len(sent) == 1
    assert sent[0]["payload"]["message_id"] == result["message_id"]
    assert 777777777777 not in layer.records


async def test_recall_builds_group_and_c2c_requests_from_cached_records() -> None:
    emitted: list[dict] = []
    layer = MessageLayer(AppProfile.for_platform("linux"), emitted.append)

    class Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, bytes]] = []

        async def call(self, command, payload, **kwargs):
            self.calls.append((command, payload))
            return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client = Client()
    layer.records[7001] = CachedMessage(
        message_id=7001,
        seq=10,
        time=1700000000,
        chat_type="group",
        chat_id=12345,
        sender_uin=1,
        sender_uid="u_sender",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[],
        account="999",
        server_sequence=10,
    )
    await layer.recall(client, {"message_id": 7001})
    command, payload = client.calls[0]
    assert command == GROUP_RECALL_COMMAND
    fields = pb_fields(payload)
    assert _pb_varint(fields, 1) == 1
    assert _pb_varint(fields, 2) == 12345
    info = pb_fields(pb_first(fields, 3).as_bytes())
    assert _pb_varint(info, 1) == 10
    assert _pb_varint(info, 2) == 0
    assert _pb_varint(info, 3) == 0
    settings = pb_fields(pb_first(fields, 4).as_bytes())
    assert _pb_varint(settings, 1) == 0

    layer.uid_by_uin[20001] = "u_bob"
    layer.records[7002] = CachedMessage(
        message_id=7002,
        seq=20,
        time=1700000000,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[],
        account="999",
        self_sent=True,
        random=55,
        client_sequence=40,
        server_sequence=30,
    )
    await layer.recall(client, {"message_id": 7002})
    command, payload = client.calls[1]
    assert command == C2C_RECALL_COMMAND
    fields = pb_fields(payload)
    assert _pb_varint(fields, 1) == 1
    assert pb_first(fields, 3).as_text() == "u_bob"
    info = pb_fields(pb_first(fields, 4).as_bytes())
    assert _pb_varint(info, 1) == 30
    assert _pb_varint(info, 2) == 55
    assert _pb_varint(info, 3) == (0x01000000 << 32) | 55
    assert _pb_varint(info, 4) == 1700000000
    assert _pb_varint(info, 5) == 0
    assert _pb_varint(info, 6) == 40
    settings = pb_fields(pb_first(fields, 5).as_bytes())
    assert _pb_varint(settings, 1) == 0
    assert _pb_varint(settings, 2) == 0
    assert _pb_varint(fields, 6) == 0

    with pytest.raises(MessageSendError):
        await layer.recall(client, {"message_id": 9999})


async def test_engine_recalls_a_cached_group_message(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654325
            message_id = 333333333333
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=message_id,
                    seq=11,
                    elements=[_elem_text("recall me")],
                ),
            )
            await _wait_envelope(events, "message.group")
            before = len(server.requests)
            result = await engine.send(
                "message.recall", {"message_id": message_id}
            )
            assert result == {}
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == GROUP_RECALL_COMMAND
            )
            fields = pb_fields(request["payload"])
            assert _pb_varint(fields, 1) == 1
            assert _pb_varint(fields, 2) == group_id
            info = pb_fields(pb_first(fields, 3).as_bytes())
            assert _pb_varint(info, 1) == 11
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_read_builds_group_and_c2c_read_reports() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)

    class Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, bytes, dict[str, Any]]] = []

        async def call(self, command, payload, **kwargs):
            self.calls.append((command, payload, kwargs))
            return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client = Client()
    layer.records[7001] = CachedMessage(
        message_id=7001,
        seq=10,
        time=1700000000,
        chat_type="group",
        chat_id=12345,
        sender_uin=1,
        sender_uid="u_sender",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[],
        account="999",
        server_sequence=10,
    )
    result = await layer.read(client, {"message_id": 7001})
    command, payload, kwargs = client.calls[0]
    assert command == READED_REPORT_COMMAND
    assert kwargs.get("encrypt_type") == "d2"
    fields = pb_fields(payload)
    group = pb_fields(pb_first(fields, 1).as_bytes())
    assert _pb_varint(group, 1) == 12345
    assert _pb_varint(group, 2) == 10
    assert pb_first(fields, 2) is None
    assert result["read"] is True
    assert result["via"] == "SsoReadedReport"
    assert result["chat_type"] == "group"

    layer.uid_by_uin[20001] = "u_bob"
    layer.records[7002] = CachedMessage(
        message_id=7002,
        seq=20,
        time=1700000000,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[],
        account="999",
        self_sent=True,
        client_sequence=40,
        server_sequence=20,
    )
    result = await layer.read(client, {"message_id": 7002})
    command, payload, kwargs = client.calls[1]
    assert command == READED_REPORT_COMMAND
    assert kwargs.get("encrypt_type") == "d2"
    fields = pb_fields(payload)
    assert pb_first(fields, 1) is None
    info = pb_fields(pb_first(fields, 2).as_bytes())
    assert pb_first(info, 2).as_text() == "u_bob"
    assert _pb_varint(info, 3) == 1700000000
    assert _pb_varint(info, 4) == 40
    assert result["message_seq"] == "40"

    # Milky can supply only the peer and the sequence; no cached message id.
    await layer.read(client, {"group_id": 12345, "message_seq": 42})
    command, payload, kwargs = client.calls[2]
    assert command == READED_REPORT_COMMAND
    fields = pb_fields(payload)
    group = pb_fields(pb_first(fields, 1).as_bytes())
    assert _pb_varint(group, 1) == 12345
    assert _pb_varint(group, 2) == 42

    with pytest.raises(MessageSendError):
        await layer.read(client, {"message_id": 9999})


async def test_engine_exposes_login_info_cached_message_get_and_read(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654329
            message_id = 333333333335
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=message_id,
                    seq=12,
                    elements=[_elem_text("read me")],
                ),
            )
            await _wait_envelope(events, "message.group")

            login = await engine.send("login.info", {})
            assert login["uin"] == server.uin
            assert "nickname" in login

            cached = await engine.send("message.get", {"message_id": message_id})
            assert cached["message_id"] == message_id
            assert cached["chat"]["id"] == group_id

            before = len(server.requests)
            result = await engine.send("message.read", {"message_id": message_id})
            assert result["read"] is True
            assert result["via"] == "SsoReadedReport"
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == READED_REPORT_COMMAND
            )
            fields = pb_fields(request["payload"])
            group = pb_fields(pb_first(fields, 1).as_bytes())
            assert _pb_varint(group, 1) == group_id
            assert _pb_varint(group, 2) == 12
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_engine_group_essence_uses_cached_seq_and_random(tmp_path: Path) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654329
            message_id = 333333333335
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=message_id,
                    seq=12,
                    random=777,
                    elements=[_elem_text("essence me")],
                ),
            )
            await _wait_envelope(events, "message.group")

            before = len(server.requests)
            result = await engine.send(
                "set_essence_msg",
                {"message_id": message_id},
            )
            assert result == {
                "group_id": group_id,
                "message_id": str(message_id),
                "ok": True,
            }
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "OidbSvcTrpcTcp.0xeac_1"
            )
            envelope = pb_fields(request["payload"])
            assert _pb_varint(envelope, 1) == 0xEAC
            assert _pb_varint(envelope, 2) == 1
            assert _pb_varint(envelope, 12) == 0
            body = pb_fields(pb_first(envelope, 4).as_bytes())
            assert _pb_varint(body, 1) == group_id
            assert _pb_varint(body, 2) == 12
            assert _pb_varint(body, 3) == 777

            before = len(server.requests)
            result = await engine.send(
                "delete_essence_msg",
                {"message_id": message_id},
            )
            assert result["ok"] is True
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "OidbSvcTrpcTcp.0xeac_2"
            )
            envelope = pb_fields(request["payload"])
            assert _pb_varint(envelope, 2) == 2

            # QSICK and the signature message cache can use different message
            # ids; group + seq is enough to recover the cached random value.
            before = len(server.requests)
            result = await engine.send(
                "group.essence.set",
                {
                    "message_id": 424242,
                    "group_id": group_id,
                    "msg_seq": 12,
                },
            )
            assert result["ok"] is True
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "OidbSvcTrpcTcp.0xeac_1"
            )
            envelope = pb_fields(request["payload"])
            body = pb_fields(pb_first(envelope, 4).as_bytes())
            assert _pb_varint(body, 1) == group_id
            assert _pb_varint(body, 2) == 12
            assert _pb_varint(body, 3) == 777
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_group_reactions_resolve_anchor_and_use_0x9083_1(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            group_id = 987654326
            message_id = 464646464651
            await server.push(
                MSG_PUSH_COMMAND,
                group_push(
                    from_uin=123456,
                    from_uid="u_alice",
                    group_id=group_id,
                    msg_uid=message_id,
                    seq=56,
                    elements=[_elem_text("react to this too")],
                ),
            )
            await _wait_envelope(events, "message.group")
            result = await engine.send(
                "message.reactions",
                {"message_id": message_id, "emoji_id": "76"},
            )
            assert result == {
                "users": [],
                "cookie": "",
                "is_last_page": True,
                "is_first_page": False,
            }
            request = next(
                item
                for item in server.requests
                if item["command"] == "OidbSvcTrpcTcp.0x9083_1"
            )
            envelope = pb_fields(request["payload"])
            body = pb_fields(pb_first(envelope, 4).as_bytes())
            assert _pb_varint(envelope, 1) == 0x9083
            assert _pb_varint(envelope, 2) == 1
            assert _pb_varint(envelope, 12) == 0
            assert _pb_varint(body, 2) == group_id
            assert _pb_varint(body, 3) == 56
            assert _pb_varint(body, 4) == 1
            assert pb_first(body, 5).as_text() == "76"
            assert pb_first(body, 6).as_text() == ""
            assert _pb_varint(body, 8) == 20
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


def test_inbound_file_elements_from_rich_text_msg_content_and_group_extras() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    md5_bytes = bytes(range(16))
    md5_hex = md5_bytes.hex()

    rich_file = _not_online_file(
        file_uuid="uuid-rich",
        file_name="report.pdf",
        file_size=2048,
        md5_bytes=md5_bytes,
        file_hash="rich-10m-hash",
        urls=["https://files.example/report.pdf"],
    )
    assert layer._parse_elements(pb_bytes(3, rich_file)) == [
        {
            "type": "file",
            "data": {
                "file_id": "uuid-rich",
                "file_name": "report.pdf",
                "file_size": 2048,
                "md5": md5_hex,
                "file_10m_md5": "rich-10m-hash",
                "download_url": "https://files.example/report.pdf",
                "element_id": "sig:0",
            },
        }
    ]

    msg_file = _not_online_file(
        file_uuid="uuid-msg",
        file_name="archive.zip",
        file_size=5120,
        md5_bytes=md5_bytes,
    )
    assert layer._parse_elements(b"", file_extra=pb_bytes(1, msg_file)) == [
        {
            "type": "file",
            "data": {
                "file_id": "uuid-msg",
                "file_name": "archive.zip",
                "file_size": 5120,
                "md5": md5_hex,
                "element_id": "sig:0",
            },
        }
    ]

    receipt = _not_online_file(
        file_uuid="uuid-receipt",
        file_name="archive.zip",
        file_size=5120,
        download_flag=2,
    )
    assert layer._parse_elements(pb_bytes(3, receipt)) == []
    assert layer._parse_elements(b"", file_extra=pb_bytes(1, receipt)) == []
    type_one_receipt = _not_online_file(
        file_uuid="uuid-type-one-receipt",
        file_name="archive.zip",
        file_size=5120,
        file_type=1,
        subcmd=2,
    )
    assert layer._parse_elements(pb_bytes(3, type_one_receipt)) == []

    group_file = _elem_group_file("group-file-id", "notes.txt", 4096)
    assert layer._parse_elements(pb_message(2, group_file)) == [
        {
            "type": "file",
            "data": {
                "file_id": "group-file-id",
                "file_name": "notes.txt",
                "file_size": 4096,
                "element_id": "sig:0",
            },
        }
    ]

    trans_file = _elem_trans_group_file(
        "trans-file-id", "voice.dat", 8192, md5_bytes
    )
    assert layer._parse_elements(pb_message(2, trans_file)) == [
        {
            "type": "file",
            "data": {
                "file_id": "trans-file-id",
                "file_name": "voice.dat",
                "file_size": 8192,
                "md5": md5_hex,
                "element_id": "sig:0",
            },
        }
    ]


def test_inbound_json_xml_and_forward_cards() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)

    json_card = '{"app":"com.tencent.qun.invite","meta":{"news":{"title":"invite"}}}'
    assert layer._parse_elements(
        pb_message(2, _elem_light_app(json_card.encode("utf-8")))
    ) == [{"type": "json", "data": {"data": json_card}}]
    assert layer._parse_elements(
        pb_message(2, _elem_text("[card fallback]"))
        + pb_message(2, _elem_light_app(json_card.encode("utf-8")))
    ) == [{"type": "json", "data": {"data": json_card}}]

    xml_card = '<msg serviceID="1" brief="[分享]"><item layout="0"/></msg>'
    assert layer._parse_elements(
        pb_message(2, _elem_rich_msg(xml_card.encode("utf-8")))
    ) == [{"type": "xml", "data": {"data": xml_card}}]

    json_forward = (
        '{"app":"com.tencent.multimsg","meta":{"detail":'
        '{"resid":"res-json","summary":"Chat history"}}}'
    )
    assert layer._parse_elements(
        pb_message(2, _elem_light_app(json_forward.encode("utf-8")))
    ) == [
        {
            "type": "forward",
            "data": {
                "res_id": "res-json",
                "summary": "Chat history",
                "content": [],
                "data": json_forward,
            },
        }
    ]

    xml_forward = (
        '<msg serviceID="35" action="viewMultiMsg" m_resid="res-xml" '
        'm_fileName="MultiMsg_11111111-2222-3333-4444-555555555555"/>'
    )
    assert layer._parse_elements(
        pb_message(2, _elem_rich_msg(xml_forward.encode("utf-8")))
    ) == [
        {
            "type": "forward",
            "data": {
                "res_id": "res-xml",
                "summary": "",
                "content": [],
                "xml": xml_forward,
                "file_name": "MultiMsg_11111111-2222-3333-4444-555555555555",
            },
        }
    ]

    raw_forward = '<msg serviceID="35" m_resid="res-raw"/>'
    assert layer._parse_elements(
        pb_message(2, _elem_rich_msg(raw_forward.encode("utf-8"), service_id=35))
    ) == [
        {
            "type": "forward",
            "data": {
                "res_id": "res-raw",
                "summary": "",
                "content": [],
                "xml": raw_forward,
            },
        }
    ]

    filename_forward = (
        '<msg serviceID="35" action="viewMultiMsg" '
        'm_fileName="MultiMsg_aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"/>'
    )
    assert layer._parse_elements(
        pb_message(2, _elem_rich_msg(filename_forward.encode("utf-8")))
    ) == [
        {
            "type": "forward",
            "data": {
                "res_id": "MultiMsg_aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "summary": "",
                "content": [],
                "xml": filename_forward,
                "file_name": "MultiMsg_aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            },
        }
    ]

    compressed = b"\x01" + zlib.compress(json_card.encode("utf-8"))
    assert layer._parse_elements(
        pb_message(2, _elem_light_app(compressed))
    ) == [{"type": "json", "data": {"data": json_card}}]


async def test_file_only_push_survives_without_rich_text_elements(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            md5_bytes = bytes(range(16))
            md5_hex = md5_bytes.hex()
            msg_file = _not_online_file(
                file_uuid="uuid-msg-content",
                file_name="archive.zip",
                file_size=5120,
                md5_bytes=md5_bytes,
                file_hash="msg-10m-hash",
            )
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    to_uid=server.credentials.uid,
                    msg_uid=444444444444,
                    seq=40,
                    elements=[],
                    msg_content=pb_bytes(1, msg_file),
                ),
            )
            envelope = await _wait_envelope(events, "message.private")
            assert envelope["payload"]["elements"] == [
                {
                    "type": "file",
                    "data": {
                        "file_id": "uuid-msg-content",
                        "file_name": "archive.zip",
                        "file_size": 5120,
                            "md5": md5_hex,
                            "file_10m_md5": "msg-10m-hash",
                            "element_id": "sig:0",
                    },
                }
            ]

            rich_file = _not_online_file(
                file_uuid="uuid-rich-text",
                file_name="report.pdf",
                file_size=2048,
                md5_bytes=md5_bytes,
            )
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20002,
                    from_uid="u_carol",
                    to_uin=server.uin,
                    to_uid=server.credentials.uid,
                    msg_uid=444444444445,
                    seq=41,
                    elements=[],
                    rich_text_extra=pb_bytes(3, rich_file),
                ),
            )
            envelope = await _wait_envelope(
                events, "message.private", count=2
            )
            assert envelope["payload"]["elements"] == [
                {
                    "type": "file",
                    "data": {
                        "file_id": "uuid-rich-text",
                        "file_name": "report.pdf",
                            "file_size": 2048,
                            "md5": md5_hex,
                            "element_id": "sig:0",
                        },
                }
            ]
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_private_and_group_voice_use_the_signature_media_layer(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=555555555560,
                    seq=46,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")

            captured: dict[str, Any] = {}

            async def fake_upload(client, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    msg_info=b"record-msg-info",
                    compat_qmsg=pb_message(4, b"legacy-ptt"),
                    file_uuid="record-file-uuid",
                    file_name="abc.amr",
                    file_size=1234,
                    md5_hex="0123456789abcdef0123456789abcdef",
                    duration=2,
                )

            engine.messages.media.upload_record = fake_upload
            before = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "private", "id": 20001},
                    "elements": [
                        {
                            "type": "record",
                            "data": {"file_id": "base64://AAEC"},
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 1
            common = pb_fields(pb_first(elems[0], 53).as_bytes())
            assert _pb_varint(common, 1) == 48
            assert pb_first(common, 2).as_bytes() == b"record-msg-info"
            assert _pb_varint(common, 3) == 12
            assert pb_first(rich, 4).as_bytes() == b"legacy-ptt"
            assert captured["target_uid"] == "u_bob"
            assert captured["group_uin"] is None
            assert captured["is_group"] is False
            assert captured["uin"] == server.uin
            assert captured["sign"] is False
            assert captured["http_sign"] is False

            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["elements"] == [
                {
                    "type": "record",
                    "data": {
                        "file_id": "record-file-uuid",
                        "duration": 2,
                        "file_name": "abc.amr",
                        "file_size": 1234,
                        "md5": "0123456789abcdef0123456789abcdef",
                    },
                }
            ]

            captured.clear()
            before = len(server.requests)
            group_id = 987654321
            await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": group_id},
                    "elements": [
                        {
                            "type": "record",
                            "data": {"file_id": "base64://AAEC"},
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            common = pb_fields(pb_first(elems[0], 53).as_bytes())
            assert _pb_varint(common, 1) == 48
            assert pb_first(common, 2).as_bytes() == b"record-msg-info"
            assert _pb_varint(common, 3) == 22
            assert 4 not in rich
            assert captured["is_group"] is True
            assert captured["group_uin"] == group_id
            assert captured["target_uid"] == ""
            assert captured["sign"] is False
            assert result["message_id"] in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_market_face_builds_the_wire_market_element(
    tmp_path: Path,
) -> None:
    face_id = "68e61e0ad5c5eef223eb31ae5e1ed020"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            before = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": 123456789},
                    "elements": [
                        {
                            "type": "mface",
                            "data": {
                                "emoji_id": face_id,
                                "emoji_package_id": 239344,
                                "key": "k1",
                                "summary": "[委屈]",
                            },
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 1
            market = pb_fields(pb_first(elems[0], 6).as_bytes())
            assert pb_first(market, 1).as_text() == "[委屈]"
            assert pb_first(market, 2).as_int() == 6
            assert pb_first(market, 3).as_int() == 1
            assert pb_first(market, 4).as_bytes() == bytes.fromhex(face_id)
            assert pb_first(market, 5).as_int() == 239344
            assert pb_first(market, 6).as_int() == 3
            assert pb_first(market, 7).as_text() == "k1"
            assert pb_first(market, 9).as_int() == 0
            assert pb_first(market, 10).as_int() == 200
            assert pb_first(market, 11).as_int() == 200
            reserve = pb_fields(pb_first(market, 13).as_bytes())
            assert pb_first(reserve, 2).as_int() == 0
            assert pb_first(reserve, 5).as_bytes() == b""
            assert pb_first(reserve, 6).as_int() == 0
            assert pb_first(reserve, 7).as_int() == 0
            assert pb_first(reserve, 8).as_int() == 1
            assert pb_first(reserve, 10).as_int() == 0
            previews = [
                (
                    pb_first(pb_fields(item.as_bytes()), 1).as_int(),
                    pb_first(pb_fields(item.as_bytes()), 2).as_int(),
                )
                for item in reserve.get(1, [])
            ]
            originals = [
                (
                    pb_first(pb_fields(item.as_bytes()), 1).as_int(),
                    pb_first(pb_fields(item.as_bytes()), 2).as_int(),
                )
                for item in reserve.get(9, [])
            ]
            assert previews == [(300, 300), (200, 200)]
            assert originals == [(300, 300), (200, 200)]

            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["elements"] == [
                {
                    "type": "mface",
                    "data": {
                        "emoji_id": face_id,
                        "emoji_package_id": 239344,
                        "key": "k1",
                        "summary": "[委屈]",
                    },
                }
            ]
            assert result["message_id"] in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_upload_private_file_builds_trans0x211_and_emits_a_file(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=555555555561,
                    seq=47,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")

            captured: dict[str, Any] = {}

            async def fake_upload(client, **kwargs):
                captured.update(kwargs)
                return {
                    "file_id": "private-file-1",
                    "file_hash": "file-addon-1",
                    "file_name": "report.bin",
                    "file_size": 12345,
                    "md5": bytes.fromhex("11" * 16),
                    "sha1": bytes.fromhex("22" * 20),
                    "head_md5": bytes.fromhex("33" * 16),
                    "tri_sha1": bytes.fromhex("44" * 20),
                    "fast_upload": False,
                }

            engine.messages.private_files.upload_private_file = fake_upload
            before = len(server.requests)
            result = await engine.send(
                "upload_private_file",
                {
                    "user_id": 20001,
                    "file_path": "base64://AAEC",
                    "name": "report.bin",
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            routing = pb_fields(pb_first(fields, 1).as_bytes())
            trans = pb_fields(pb_first(routing, 15).as_bytes())
            assert _pb_varint(trans, 1) == 20001
            assert _pb_varint(trans, 2) == 4
            assert pb_first(trans, 8).as_text() == "u_bob"
            content_head = pb_fields(pb_first(fields, 2).as_bytes())
            assert _pb_varint(content_head, 1) == 1
            body = pb_fields(pb_first(fields, 3).as_bytes())
            file_extra = pb_fields(pb_first(body, 2).as_bytes())
            file = pb_fields(pb_first(file_extra, 1).as_bytes())
            assert _pb_varint(file, 1) == 0
            assert pb_first(file, 3).as_text() == "private-file-1"
            assert pb_first(file, 4).as_bytes() == bytes.fromhex("11" * 16)
            assert pb_first(file, 5).as_text() == "report.bin"
            assert _pb_varint(file, 6) == 12345
            assert _pb_varint(file, 9) == 1
            assert _pb_varint(file, 50) == 0
            assert _pb_varint(file, 55) > 0
            assert pb_first(file, 57).as_text() == "file-addon-1"
            assert captured["sender_uin"] == server.uin
            assert captured["sender_uid"] == server.credentials.uid
            assert captured["receiver_uid"] == "u_bob"
            assert captured["file_path"] == "base64://AAEC"
            assert captured["file_name"] == "report.bin"
            assert captured["sign_upload"] is False
            assert captured["sign_http"] is False

            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["elements"] == [
                {
                    "type": "file",
                    "data": {
                        "file_id": "private-file-1",
                        "file_name": "report.bin",
                        "file_size": 12345,
                        "md5": "11" * 16,
                        "file_10m_md5": "file-addon-1",
                    },
                }
            ]
            cached = engine.messages.get(result["message_id"])
            assert cached is not None
            assert cached.elements == sent["payload"]["elements"]
            assert result["file_id"] == "private-file-1"
            assert result["file_id_pending"] is False
            assert result["ok"] is True
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_json_and_xml_cards_builds_deflated_wire_elements(
    tmp_path: Path,
) -> None:
    json_card = '{"app":"com.example.demo","meta":{"detail_1":{"title":"Demo"}}}'
    xml_card = (
        '<msg serviceID="35" templateID="1" action="viewMultiMsg">'
        "<item><title>Demo</title></item></msg>"
    )
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            before = len(server.requests)
            result = await engine.send(
                "message.send",
                {
                    "chat": {"type": "group", "id": 123456789},
                    "elements": [
                        {"type": "json", "data": {"data": json_card}},
                        {
                            "type": "xml",
                            "data": {"data": xml_card, "service_id": 35},
                        },
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            assert len(elems) == 2
            light = pb_fields(pb_first(elems[0], 51).as_bytes())
            payload = pb_first(light, 1).as_bytes()
            assert payload[0] == 1
            assert zlib.decompress(payload[1:]).decode("utf-8") == json_card
            rich_msg = pb_fields(pb_first(elems[1], 12).as_bytes())
            payload = pb_first(rich_msg, 1).as_bytes()
            assert payload[0] == 1
            assert zlib.decompress(payload[1:]).decode("utf-8") == xml_card
            assert _pb_varint(rich_msg, 2) == 35
            sent = await _wait_envelope(events, "message.sent")
            assert sent["payload"]["elements"] == [
                {"type": "json", "data": {"data": json_card}},
                {"type": "xml", "data": {"data": xml_card}},
            ]
            assert result["message_id"] in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


def _forward_nodes(request: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    fields = pb_fields(request["payload"])
    info = pb_fields(pb_first(fields, 2).as_bytes())
    payload = pb_first(info, 4).as_bytes()
    result = pb_fields(gzip.decompress(payload))
    action = pb_fields(pb_first(result, 2).as_bytes())
    assert pb_first(action, 1).as_text() == "MultiMsg"
    action_data = pb_fields(pb_first(action, 2).as_bytes())
    nodes = [pb_fields(item.as_bytes()) for item in action_data.get(1, [])]
    return info, nodes


def _node_elems(node: dict[str, Any]) -> list[dict[str, Any]]:
    body = pb_fields(pb_first(node, 3).as_bytes())
    rich = pb_fields(pb_first(body, 1).as_bytes())
    return [pb_fields(item.as_bytes()) for item in rich.get(2, [])]


async def test_send_group_forward_uploads_nodes_then_posts_preview_card(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            before = len(server.requests)
            result = await engine.send(
                "send_group_forward_msg",
                {
                    "group_id": 123456789,
                    "messages": [
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20001,
                                "name": "Alice",
                                "content": [
                                    {"type": "text", "data": {"text": "hello"}}
                                ],
                            },
                        },
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20002,
                                "nickname": "Bob",
                                "content": [
                                    {"type": "face", "data": {"id": 14}}
                                ],
                            },
                        },
                    ],
                },
            )
            sent_requests = [
                item
                for item in server.requests[before:]
                if item["command"]
                in (
                    "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg",
                    "MessageSvc.PbSendMsg",
                )
            ]
            assert [item["command"] for item in sent_requests] == [
                "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg",
                "MessageSvc.PbSendMsg",
            ]
            info, nodes = _forward_nodes(sent_requests[0])
            assert _pb_varint(info, 1) == 3
            peer = pb_fields(pb_first(info, 2).as_bytes())
            assert pb_first(peer, 2).as_text() == "123456789"
            assert _pb_varint(info, 3) == 123456789
            attr = pb_fields(pb_first(pb_fields(sent_requests[0]["payload"]), 15).as_bytes())
            assert [_pb_varint(attr, index) for index in (1, 2, 3, 4)] == [4, 1, 7, 0]
            assert len(nodes) == 2
            routing = pb_fields(pb_first(nodes[0], 1).as_bytes())
            group = pb_fields(pb_first(routing, 8).as_bytes())
            assert pb_first(routing, 1).as_int() == 20001
            assert _pb_varint(group, 1) == 123456789
            assert pb_first(group, 2) is None
            assert pb_first(group, 4).as_text() == "Alice"
            content = pb_fields(pb_first(nodes[0], 2).as_bytes())
            assert _pb_varint(content, 1) == 82
            elems = _node_elems(nodes[0])
            text_fields = pb_fields(pb_first(elems[0], 1).as_bytes())
            assert pb_first(text_fields, 1).as_text() == "hello"
            elems = _node_elems(nodes[1])
            face = pb_fields(pb_first(elems[0], 2).as_bytes())
            assert pb_first(face, 1).as_int() == 14

            final = sent_requests[1]
            final_fields = pb_fields(final["payload"])
            body = pb_fields(pb_first(final_fields, 3).as_bytes())
            card = pb_fields(pb_first(body, 1).as_bytes())
            card_elems = [pb_fields(item.as_bytes()) for item in card.get(2, [])]
            rich = pb_fields(pb_first(card_elems[0], 12).as_bytes())
            assert _pb_varint(rich, 2) == 35
            xml = zlib.decompress(pb_first(rich, 1).as_bytes()[1:]).decode("utf-8")
            assert 'm_resid="fake-forward-res-id"' in xml
            parsed = engine.messages._parse_elements(pb_first(body, 1).as_bytes())
            assert parsed[0]["type"] == "forward"
            assert parsed[0]["data"]["res_id"] == "fake-forward-res-id"
            sent_event = await _wait_envelope(events, "message.sent")
            assert sent_event["payload"]["elements"][0]["type"] == "forward"
            assert sent_event["payload"]["elements"][0]["data"]["res_id"] == "fake-forward-res-id"
            assert result["res_id"] == "fake-forward-res-id"
            assert result["forward_id"] == "fake-forward-res-id"
            assert result["message_id"] > 0
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_send_private_forward_uses_target_uid_in_long_msg_peer(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=555555555562,
                    seq=48,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")
            before = len(server.requests)
            result = await engine.send(
                "send_private_forward_msg",
                {
                    "user_id": 20001,
                    "messages": [
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20002,
                                "name": "Bob",
                                "content": [
                                    {"type": "text", "data": {"text": "private"}}
                                ],
                            },
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"]
                == "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg"
            )
            info, nodes = _forward_nodes(request)
            assert _pb_varint(info, 1) == 1
            peer = pb_fields(pb_first(info, 2).as_bytes())
            assert pb_first(peer, 2).as_text() == "u_bob"
            assert 3 not in info
            routing = pb_fields(pb_first(nodes[0], 1).as_bytes())
            assert pb_first(routing, 1).as_int() == 20002
            assert pb_first(routing, 6).as_text() == server.credentials.uid
            c2c = pb_fields(pb_first(routing, 7).as_bytes())
            assert pb_first(c2c, 6).as_text() == "Bob"
            content = pb_fields(pb_first(nodes[0], 2).as_bytes())
            assert _pb_varint(content, 1) == 9
            assert _pb_varint(content, 2) == 4
            sent_event = await _wait_envelope(events, "message.sent")
            assert sent_event["payload"]["elements"][0]["data"]["res_id"] == "fake-forward-res-id"
            assert result["res_id"] == "fake-forward-res-id"
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_forward_preview_title_uses_the_source_chat_name(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            await server.push(
                MSG_PUSH_COMMAND,
                private_push(
                    from_uin=20001,
                    from_uid="u_bob",
                    to_uin=server.uin,
                    name="Bob",
                    msg_uid=555555555563,
                    seq=49,
                    elements=[_elem_text("seed")],
                ),
            )
            await _wait_envelope(events, "message.private")
            before = len(server.requests)
            await engine.send(
                "send_private_forward_msg",
                {
                    "user_id": 20001,
                    # Same shape as the gotmsginfo plugin: a chat object, not
                    # a pre-rendered title string.
                    "source": {"type": "private", "id": server.uin},
                    "messages": [
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20002,
                                "name": "Bob",
                                "content": [
                                    {"type": "text", "data": {"text": "title test"}}
                                ],
                            },
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            item = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(entry.as_bytes()) for entry in item.get(2, [])]
            rich = pb_fields(pb_first(elems[0], 12).as_bytes())
            xml = zlib.decompress(pb_first(rich, 1).as_bytes()[1:]).decode("utf-8")
            assert ">Fake Nickname的聊天记录</title>" in xml
            assert 'name="Fake Nickname的聊天记录"' in xml
            assert "{'type': 'private'" not in xml
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_upload_forward_only_does_not_send_a_chat_message(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, _events = await _start_online(server, tmp_path)
        try:
            before = len(server.requests)
            result = await engine.send(
                "upload_forward_msg",
                {
                    "group_id": 123456789,
                    "messages": [
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20001,
                                "name": "Alice",
                                "content": [
                                    {"type": "text", "data": {"text": "only upload"}}
                                ],
                            },
                        }
                    ],
                },
            )
            commands = [
                item["command"]
                for item in server.requests[before:]
                if item["command"]
                in (
                    "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg",
                    "MessageSvc.PbSendMsg",
                )
            ]
            assert commands == [
                "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg"
            ]
            assert result == {
                "message_id": 0,
                "res_id": "fake-forward-res-id",
                "forward_id": "fake-forward-res-id",
            }
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_group_forward_node_uploads_image_into_the_forward_body(
    tmp_path: Path,
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, _events = await _start_online(server, tmp_path)
        try:
            captured: dict[str, Any] = {}

            async def fake_upload(client, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    msg_info=b"forward-image-msg-info",
                    compat_qmsg=b"",
                    file_uuid="forward-image-uuid",
                    file_name="forward.jpg",
                    file_size=123,
                    md5_hex="0123456789abcdef0123456789abcdef",
                    width=640,
                    height=480,
                    url="https://example.invalid/forward-image",
                    sub_type=0,
                    summary="",
                )

            engine.messages.media.upload_image = fake_upload
            before = len(server.requests)
            await engine.send(
                "send_group_forward_msg",
                {
                    "group_id": 123456789,
                    "messages": [
                        {
                            "type": "node",
                            "data": {
                                "user_id": 20001,
                                "name": "Alice",
                                "content": [
                                    {
                                        "type": "image",
                                        "data": {
                                            "file_id": "base64://AAEC",
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"]
                == "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg"
            )
            _info, nodes = _forward_nodes(request)
            elems = _node_elems(nodes[0])
            common = next(
                pb_fields(pb_first(elem, 53).as_bytes())
                for elem in elems
                if pb_first(elem, 53) is not None
            )
            assert _pb_varint(common, 1) == 48
            assert pb_first(common, 2).as_bytes() == b"forward-image-msg-info"
            assert _pb_varint(common, 3) == 20
            assert captured["is_group"] is True
            assert captured["group_uin"] == 123456789
            assert captured["target_uid"] == ""
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


@pytest.mark.parametrize("is_group", [True, False])
async def test_send_video_builds_modern_common_elem(
    tmp_path: Path, is_group: bool
) -> None:
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine, events = await _start_online(server, tmp_path)
        try:
            if not is_group:
                await server.push(
                    MSG_PUSH_COMMAND,
                    private_push(
                        from_uin=20001,
                        from_uid="u_bob",
                        to_uin=server.uin,
                        name="Bob",
                        msg_uid=555555555563,
                        seq=49,
                        elements=[_elem_text("seed")],
                    ),
                )
                await _wait_envelope(events, "message.private")
            captured: dict[str, Any] = {}

            async def fake_upload(client, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    msg_info=b"video-msg-info",
                    compat_qmsg=b"legacy-video-compat",
                    file_uuid="video-file-uuid",
                    file_name="clip.mp4",
                    file_size=123456,
                    md5_hex="11" * 16,
                    sha1_hex="22" * 20,
                    width=1280,
                    height=720,
                    duration=8,
                )

            engine.messages.media.upload_video = fake_upload
            before = len(server.requests)
            chat = (
                {"type": "group", "id": 123456789}
                if is_group
                else {"type": "private", "id": 20001}
            )
            result = await engine.send(
                "message.send",
                {
                    "chat": chat,
                    "elements": [
                        {
                            "type": "video",
                            "data": {"file": "base64://AAEC"},
                        }
                    ],
                },
            )
            request = next(
                item
                for item in server.requests[before:]
                if item["command"] == "MessageSvc.PbSendMsg"
            )
            fields = pb_fields(request["payload"])
            body = pb_fields(pb_first(fields, 3).as_bytes())
            rich = pb_fields(pb_first(body, 1).as_bytes())
            elems = [pb_fields(item.as_bytes()) for item in rich.get(2, [])]
            common = pb_fields(pb_first(elems[0], 53).as_bytes())
            assert _pb_varint(common, 1) == 48
            assert pb_first(common, 2).as_bytes() == b"video-msg-info"
            assert _pb_varint(common, 3) == (21 if is_group else 11)
            assert pb_first(elems[0], 19) is None
            assert captured["is_group"] is is_group
            assert captured["sign"] is False
            assert captured["http_sign"] is False
            if is_group:
                assert captured["group_uin"] == 123456789
                assert captured["target_uid"] == ""
            else:
                assert captured["group_uin"] is None
                assert captured["target_uid"] == "u_bob"
            sent = await _wait_envelope(events, "message.sent")
            video = sent["payload"]["elements"][0]
            assert video["type"] == "video"
            assert video["data"]["file_id"] == "video-file-uuid"
            assert video["data"]["duration"] == 8
            assert video["data"]["width"] == 1280
            assert video["data"]["height"] == 720
            assert result["message_id"] in engine.message_ids
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


def test_video_upload_sign_policy_follows_scene_and_platform() -> None:
    linux = MessageLayer(
        AppProfile.for_platform("linux"), lambda event: None
    )
    windows = MessageLayer(
        AppProfile.for_platform("windows"), lambda event: None
    )
    client = SimpleNamespace(sign_mode="auto")
    assert linux._video_upload_needs_signature(client, is_group=True) is False
    assert linux._video_upload_needs_signature(client, is_group=False) is False
    assert windows._video_upload_needs_signature(client, is_group=True) is False
    assert windows._video_upload_needs_signature(client, is_group=False) is True
    required = SimpleNamespace(sign_mode="required")
    assert windows._video_upload_needs_signature(required, is_group=True) is True
    off = SimpleNamespace(sign_mode="off")
    assert linux._video_upload_needs_signature(off, is_group=True) is False


def test_quoted_source_elements_filter_nested_reply_companions_and_reactions() -> None:
    outer = _elem_text("outer")
    nested = _elem_reply(9, 999000111, 123456, "u_alice")
    companion = _elem_mention("@Alice", 123456, "u_alice")
    space = _elem_text(" ")
    tail = _elem_text("tail")
    reaction = pb_message(53, pb_varint(1, 38) + pb_bytes(2, b"reaction"))
    assert _quoted_source_elements(
        [outer, nested, companion, space, tail, reaction], is_group=True
    ) == [outer, tail]
    assert _quoted_source_elements(
        [outer, nested, companion, space, tail], is_group=False
    ) == [outer, companion, space, tail]


async def test_self_echo_updates_local_send_fields_for_recall_by_local_id() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.uid_by_uin[20001] = "u_bob"
    local_id = (0x10000000 << 32) | 55
    local = CachedMessage(
        message_id=local_id,
        seq=20,
        time=1700000000,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=55,
        client_sequence=777,
        server_sequence=0,
    )
    layer.records[local_id] = local
    layer._remember_send(55, 777)
    echo = CachedMessage(
        message_id=888888,
        seq=30,
        time=1700000001,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=66,
        client_sequence=777,
        nt_sequence=777,
        server_sequence=30,
        native_msg_id=66,
        raw_elements=[b"echo-raw"],
    )
    assert layer._reconcile_echo(echo) is True
    assert local.message_id == local_id
    assert local.server_sequence == 30
    assert local.client_sequence == 777
    assert local.nt_sequence == 777
    assert local.random == 66
    assert local.time == 1700000001
    assert local.native_msg_id == 66
    assert local.raw_elements == [b"echo-raw"]
    assert not layer._pending_echoes

    class Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, bytes]] = []

        async def call(self, command, payload, **kwargs):
            self.calls.append((command, payload))
            return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client = Client()
    await layer.recall(client, {"message_id": local_id})
    command, payload = client.calls[0]
    assert command == C2C_RECALL_COMMAND
    info = pb_fields(pb_first(pb_fields(payload), 4).as_bytes())
    assert _pb_varint(info, 1) == 30
    assert _pb_varint(info, 2) == 66
    assert _pb_varint(info, 4) == 1700000001
    assert _pb_varint(info, 6) == 777


def test_self_echo_before_send_record_is_applied_when_record_is_created() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    local_id = (0x10000000 << 32) | 88
    layer._remember_send(88, 9999)
    echo = CachedMessage(
        message_id=424242,
        seq=40,
        time=1700000002,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=99,
        client_sequence=9999,
        nt_sequence=9999,
        server_sequence=40,
        native_msg_id=99,
    )
    assert layer._reconcile_echo(echo) is True
    assert local_id in layer._pending_echoes
    assert local_id not in layer.records
    local = CachedMessage(
        message_id=local_id,
        seq=21,
        time=1700000000,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=88,
        client_sequence=9999,
        server_sequence=0,
    )
    layer.records[local_id] = local
    layer._apply_pending_echo(local)
    assert local.server_sequence == 40
    assert local.client_sequence == 9999
    assert local.nt_sequence == 9999
    assert local.random == 99
    assert local.time == 1700000002
    assert local.native_msg_id == 99
    assert not layer._pending_echoes


def test_history_self_message_reuses_local_send_id() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    local_id = (0x10000000 << 32) | 55
    local = CachedMessage(
        message_id=local_id,
        seq=20,
        time=1700000000,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=55,
        client_sequence=777,
        server_sequence=30,
    )
    layer.records[local_id] = local
    history_self = CachedMessage(
        message_id=888888,
        seq=30,
        time=1700000001,
        chat_type="private",
        chat_id=20001,
        sender_uin=999,
        sender_uid="u_self",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "self"}}],
        account="999",
        self_sent=True,
        random=66,
        client_sequence=777,
        nt_sequence=777,
        server_sequence=30,
    )
    incoming = CachedMessage(
        message_id=999999,
        seq=31,
        time=1700000002,
        chat_type="private",
        chat_id=20001,
        sender_uin=20001,
        sender_uid="u_bob",
        sender_nickname="",
        sender_card="",
        sender_role="member",
        elements=[{"type": "text", "data": {"text": "hello"}}],
        account="999",
        client_sequence=778,
        server_sequence=31,
    )
    layer.remember_history([history_self, incoming])
    assert history_self.message_id == local_id
    assert layer.get(local_id) is not None
    assert layer.get(888888) is None
    assert layer.get(999999) is not None
