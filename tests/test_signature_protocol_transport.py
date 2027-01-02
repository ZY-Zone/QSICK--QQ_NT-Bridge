"""Signature transport SSO frame/matching tests."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from types import SimpleNamespace

import pytest

from qsick.config import ConfigError
from qsick.signature.config import SignatureAdvanced, SignatureConfig
from qsick.signature.protocol.clock import ProtocolClock
from qsick.signature.protocol.engine import EngineConfig
from qsick.signature.protocol.sso import AppProfile
from qsick.signature.protocol.transport import (
    MSF_HANDSHAKE_FRAME,
    MSF_HANDSHAKE_REPLY_LENGTH,
    MSF_HANDSHAKE_REPLY_PREFIX,
    QqSsoClient,
    QqTransport,
)

MSF_REPLY_FRAME = (
    MSF_HANDSHAKE_REPLY_LENGTH.to_bytes(4, "big")
    + MSF_HANDSHAKE_REPLY_PREFIX
    + b"\x70\x15\x2f\xd4"
)


def test_unmatched_push_sequences_are_deduplicated() -> None:
    transport = QqTransport()
    response = SimpleNamespace(sequence=41, command="trpc.push", response=b"")
    transport._enqueue_push(response)
    transport._enqueue_push(response)
    assert transport.events.qsize() == 1
    assert transport.events.get_nowait().sequence == 41


def test_push_sequence_cache_is_bounded() -> None:
    transport = QqTransport()
    for sequence in range(2048):
        assert transport._is_duplicate_push(sequence) is False
    assert transport._is_duplicate_push(0) is True
    assert transport._is_duplicate_push(2048) is False
    assert transport._is_duplicate_push(0) is False
    assert transport._is_duplicate_push(2048) is True


async def _read_frame(reader: asyncio.StreamReader) -> bytes:
    header = await reader.readexactly(4)
    length = int.from_bytes(header, "big")
    return header + await reader.readexactly(length - 4)


@pytest.mark.asyncio
async def test_msf_handshake_then_transport_connected() -> None:
    seen: list[bytes] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            seen.append(await _read_frame(reader))
            writer.write(MSF_REPLY_FRAME)
            await writer.drain()
            await reader.read(1)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    transport = QqTransport(
        "127.0.0.1",
        port,
        ports=(port,),
        msf_handshake=True,
        msf_handshake_timeout=1.0,
    )
    try:
        await transport.connect()
        assert transport.connected
        assert transport.connect_mode == "msf"
        assert transport.endpoint == f"127.0.0.1:{port}"
        assert transport.fallback_reason == ""
        assert transport.msf_successes == 1
        assert seen == [MSF_HANDSHAKE_FRAME]
    finally:
        await transport.close("test complete")
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_invalid_msf_reply_falls_back_to_direct_sso() -> None:
    connections = 0

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        try:
            try:
                frame = await _read_frame(reader)
            except (asyncio.IncompleteReadError, ConnectionError):
                return
            if frame == MSF_HANDSHAKE_FRAME:
                writer.write(
                    MSF_HANDSHAKE_REPLY_LENGTH.to_bytes(4, "big") + b"X" * 21
                )
                await writer.drain()
            # The fallback connection sends no pre-login bytes before the test
            # closes it; simply wait for peer EOF.
            await reader.read(1)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    transport = QqTransport(
        "127.0.0.1",
        port,
        ports=(port,),
        msf_handshake=True,
        msf_handshake_timeout=1.0,
    )
    try:
        await transport.connect()
        assert transport.connected
        assert transport.connect_mode == "direct-fallback"
        assert "MSF preamble" in transport.fallback_reason
        assert transport.connect_attempts == 2
        assert transport.msf_attempts == 1
        assert transport.msf_fallbacks == 1
        assert connections == 2
    finally:
        await transport.close("test complete")
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_qr_fetch_uses_calibrated_protocol_clock() -> None:
    timestamps: list[int | None] = []

    class _Codec:
        def build_trans_emp_fetch(
            self,
            guid: bytes,
            device_name: str,
            *,
            unusual_sig: bytes | None = None,
            timestamp: int | None = None,
        ) -> bytes:
            timestamps.append(timestamp)
            raise RuntimeError("captured")

    clock = ProtocolClock(wall_time=lambda: 1000.0)
    clock.apply_ntp_offset_ms(5000.0)
    client = QqSsoClient(
        AppProfile.for_platform("linux"),
        codec=_Codec(),
        clock=clock,
    )
    with pytest.raises(RuntimeError, match="captured"):
        await client.fetch_qr()
    assert timestamps == [1005]


@pytest.mark.asyncio
async def test_a1_refresh_uses_calibrated_protocol_clock(monkeypatch) -> None:
    import qsick.signature.protocol.transport as transport_module

    timestamps: list[int | None] = []

    def fake_build_key_exchange(uin, guid, *, timestamp=None):
        timestamps.append(timestamp)
        raise RuntimeError("captured")

    monkeypatch.setattr(
        transport_module, "build_key_exchange_request", fake_build_key_exchange
    )
    clock = ProtocolClock(wall_time=lambda: 1000.0)
    clock.apply_ntp_offset_ms(5000.0)
    client = QqSsoClient(
        AppProfile.for_platform("linux"),
        uin=123456789,
        guid=bytes(range(16)),
        device_name="QSICK-TEST",
        clock=clock,
    )
    with pytest.raises(RuntimeError, match="captured"):
        await client.refresh_a1(b"fake-a1")
    assert timestamps == [1005]


@pytest.mark.asyncio
async def test_msf_timeout_falls_back_to_direct_sso() -> None:
    connections = 0
    release = asyncio.Event()

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        try:
            await release.wait()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    transport = QqTransport(
        "127.0.0.1",
        port,
        ports=(port,),
        msf_handshake=True,
        msf_handshake_timeout=0.1,
    )
    try:
        await transport.connect()
        assert transport.connect_mode == "direct-fallback"
        assert "timed out" in transport.fallback_reason
        assert transport.msf_fallbacks == 1
        assert connections == 2
    finally:
        await transport.close("test complete")
        release.set()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_connect_falls_back_to_next_port_candidate() -> None:
    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            frame = await _read_frame(reader)
            assert frame == MSF_HANDSHAKE_FRAME
            writer.write(MSF_REPLY_FRAME)
            await writer.drain()
            await reader.read(1)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    transport = QqTransport(
        "127.0.0.1",
        dead_port,
        ports=(dead_port, port),
        msf_handshake=True,
        msf_handshake_timeout=1.0,
        connect_timeout=0.5,
    )
    try:
        await transport.connect()
        assert transport.connect_mode == "msf"
        assert transport.endpoint == f"127.0.0.1:{port}"
        assert transport.connect_attempts == 2
    finally:
        await transport.close("test complete")
        server.close()
        await server.wait_closed()


def test_msf_and_ui_defaults_are_config_mapped() -> None:
    defaults = EngineConfig().normalized()
    assert defaults.ports == (8080, 80)
    assert defaults.msf_handshake is True
    assert defaults.startup_heartbeat is True
    assert defaults.sign_policy == "whitelist"
    assert defaults.sign_ssoheartbeat is False
    assert defaults.heartbeat_interval == 360.0
    assert defaults.heartbeat_follow_server is True
    assert defaults.ui_beacon is True
    assert defaults.ui_beacon_interval == 600.0
    assert defaults.ui_rdt is False
    assert defaults.ui_ntp is True
    assert defaults.ui_emoji is False
    assert defaults.ui_rdt_host.endswith(".rdt.tfogc.com")
    signature_defaults = SignatureConfig(
        platform="linux",
        protocol="lagrange_v2",
        authorizekey="0123456789",
    ).normalized()
    assert signature_defaults.advanced.ui_beacon is True
    assert signature_defaults.advanced.sign_policy == "whitelist"
    assert signature_defaults.advanced.sign_ssoheartbeat is False
    assert signature_defaults.advanced.ssoheartbeat_interval == 360.0
    assert signature_defaults.advanced.ssoheartbeat_follow_server is True
    assert signature_defaults.advanced.ui_beacon_interval == 600.0
    assert signature_defaults.advanced.ui_rdt is False
    assert signature_defaults.advanced.ui_rdt_host.endswith(".rdt.tfogc.com")
    assert signature_defaults.advanced.ui_ntp is True
    assert signature_defaults.advanced.ui_emoji is False
    # A deliberately overridden single port stays single (important for local
    # endpoints and tests); the official pair is the default only.
    assert EngineConfig(port=9123).normalized().ports == (9123,)

    signature = SignatureConfig(
        platform="linux",
        protocol="lagrange_v2",
        authorizekey="0123456789",
        advanced={
            "msf_handshake": False,
            "msf_handshake_timeout": 1.5,
            "msf_ports": "80, 8080, 80",
            "startup_heartbeat": False,
            "sign_policy": "maximum",
            "sign_ssoheartbeat": True,
            "ssoheartbeat_interval": 480,
            "ssoheartbeat_follow_server": False,
            "ui_beacon": True,
            "ui_beacon_host": "beacon.example.test",
            "ui_beacon_interval": 600,
            "ui_beacon_transports": "h2,h3",
            "ui_ntp": True,
            "ui_emoji": True,
            "ui_emoji_source": "D:/emoji",
            "ui_emoji_urls": "https://example.test/a.zip\nhttps://example.test/b.zip",
            "ui_emoji_min_bytes": 2048,
        },
    ).normalized()
    mapped = EngineConfig.from_source(signature)
    assert mapped.ports == (80, 8080)
    assert mapped.msf_handshake is False
    assert mapped.msf_handshake_timeout == 1.5
    assert mapped.startup_heartbeat is False
    assert mapped.sign_policy == "maximum"
    assert mapped.sign_ssoheartbeat is True
    assert mapped.heartbeat_interval == 480.0
    assert mapped.heartbeat_follow_server is False
    assert mapped.ui_beacon is True
    assert mapped.ui_beacon_host == "beacon.example.test"
    assert mapped.ui_beacon_interval == 600
    assert mapped.ui_ntp is True
    assert mapped.ui_emoji is True
    assert mapped.ui_emoji_urls == (
        "https://example.test/a.zip",
        "https://example.test/b.zip",
    )


def test_ui_rdt_requires_service_assigned_host() -> None:
    with pytest.raises(ConfigError, match="ui_rdt_host"):
        SignatureAdvanced(ui_rdt=True, ui_rdt_host="").validate()


def test_signing_advanced_defaults_validate_and_migrate_old_defaults() -> None:
    assert SignatureAdvanced().sign_policy == "whitelist"
    assert SignatureAdvanced().sign_ssoheartbeat is False
    assert SignatureAdvanced().ssoheartbeat_interval == 360.0
    assert SignatureAdvanced().ssoheartbeat_follow_server is True
    assert SignatureAdvanced().ui_beacon_interval == 600.0
    migrated = SignatureAdvanced.from_mapping(
        {
            "ui_beacon_appkey": "0WEB0C0CG154MK0F",
            "ui_beacon_interval": 300,
        }
    )
    assert migrated.ui_beacon_appkey == "0WEB04SGH543EALS"
    assert migrated.ui_beacon_interval == 600.0
    assert migrated.ssoheartbeat_interval == 360.0
    assert migrated.ssoheartbeat_follow_server is True
    intentional = SignatureAdvanced.from_mapping(
        {
            "ssoheartbeat_interval": 360,
            "ui_beacon_interval": 300,
        }
    )
    assert intentional.ui_beacon_interval == 300.0
    assert (
        EngineConfig(ui_beacon_appkey="0WEB0C0CG154MK0F")
        .normalized()
        .ui_beacon_appkey
        == "0WEB04SGH543EALS"
    )
    assert (
        EngineConfig.from_source(
            {"advanced": {"ui_beacon_interval": 300}}
        ).ui_beacon_interval
        == 600.0
    )
    assert (
        EngineConfig.from_source(
            {
                "advanced": {
                    "ssoheartbeat_interval": 360,
                    "ui_beacon_interval": 300,
                }
            }
        ).ui_beacon_interval
        == 300.0
    )
    with pytest.raises(ConfigError, match="sign_policy"):
        SignatureAdvanced.from_mapping({"sign_policy": "everything"})
    with pytest.raises(ValueError, match="sign policy"):
        EngineConfig(sign_policy="everything").normalized()


def test_all_new_advanced_fields_roundtrip_through_signature_config() -> None:
    original = SignatureConfig(
        platform="linux",
        protocol="lagrange_v2",
        authorizekey="0123456789",
        advanced={
            "msf_handshake": False,
            "msf_handshake_timeout": 2.5,
            "msf_ports": "8080,80",
            "startup_heartbeat": False,
            "sign_policy": "maximum",
            "sign_ssoheartbeat": True,
            "ssoheartbeat_interval": 480,
            "ssoheartbeat_follow_server": False,
            "ui_beacon": True,
            "ui_beacon_host": "beacon.example.test",
            "ui_beacon_interval": 450,
            "ui_beacon_transports": "h2,h3",
            "ui_beacon_path": "/custom/upload",
            "ui_beacon_appkey": "TESTKEY",
            "ui_rdt": True,
            "ui_rdt_host": "abc.rdt.example.test",
            "ui_rdt_keepalive": 45,
            "ui_ntp": True,
            "ui_ntp_server": "127.0.0.1",
            "ui_emoji": True,
            "ui_emoji_source": "D:/emoji\nD:/emoji2",
            "ui_emoji_urls": "https://example.test/a.zip",
            "ui_emoji_cache_dir": "D:/emoji-cache",
            "ui_emoji_min_bytes": 2048,
            "ui_network_timeout": 7.5,
        },
    ).normalized()
    restored = SignatureConfig.from_dict(original.to_dict())
    assert restored == original
    public = original.public_dict()
    assert public["advanced"]["ui_rdt_host"] == "abc.rdt.example.test"
    assert public["advanced"]["ui_emoji"] is True
    assert public["advanced"]["sign_policy"] == "maximum"
    assert public["advanced"]["sign_ssoheartbeat"] is True
    assert public["advanced"]["ssoheartbeat_interval"] == 480.0
    assert public["advanced"]["ssoheartbeat_follow_server"] is False
    assert "authorizekey" not in public
