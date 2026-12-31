"""Signature-instance control and meta events through the plugin surface."""
from __future__ import annotations

import asyncio
import inspect
import json

import pytest

from qsick.plugins.api import PermissionDenied, PluginContext
from qsick.plugins.host import LoadedPlugin
from qsick.plugins.manifest import PluginManifest
from qsick.signature.manager import SignatureManager


def _manifest(tmp_path, permissions):
    payload = {
        "id": "signature_contract",
        "name": "Signature Contract",
        "version": "1.0.0",
        "entry": "plugin.py:Demo",
        "tier": "standard",
        "permissions": permissions,
        "accounts": ["ALL"],
    }
    path = tmp_path / "signature_contract" / "basic.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return PluginManifest.load(path)


class _QrEngine:
    def __init__(self, on_state, on_event):
        self._on_state = on_state
        self._on_event = on_event
        self.refresh_calls = 0

    async def start(self):
        self._on_state({
            "phase": "qr_ready", "stage": "waiting_scan", "running": True,
            "logged_in": False, "qr_url": "https://example.test/qr",
        })

    def refresh_qr(self):
        self.refresh_calls += 1
        return True

    async def stop(self):
        return None


@pytest.mark.parametrize("method,args", [
    ("signature_status", ()),
    ("signature_qrcode", ()),
    ("signature_configure", ({"platform": "linux"},)),
    ("signature_start", ()),
    ("signature_stop", ()),
    ("signature_refresh_qr", ()),
    ("signature_delete", ()),
    ("signature_set_auto_login", (True,)),
    ("signature_set_status_command", (True,)),
])
async def test_every_signature_method_requires_signature_manage(runtime, tmp_path, method, args):
    ctx = PluginContext(runtime, _manifest(tmp_path, ["events.read"]))
    with pytest.raises(PermissionDenied):
        result = getattr(ctx, method)(*args)
        if inspect.isawaitable(result):
            await result


async def test_plugin_can_control_the_signature_instance(runtime, tmp_path):
    ctx = PluginContext(runtime, _manifest(tmp_path, ["signature.manage"]))
    assert ctx.signature_status()["configured"] is False

    status = await ctx.signature_configure({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    assert status["configured"] is True
    assert status["config"]["authorizekey_set"] is True
    assert "authorizekey" not in status["config"], "the qskey must never be echoed"

    assert ctx.signature_set_auto_login(True)["auto_login"] is True
    assert ctx.signature_set_status_command(True)["status_command"] is True

    holder = {}

    def factory(on_state, on_event):
        holder["engine"] = _QrEngine(on_state, on_event)
        return holder["engine"]

    runtime.signature._engine_factory = factory
    status = await ctx.signature_start()
    assert status["running"] is True
    assert status["phase"] == "qr_ready"
    qr = ctx.signature_qrcode()
    assert qr["stage"] == "qr_ready"
    assert qr["qr_url"] == "https://example.test/qr"

    status = await ctx.signature_refresh_qr()
    assert holder["engine"].refresh_calls == 1
    assert status["running"] is True

    assert (await ctx.signature_stop())["running"] is False
    assert (await ctx.signature_delete())["configured"] is False


@pytest.mark.asyncio
async def test_signature_manager_forwards_meta_events_without_qr_credentials(tmp_path):
    class MetaEngine:
        def __init__(self, on_state, on_event):
            self._on_state = on_state
            self._on_event = on_event

        async def start(self):
            self._on_event({
                "time": 1, "self_id": 0, "post_type": "meta_event",
                "meta_event_type": "signature_login", "sub_type": "qr_ready",
                "login": {
                    "phase": "qr_ready", "uin": "", "qr_url": "https://example.test/secret-qr",
                    "qr_data": "secret-data", "qr_image_png_b64": "secret-image",
                },
            })
            self._on_event({
                "time": 2, "self_id": 0, "post_type": "meta_event",
                "meta_event_type": "signature_push", "command": "trpc.test.Push",
                "sequence": 7, "ret_code": 0, "payload_b64": "AAEC",
            })

        async def stop(self):
            return None

    from qsick.config import RuntimeConfig

    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    manager = SignatureManager(config, engine_factory=MetaEngine)
    await manager.save_config({
        "platform": "linux", "protocol": "lagrange_v2",
        "authorizekey": "0123456789", "auto_login": False,
    })
    events = manager.events()
    await manager.start()
    try:
        first = await asyncio.wait_for(anext(events), 2)
        second = await asyncio.wait_for(anext(events), 2)
    finally:
        await manager.stop()

    assert first.cmd == "signature.meta" and first.kind == "meta"
    login_payload = json.loads(first.body)
    assert login_payload["post_type"] == "meta_event"
    assert login_payload["meta_event_type"] == "signature_login"
    for secret in ("qr_url", "qr_data", "qr_image_png_b64"):
        assert secret not in login_payload["login"]
    push_payload = json.loads(second.body)
    assert push_payload["meta_event_type"] == "signature_push"
    assert push_payload["command"] == "trpc.test.Push"
    assert push_payload["sequence"] == 7
    assert push_payload["ret_code"] == 0


async def test_signature_meta_reaches_plugins_and_clients(runtime, tmp_path):
    recorded = []

    class Recorder:
        def on_event(self, event, ctx):
            recorded.append(event)

    manifest = _manifest(tmp_path, ["events.read"])
    runtime.plugins._loaded["signature_meta_recorder"] = LoadedPlugin(
        manifest, Recorder(), PluginContext(runtime, manifest),
        "qsick_plugin_signature_meta_recorder", {},
    )
    published = []
    original_publish = runtime._publish

    async def spy(event, **kwargs):
        published.append(dict(event))
        await original_publish(event, **kwargs)

    runtime._publish = spy
    try:
        runtime.signature._on_engine_event({
            "time": 3, "self_id": 0, "post_type": "meta_event",
            "meta_event_type": "signature_login", "sub_type": "qr_ready",
            "login": {
                "phase": "qr_ready", "qr_url": "https://example.test/secret-qr",
                "qr_image_png_b64": "secret-image",
            },
        })
        for _ in range(200):
            if recorded and any(item.get("meta_event_type") == "signature_login"
                                for item in published):
                break
            await asyncio.sleep(0.01)

        assert any(item.get("meta_event_type") == "signature_login" for item in recorded)
        assert any(item.get("meta_event_type") == "signature_login" for item in published)
        delivered = next(item for item in published
                         if item.get("meta_event_type") == "signature_login")
        assert not any(key.startswith("qr_") for key in delivered.get("login", {}))
    finally:
        runtime._publish = original_publish
        runtime.plugins._loaded.pop("signature_meta_recorder", None)
