"""Signature mode keeps a verified login offline while the network is away."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from qsick.config import RuntimeConfig
from qsick.signature.manager import SignatureManager
from qsick.signature.protocol.engine import EngineConfig, QrLoginEngine
from qsick.signature.protocol.errors import TransportError
from qsick.signature.protocol.session import SessionCredentials, SessionData


def _runtime_config(tmp_path) -> RuntimeConfig:
    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    config.transport.mode = "mock"
    config.headless_root = str(tmp_path / "headlessClient")
    config.log.level = "WARN"
    return config


def test_manager_projects_logged_in_offline_without_an_error(tmp_path):
    manager = SignatureManager(_runtime_config(tmp_path))
    manager._on_engine_state({
        "phase": "offline",
        "stage": "reconnecting",
        "running": True,
        "logged_in": True,
        "online": False,
        "uin": "123456789",
        "nickname": "Tester",
        "error": None,
    })

    status = manager.status()
    assert status["running"] is True
    assert status["logged_in"] is True
    assert status["online"] is False
    assert status["phase"] == "offline"
    assert status["error"] == ""
    assert manager.login.online is False


@pytest.mark.asyncio
async def test_connection_loss_keeps_login_state_and_reconnects(tmp_path):
    """A network drop after login must not turn into an error/stop state.

    Reconnect attempts are scripted: the first importable client fails with a
    network error, the next one succeeds.  `reconnect_attempts=1` means the
    second, still-failing attempt is the offline retry budget; the state must
    remain logged-in/offline until the network is explicitly restored.
    """

    session_path = tmp_path / "signature" / "session.json"
    states: list[dict] = []
    engine = QrLoginEngine(
        EngineConfig(
            platform="linux",
            protocol="lagrange_v2",
            qskey="",
            auto_login=True,
            sign_mode="off",
            enable_signer=False,
            ui_beacon=False,
            ui_rdt=False,
            ui_ntp=False,
            ui_emoji=False,
            reconnect_attempts=1,
            reconnect_delay=0.01,
            offline_retry_interval=0.02,
            alive_interval=3600.0,
            heartbeat_interval=3600.0,
            device_name="QSICK-OFFLINE",
        ),
        session_path=session_path,
        on_state=states.append,
    )
    session = SessionData(
        platform="linux",
        qq_version=engine.profile.qq_version,
        qua=engine.profile.qua,
        uin=123456789,
        uid="u_offline",
        nickname="Tester",
        guid=engine._identity_guid,
        device_name="QSICK-OFFLINE",
        credentials=SessionCredentials(
            a2=b"a2", d2=b"d2", d2_key=b"k" * 16
        ),
    )

    offline_attempts = {"count": 0}
    network_restored = asyncio.Event()
    initial = SimpleNamespace(connected=True, uin=123456789, uid="u_offline")

    async def fake_open(session_data):
        offline_attempts["count"] += 1
        if not network_restored.is_set():
            raise TransportError("network still down")
        return SimpleNamespace(connected=True, uin=123456789, uid="u_offline")

    async def fake_register(client):
        return None

    async def fake_close(client):
        return None

    async def hold_forever(client):
        await asyncio.Event().wait()

    monitor_calls = {"count": 0}

    async def fake_monitor(client):
        monitor_calls["count"] += 1
        if monitor_calls["count"] == 1:
            raise TransportError("network switched")
        await hold_forever(client)

    engine._open_client = fake_open
    engine._register_online = fake_register
    engine._close_client = fake_close
    engine._keepalive = hold_forever
    engine._monitor = fake_monitor

    async def drive():
        engine._run_owner = asyncio.current_task()
        engine._session_data = session
        engine._client = initial
        await engine._mark_online(initial, "Tester")
        await engine._online_loop(initial)

    task = asyncio.create_task(drive())
    try:
        offline_state = None
        for _ in range(300):
            offline_state = next(
                (state for state in states
                 if state.get("phase") == "offline" and state.get("logged_in")),
                None,
            )
            if offline_state is not None and offline_attempts["count"] >= 2:
                break
            await asyncio.sleep(0.01)

        assert offline_state is not None
        assert offline_state["running"] is True
        assert offline_state["logged_in"] is True
        assert offline_state["online"] is False
        assert offline_state["error"] is None
        assert engine.snapshot()["phase"] == "offline"
        assert engine.snapshot()["online"] is False
        # This attempt is already past reconnect_attempts=1: the instance is
        # still retrying instead of failing.
        assert offline_attempts["count"] >= 2

        network_restored.set()
        for _ in range(300):
            snapshot = engine.snapshot()
            if snapshot["phase"] == "online" and snapshot["online"]:
                break
            await asyncio.sleep(0.01)
        snapshot = engine.snapshot()
        assert snapshot["phase"] == "online"
        assert snapshot["logged_in"] is True
        assert snapshot["online"] is True
        assert snapshot["running"] is True
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
