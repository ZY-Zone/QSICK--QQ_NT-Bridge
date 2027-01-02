"""End-to-end QR/login/online tests against the synthetic QQ SSO server."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

import qsick.signature.protocol.ui_realism as ui_realism
from qsick.signature.protocol import (
    EngineConfig,
    MessageSendError,
    QrLoginEngine,
    SignerUnavailable,
    SessionCredentials,
    SessionData,
    SessionStore,
    SecTokenChallenge,
    SignerError,
    SignResult,
    TransportError,
)
from qsick.signature.protocol.messaging import READED_REPORT_COMMAND
from qsick.signature.protocol.ntlogin import (
    EASY_LOGIN_COMMAND,
    EASY_LOGIN_UNUSUAL_COMMAND,
    KEY_EXCHANGE_COMMAND,
)
from qsick.signature.protocol.proto import pb_fields, pb_first
from qsick.signature.protocol.session import KnownUinStore
from qsick.signature.protocol.sso import decode_reserved

from signature_protocol_helpers import FakeQqServer

TEST_GUID = bytes(range(16))
SEC_TOKEN_COMMAND = "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey"


def _registration_flags(requests: list[dict]) -> list[int]:
    flags: list[int] = []
    for entry in requests:
        command = entry["command"]
        if command == "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync":
            register_info = pb_first(pb_fields(entry["payload"]), 9).as_bytes()
            flags.append(pb_first(pb_fields(register_info), 4).as_int())
        elif command == "trpc.qq_new_tech.status_svc.StatusService.Register":
            flags.append(pb_first(pb_fields(entry["payload"]), 4).as_int())
    return flags


def make_engine(
    server: FakeQqServer,
    session_path: Path,
    *,
    auto_login: bool,
    states: list[dict] | None = None,
    events: list[dict] | None = None,
    signer=None,
    **overrides,
) -> QrLoginEngine:
    values = dict(
        platform="linux",
        protocol="lagrange_v2",
        qskey="",
        auto_login=auto_login,
        host="127.0.0.1",
        port=server.port,
        qr_poll_interval=0.01,
        qr_timeout=5.0,
        qr_ttl=120.0,
        alive_interval=3600.0,
        heartbeat_interval=3600.0,
        reconnect_attempts=0,
        reconnect_delay=0.01,
        sign_mode="off",
        enable_signer=False,
        # UI-shaped layers default on in production; the synthetic login tests
        # must not open real beacon/RDT/NTP network traffic.
        ui_beacon=False,
        ui_rdt=False,
        ui_ntp=False,
        ui_emoji=False,
        server_public_key=server.public_key,
        guid=TEST_GUID,
        device_name="QSICK-TEST",
    )
    values.update(overrides)
    config = EngineConfig(**values)
    return QrLoginEngine(
        config,
        session_path,
        on_state=states.append if states is not None else None,
        on_event=events.append if events is not None else None,
        signer=signer,
    )


async def test_qr_login_state_flow_callbacks_and_persistence(tmp_path: Path) -> None:
    session_path = tmp_path / "signature" / "session.json"
    states: list[dict] = []
    events: list[dict] = []
    async with FakeQqServer(poll_states=[48, 53, 0]) as server:
        engine = make_engine(
            server, session_path, auto_login=False, states=states, events=events
        )
        assert engine.start() is True
        assert engine.start() is False  # already active
        qr = await engine.wait_phase("qr_ready", timeout=5)
        assert qr["qr_url"] == server.qr_url
        assert qr["qr_data"] == server.qr_url
        assert qr["qr_token"] == server.qr_token.hex()
        assert qr["qr_image_png_b64"]
        assert qr["qr_expires_at"] > qr["qr_created_at"]
        assert engine.qr_url == server.qr_url
        assert engine.qr_data == server.qr_url
        assert engine.qr_token == server.qr_token.hex()
        assert engine.qr_png == server.qr_png
        online = await engine.wait_online(timeout=5)
        assert online["uin"] == server.uin
        assert online["nickname"] == server.credentials.nickname
        assert online["logged_in"] is True
        assert online["running"] is True
        assert online["qr_url"] is None
        assert engine.uin == server.uin
        assert engine.account["uid"] == server.credentials.uid
        engine.stop()
        await engine.wait_done(timeout=5)

        phases = [snapshot["phase"] for snapshot in states]
        for expected in ("starting", "qr_ready", "scanned", "confirmed", "online"):
            assert expected in phases
        lifecycle_connect = [
            event
            for event in events
            if event.get("meta_event_type") == "lifecycle"
            and event.get("sub_type") == "connect"
        ]
        assert lifecycle_connect
        assert lifecycle_connect[-1]["self_id"] == server.uin
        assert lifecycle_connect[-1]["post_type"] == "meta_event"
        login_events = [
            event for event in events if event.get("meta_event_type") == "signature_login"
        ]
        assert {event["sub_type"] for event in login_events} >= {"qr_ready", "confirmed"}
        assert all("login" in event for event in events)

        data = json.loads(session_path.read_text(encoding="utf-8"))
        assert data["version"] == 1
        assert data["platform"] == "linux"
        assert data["uin"] == server.uin
        assert data["uid"] == server.credentials.uid
        assert data["nickname"] == server.credentials.nickname
        assert data["guid"] == TEST_GUID.hex()
        assert data["device_name"] == "QSICK-TEST"
        credentials = data["credentials"]
        assert credentials["a2"] == server.credentials.a2.hex()
        assert credentials["d2"] == server.credentials.d2.hex()
        assert credentials["d2_key"] == server.credentials.d2_key.hex()
        assert credentials["a1"] == server.credentials.a1.hex()
        assert credentials["tgtgt_key"] == server.credentials.tgtgt_key.hex()
        assert credentials["no_pic_sig"] == server.credentials.no_pic_sig.hex()
        serialized = json.dumps(data)
        assert "qskey" not in serialized
        assert "password" not in serialized.lower()
        assert server.commands().count("wtlogin.trans_emp") >= 4  # fetch + 3 polls
        assert "wtlogin.login" in server.commands()
        assert "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync" in server.commands()
        assert engine.snapshot()["error_code"] == "stopped"
        if os.name == "posix":
            assert stat.S_IMODE(session_path.stat().st_mode) == 0o600


async def test_restart_after_stop_uses_fresh_qr_flow(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    states: list[dict] = []
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server, session_path, auto_login=False, states=states
        )
        assert engine.start() is True
        await engine.wait_online(timeout=5)
        engine.stop()
        await engine.wait_done(timeout=5)
        # Starting/stopping multiple times must be supported.
        server.poll_states = [0]
        before = len(states)
        assert engine.start() is True
        await engine.wait_online(timeout=5)
        assert engine.running is True
        engine.cancel()
        await engine.wait_done(timeout=5)
        assert engine.running is False
        assert any(snapshot["phase"] == "online" for snapshot in states[before:])


async def test_auto_login_from_persisted_session_skips_qr(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        first = make_engine(server, session_path, auto_login=False)
        first.start()
        await first.wait_online(timeout=5)
        first.stop()
        await first.wait_done(timeout=5)
        before = len(server.requests)
        states: list[dict] = []
        second = make_engine(
            server, session_path, auto_login=True, states=states
        )
        assert second.start() is True
        online = await second.wait_online(timeout=5)
        assert online["uin"] == server.uin
        assert online["nickname"] == server.credentials.nickname
        phases = [snapshot["phase"] for snapshot in states]
        assert "auto_login" in phases
        assert "qr_ready" not in phases
        new_commands = [entry["command"] for entry in server.requests[before:]]
        assert "wtlogin.trans_emp" not in new_commands
        assert "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync" in new_commands
        second.stop()
        await second.wait_done(timeout=5)


async def test_uin_history_controls_first_online_registration(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        first = make_engine(server, session_path, auto_login=False)
        first.start()
        await first.wait_online(timeout=5)
        first.stop()
        await first.wait_done(timeout=5)

        assert _registration_flags(server.requests) == [1]
        known = KnownUinStore(session_path.with_name("known_uins.json"))
        assert known.load() == {server.uin}

        before = len(server.requests)
        second = make_engine(server, session_path, auto_login=True)
        second.start()
        await second.wait_online(timeout=5)
        second.stop()
        await second.wait_done(timeout=5)

        assert _registration_flags(server.requests[before:]) == [0]
        assert known.load() == {server.uin}


async def test_uin_history_keeps_other_accounts_first(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    known = KnownUinStore(session_path.with_name("known_uins.json"))
    assert known.remember(12345) is True
    assert known.remember(12345) is False

    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(server, session_path, auto_login=False)
        engine.start()
        await engine.wait_online(timeout=5)
        engine.stop()
        await engine.wait_done(timeout=5)

        assert _registration_flags(server.requests) == [1]
        assert known.load() == {12345, server.uin}


async def test_ntp_offset_calibrates_protocol_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_ntp(server: str, *, timeout: float) -> dict:
        return {"rtt_ms": 1.25, "offset_ms": 120000.0, "stratum": 1}

    monkeypatch.setattr(ui_realism, "ntp_query", fake_ntp)
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server, session_path, auto_login=False, ui_ntp=True
        )
        try:
            engine.start()
            await engine.wait_online(timeout=5)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while loop.time() < deadline:
                ntp = engine.snapshot()["observability"]["ui_realism"]["ntp"]
                if engine._clock.synchronized and ntp["clock_synced"]:
                    break
                await asyncio.sleep(0.02)
            assert engine._clock.synchronized is True
            assert engine._clock.offset_ms == pytest.approx(120000.0)
            assert engine.client is not None
            assert engine.client.clock is engine._clock
            assert engine.messages.clock is engine._clock
            assert ntp["applied_offset_ms"] == pytest.approx(120000.0)
            assert ntp["clock_synced"] is True

            engine.messages.uid_by_uin[20001] = "u_peer"
            before = len(server.requests)
            await engine.send(
                "message.read", {"user_id": 20001, "message_seq": 7}
            )
            request = next(
                entry
                for entry in server.requests[before:]
                if entry["command"] == READED_REPORT_COMMAND
            )
            info = pb_fields(pb_first(pb_fields(request["payload"]), 2).as_bytes())
            timestamp = pb_first(info, 3).as_int()
            assert abs(timestamp - engine._clock.now_int()) <= 1
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_invalid_persisted_session_is_cleared_and_falls_back_to_qr(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(
        poll_states=[48, 0], reject_auto_online=True
    ) as server:
        server.d2_key = server.credentials.d2_key
        server.a1_refresh_error = 140022014
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a2=server.credentials.a2,
                    d2=server.credentials.d2,
                    d2_key=server.credentials.d2_key,
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        states: list[dict] = []
        engine = make_engine(
            server, session_path, auto_login=True, states=states
        )
        assert engine.start() is True
        online = await engine.wait_online(timeout=5)
        assert online["uin"] == server.uin
        phases = [snapshot["phase"] for snapshot in states]
        assert "auto_login" in phases
        assert "qr_ready" in phases
        commands = [entry["command"] for entry in server.requests]
        assert commands.index("trpc.msg.register_proxy.RegisterProxy.SsoInfoSync") < commands.index(
            "wtlogin.trans_emp"
        )
        assert "wtlogin.login" in commands
        engine.stop()
        await engine.wait_done(timeout=5)
        assert server.login_completed is True
    saved = json.loads(session_path.read_text(encoding="utf-8"))
    assert saved["version"] == 1 and saved["uin"] == server.uin


async def test_a1_only_session_is_refreshed_before_online_registration(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(server, session_path, auto_login=True)
        assert engine.start() is True
        online = await engine.wait_online(timeout=5)
        assert online["uin"] == server.uin
        commands = server.commands()
        assert commands.index(KEY_EXCHANGE_COMMAND) < commands.index(EASY_LOGIN_COMMAND)
        assert commands.index(EASY_LOGIN_COMMAND) < commands.index(
            "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync"
        )
        assert "wtlogin.trans_emp" not in commands
        easy = [
            item for item in server.a1_requests if item["kind"] == "easy_login"
        ][-1]
        assert easy["account"] == str(server.uin)
        assert easy["guid"] == TEST_GUID
        assert easy["device_name"] == "QSICK-TEST"
        assert easy["app_version"] == "Linux"
        assert easy["a1"] == server.credentials.a1
        saved = SessionStore(session_path).load()
        assert saved is not None
        assert saved.credentials.a2 == server.credentials.a2
        assert saved.credentials.d2 == server.credentials.d2
        assert saved.credentials.d2_key == server.credentials.d2_key
        assert saved.credentials.a1 == server.credentials.a1
    engine.stop()
    await engine.wait_done(timeout=5)


async def test_a1_unusual_device_requires_qr_then_uses_dedicated_renewal(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    old_a1 = b"stored-a1-needs-device-confirmation"
    states: list[dict] = []
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.a1_unusual_device = True
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a1=old_a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(
            server,
            session_path,
            auto_login=True,
            states=states,
        )
        assert engine.start() is True
        try:
            online = await engine.wait_online(timeout=5)
            assert online["online"] is True
            assert online["error"] is None
            phases = [snapshot["phase"] for snapshot in states]
            assert "auto_login" in phases
            assert "qr_ready" in phases
            assert "confirmed" in phases

            commands = server.commands()
            assert EASY_LOGIN_UNUSUAL_COMMAND in commands
            assert commands.index(KEY_EXCHANGE_COMMAND) < commands.index(
                EASY_LOGIN_COMMAND
            )
            assert commands.index(EASY_LOGIN_COMMAND) < commands.index(
                EASY_LOGIN_UNUSUAL_COMMAND
            )
            assert "wtlogin.login" not in commands
            assert server.qr_fetch_unusual_sigs == [server.a1_unusual_sig]
            easy_requests = [
                request
                for request in server.a1_requests
                if request["kind"] == "easy_login"
            ]
            unusual_requests = [
                request
                for request in server.a1_requests
                if request["kind"] == "unusual_easy_login"
            ]
            assert len(easy_requests) == 1
            assert len(unusual_requests) == 1
            assert unusual_requests[0]["cookie"] == server.a1_unusual_cookie
            assert unusual_requests[0]["a1"] == old_a1

            saved = SessionStore(session_path).load()
            assert saved is not None
            assert saved.credentials.a1 == server.credentials.a1
            assert saved.credentials.a2 == server.credentials.a2
            assert saved.credentials.d2 == server.credentials.d2
            assert saved.credentials.d2_key == server.credentials.d2_key
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_unusual_device_qr_must_match_the_a1_session_account(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.a1_unusual_device = True
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin + 1,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a1=b"stored-a1-other-account",
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(
            server,
            session_path,
            auto_login=True,
        )
        assert engine.start() is True
        try:
            ended = await engine.wait_phase("error", timeout=5)
            await engine.wait_done(timeout=5)
            assert ended["error_code"] == "qr_account_mismatch"
            assert ended["running"] is False
            assert EASY_LOGIN_UNUSUAL_COMMAND not in server.commands()
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_expired_online_ticket_is_refreshed_once_and_saved(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    old_d2_key = bytes.fromhex("ffeeddccbbaa99887766554433221100")
    async with FakeQqServer(
        poll_states=[48, 0], reject_auto_online=True
    ) as server:
        server.d2_key = old_d2_key
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a2=b"old-a2-ticket",
                    d2=b"old-d2-ticket",
                    d2_key=old_d2_key,
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(server, session_path, auto_login=True)
        assert engine.start() is True
        online = await engine.wait_online(timeout=5)
        assert online["uin"] == server.uin
        commands = server.commands()
        assert commands.count(KEY_EXCHANGE_COMMAND) == 1
        assert commands.count(EASY_LOGIN_COMMAND) == 1
        assert "wtlogin.trans_emp" not in commands
        saved = SessionStore(session_path).load()
        assert saved is not None
        assert saved.credentials.a2 == server.credentials.a2
        assert saved.credentials.d2 == server.credentials.d2
        assert saved.credentials.d2_key == server.credentials.d2_key
        engine.stop()
        await engine.wait_done(timeout=5)


async def test_transient_a1_refresh_failure_preserves_session(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(
        poll_states=[48, 0], reject_auto_online=True
    ) as server:
        server.a1_refresh_error = 140022002
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(server, session_path, auto_login=True)
        assert engine.start() is True
        await engine.wait_phase("error", timeout=5)
        await engine.wait_done(timeout=5)
        snapshot = engine.snapshot()
        assert snapshot["error_code"] == "a1_refresh_failed"
        assert "wtlogin.trans_emp" not in server.commands()
        saved = SessionStore(session_path).load()
        assert saved is not None
        assert saved.credentials.a1 == server.credentials.a1
        assert saved.credentials.a2 == b""
        assert saved.credentials.d2 == b""


async def test_signer_failure_during_a1_refresh_preserves_session(
    tmp_path: Path,
) -> None:
    class OfflineSigner:
        async def sign(self, *args, **kwargs):
            raise SignerUnavailable("signer offline")

    session_path = tmp_path / "session.json"
    async with FakeQqServer(
        poll_states=[48, 0], reject_auto_online=True
    ) as server:
        server.a1_refresh_error = 140022014
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(
            server,
            session_path,
            auto_login=True,
            sign_mode="auto",
            signer=OfflineSigner(),
        )
        assert engine.start() is True
        await engine.wait_phase("error", timeout=5)
        await engine.wait_done(timeout=5)
        snapshot = engine.snapshot()
        assert snapshot["error_code"] == "signer_error"
        assert "wtlogin.trans_emp" not in server.commands()
        saved = SessionStore(session_path).load()
        assert saved is not None
        assert saved.credentials.a1 == server.credentials.a1
        assert saved.credentials.a2 == b""


async def test_heartbeat_invalid_session_refreshes_from_a1(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.d2_key = server.credentials.d2_key
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a2=server.credentials.a2,
                    d2=server.credentials.d2,
                    d2_key=server.credentials.d2_key,
                    a1=server.credentials.a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(
            server,
            session_path,
            auto_login=True,
            heartbeat_interval=1.0,
        )
        assert engine.start() is True
        await engine.wait_online(timeout=5)
        # The next heartbeat rejects the session and the next register attempt
        # must fail before A1 refresh can replace the tickets.
        server.login_completed = False
        server.a1_refreshed = False
        server.reject_auto_online = True
        server.heartbeat_rejections = 1
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        while loop.time() < deadline:
            if any(item["kind"] == "easy_login" for item in server.a1_requests):
                break
            await asyncio.sleep(0.05)
        commands = server.commands()
        assert commands.count(KEY_EXCHANGE_COMMAND) == 1
        assert commands.count(EASY_LOGIN_COMMAND) == 1
        assert "wtlogin.trans_emp" not in commands
        saved = SessionStore(session_path).load()
        assert saved is not None
        assert saved.credentials.a2 == server.credentials.a2
        assert saved.credentials.d2 == server.credentials.d2
        assert saved.credentials.d2_key == server.credentials.d2_key
        engine.stop()
        await engine.wait_done(timeout=5)


async def test_heartbeat_unusual_device_restores_online_after_qr_confirmation(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    old_a1 = b"stored-a1-for-heartbeat-confirmation"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.d2_key = server.credentials.d2_key
        SessionStore(session_path).save(
            SessionData(
                platform="linux",
                qq_version="3.2.36-55723",
                qua="V1_LNX_NQ_3.2.36_55723_GW_B",
                uin=server.uin,
                uid=server.credentials.uid,
                nickname=server.credentials.nickname,
                guid=TEST_GUID,
                device_name="QSICK-TEST",
                credentials=SessionCredentials(
                    a2=server.credentials.a2,
                    d2=server.credentials.d2,
                    d2_key=server.credentials.d2_key,
                    a1=old_a1,
                    tgtgt_key=server.credentials.tgtgt_key,
                    no_pic_sig=server.credentials.no_pic_sig,
                ),
            )
        )
        engine = make_engine(
            server,
            session_path,
            auto_login=True,
            heartbeat_interval=1.0,
        )
        assert engine.start() is True
        try:
            await engine.wait_online(timeout=5)
            server.login_completed = False
            server.a1_refreshed = False
            server.reject_auto_online = True
            server.a1_unusual_device = True
            server.heartbeat_rejections = 1
            await _wait_until(
                lambda: any(
                    request["kind"] == "unusual_easy_login"
                    for request in server.a1_requests
                ),
                timeout=5,
            )
            await _wait_until(
                lambda: engine.snapshot()["phase"] == "online"
                and engine.snapshot()["logged_in"] is True,
                timeout=5,
            )
            commands = server.commands()
            assert commands.count(KEY_EXCHANGE_COMMAND) == 1
            assert commands.count(EASY_LOGIN_COMMAND) == 1
            assert commands.count(EASY_LOGIN_UNUSUAL_COMMAND) == 1
            assert server.qr_fetch_unusual_sigs == [server.a1_unusual_sig]
            unusual_request = next(
                request
                for request in server.a1_requests
                if request["kind"] == "unusual_easy_login"
            )
            assert unusual_request["cookie"] == server.a1_unusual_cookie
            assert unusual_request["a1"] == old_a1
            saved = SessionStore(session_path).load()
            assert saved is not None
            assert saved.credentials.a1 == server.credentials.a1
            assert saved.credentials.a2 == server.credentials.a2
            assert saved.credentials.d2 == server.credentials.d2
            assert saved.credentials.d2_key == server.credentials.d2_key
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


@pytest.mark.parametrize(
    ("poll_states", "expected_phase", "error_code"),
    [
        ([53, 54], "cancelled", "qr_cancelled"),
        ([53, 144], "error", "qr_invalid"),
    ],
)
async def test_qr_terminal_states(
    tmp_path: Path,
    poll_states: list[int],
    expected_phase: str,
    error_code: str,
) -> None:
    session_path = tmp_path / "session.json"
    states: list[dict] = []
    async with FakeQqServer(poll_states=poll_states) as server:
        engine = make_engine(
            server, session_path, auto_login=False, states=states
        )
        engine.start()
        await engine.wait_phase(expected_phase, timeout=5)
        await engine.wait_done(timeout=5)
        snapshot = engine.snapshot()
        assert snapshot["phase"] == expected_phase
        assert snapshot["error_code"] == error_code
        assert snapshot["running"] is False
        assert snapshot["logged_in"] is False
        assert not session_path.exists()
        if expected_phase == "error":
            # The invalid-QR path is still a terminal "error" state.
            assert snapshot["error"]
        phases = [item["phase"] for item in states]
        if poll_states[0] == 53:
            assert "scanned" in phases


@pytest.mark.asyncio
async def test_qr_expiry_keeps_running_until_refresh(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    states: list[dict] = []
    async with FakeQqServer(poll_states=[48, 17, 48, 53, 0]) as server:
        engine = make_engine(server, session_path, auto_login=False, states=states)
        engine.start()
        expired = await engine.wait_phase("qr_expired", timeout=5)
        assert expired["running"] is True
        assert expired["logged_in"] is False
        assert expired["error"] is None
        assert expired["error_code"] is None
        assert expired["qr_url"] is None
        assert expired["qr_token"] is None
        assert server.qr_fetches == 1

        assert engine.refresh_qr() is True
        online = await engine.wait_online(timeout=5)
        assert online["running"] is True
        assert server.qr_fetches == 2
        assert session_path.exists()

        engine.stop()
        await engine.wait_done(timeout=5)
        phases = [snapshot["phase"] for snapshot in states]
        assert "qr_expired" in phases
        assert phases.count("qr_ready") == 2


@pytest.mark.asyncio
async def test_qr_refresh_while_waiting_fetches_a_new_code(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48] * 50) as server:
        engine = make_engine(
            server, session_path, auto_login=False, qr_poll_interval=0.05
        )
        engine.start()
        await engine.wait_phase("qr_ready", timeout=5)
        assert server.qr_fetches == 1
        assert engine.refresh_qr() is True

        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        while server.qr_fetches < 2 and loop.time() < deadline:
            await asyncio.sleep(0.01)
        snapshot = engine.snapshot()
        assert server.qr_fetches == 2
        assert snapshot["running"] is True
        assert snapshot["error"] is None
        assert snapshot["qr_url"] == server.qr_url

        engine.stop()
        await engine.wait_done(timeout=5)


async def test_login_error_reports_failed_state_and_no_session(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    states: list[dict] = []
    async with FakeQqServer(poll_states=[48, 0], login_error=True) as server:
        engine = make_engine(
            server, session_path, auto_login=False, states=states
        )
        engine.start()
        await engine.wait_phase("error", timeout=5)
        await engine.wait_done(timeout=5)
        snapshot = engine.snapshot()
        assert snapshot["phase"] == "error"
        assert snapshot["error_code"] == "login_failed"
        assert "fake login error" in snapshot["error"]
        assert snapshot["running"] is False
        assert not session_path.exists()
        assert "wtlogin.login" in server.commands()


async def test_keepalive_sends_alive_and_status_heartbeats(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            alive_interval=0.1,
            heartbeat_interval=1.0,
        )
        engine.start()
        await engine.wait_online(timeout=5)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        while loop.time() < deadline:
            commands = server.commands()
            if "Heartbeat.Alive" in commands and (
                "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat" in commands
            ):
                break
            await asyncio.sleep(0.05)
        commands = server.commands()
        assert "Heartbeat.Alive" in commands
        assert "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat" in commands
        assert engine.logged_in is True
        engine.stop()
        await engine.wait_done(timeout=5)


async def test_status_heartbeat_interval_can_ignore_server_value(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            alive_interval=3600.0,
            heartbeat_interval=1.0,
            heartbeat_follow_server=False,
        )
        try:
            engine.start()
            await engine.wait_online(timeout=5)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while loop.time() < deadline:
                beats = engine.snapshot()["observability"]["heartbeats"]
                if beats["status"]["successes"] >= 2:
                    break
                await asyncio.sleep(0.05)
            beats = engine.snapshot()["observability"]["heartbeats"]
            assert beats["status"]["successes"] >= 2
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_status_heartbeat_follows_server_value_by_default(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        # The synthetic server answers field 3 with 270 seconds.
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            alive_interval=3600.0,
            heartbeat_interval=1.0,
        )
        try:
            engine.start()
            await engine.wait_online(timeout=5)
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                beats = engine.snapshot()["observability"]["heartbeats"]
                if beats["status"]["successes"] >= 1:
                    break
                await asyncio.sleep(0.05)
            assert engine.snapshot()["observability"]["heartbeats"]["status"][
                "successes"
            ] >= 1
            await asyncio.sleep(1.8)
            assert engine.snapshot()["observability"]["heartbeats"]["status"][
                "successes"
            ] == 1
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_default_msf_handshake_and_prelogin_startup_heartbeat(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48]) as server:
        engine = make_engine(server, session_path, auto_login=False)
        try:
            engine.start()
            await engine.wait_phase("qr_ready", timeout=5)
            assert server.msf_handshakes >= 1
            # SSO requests exclude the raw MSF preamble.  The first SSO frame
            # must therefore be the startup heartbeat, before QR login.
            assert server.commands()[0] == "Heartbeat.Alive"
            observability = engine.snapshot()["observability"]
            transport = observability["transport"]
            assert transport["connect_mode"] == "msf"
            assert transport["fallback_reason"] == ""
            assert transport["msf_handshake"] is True
            assert transport["msf_successes"] >= 1
            alive = observability["heartbeats"]["alive"]
            assert alive["attempts"] >= 1
            assert alive["successes"] >= 1
            assert alive["last_origin"] == "startup"
            assert alive["last_rtt_ms"] is not None
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_keepalive_observability_separates_alive_status_and_rtt(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            alive_interval=0.1,
            heartbeat_interval=1.0,
        )
        try:
            engine.start()
            await engine.wait_online(timeout=5)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            alive_successes = 0
            status_successes = 0
            while loop.time() < deadline:
                beats = engine.snapshot()["observability"]["heartbeats"]
                alive_successes = beats["alive"]["successes"]
                status_successes = beats["status"]["successes"]
                if alive_successes >= 2 and status_successes >= 1:
                    break
                await asyncio.sleep(0.05)
            beats = engine.snapshot()["observability"]["heartbeats"]
            assert alive_successes >= 2
            assert status_successes >= 1
            assert beats["alive"]["last_origin"] in ("idle", "startup")
            assert beats["status"]["last_origin"] == "scheduled"
            assert beats["alive"]["last_rtt_ms"] is not None
            assert beats["status"]["last_rtt_ms"] is not None
            assert beats["alive"]["last_error"] == ""
            assert beats["status"]["last_error"] == ""
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_reconnect_observability_records_loss_and_failed_attempts(
    tmp_path: Path,
) -> None:
    session_path = tmp_path / "session.json"
    server = FakeQqServer(poll_states=[48, 0])
    await server.start()
    engine = make_engine(
        server,
        session_path,
        auto_login=False,
        reconnect_attempts=0,
        reconnect_delay=0.01,
        offline_retry_interval=0.05,
    )
    try:
        engine.start()
        await engine.wait_online(timeout=5)
        await server.stop()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        reconnects: dict = {}
        while loop.time() < deadline:
            reconnects = engine.snapshot()["observability"]["reconnects"]
            if reconnects["count"] >= 1 and reconnects["attempts"] >= 1:
                break
            await asyncio.sleep(0.05)
        assert reconnects["count"] >= 1
        assert reconnects["attempts"] >= 1
        assert reconnects["last_reason"]
        assert reconnects["last_at"] is not None
    finally:
        engine.stop()
        await engine.wait_done(timeout=5)
        await server.stop()


class _FlakyTokenSigner:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.attempts = 0

    async def start_sec_token(self, **kwargs):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise SignerUnavailable("signing server unreachable: restarting")
        return SecTokenChallenge(
            id="", command="", body=b"", token=b"cached-after-restart"
        )

    async def sign(self, *args, **kwargs):
        return SignResult(sign=b"\x01" * 96)

    async def finish_sec_token(self, exchange_id, response, *, uin=0):
        raise AssertionError("cached token should not need an O3 finish")


async def test_transient_sec_token_failure_retries_faster_than_refresh_interval(
    tmp_path: Path,
) -> None:
    signer = _FlakyTokenSigner(failures=2)
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server,
            tmp_path / "session.json",
            auto_login=False,
            signer=signer,
            sign_mode="auto",
            enable_signer=True,
            enable_sec_token=True,
            sec_token_refresh_interval=5.0,
            sec_token_retry_initial=0.05,
            sec_token_retry_max=0.1,
        )
        try:
            engine.start()
            await engine.wait_online(timeout=5)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 2.0
            while signer.attempts < 3 and loop.time() < deadline:
                await asyncio.sleep(0.02)
            assert signer.attempts >= 3
            assert engine.client is not None
            assert engine.client.sec_token == b"cached-after-restart"
            assert engine._sec_token_retryable is False
        finally:
            engine.stop()
            await engine.wait_done(timeout=5)


async def test_qr_poll_timeout_waits_for_refresh(tmp_path: Path) -> None:
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48] * 100) as server:
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            qr_timeout=1.0,
            qr_poll_interval=0.02,
        )
        engine.start()
        expired = await engine.wait_phase("qr_expired", timeout=5)
        assert expired["running"] is True
        assert expired["error"] is None
        assert expired["error_code"] is None
        assert server.qr_fetches == 1

        server.poll_states = [48, 53, 0]
        assert engine.refresh_qr() is True
        online = await engine.wait_online(timeout=5)
        assert server.qr_fetches == 2
        assert online["running"] is True

        engine.stop()
        await engine.wait_done(timeout=5)


async def test_engine_sign_number_uses_only_the_active_signer(tmp_path: Path) -> None:
    class ActiveSigner:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def sign_number(self, number: str) -> SignResult:
            self.calls.append(number)
            return SignResult(sign=b"\xaa\xbb", token=b"\x03", extra=b"\x04")

    signer = ActiveSigner()
    async with FakeQqServer(poll_states=[]) as server:
        engine = make_engine(
            server,
            tmp_path / "session.json",
            auto_login=False,
            signer=signer,
        )
        engine._active_signer = signer
        result = await engine.send("sign.number", {"number": "75411"})
        with pytest.raises(MessageSendError):
            await engine.send("sign.number", {"number": "12a"})

        no_signer = make_engine(
            server,
            tmp_path / "session-no-signer.json",
            auto_login=False,
        )
        with pytest.raises(MessageSendError):
            await no_signer.send("sign.number", {"number": "75411"})

    assert signer.calls == ["75411"]
    assert result == {
        "number": "75411",
        "sign": "AABB",
        "extra": "04",
        "token": "03",
        "platform": "",
        "version": "",
    }


async def _wait_until(predicate, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("timed out waiting for test condition")
        await asyncio.sleep(0.01)


class _TokenBrokerSigner:
    """Minimal signer double for the optional O3 token-broker flow."""

    def __init__(
        self,
        *,
        token: bytes = b"",
        cached_token: bytes = b"",
        cache_once: bool = False,
        start_error: Exception | None = None,
        finish_error: Exception | None = None,
    ) -> None:
        self.token = token
        self.cached_token = cached_token
        self.cache_once = cache_once
        self.cached_returned = False
        self.start_error = start_error
        self.finish_error = finish_error
        self.sign_calls: list[str] = []
        self.start_calls: list[dict] = []
        self.start_device_infos: list[dict | None] = []
        self.finish_calls: list[dict] = []

    async def sign(self, command: str, sequence: int, body: bytes, **kwargs):
        self.sign_calls.append(command)
        return SignResult(sign=b"\x01", token=b"", extra=b"")

    async def start_sec_token(
        self,
        *,
        uin: int,
        guid: str,
        qua: str,
        platform: str,
        o3_device_info: dict | None = None,
    ) -> SecTokenChallenge:
        self.start_device_infos.append(o3_device_info)
        self.start_calls.append(
            {
                "uin": uin,
                "guid": guid,
                "qua": qua,
                "platform": platform,
            }
        )
        if self.start_error is not None:
            raise self.start_error
        if self.cached_token and (not self.cache_once or not self.cached_returned):
            self.cached_returned = True
            return SecTokenChallenge(
                id="",
                command="",
                body=b"",
                token=self.cached_token,
            )
        return SecTokenChallenge(
            id="exchange-id",
            command=SEC_TOKEN_COMMAND,
            body=b"synthetic-o3-request",
        )

    async def finish_sec_token(
        self,
        exchange_id: str,
        response: bytes,
        *,
        uin: int = 0,
    ) -> bytes:
        self.finish_calls.append(
            {
                "id": exchange_id,
                "response": response,
                "uin": uin,
            }
        )
        if self.finish_error is not None:
            raise self.finish_error
        return self.token


async def test_qr_login_acquires_sec_token_and_injects_it_into_next_sso_frame(
    tmp_path: Path,
) -> None:
    token = bytes(range(32, 44))
    o3_response = b"synthetic-o3-response"
    signer = _TokenBrokerSigner(token=token)
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.sec_token_response = o3_response
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            signer=signer,
            sign_mode="auto",
            sign_ssoheartbeat=True,
            enable_signer=True,
            heartbeat_interval=0.05,
        )
        engine.start()
        await engine.wait_online(timeout=5)
        await _wait_until(lambda: bool(signer.finish_calls))
        current = engine._client
        assert current is not None
        await _wait_until(lambda: current.has_sec_token)

        assert current.sec_token == token
        assert signer.start_calls == [
            {
                "uin": server.uin,
                "guid": TEST_GUID.hex(),
                "qua": engine.profile.qua,
                "platform": "linux",
            }
        ]
        assert len(signer.start_device_infos) == 1
        report = signer.start_device_infos[0]
        assert report is not None
        assert report["platform"] in {"linux", "windows", "macos", "unknown"}
        if report["platform"] == "linux":
            assert len(report["entries"]) == 55
            assert [entry["id"] for entry in report["entries"]] == list(range(55))
        else:
            assert report["entries"] == []
        assert signer.finish_calls == [
            {
                "id": "exchange-id",
                "response": o3_response,
                "uin": server.uin,
            }
        ]
        o3_requests = [
            entry
            for entry in server.requests
            if entry["command"] == SEC_TOKEN_COMMAND
        ]
        assert len(o3_requests) == 1
        assert o3_requests[0]["payload"] == b"synthetic-o3-request"

        heartbeat = "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat"
        await _wait_until(
            lambda: any(
                entry["command"] == heartbeat
                and decode_reserved(entry["reserved"]).get("sec_token") == token
                for entry in server.requests
            )
        )
        assert "sec_token" not in session_path.read_text(encoding="utf-8")
        snapshot = engine.snapshot()
        assert snapshot["phase"] == "online"
        assert snapshot["online"] is True
        assert snapshot["error"] is None
        engine.stop()
        await engine.wait_done(timeout=5)


async def test_periodic_refresh_can_replace_a_warm_signer_token(
    tmp_path: Path,
) -> None:
    first_token = bytes(range(140, 152))
    refreshed_token = bytes(range(152, 164))
    signer = _TokenBrokerSigner(
        token=refreshed_token,
        cached_token=first_token,
        cache_once=True,
    )
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.sec_token_response = b"refresh-o3-response"
        engine = make_engine(
            server,
            tmp_path / "session.json",
            auto_login=False,
            signer=signer,
            sign_mode="auto",
            enable_signer=True,
            sec_token_refresh_interval=0.05,
        )
        engine.start()
        await engine.wait_online(timeout=5)
        current = engine._client
        assert current is not None
        await _wait_until(lambda: current.sec_token == refreshed_token)

        assert len(signer.start_calls) >= 2
        assert signer.cached_returned is True
        assert len(signer.finish_calls) >= 1
        assert signer.finish_calls[-1]["id"] == "exchange-id"
        assert signer.finish_calls[-1]["response"] == b"refresh-o3-response"
        assert SEC_TOKEN_COMMAND in server.commands()
        assert current.has_sec_token is True
        assert current.sec_token == refreshed_token
        engine.stop()
        await engine.wait_done(timeout=5)


async def test_qr_login_reuses_warm_signer_token_without_sending_o3(
    tmp_path: Path,
) -> None:
    token = bytes(range(120, 132))
    signer = _TokenBrokerSigner(cached_token=token)
    async with FakeQqServer(poll_states=[48, 0]) as server:
        engine = make_engine(
            server,
            tmp_path / "session.json",
            auto_login=False,
            signer=signer,
            sign_mode="auto",
            enable_signer=True,
        )
        engine.start()
        await engine.wait_online(timeout=5)
        await _wait_until(lambda: bool(signer.start_calls))
        await _wait_until(
            lambda: engine._client is not None and engine._client.has_sec_token
        )

        assert engine._client is not None
        assert engine._client.sec_token == token
        assert signer.finish_calls == []
        assert SEC_TOKEN_COMMAND not in server.commands()
        snapshot = engine.snapshot()
        assert snapshot["phase"] == "online"
        assert snapshot["online"] is True
        assert snapshot["error"] is None
        engine.stop()
        await engine.wait_done(timeout=5)


@pytest.mark.parametrize("failure", ["unsupported", "finish"])
async def test_sec_token_failure_does_not_break_qr_login(
    tmp_path: Path, failure: str
) -> None:
    signer = _TokenBrokerSigner(
        start_error=(
            SignerError("broker endpoint unavailable", status=501)
            if failure == "unsupported"
            else None
        ),
        finish_error=(
            SignerError("native cache stayed empty", status=500)
            if failure == "finish"
            else None
        ),
    )
    session_path = tmp_path / "session.json"
    async with FakeQqServer(poll_states=[48, 0]) as server:
        server.sec_token_response = b"synthetic-o3-response"
        engine = make_engine(
            server,
            session_path,
            auto_login=False,
            signer=signer,
            sign_mode="auto",
            enable_signer=True,
        )
        engine.start()
        await engine.wait_online(timeout=5)
        if failure == "unsupported":
            await _wait_until(lambda: bool(signer.start_calls))
        else:
            await _wait_until(lambda: bool(signer.finish_calls))
        await asyncio.sleep(0.05)

        snapshot = engine.snapshot()
        assert snapshot["phase"] == "online"
        assert snapshot["online"] is True
        assert snapshot["error"] is None
        assert engine._client is not None
        assert engine._client.has_sec_token is False
        if failure == "unsupported":
            assert SEC_TOKEN_COMMAND not in server.commands()
        else:
            assert SEC_TOKEN_COMMAND in server.commands()
        engine.stop()
        await engine.wait_done(timeout=5)


class _ReconnectClient:
    """Stand-in for a freshly opened QqSsoClient."""

    def __init__(
        self,
        *,
        uin: int,
        uid: str,
        guid: bytes,
        sec_token: bytes = b"",
    ) -> None:
        self.uin = uin
        self.uid = uid
        self.guid = guid
        self._sec_token = bytes(sec_token)
        self.calls: list[tuple[str, bytes]] = []
        self.closed = False

    @property
    def sec_token(self) -> bytes:
        return self._sec_token

    @property
    def has_sec_token(self) -> bool:
        return bool(self._sec_token)

    async def call(self, command: str, payload: bytes, **kwargs):
        self.calls.append((command, payload))
        return SimpleNamespace(ret_code=0, payload=b"synthetic-o3-response")

    def update_credentials(self, *, sec_token: bytes | None = None) -> None:
        if sec_token is not None:
            self._sec_token = bytes(sec_token)


@pytest.mark.parametrize("initial_token", [b"existing-token", b""])
async def test_reconnect_keeps_token_or_refetches_when_missing(
    tmp_path: Path, initial_token: bytes
) -> None:
    new_token = bytes(range(80, 92))
    signer = _TokenBrokerSigner(token=new_token, cached_token=initial_token)
    session_path = tmp_path / "session.json"
    server = FakeQqServer()
    engine = make_engine(
        server,
        session_path,
        auto_login=True,
        signer=signer,
        sign_mode="auto",
        enable_signer=True,
        reconnect_attempts=1,
        reconnect_delay=0.01,
        offline_retry_interval=0.01,
        alive_interval=3600.0,
        heartbeat_interval=3600.0,
    )
    session = SessionData(
        platform="linux",
        qq_version=engine.profile.qq_version,
        qua=engine.profile.qua,
        uin=server.uin,
        uid="u_reconnect",
        nickname="Reconnect Tester",
        guid=TEST_GUID,
        device_name="QSICK-TEST",
        credentials=SessionCredentials(
            a2=b"a2",
            d2=b"d2",
            d2_key=b"k" * 16,
        ),
    )
    engine._session_data = session
    engine._active_signer = signer
    initial = _ReconnectClient(
        uin=session.uin,
        uid=session.uid,
        guid=session.guid,
        sec_token=initial_token,
    )
    opened: list[dict] = []

    async def fake_open(session_data, *, sec_token: bytes = b""):
        client = _ReconnectClient(
            uin=session_data.uin,
            uid=session_data.uid,
            guid=session_data.guid,
            sec_token=sec_token,
        )
        opened.append({"client": client, "sec_token": sec_token})
        return client

    async def fake_register(client, session_data) -> None:
        return None

    async def fake_close(client) -> None:
        client.closed = True

    async def hold_forever(client) -> None:
        await asyncio.Event().wait()

    monitor_calls = 0

    async def fake_monitor(client) -> None:
        nonlocal monitor_calls
        monitor_calls += 1
        if monitor_calls == 1:
            raise TransportError("network switched")
        await asyncio.Event().wait()

    engine._open_client = fake_open
    engine._register_with_refresh = fake_register
    engine._close_client = fake_close
    engine._keepalive = hold_forever
    engine._monitor = fake_monitor

    async def drive() -> None:
        engine._run_owner = asyncio.current_task()
        engine._client = initial
        await engine._mark_online(initial, session.nickname)
        await engine._online_loop(initial)

    task = asyncio.create_task(drive())
    try:
        await _wait_until(lambda: len(opened) == 1 and monitor_calls >= 2)
        restored = opened[0]["client"]
        assert opened[0]["sec_token"] == initial_token
        if initial_token:
            assert restored.sec_token == initial_token
            assert len(signer.start_calls) == 1
            assert signer.finish_calls == []
            assert restored.calls == []
        else:
            await _wait_until(lambda: restored.sec_token == new_token)
            assert len(signer.start_calls) == 1
            assert signer.start_calls[0]["uin"] == session.uin
            assert signer.finish_calls[0]["id"] == "exchange-id"
            assert signer.finish_calls[0]["response"] == b"synthetic-o3-response"
            assert restored.calls == [
                (SEC_TOKEN_COMMAND, b"synthetic-o3-request")
            ]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_engine_config_can_disable_sec_token_from_mapping() -> None:
    assert EngineConfig.from_source({}).enable_sec_token is True
    assert EngineConfig.from_source({"enable_sec_token": False}).enable_sec_token is False
    assert EngineConfig.from_source({}).sec_token_refresh_interval == 300.0
    disabled = EngineConfig.from_source({"sec_token_refresh_interval": 0}).normalized()
    assert disabled.sec_token_refresh_interval == 0.0
