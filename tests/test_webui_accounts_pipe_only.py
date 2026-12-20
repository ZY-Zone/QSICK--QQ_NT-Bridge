"""账户页只保留 pipe session：headless 的创建与逐实例维护已从 WebUI 移除。

这组用例守住移除结果，防止以后把「新建实例」按钮、实例表或
``/api/accounts`` 端点又加回来。
"""

from __future__ import annotations

import httpx
import pytest

from qsick.config import RuntimeConfig
from qsick.runtime import Runtime
from qsick.webui.app import create_app


@pytest.fixture()
async def runtime(tmp_path):
    config = RuntimeConfig(data_dir=str(tmp_path / "data"))
    config.transport.mode = "mock"
    config.headless_root = str(tmp_path / "headlessClient")
    instance = Runtime(config)
    await instance.start(serve=False)
    try:
        yield instance
    finally:
        await instance.stop()


def _client(runtime: Runtime) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(runtime)),
        base_url="http://ui",
    )


async def test_accounts_page_only_manages_pipe_sessions(runtime: Runtime):
    async with _client(runtime) as web:
        page = await web.get("/accounts")

    assert page.status_code == 200
    assert "pipe session" in page.text
    # 移除的入口与 headless 实例表都不该再出现。
    assert "新建实例" not in page.text
    assert "accounts-list" not in page.text
    assert "/api/accounts" not in page.text


async def test_headless_management_endpoints_are_gone(runtime: Runtime):
    async with _client(runtime) as web:
        assert (await web.get("/api/accounts")).status_code == 404
        assert (await web.post("/api/accounts", json={})).status_code == 404
        assert (await web.get("/partials/accounts")).status_code == 404
        assert (await web.get("/accounts/C0/login")).status_code == 404
        assert (await web.post("/api/accounts/C0/auto-start", json={"enabled": True})).status_code == 404
        assert (await web.post("/api/accounts/C0/auto-relogin", json={"enabled": True})).status_code == 404
        assert (await web.post("/api/accounts/C0/start")).status_code == 404
        assert (await web.delete("/api/accounts/C0")).status_code == 404


async def test_pipe_session_qr_button_and_page(runtime: Runtime, tmp_path):
    from qsick import headless

    directory = headless.session_dll_dir(runtime.config.headless_root) / "abcd"
    directory.mkdir(parents=True)
    (directory / headless.PIPE_DLL_CONFIG).write_text(
        '{"session": {"tmp_id": "abcd", "port": 7540}, "port": 7540}',
        encoding="utf-8",
    )
    (directory / "qrcode.txt").write_text("data:image/png;base64,AAAA", encoding="utf-8")
    (directory / "login-boot.json").write_text(
        '{"stage": "waiting_qrcode", "uin": ""}', encoding="utf-8")

    async with _client(runtime) as web:
        page = await web.get("/accounts")
        data = await web.get("/api/sessions/abcd/qrcode")
        qr_page = await web.get("/sessions/abcd/qr")

    assert "登录二维码" in page.text
    assert "/sessions/" in page.text
    assert data.status_code == 200
    assert data.json()["qr"].endswith("AAAA")
    assert qr_page.status_code == 200
    assert '"/api/sessions/"' in qr_page.text
    assert "/qrcode" in qr_page.text


async def test_sessions_api_exposes_the_kicked_badge_state(runtime: Runtime, monkeypatch):
    from qsick import headless as headless_mod
    from qsick.transport.session_link import SessionLink

    item = {"tmp_id": "abcd", "port": 7540, "nowport": 7540}
    monkeypatch.setattr(headless_mod, "read_session_dirs", lambda *a, **k: [item])
    runtime._session_list = [item]
    link = SessionLink(7540, "tok", name="abcd")
    link.state.connected = True
    link.state.uin = "10001"
    link.state.kicked = True
    link.state.kick_reason = "账号已在其他设备登录"
    link.state.security_kicked = True
    runtime._links["abcd"] = link

    async with _client(runtime) as web:
        response = await web.get("/api/sessions")

    row = response.json()["sessions"][0]
    assert row["kicked"] is True
    assert row["kick_reason"] == "账号已在其他设备登录"
    assert row["security_kicked"] is True
