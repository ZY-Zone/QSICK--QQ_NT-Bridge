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
