"""End-to-end QR/login/online tests against the synthetic QQ SSO server."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from qsick.signature.protocol import (
    EngineConfig,
    QrLoginEngine,
    SignerUnavailable,
    SessionCredentials,
    SessionData,
    SessionStore,
)
from qsick.signature.protocol.ntlogin import (
    EASY_LOGIN_COMMAND,
    KEY_EXCHANGE_COMMAND,
)

from signature_protocol_helpers import FakeQqServer

TEST_GUID = bytes(range(16))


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
