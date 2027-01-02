"""Opt-in UI/client-shaped layers (5.1–5.4) and their dedup behaviour."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import http.server
import json
import ssl
import struct
import threading
import time
from pathlib import Path

import pytest

from qsick.signature.protocol import ui_realism
from qsick.signature.protocol.engine import EngineConfig
from qsick.signature.protocol.ui_realism import (
    BeaconSession,
    UiRealismLayer,
    _beacon_payload,
    _ntp_metrics,
    _rdt_ssl_context,
    beacon_probe,
    ntp_query,
    run_emoji_warmup,
)
from qsick.signature.protocol.clock import (
    MAX_NTP_OFFSET_SECONDS,
    ProtocolClock,
)


def _object_files(cache: Path) -> list[Path]:
    root = cache / "objects"
    return [path for path in root.rglob("*") if path.is_file()] if root.exists() else []


async def test_emoji_warmup_deduplicates_content_and_is_first_login_scoped(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.zip").write_bytes(b"A" * 4096)
    (source / "duplicate.zip").write_bytes(b"A" * 4096)
    (source / "b.json").write_bytes(b"B" * 2048)
    cache = tmp_path / "cache"

    first = await run_emoji_warmup(
        uin="123456789",
        source=str(source),
        urls=(),
        cache_dir=str(cache),
        min_bytes=0,
        timeout=5.0,
    )
    assert first["copied"] == 2
    assert first["deduplicated"] == 1
    assert first["bytes"] == 6144
    assert first["completed"] is True
    assert len(_object_files(cache)) == 2

    manifest_path = cache / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["entries"]) == 2
    assert len(manifest["completed"]) == 1
    assert "123456789" not in manifest_path.read_text(encoding="utf-8")

    same_login = await run_emoji_warmup(
        uin="123456789",
        source=str(source),
        urls=(),
        cache_dir=str(cache),
        min_bytes=0,
        timeout=5.0,
    )
    assert same_login["already_completed"] is True
    assert same_login["copied"] == 0
    assert len(_object_files(cache)) == 2

    new_account = await run_emoji_warmup(
        uin="987654321",
        source=str(source),
        urls=(),
        cache_dir=str(cache),
        min_bytes=0,
        timeout=5.0,
    )
    assert new_account["copied"] == 0
    assert new_account["skipped"] == 3
    assert new_account["completed"] is True
    assert len(_object_files(cache)) == 2
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["completed"]) == 2


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


async def test_emoji_url_download_deduplicates_and_avoids_repeat_transfer(
    tmp_path: Path,
) -> None:
    source = tmp_path / "served"
    source.mkdir()
    (source / "a.zip").write_bytes(b"C" * 8192)
    (source / "duplicate.zip").write_bytes(b"C" * 8192)
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0),
        functools.partial(_QuietHandler, directory=str(source)),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cache = tmp_path / "cache"
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        first = await run_emoji_warmup(
            uin="111111",
            source="",
            urls=(f"{base}/a.zip", f"{base}/duplicate.zip"),
            cache_dir=str(cache),
            min_bytes=0,
            timeout=5.0,
        )
        assert first["downloaded"] == 2
        assert first["copied"] == 1
        assert first["deduplicated"] == 1
        assert len(_object_files(cache)) == 1

        second = await run_emoji_warmup(
            uin="222222",
            source="",
            urls=(f"{base}/a.zip", f"{base}/duplicate.zip"),
            cache_dir=str(cache),
            min_bytes=0,
            timeout=5.0,
        )
        assert second["downloaded"] == 0
        assert second["skipped"] == 2
        assert len(_object_files(cache)) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


async def test_emoji_warmup_accepts_an_offline_preloaded_cache(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "preloaded.zip").write_bytes(b"P" * 1024)
    cache = tmp_path / "cache"
    prepared = await run_emoji_warmup(
        uin="preparer",
        source=str(source),
        urls=(),
        cache_dir=str(cache),
        min_bytes=0,
        timeout=5.0,
    )
    assert prepared["completed"] is True
    assert len(_object_files(cache)) == 1

    actual_login = await run_emoji_warmup(
        uin="actual-account",
        source="",
        urls=(),
        cache_dir=str(cache),
        min_bytes=0,
        timeout=5.0,
    )
    assert actual_login["completed"] is True
    assert actual_login["preloaded"] is True
    assert actual_login["skipped"] == 1
    assert actual_login["copied"] == 0
    assert actual_login["downloaded"] == 0
    assert len(_object_files(cache)) == 1


async def test_ntp_query_validates_a_local_server_response() -> None:
    loop = asyncio.get_running_loop()

    class _NtpServer(asyncio.DatagramProtocol):
        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            request = data[:48]
            response = bytearray(48)
            response[0] = 0x1C  # LI=0, VN=3, Mode=4 (server)
            response[1] = 1
            response[2] = 6
            response[24:32] = request[40:48]
            epoch = time.time() + 2_208_988_800
            seconds = int(epoch)
            fraction = int((epoch - seconds) * (1 << 32))
            struct.pack_into("!II", response, 32, seconds, fraction)
            struct.pack_into("!II", response, 40, seconds, fraction)
            assert isinstance(self.transport, asyncio.DatagramTransport)
            self.transport.sendto(bytes(response), addr)

    transport, _protocol = await loop.create_datagram_endpoint(
        _NtpServer, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]
    try:
        result = await ntp_query("127.0.0.1", port=port, timeout=1.0)
        assert result["stratum"] == 1
        assert result["rtt_ms"] >= 0
        assert abs(result["offset_ms"]) < 1000
    finally:
        transport.close()


def test_rdt_requires_tls13_and_beacon_payload_uses_live_heartbeat_schema() -> None:
    assert _rdt_ssl_context().minimum_version == ssl.TLSVersion.TLSv1_3
    payload = _beacon_payload(
        "0WEBTEST",
        "3.2.36-55723",
        uin="123456789",
        device_id="a" * 32,
        session_id="1234567890123456",
        session_start_ms=1_798_914_617_000,
        now_ms=1_798_914_617_500,
    )
    assert list(payload) == [
        "appVersion",
        "sdkId",
        "sdkVersion",
        "mainAppKey",
        "platformId",
        "common",
        "events",
    ]
    assert payload["sdkId"] == "js"
    assert payload["sdkVersion"] == "4.7.0-web"
    assert payload["platformId"] == 3
    common = payload["common"]
    assert len(common) == 12
    assert common["A2"] == "a" * 32
    assert common["A76"] == "0WEBTEST_1798914617000"
    assert common["A101"].startswith("Mozilla/5.0 (X11; Linux x86_64)")
    assert "QqAppId/537410844" in common["A101"]
    assert common["A102"].startswith("app://./renderer/index.html?")
    events = payload["events"]
    assert len(events) == 1
    assert events[0]["eventCode"] == "ev_bas_ntpc_heartbeat"
    assert events[0]["eventTime"] == "1798914617500"
    values = events[0]["mapValue"]
    assert len(values) == 43
    assert values["dt_qq_h5"] == "123456789"
    assert values["dt_sessionid_h5"] == "1234567890123456"
    assert values["app_version"] == "3.2.36-55723"
    assert values["scenes_version"] == "3.2.36"
    assert values["A100"] == "2"
    assert values["A88"] == "1798914617000"
    assert json.loads(values["udf_kv"])["heartbeat_increment_cnt"] == 1
    text = json.dumps(payload)
    assert "token" not in text.lower()
    assert "sec_sign" not in text.lower()
    assert "password" not in text.lower()


async def test_beacon_probe_reuses_session_and_advances_event_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []

    async def fake_h2(
        host: str,
        path: str,
        appkey: str,
        body: dict,
        *,
        timeout: float,
        qq_version: str = "",
        user_agent: str = "",
    ) -> dict:
        sent.append(body)
        assert host == "otheve.beacon.qq.com"
        assert path == "/analytics/v2_upload"
        assert appkey == "0WEBTEST"
        assert qq_version == "3.2.36-55723"
        assert user_agent == body["common"]["A101"]
        return {
            "transport": "h2",
            "status": 200,
            "http_version": "HTTP/2",
        }

    monkeypatch.setattr(ui_realism, "beacon_h2", fake_h2)
    config = EngineConfig(
        ui_beacon=True,
        ui_beacon_transports="h2",
        ui_beacon_appkey="0WEBTEST",
    ).normalized()
    session = BeaconSession(
        start_ms=1_798_914_617_000,
        session_id="1234567890123456",
        device_id="a" * 32,
    )
    session.uin = "123456789"
    first = await beacon_probe(config, session=session)
    second = await beacon_probe(config, session=session)
    assert first[0]["ok"] is True and second[0]["ok"] is True
    values = [body["events"][0]["mapValue"] for body in sent]
    assert [item["A100"] for item in values] == ["2", "3"]
    assert [json.loads(item["udf_kv"])["heartbeat_increment_cnt"] for item in values] == [
        1,
        2,
    ]
    assert session.event_id == 4


def test_ntp_offset_is_server_minus_local_and_clock_is_bounded() -> None:
    rtt_ms, offset_ms = _ntp_metrics(100.0, 103.0, 104.0, 103.0)
    assert rtt_ms == 2000.0
    assert offset_ms == 2000.0

    clock = ProtocolClock(wall_time=lambda: 1000.0)
    assert clock.synchronized is False
    assert clock.apply_ntp_offset_ms(250.5) == pytest.approx(250.5)
    assert clock.offset_ms == pytest.approx(250.5)
    assert clock.now() == pytest.approx(1000.2505)
    assert clock.synchronized is True

    with pytest.raises(ValueError, match="safety limit"):
        clock.apply_ntp_offset_ms(MAX_NTP_OFFSET_SECONDS * 1000.0 + 1.0)
    assert clock.offset_ms == pytest.approx(250.5)


async def test_ui_layer_supervisor_records_beacon_and_ntp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_beacon(
        config: EngineConfig, *, session: BeaconSession | None = None
    ) -> list[dict]:
        assert config.ui_beacon is True
        assert session is not None
        assert session.uin == "123456"
        assert session.device_id == "b" * 32
        return [
            {
                "transport": "h2",
                "ok": True,
                "status": 200,
                "http_version": "HTTP/2",
            }
        ]

    async def fake_ntp(server: str, *, timeout: float) -> dict:
        assert server == "127.0.0.1"
        return {"rtt_ms": 1.25, "offset_ms": 0.5, "stratum": 1}

    monkeypatch.setattr(ui_realism, "beacon_probe", fake_beacon)
    monkeypatch.setattr(ui_realism, "ntp_query", fake_ntp)
    config = EngineConfig(
        ui_beacon=True,
        ui_beacon_interval=600.0,
        ui_rdt=False,
        ui_ntp=True,
        ui_ntp_server="127.0.0.1",
    ).normalized()
    events: list[tuple[str, dict]] = []

    def record(layer: str, **changes: object) -> None:
        events.append((layer, changes))

    clock = ProtocolClock(wall_time=lambda: 1000.0)
    layer = UiRealismLayer(config, tmp_path / "cache", record, clock=clock)
    task = asyncio.create_task(layer.run("123456", device_id="b" * 32))
    try:
        for _ in range(50):
            if any(layer_name == "ntp" for layer_name, _ in events) and any(
                layer_name == "beacon" for layer_name, _ in events
            ):
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert any(
        name == "beacon" and changes.get("successes") == 1
        for name, changes in events
    )
    assert any(
        name == "ntp" and changes.get("successes") == 1
        for name, changes in events
    )
    assert clock.offset_ms == pytest.approx(0.5)
    assert clock.synchronized is True
