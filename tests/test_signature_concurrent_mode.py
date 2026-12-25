"""Normal mode runs the signature instance beside injected sessions."""

from __future__ import annotations

import asyncio

import pytest

from qsick.config import RuntimeConfig
from qsick.runtime import Runtime


class _ConcurrentEngine:
    """A small signature engine that logs in and emits one message."""

    def __init__(self, on_state, on_event):
        self._on_state = on_state
        self._on_event = on_event
        self.calls: list[tuple[str, dict]] = []
        self._task: asyncio.Task | None = None

    async def start(self):
        self._on_state({
            "phase": "online",
            "stage": "online",
            "running": True,
            "logged_in": True,
            "online": True,
            "uin": "123456789",
            "uid": "u_signature",
            "nickname": "Signature Tester",
        })
        self._task = asyncio.create_task(self._emit_message(), name="test-sig-message")

    async def _emit_message(self):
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
        payload = dict(params or {})
        self.calls.append((op, payload))
        if op == "group.list":
            return {
                "groups": [{
                    "group_id": 88001,
                    "group_name": "Signature Group",
                    "member_count": 1,
                    "max_member_count": 10,
                    "remark": "sig",
                    "create_time": 1700000000,
                    "description": "signature-only group",
                    "question": "q",
                    "announcement": "a",
                }]
            }
        return {"message_id": 99}


def _config(tmp_path) -> RuntimeConfig:
    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    config.transport.mode = "mock"
    config.headless_root = str(tmp_path / "headlessClient")
    config.log.level = "WARN"
    config.plugins.enabled = False
    # Action handlers cache per op, not per account.  Disable that cache so
    # this test really exercises both transports rather than the first reply.
    config.onebot.cache_seconds = 0.0
    return config


@pytest.mark.asyncio
async def test_signature_instance_runs_alongside_injected_runtime(tmp_path):
    runtime = Runtime(_config(tmp_path))
    holder: dict[str, _ConcurrentEngine] = {}

    def factory(on_state, on_event):
        engine = _ConcurrentEngine(on_state, on_event)
        holder["engine"] = engine
        return engine

    runtime.signature._engine_factory = factory

    async def _noop_report(uin):
        return None

    runtime.signature._report_login = _noop_report
    await runtime.signature.save_config({
        "platform": "linux",
        "protocol": "lagrange_v2",
        "authorizekey": "0123456789",
        "auto_login": True,
    })

    await runtime.start(serve=False)
    try:
        for _ in range(300):
            signature_login = runtime._logins.get("signature")
            cached = runtime.cache_store.get(4242)
            if (
                runtime.signature.status()["logged_in"]
                and signature_login is not None
                and signature_login.logged_in
                and cached is not None
            ):
                break
            await asyncio.sleep(0.01)

        # Normal mode still has its injected (mock) instance, and the
        # signature instance is now a second live account.
        injected = runtime._logins.get("C0")
        signature = runtime._logins.get("signature")
        assert injected is not None and injected.logged_in
        assert signature is not None and signature.logged_in
        assert signature.uin == "123456789"
        kinds = {item["kind"] for item in runtime.online_accounts()}
        assert {"headless", "signature"} <= kinds
        assert "123456789" in runtime._active_accounts()
        assert runtime.account_status("123456789")["online"] is True

        # The signature event was consumed through the normal-mode event
        # consumer, not just through its own status object.
        assert runtime.cache_store.get(4242) is not None

        # Actions route per account: injected account -> mock transport,
        # signature account -> signature engine.
        injected_groups = await runtime.invoke(
            "get_group_list", {"account": "10001"}
        )
        assert injected_groups["status"] == "ok"
        assert injected_groups["data"][0]["group_id"] == 30001

        signature_groups = await runtime.invoke(
            "get_group_list", {"account": "123456789"}
        )
        assert signature_groups["status"] == "ok"
        assert signature_groups["data"][0]["group_id"] == 88001
        assert any(
            op == "group.list" and params.get("account") == "123456789"
            for op, params in holder["engine"].calls
        )
    finally:
        await runtime.stop()
