"""Offline tests for the 0x210/349 online-device snapshot."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.messaging import MSG_PUSH_COMMAND, MessageLayer
from qsick.signature.protocol.proto import pb_message, pb_string, pb_varint
from qsick.signature.protocol.sso import AppProfile


def _device(app_id: int, instance_id: int, client_type: int, name: str) -> bytes:
    return (
        pb_varint(1, app_id)
        + pb_varint(2, instance_id)
        + pb_varint(3, client_type)
        + pb_varint(4, 3)
        + pb_string(5, name)
    )


def _online_push(devices: list[bytes]) -> bytes:
    notify = b"".join(pb_message(5, device) for device in devices)
    body = pb_message(2, notify)
    content = (
        pb_varint(1, 528)
        + pb_varint(2, 349)
        + pb_varint(5, 800)
        + pb_varint(6, 1700000000)
    )
    common = pb_message(2, content) + pb_message(3, body)
    return pb_message(1, common)


def _push(devices: list[bytes]) -> SimpleNamespace:
    return SimpleNamespace(command=MSG_PUSH_COMMAND, payload=_online_push(devices))


async def test_online_device_push_is_cached_and_deduplicated() -> None:
    emitted: list[dict] = []
    layer = MessageLayer(AppProfile.for_platform("linux"), emitted.append)
    assert layer.online_devices is None
    assert layer.handle_push(_push([
        _device(1001, 202, 1, "DESKTOP"),
        _device(1001, 203, 0x14702, "Phone"),
        _device(1001, 204, 7, "Duplicate Phone"),
        _device(1002, 205, 8, "Pad"),
    ]))
    snapshot = layer.online_devices
    assert snapshot is not None
    assert [(item["device_kind"], item["device_name"], item["client_type"]) for item in snapshot] == [
        ("computer", "DESKTOP", 1),
        ("phone", "Phone", 2),
        ("pad", "Pad", 8),
    ]
    assert emitted == []


async def test_push_params_online_devices_use_legacy_shape() -> None:
    def device(instance: int, client_type: int, name: str) -> bytes:
        return (
            pb_varint(1, instance)
            + pb_varint(2, client_type)
            + pb_varint(4, 3)
            + pb_string(5, "Windows")
            + pb_varint(6, client_type)
            + pb_string(7, name)
        )

    payload = (
        pb_message(4, device(301, 1, "Windows PC"))
        + pb_message(4, device(302, 6, "Android Phone"))
        + pb_message(4, device(303, 7, "Duplicate Phone"))
    )
    emitted: list[dict] = []
    layer = MessageLayer(AppProfile.for_platform("linux"), emitted.append)
    assert layer.handle_push_params(payload)
    snapshot = layer.online_devices
    assert snapshot is not None
    assert [(item["device_name"], item["device_kind"], item["app_id"]) for item in snapshot] == [
        ("Windows PC", "computer", 0),
        ("Android Phone", "phone", 0),
    ]


async def test_online_clients_action_uses_cached_snapshot(tmp_path: Path) -> None:
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = SimpleNamespace(connected=True)
    engine._state["logged_in"] = True
    engine._messages.handle_push(_push([
        _device(1001, 202, 1, "DESKTOP"),
        _device(1002, 203, 4, "Phone"),
    ]))
    result = await engine.send("online.clients", {})
    assert result["clients"] == [
        {"app_id": 1001, "device_name": "DESKTOP", "device_kind": "电脑"},
        {"app_id": 1002, "device_name": "Phone", "device_kind": "手机"},
    ]


async def test_online_clients_is_empty_before_snapshot(tmp_path: Path) -> None:
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = SimpleNamespace(connected=True)
    engine._state["logged_in"] = True
    try:
        await engine.send("online.clients", {})
    except Exception as exc:  # noqa: BLE001
        assert "snapshot has not been observed" in str(exc)
    else:
        raise AssertionError("online.clients should require an observed snapshot")
