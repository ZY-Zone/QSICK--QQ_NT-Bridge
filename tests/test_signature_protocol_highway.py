"""Highway upload ack/sequence/retry tests for the signature transport."""

from __future__ import annotations

import hashlib

import httpx
import pytest

from qsick.signature.protocol import rich_media
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_fields,
    pb_first,
    pb_message,
    pb_varint,
)
from qsick.signature.protocol.rich_media import (
    HIGHWAY_BLOCK_SIZE,
    HIGHWAY_QUERY_COMMAND,
    HighwayAck,
    HighwaySession,
    _build_highway_head,
    _parse_highway_response,
    _unpack_highway_frame,
    _upload_highway_blocks,
)


def _response(
    *,
    base_seq: int = 0,
    error: int = 0,
    allow_retry: int = 0,
    delay: int = 0,
    is_reset: int = 0,
    range_value: int = 0,
    seg_flag: int = 0,
    seg_ret: int = 0,
    cache_addr: int = 0,
    cache_port: int = 0,
    update_cache_ip: int = 0,
    body: bytes = b"",
) -> bytes:
    base = pb_varint(4, base_seq) if base_seq else b""
    seg = b""
    if seg_ret:
        seg += pb_varint(5, seg_ret)
    if seg_flag:
        seg += pb_varint(7, seg_flag)
    if cache_addr:
        seg += pb_varint(10, cache_addr)
    if update_cache_ip:
        seg += pb_varint(12, update_cache_ip)
    if cache_port:
        seg += pb_varint(13, cache_port)
    head = b""
    if base:
        head += pb_message(1, base)
    if seg:
        head += pb_message(2, seg)
    if error:
        head += pb_varint(3, error)
    if allow_retry:
        head += pb_varint(4, allow_retry)
    if range_value:
        head += pb_varint(9, range_value)
    if is_reset:
        head += pb_varint(10, is_reset)
    if delay:
        head += pb_varint(11, delay)
    return (
        b"\x28"
        + len(head).to_bytes(4, "big")
        + len(body).to_bytes(4, "big")
        + head
        + body
        + b"\x29"
    )


def _hole_body(begin: int, end: int) -> bytes:
    return pb_message(
        1,
        pb_varint(1, 0) + pb_message(2, pb_varint(1, begin) + pb_varint(2, end)),
    )


def _field_int(fields: dict, number: int) -> int:
    field = pb_first(fields, number)
    return field.as_int() if field is not None else 0


def _request_record(request: httpx.Request) -> dict:
    head, body = _unpack_highway_frame(request.content)
    fields = pb_fields(head)
    base = pb_fields(pb_first(fields, 1).as_bytes())
    seg = pb_fields(pb_first(fields, 2).as_bytes())
    return {
        "command": pb_first(base, 3).as_text(),
        "seq": _field_int(base, 4),
        "retry": _field_int(base, 5),
        "offset": _field_int(seg, 3),
        "length": _field_int(seg, 4),
        "cache_addr": _field_int(seg, 10),
        "cache_port": _field_int(seg, 13),
        "host": request.url.host,
        "body": body,
    }


async def _run_upload(
    handler,
    content: bytes,
    *,
    servers: list[tuple[str, int]] | None = None,
    read_offsets: list[int] | None = None,
) -> None:
    session = HighwaySession(
        sig_session=b"sig-session",
        session_key=b"session-key",
        servers=servers or [("127.0.0.1", 8080)],
    )

    async def read(offset: int, size: int) -> bytes:
        if read_offsets is not None:
            read_offsets.append(offset)
        return content[offset : offset + size]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        await _upload_highway_blocks(
            client,
            session=session,
            uin=10001,
            command_id=1003,
            file_size=len(content),
            file_md5=hashlib.md5(content).digest(),
            extend=b"extend",
            app_id=1600001615,
            label="test",
            read=read,
        )


def test_highway_head_encodes_sequence_retry_and_cache() -> None:
    head = _build_highway_head(
        uin=10001,
        command_id=1003,
        file_size=99,
        offset=0,
        chunk=b"",
        file_md5=b"file-md5",
        sig_session=b"sig",
        extend=b"extend",
        app_id=1600001615,
        seq=7,
        retry_times=2,
        command=HIGHWAY_QUERY_COMMAND,
        body_md5=b"",
        cache_addr=123,
        cache_port=456,
    )
    fields = pb_fields(head)
    base = pb_fields(pb_first(fields, 1).as_bytes())
    seg = pb_fields(pb_first(fields, 2).as_bytes())
    assert pb_first(base, 3).as_text() == "PicUp.QueryOffset"
    assert _field_int(base, 4) == 7
    assert _field_int(base, 5) == 2
    assert _field_int(base, 6) == 1600001615
    body_md5 = pb_first(seg, 8)
    assert body_md5 is not None and body_md5.as_bytes() == b""
    assert _field_int(seg, 10) == 123
    assert _field_int(seg, 13) == 456


def test_highway_response_ack_fields_are_decoded() -> None:
    ack = _parse_highway_response(
        _response(
            base_seq=42,
            error=3,
            allow_retry=1,
            delay=1500,
            is_reset=1,
            range_value=99,
            seg_flag=1,
            seg_ret=2,
            cache_addr=5,
            cache_port=6,
            update_cache_ip=1,
        ),
        label="test",
    )
    assert ack == HighwayAck(
        base_seq=42,
        error_code=3,
        allow_retry=1,
        delay_time=1500,
        is_reset=1,
        range=99,
        seg_flag=1,
        seg_ret_code=2,
        cache_addr=5,
        cache_port=6,
        update_cache_ip=1,
    )


@pytest.mark.asyncio
async def test_highway_upload_increments_sequence_for_each_block() -> None:
    content = b"a" * HIGHWAY_BLOCK_SIZE + b"b" * HIGHWAY_BLOCK_SIZE + b"tail"
    records: list[dict] = []
    read_offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        last = record["offset"] + record["length"] >= len(content)
        return httpx.Response(
            200,
            content=_response(
                base_seq=record["seq"], seg_flag=1 if last else 0
            ),
        )

    await _run_upload(handler, content, read_offsets=read_offsets)
    assert [record["seq"] for record in records] == [1, 2, 3]
    assert [record["offset"] for record in records] == [
        0, HIGHWAY_BLOCK_SIZE, 2 * HIGHWAY_BLOCK_SIZE,
    ]
    assert [len(record["body"]) for record in records] == [
        HIGHWAY_BLOCK_SIZE, HIGHWAY_BLOCK_SIZE, 4,
    ]
    assert all(record["command"] == "PicUp.DataUp" for record in records)
    assert all(record["retry"] == 0 for record in records)
    assert read_offsets == [0, HIGHWAY_BLOCK_SIZE, 2 * HIGHWAY_BLOCK_SIZE]


@pytest.mark.asyncio
async def test_highway_upload_retries_on_response_sequence_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"hello"
    records: list[dict] = []
    monkeypatch.setattr(
        rich_media, "_highway_retry_delay", lambda *args, **kwargs: 0.0
    )

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if len(records) == 1:
            return httpx.Response(
                200, content=_response(base_seq=record["seq"] + 1)
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert [record["seq"] for record in records] == [1, 2]
    assert [record["retry"] for record in records] == [0, 1]


@pytest.mark.asyncio
async def test_highway_upload_retries_allow_retry_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"hello"
    records: list[dict] = []
    monkeypatch.setattr(
        rich_media, "_highway_retry_delay", lambda *args, **kwargs: 0.0
    )

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if len(records) == 1:
            return httpx.Response(
                200, content=_response(error=7, allow_retry=1)
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert [record["seq"] for record in records] == [1, 2]


@pytest.mark.asyncio
async def test_highway_upload_fails_non_retryable_errors() -> None:
    records: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        records.append(_request_record(request))
        return httpx.Response(200, content=_response(error=7))

    with pytest.raises(MessageSendError) as error:
        await _run_upload(handler, b"hello")
    assert error.value.code == 7
    assert len(records) == 1


@pytest.mark.asyncio
async def test_highway_upload_restarts_from_zero_on_reset() -> None:
    content = b"hello"
    records: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if len(records) == 1:
            return httpx.Response(200, content=_response(is_reset=1))
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert [record["offset"] for record in records] == [0, 0]
    assert [record["seq"] for record in records] == [1, 2]


@pytest.mark.asyncio
async def test_highway_upload_uses_response_range_to_skip_blocks() -> None:
    content = b"a" * HIGHWAY_BLOCK_SIZE * 3
    records: list[dict] = []
    read_offsets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if record["offset"] == 0:
            return httpx.Response(
                200,
                content=_response(
                    base_seq=record["seq"],
                    range_value=2 * HIGHWAY_BLOCK_SIZE,
                ),
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content, read_offsets=read_offsets)
    assert [record["offset"] for record in records] == [
        0, 2 * HIGHWAY_BLOCK_SIZE,
    ]
    assert read_offsets == [0, 2 * HIGHWAY_BLOCK_SIZE]


@pytest.mark.asyncio
async def test_highway_upload_rotates_hosts_after_transport_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records: list[dict] = []
    monkeypatch.setattr(
        rich_media, "_highway_retry_delay", lambda *args, **kwargs: 0.0
    )

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if request.url.host == "127.0.0.1":
            return httpx.Response(500, content=b"")
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(
        handler,
        b"hello",
        servers=[("127.0.0.1", 8080), ("127.0.0.2", 8080)],
    )
    assert [record["host"] for record in records] == [
        "127.0.0.1", "127.0.0.2",
    ]
    assert [record["seq"] for record in records] == [1, 2]


@pytest.mark.asyncio
async def test_highway_upload_propagates_cache_fields_to_next_block() -> None:
    content = b"a" * HIGHWAY_BLOCK_SIZE + b"tail"
    records: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if record["offset"] == 0:
            return httpx.Response(
                200,
                content=_response(
                    base_seq=record["seq"],
                    cache_addr=111,
                    cache_port=222,
                    update_cache_ip=1,
                ),
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert records[0]["cache_addr"] == 0
    assert records[1]["cache_addr"] == 111
    assert records[1]["cache_port"] == 222


@pytest.mark.asyncio
async def test_highway_upload_queries_holes_and_reuploads_affected_block() -> None:
    content = b"a" * HIGHWAY_BLOCK_SIZE + b"b" * HIGHWAY_BLOCK_SIZE
    records: list[dict] = []
    holes = _hole_body(HIGHWAY_BLOCK_SIZE, 2 * HIGHWAY_BLOCK_SIZE)

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if record["command"] == "PicUp.QueryOffset":
            return httpx.Response(
                200,
                content=_response(
                    base_seq=record["seq"],
                    body=holes,
                ),
            )
        if record["seq"] in (1, 2):
            return httpx.Response(
                200, content=_response(base_seq=record["seq"])
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert [record["command"] for record in records] == [
        "PicUp.DataUp", "PicUp.DataUp", "PicUp.QueryOffset", "PicUp.DataUp",
    ]
    assert [record["offset"] for record in records] == [
        0, HIGHWAY_BLOCK_SIZE, 0, HIGHWAY_BLOCK_SIZE,
    ]
    assert [record["seq"] for record in records] == [1, 2, 3, 4]
    assert records[2]["body"] == b""


@pytest.mark.asyncio
async def test_highway_upload_query_restarts_data_pass_on_reset() -> None:
    content = b"a" * HIGHWAY_BLOCK_SIZE + b"b" * HIGHWAY_BLOCK_SIZE
    records: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        record = _request_record(request)
        records.append(record)
        if record["command"] == "PicUp.QueryOffset":
            return httpx.Response(
                200, content=_response(base_seq=record["seq"], is_reset=1)
            )
        if record["seq"] in (1, 2):
            return httpx.Response(
                200, content=_response(base_seq=record["seq"])
            )
        if record["seq"] == 4:
            return httpx.Response(
                200, content=_response(base_seq=record["seq"])
            )
        return httpx.Response(
            200,
            content=_response(base_seq=record["seq"], seg_flag=1),
        )

    await _run_upload(handler, content)
    assert [record["command"] for record in records] == [
        "PicUp.DataUp",
        "PicUp.DataUp",
        "PicUp.QueryOffset",
        "PicUp.DataUp",
        "PicUp.DataUp",
    ]
    assert [record["offset"] for record in records] == [
        0, HIGHWAY_BLOCK_SIZE, 0, 0, HIGHWAY_BLOCK_SIZE,
    ]
    assert [record["seq"] for record in records] == [1, 2, 3, 4, 5]
