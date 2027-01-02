"""The single pure-protocol signature instance: config, lifecycle and UI hooks."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from qsick.config import RuntimeConfig
from qsick.signature.config import SignatureConfig
from qsick.signature.manager import SignatureManager
from qsick.signature.store import SignatureStore
from qsick.runtime import Runtime
from qsick.webui.app import create_app

ROOT = Path(__file__).resolve().parents[1]


def _config(tmp_path, mode: str = "signature") -> RuntimeConfig:
    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    config.transport.mode = mode
    config.headless_root = str(tmp_path / "headlessClient")
    return config


def test_signature_config_roundtrips_without_exposing_qskey(tmp_path):
    store = SignatureStore(_config(tmp_path))
    saved = store.save(SignatureConfig(
        platform="Linux",
        protocol="Lagrangev1",
        authorizekey="0123456789",
        server_url="",
        advanced={"qq_version": "", "qua": "", "proxy": "", "display_name": "测试"},
    ))

    assert saved.platform == "linux"
    assert saved.protocol == "lagrange_v1"
    assert saved.authorizekey == "0123456789"
    assert store.load() == saved
    public = saved.public_dict()
    assert "authorizekey" not in public
    assert public["authorizekey_set"] is True
    assert json.dumps(public, ensure_ascii=False).find("0123456789") == -1


def test_deleting_signature_instance_removes_registration_history(tmp_path):
    store = SignatureStore(_config(tmp_path))
    store.known_uins_path.write_text(
        '{"version": 1, "uins": ["12345"]}\n', encoding="utf-8"
    )

    assert store.delete() is True
    assert not store.instance_path.exists()
    assert not store.session_path.exists()
    assert not store.known_uins_path.exists()


def test_qskey_login_report_url_uses_the_selected_protocol_root():
    base = SignatureConfig(
        platform="linux", protocol="lagrange_v2", authorizekey="0123456789",
        server_url="https://example.test/milky/",
    )
    onebot = SignatureConfig(
        platform="linux", protocol="onebot", authorizekey="0123456789",
        server_url="https://example.test/onebot",
    )
    assert SignatureManager._login_report_url(base) == "https://example.test/milky/api/sign/login-report"
    assert SignatureManager._login_report_url(onebot) == "https://example.test/onebot/api/sign/login-report"


@pytest.mark.asyncio
async def test_editing_without_a_new_qskey_keeps_the_saved_key(tmp_path):
    manager = SignatureManager(_config(tmp_path))
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "server_url": "",
    })
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "", "server_url": "https://example.test",
        "advanced": {"display_name": "改名"},
    })
    assert manager.config is not None
    assert manager.config.authorizekey == "0123456789"
    assert manager.config.server_url == "https://example.test"
    assert manager.config.advanced.display_name == "改名"


@pytest.mark.asyncio
async def test_signing_policy_and_ssoheartbeat_are_saved_in_advanced(tmp_path):
    manager = SignatureManager(_config(tmp_path))
    await manager.save_config({
        "platform": "linux",
        "protocol": "lagrange_v2",
        "authorizekey": "0123456789",
        "advanced": {
            "sign_policy": "maximum",
            "sign_ssoheartbeat": True,
            "ssoheartbeat_interval": 480,
            "ssoheartbeat_follow_server": False,
        },
    })
    assert manager.config is not None
    assert manager.config.advanced.sign_policy == "maximum"
    assert manager.config.advanced.sign_ssoheartbeat is True
    assert manager.config.advanced.ssoheartbeat_interval == 480.0
    assert manager.config.advanced.ssoheartbeat_follow_server is False
    public = manager.config.public_dict()["advanced"]
    assert public["sign_policy"] == "maximum"
    assert public["sign_ssoheartbeat"] is True
    assert public["ssoheartbeat_interval"] == 480.0
    assert public["ssoheartbeat_follow_server"] is False


class _FakeEngine:
    def __init__(self, on_state, on_event):
        self._on_state = on_state
        self._on_event = on_event

    async def start(self):
        self._on_state({"phase": "qr_ready", "qr_url": "https://example.test/qr"})
        self._on_state({
            "phase": "online", "uin": "123456789", "nickname": "Tester",
            "logged_in": True, "online": True,
        })

    async def stop(self):
        return None


class _RefreshableQrEngine:
    def __init__(self, on_state, on_event):
        self._on_state = on_state
        self._on_event = on_event
        self.refresh_calls = 0

    async def start(self):
        self._on_state({
            "phase": "qr_ready", "stage": "waiting_scan", "running": True,
            "logged_in": False, "qr_url": "https://example.test/qr",
        })
        self._on_state({
            "phase": "qr_expired", "stage": "qr_expired", "running": True,
            "logged_in": False, "error": None, "error_code": None,
            "qr_url": None, "qr_data": None, "qr_image_png_b64": None,
            "qr_created_at": None, "qr_expires_at": None,
        })

    def refresh_qr(self):
        self.refresh_calls += 1
        return True

    async def stop(self):
        return None


class _MessageEngine(_FakeEngine):
    async def start(self):
        self._on_event({
            "qsick_cmd": "message.group",
            "payload": {
                "message_id": 42, "seq": 7, "time": 1700000000,
                "chat": {"type": "group", "id": 12345},
                "sender": {"uin": 10001, "nickname": "Alice"},
                "elements": [{"type": "text", "data": {"text": "hi"}}],
                "account": "10001",
            },
        })


class _RuntimeMessageEngine:
    def __init__(self, on_state, on_event):
        self._on_state = on_state
        self._on_event = on_event
        self._task = None
        self.calls = []

    async def start(self):
        self._on_state({
            "phase": "online", "stage": "online", "running": True,
            "logged_in": True, "uin": "123456789", "uid": "u_123",
            "nickname": "Tester",
        })
        self._task = asyncio.create_task(self._later())

    async def _later(self):
        await asyncio.sleep(0.05)
        self._on_event({
            "qsick_cmd": "message.group",
            "payload": {
                "message_id": 4242, "seq": 17, "time": 1700000000,
                "chat": {"type": "group", "id": 12345},
                "sender": {"uin": 10001, "uid": "u_10001", "nickname": "Alice"},
                "elements": [{"type": "text", "data": {"text": "hello"}}],
                "account": "123456789",
            },
        })

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def send(self, op, params=None):
        self.calls.append((op, dict(params or {})))
        return {"message_id": 99, "message_seq": 5}


@pytest.mark.asyncio
async def test_fake_engine_login_updates_status_and_emits_a_login_event(tmp_path):
    manager = SignatureManager(
        _config(tmp_path),
        engine_factory=lambda on_state, on_event: _FakeEngine(on_state, on_event),
    )
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": True,
    })
    events = manager.events()
    waiter = asyncio.create_task(anext(events))
    await manager.start()
    event = await asyncio.wait_for(waiter, 2)

    assert event.cmd == "login"
    assert event.kind == "login"
    assert event.instance == "signature"
    payload = json.loads(event.body)
    assert payload["logged_in"] is True
    assert payload["uin"] == "123456789"
    status = manager.status()
    assert status["logged_in"] is True
    assert status["account"]["uin"] == "123456789"
    assert status["config"]["authorizekey_set"] is True
    assert manager.online_row()["kind"] == "signature"
    assert manager.status_command_uins() == {"123456789"}
    await manager.stop()


@pytest.mark.asyncio
async def test_qr_expired_keeps_manager_running_and_refresh_reaches_engine(tmp_path):
    holder = {}

    def factory(on_state, on_event):
        holder["engine"] = _RefreshableQrEngine(on_state, on_event)
        return holder["engine"]

    manager = SignatureManager(_config(tmp_path), engine_factory=factory)
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    await manager.start()
    status = manager.status()
    assert status["running"] is True
    assert status["phase"] == "qr_expired"
    assert status["error"] == ""
    assert status["qr"] == ""

    await manager.refresh_qr()
    assert holder["engine"].refresh_calls == 1
    await manager.stop()


@pytest.mark.asyncio
async def test_signature_api_can_start_in_normal_mode(tmp_path):
    config = _config(tmp_path, mode="mock")
    runtime = Runtime(config)
    runtime.signature._engine_factory = lambda on_state, on_event: _FakeEngine(
        on_state, on_event
    )
    async def _noop_report(uin):
        return None
    runtime.signature._report_login = _noop_report
    await runtime.signature.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    await runtime.start(serve=False)
    try:
        assert runtime.signature.status()["running"] is False
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime)),
            base_url="http://ui",
        ) as web:
            response = await web.post("/api/signature-instance/start")
    finally:
        await runtime.stop()
    assert response.status_code == 200
    assert response.json()["status"]["running"] is True


@pytest.mark.asyncio
async def test_signature_qr_refresh_api_reaches_running_engine(tmp_path):
    config = _config(tmp_path, mode="mock")
    runtime = Runtime(config)
    holder = {}

    def factory(on_state, on_event):
        holder["engine"] = _RefreshableQrEngine(on_state, on_event)
        return holder["engine"]

    runtime.signature._engine_factory = factory

    async def _noop_report(uin):
        return None

    runtime.signature._report_login = _noop_report
    await runtime.signature.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    await runtime.start(serve=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime)),
            base_url="http://ui",
        ) as web:
            started = await web.post("/api/signature-instance/start")
            assert started.status_code == 200
            refresh = await web.post("/api/signature-instance/qr/refresh")
    finally:
        await runtime.stop()
    assert refresh.status_code == 200
    body = refresh.json()
    assert body["ok"] is True
    assert body["status"]["running"] is True
    assert body["status"]["phase"] == "qr_expired"
    assert holder["engine"].refresh_calls == 1


@pytest.mark.asyncio
async def test_signature_config_api_masks_qskey_and_updates_switches(tmp_path):
    config = _config(tmp_path, mode="mock")
    runtime = Runtime(config)
    await runtime.start(serve=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime)),
            base_url="http://ui",
        ) as web:
            created = await web.post("/api/signature-instance/config", json={
                "platform": "linux", "protocol": "lagrange_v2",
                "authorizekey": "0123456789",
            })
            assert created.status_code == 200
            assert "0123456789" not in created.text
            assert created.json()["status"]["config"]["authorizekey_set"] is True
            qs = await web.post("/api/signature-instance/status-command", json={"enabled": False})
            assert qs.status_code == 200
            assert qs.json()["status"]["status_command"] is False
            auto = await web.post("/api/signature-instance/auto-login", json={"enabled": False})
            assert auto.status_code == 200
            assert auto.json()["status"]["auto_login"] is False
            page = await web.get("/api/signature-instance")
            assert "0123456789" not in page.text
            deleted = await web.post("/api/signature-instance/delete")
            assert deleted.status_code == 200
            assert deleted.json()["status"]["configured"] is False
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_signature_message_reaches_the_shared_runtime_cache(tmp_path):
    config = _config(tmp_path, mode="signature")
    runtime = Runtime(config)
    holder = {}

    def factory(on_state, on_event):
        holder["engine"] = _RuntimeMessageEngine(on_state, on_event)
        return holder["engine"]

    runtime.signature._engine_factory = factory

    async def _noop_report(uin):
        return None

    runtime.signature._report_login = _noop_report
    await runtime.signature.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": True,
    })
    await runtime.start(serve=False)
    try:
        cached = None
        for _ in range(100):
            cached = runtime.cache_store.get(4242)
            if cached is not None:
                break
            await asyncio.sleep(0.02)
        assert cached is not None
        assert cached.text == "hello"
        assert "signature" in runtime.instances.names()
        online = runtime.online_accounts()
        assert any(item["instance"] == "signature" and item["account"] == "123456789"
                   for item in online)
        assert "123456789" in runtime.status_command_accounts()
        sent = await runtime.invoke("send_group_msg", {
            "group_id": 12345, "message": "ok", "account": "123456789",
        })
        assert sent["status"] == "ok"
        assert sent["data"]["message_id"] == 99
        holder["engine"].calls.clear()
        answered = await runtime.answer_status_command({
            "post_type": "message", "message_type": "group", "self_id": "123456789",
            "group_id": 12345, "user_id": 10001, "target_id": 12345,
            "message": [{"type": "text", "data": {"text": "#QS"}}],
        })
        assert answered is True
        sends = [params for op, params in holder["engine"].calls if op == "message.send"]
        assert sends
        assert sends[-1]["chat"] == {"type": "group", "id": 12345}
        assert sends[-1]["account"] == "123456789"
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_protocol_message_envelope_becomes_a_qsick_packet_event(tmp_path):
    manager = SignatureManager(
        _config(tmp_path),
        engine_factory=lambda on_state, on_event: _MessageEngine(on_state, on_event),
    )
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    events = manager.events()
    waiter = asyncio.create_task(anext(events))
    await manager.start()
    event = await asyncio.wait_for(waiter, 2)
    assert event.cmd == "message.group"
    assert event.kind == "message"
    assert event.instance == "signature"
    body = json.loads(event.body)
    assert body["chat"]["id"] == 12345
    assert body["elements"][0]["data"]["text"] == "hi"
    await manager.stop()


@pytest.mark.asyncio
async def test_signature_mode_disables_pipe_session_buttons(tmp_path):
    config = _config(tmp_path, mode="mock")
    runtime = Runtime(config)
    await runtime.start(serve=False)
    try:
        # Render one page in signature mode. The page only reads the mode and
        # manager state; it does not need a live engine.
        runtime.config.transport.mode = "signature"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime)),
            base_url="http://ui",
        ) as web:
            page = (await web.get("/accounts")).text
    finally:
        await runtime.stop()
    assert 'id="signature-instance"' in page
    assert 'data-signature-mode="1"' in page
    assert 'id="pipe-start" disabled' in page
    assert '"/api/signature-instance/qr/refresh"' in page
    assert 'id="signature-sign-policy"' in page
    assert '<option value="whitelist" selected>' in page
    assert '<option value="maximum">' in page
    assert 'id="signature-sign-ssoheartbeat" type="checkbox">' in page
    assert 'id="signature-ssoheartbeat-interval" type="number" min="15" step="1" value="360">' in page
    assert 'id="signature-ssoheartbeat-follow-server" type="checkbox" checked>' in page
    assert 'id="signature-ui-beacon" type="checkbox" checked>' in page
    assert 'id="signature-ui-beacon-interval" type="number" min="1" step="1" value="600">' in page
    assert 'id="signature-msf-timeout" type="number" min="0.05" step="any" value="3.0">' in page
    assert 'id="signature-ui-network-timeout" type="number" min="0.05" step="any" value="10">' in page
    assert 'value="0WEB04SGH543EALS"' in page


@pytest.mark.asyncio
async def test_normal_mode_keeps_pipe_controls_and_signature_offline_status(tmp_path):
    config = _config(tmp_path, mode="mock")
    runtime = Runtime(config)
    await runtime.start(serve=False)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime)),
            base_url="http://ui",
        ) as web:
            page = (await web.get("/accounts")).text
    finally:
        await runtime.stop()
    assert 'data-signature-mode="0"' in page
    assert 'id="pipe-start" disabled' not in page
    assert "请以签名模式启动 QSICK" not in page
    assert "已登录·离线" in page


@pytest.mark.asyncio
async def test_can_send_image_advertises_the_signature_account() -> None:
    from qsick.onebot.actions.system.can_send_image import _handle

    class Signature:
        def status(self):
            return {"account": {"uin": "3905548034"}}

    def context(transport: str, self_id: int, signature=None):
        runtime = SimpleNamespace(signature=signature) if signature is not None else None
        return SimpleNamespace(
            transport=SimpleNamespace(name=transport),
            runtime=runtime,
            self_id=self_id,
        )

    assert (await _handle(context("signature", 3905548034)))["yes"] is True
    assert (await _handle(context("mock", 0)))["yes"] is True
    # In normal mode the signature account is executed through the injected
    # transport's facade, whose name is not "signature".
    assert (await _handle(context("headless", 3905548034, Signature())))["yes"] is True
    assert (await _handle(context("headless", 2208948865, Signature())))["yes"] is False


@pytest.mark.asyncio
async def test_can_send_record_advertises_the_signature_account() -> None:
    from qsick.onebot.actions.system.can_send_record import _handle

    class Signature:
        def status(self):
            return {"account": {"uin": "3905548034"}}

    def context(transport: str, self_id: int, signature=None):
        runtime = SimpleNamespace(signature=signature) if signature is not None else None
        return SimpleNamespace(
            transport=SimpleNamespace(name=transport),
            runtime=runtime,
            self_id=self_id,
        )

    assert (await _handle(context("signature", 3905548034)))["yes"] is True
    assert (await _handle(context("mock", 0)))["yes"] is True
    assert (await _handle(context("headless", 3905548034, Signature())))["yes"] is True
    assert (await _handle(context("headless", 2208948865, Signature())))["yes"] is False


@pytest.mark.asyncio
async def test_signature_olpush_bridge_event_reaches_feed_packet(runtime) -> None:
    from qsick.transport.base import PacketEvent

    calls = []

    async def fake_feed(
        data: bytes,
        *,
        instance: str = "",
        account: str = "",
        gray_tip_channel: bool = True,
    ):
        calls.append((data, instance, account, gray_tip_channel))
        return 0

    runtime.feed_packet = fake_feed
    await runtime._dispatch_event(
        PacketEvent(
            cmd="olpush.push",
            body=json.dumps({"data_hex": "0a00"}).encode(),
            instance="signature",
            account="123456789",
        )
    )
    assert calls == [(b"\x0a\x00", "signature", "123456789", False)]


def test_signature_cli_flag_selects_the_signature_transport():
    from qsick.__main__ import apply_args, build_parser

    config = RuntimeConfig(data_dir="unused")
    args = build_parser().parse_args(["--signature"])
    assert apply_args(config, args).transport.mode == "signature"


def test_signature_launcher_gate_skips_the_qq_client_check():
    spec = importlib.util.spec_from_file_location("qsick_packaging_launcher_sig", ROOT / "packaging" / "launcher.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    config = RuntimeConfig()
    config.transport.mode = "headless"
    assert module.runtime_gate_needed(config, ["--signature"]) is False
    assert module.runtime_gate_needed(config, []) is True


def test_signature_launcher_main_skips_the_client_gate(monkeypatch):
    spec = importlib.util.spec_from_file_location("qsick_packaging_launcher_sig_main", ROOT / "packaging" / "launcher.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    seen = []
    monkeypatch.setattr(module, "app_dir", lambda: ROOT)
    monkeypatch.setattr(module, "redirect_streams", lambda root: ROOT / "logs" / "console.log")
    monkeypatch.setattr(module, "resolve_src", lambda root: ROOT / "src")
    monkeypatch.setattr(module, "qsick_is_running", lambda host, port: False)
    monkeypatch.setattr(module, "ensure_client_ready",
                        lambda *args, **kwargs: pytest.fail("signature mode must not check QQNT/pipe"))
    monkeypatch.setattr(module, "schedule_browser", lambda url: None)
    import qsick.__main__ as qsick_main_module

    monkeypatch.setattr(qsick_main_module, "main", lambda arguments: seen.append(list(arguments)) or 0)
    assert module.main(["--signature"]) == 0
    assert seen == [["--signature"]]
