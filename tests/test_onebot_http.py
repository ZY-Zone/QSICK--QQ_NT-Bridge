from __future__ import annotations

import httpx
import pytest
from starlette.testclient import TestClient

from qsick.config import RuntimeConfig
from qsick.onebot.server import create_app
from qsick.runtime import Runtime


async def _client(runtime) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app(runtime))
    return httpx.AsyncClient(transport=transport, base_url="http://onebot")


async def test_post_action_ok(runtime):
    async with await _client(runtime) as client:
        response = await client.post(
            "/", json={"action": "send_group_msg", "params": {"group_id": 30001, "message": "hi"}, "echo": 7}
        )
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["echo"] == 7
    assert payload["data"]["message_id"] > 0


async def test_get_action_ok(runtime):
    """The query-string form lives at `/action`, the standard address.

    It used to answer on the configured HTTP path too, but that GET now belongs to the SSE stream:
    OneBot v11 serves actions and events on one URL, split by method (POST = action, GET = stream).
    Both cannot own GET, and the stream is the one clients ask for by URL.
    """
    async with await _client(runtime) as client:
        response = await client.get("/action", params={"action": "get_login_info"})
    payload = response.json()
    assert payload["data"]["user_id"] == 10001


async def test_get_group_detail_info_reuses_group_info(runtime):
    async with await _client(runtime) as client:
        response = await client.get(
            "/action", params={"action": "get_group_detail_info", "group_id": 30001}
        )
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["data"]["group_id"] == 30001
    assert payload["data"]["group_name"]


async def test_get_on_the_http_path_is_served_by_the_stream(runtime):
    """The configured path's GET belongs to SSE, not to a JSON action reply.

    Checked against the route table rather than by opening the stream: a streaming response never
    finishes, so any client that reads it to the end (which is what leaving a `stream()` block
    does) waits forever. `test_sse_path.py` covers the mounting rules in detail.
    """
    from qsick.onebot.server import create_app

    app = create_app(runtime)
    get_endpoints = {route.endpoint.__name__ for route in app.routes
                     if getattr(route, "path", "") == "/"
                     and "GET" in (getattr(route, "methods", None) or set())}
    assert get_endpoints == {"sse"}, get_endpoints


async def test_unknown_action_uses_http_200_with_retcode(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/", json={"action": "nope", "params": {}})
    assert response.status_code == 200
    assert response.json()["retcode"] == 1404


async def test_access_token_is_enforced(config: RuntimeConfig):
    config.onebot.access_token = "secret"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            denied = await client.post("/", json={"action": "get_status", "params": {}})
            allowed = await client.post(
                "/", json={"action": "get_status", "params": {}}, params={"access_token": "secret"}
            )
        assert denied.status_code == 401
        assert allowed.status_code == 200
        assert allowed.json()["status"] == "ok"
    finally:
        await rt.stop()


async def test_bearer_header_is_accepted(config: RuntimeConfig):
    config.onebot.access_token = "secret"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            response = await client.post(
                "/",
                json={"action": "get_status", "params": {}},
                headers={"Authorization": "Bearer secret"},
            )
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
    finally:
        await rt.stop()


async def test_wrong_token_length_is_rejected(config: RuntimeConfig):
    config.onebot.access_token = "secret"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            response = await client.post("/", json={"action": "get_status", "params": {}}, params={"access_token": "secr"})
        assert response.status_code == 401
    finally:
        await rt.stop()


async def test_invalid_json_body(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/", content=b"not json", headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_websocket_action_roundtrip(config: RuntimeConfig):
    rt = Runtime(config)
    app = create_app(rt)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            hello = ws.receive_json()
            assert hello["meta_event_type"] == "lifecycle"
            ws.send_json({"action": "get_login_info", "params": {}, "echo": "x"})
            reply = ws.receive_json()
            assert reply["status"] == "ok"
            assert reply["echo"] == "x"
            assert reply["data"]["user_id"] == 10001


def test_websocket_root_alias(config: RuntimeConfig):
    """The the other reference implementation adapter connects to the bare origin; the configured path still works."""
    rt = Runtime(config)
    app = create_app(rt)
    with TestClient(app) as client:
        with client.websocket_connect("/") as ws:
            hello = ws.receive_json()
            assert hello["meta_event_type"] == "lifecycle"
            ws.send_json({"action": "get_login_info", "params": {}, "echo": "root"})
            reply = ws.receive_json()
            assert reply["status"] == "ok"
            assert reply["echo"] == "root"


def test_websocket_slash_ws_alias_when_configured_at_root(config: RuntimeConfig):
    config.onebot.ws_path = "/"
    rt = Runtime(config)
    app = create_app(rt)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            hello = ws.receive_json()
            assert hello["meta_event_type"] == "lifecycle"
            ws.send_json({"action": "get_login_info", "params": {}, "echo": "ws"})
            reply = ws.receive_json()
            assert reply["status"] == "ok"
            assert reply["echo"] == "ws"


def test_websocket_rejects_bad_token(config: RuntimeConfig):
    config.onebot.access_token = "secret"
    rt = Runtime(config)
    app = create_app(rt)
    with TestClient(app) as client:
        with pytest.raises(Exception):
            with client.websocket_connect("/ws?access_token=wrong") as ws:
                ws.receive_json()


# ---------------------------------------------------------------- OneBot 11 规范路径 `/:action`
#
# 交付的形态是三种并存：`POST /`（body-envelope）、`POST /action`、以及规范要求的 `POST|GET /{action}`。
# 这里钉住三件事：动作真的能按路径执行、路径与 body 的动作名冲突时拒绝、动态路由不会抢走 `/sse`。


async def test_post_action_by_path(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"echo": "p1"})
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["echo"] == "p1"


async def test_get_action_by_path(runtime):
    async with await _client(runtime) as client:
        response = await client.get("/get_status", params={"echo": "p2"})
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["echo"] == "p2"


async def test_unknown_path_action_is_404(runtime):
    # 规范路径按真实状态码回答；retcode 仍然是 1404，方便只看信封的调用方。
    async with await _client(runtime) as client:
        response = await client.post("/no_such_action", json={})
    assert response.status_code == 404
    assert response.json()["retcode"] == 1404


async def test_unsupported_content_type_is_406(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", content=b"x=1",
                                     headers={"content-type": "text/plain"})
    assert response.status_code == 406


async def test_wrong_token_is_403_and_missing_is_401(config: RuntimeConfig):
    config.onebot.access_token = "secr"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            missing = await client.post("/get_status", json={})
            wrong = await client.post("/get_status", json={},
                                      headers={"Authorization": "Bearer nope"})
            okay = await client.post("/get_status", json={},
                                     headers={"Authorization": "Bearer secr"})
        assert missing.status_code == 401
        assert wrong.status_code == 403
        assert okay.status_code == 200
    finally:
        await rt.stop()


async def test_trailing_slash_answers_directly(runtime):
    """规范允许 `/:action/`。默认的 307 会让不跟随重定向的客户端丢掉整个请求。"""
    async with await _client(runtime) as client:
        posted = await client.post("/get_status/", json={}, follow_redirects=False)
        fetched = await client.get("/get_status/", follow_redirects=False)
    assert posted.status_code == 200
    assert fetched.status_code == 200
    assert posted.json()["status"] == "ok"


async def test_legacy_action_alias_keeps_its_trailing_slash(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/action/", json={"action": "get_status", "params": {}})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_legacy_body_form_keeps_200_for_unknown_actions(runtime):
    """老形式不改状态码：它的调用方读信封，不读 HTTP 状态。"""
    app = create_app(runtime)
    with TestClient(app) as client:
        response = client.post("/", json={"action": "no_such_action", "params": {}})
    assert response.status_code == 200
    assert response.json()["retcode"] == 1404


async def test_path_action_rejects_a_different_body_action(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"action": "get_login_info"})
    assert response.status_code == 400
    assert "disagrees" in response.json()["message"]


async def test_path_action_accepts_a_matching_envelope(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"action": "get_status", "params": {}})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_path_action_requires_the_token(config: RuntimeConfig):
    config.onebot.access_token = "secr"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            denied = await client.post("/get_status", json={})
            allowed = await client.post("/get_status", json={},
                                        headers={"Authorization": "Bearer secr"})
        assert denied.status_code == 401
        assert allowed.status_code == 200
    finally:
        await rt.stop()


def test_dynamic_route_cannot_shadow_the_specific_ones(config: RuntimeConfig):
    """`/{action}` 会吞掉所有剩余的 GET/POST，所以它必须最后注册。

    顺序反了的话，`GET /sse` 会被当成名为 `sse` 的动作、`POST /action` 也不再走 body 形式——
    两者都不会报错，只会安静地换一条语义。
    """
    app = create_app(Runtime(config))
    paths = [getattr(route, "path", "") for route in app.routes]
    dynamic = paths.index("/{action}/")
    for specific in ("/health", "/action", "/action/", "/sse", "/"):
        assert paths.index(specific) < dynamic, specific
    assert paths.index("/{action}/") < paths.index("/{action}")


# ---------------------------------------------------------------- OneBot 11 规范路径 `/:action`
#
# 交付的形态是三种并存：`POST /`（body-envelope）、`POST /action`、以及规范要求的 `POST|GET /{action}`。
# 这里钉住三件事：动作真的能按路径执行、路径与 body 的动作名冲突时拒绝、动态路由不会抢走 `/sse`。


async def test_post_action_by_path(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"echo": "p1"})
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["echo"] == "p1"


async def test_get_action_by_path(runtime):
    async with await _client(runtime) as client:
        response = await client.get("/get_status", params={"echo": "p2"})
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["echo"] == "p2"


async def test_unknown_path_action_is_404(runtime):
    # 规范路径按真实状态码回答；retcode 仍然是 1404，方便只看信封的调用方。
    async with await _client(runtime) as client:
        response = await client.post("/no_such_action", json={})
    assert response.status_code == 404
    assert response.json()["retcode"] == 1404


async def test_unsupported_content_type_is_406(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", content=b"x=1",
                                     headers={"content-type": "text/plain"})
    assert response.status_code == 406


async def test_wrong_token_is_403_and_missing_is_401(config: RuntimeConfig):
    config.onebot.access_token = "secr"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            missing = await client.post("/get_status", json={})
            wrong = await client.post("/get_status", json={},
                                      headers={"Authorization": "Bearer nope"})
            okay = await client.post("/get_status", json={},
                                     headers={"Authorization": "Bearer secr"})
        assert missing.status_code == 401
        assert wrong.status_code == 403
        assert okay.status_code == 200
    finally:
        await rt.stop()


async def test_trailing_slash_answers_directly(runtime):
    """规范允许 `/:action/`。默认的 307 会让不跟随重定向的客户端丢掉整个请求。"""
    async with await _client(runtime) as client:
        posted = await client.post("/get_status/", json={}, follow_redirects=False)
        fetched = await client.get("/get_status/", follow_redirects=False)
    assert posted.status_code == 200
    assert fetched.status_code == 200
    assert posted.json()["status"] == "ok"


async def test_legacy_action_alias_keeps_its_trailing_slash(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/action/", json={"action": "get_status", "params": {}})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_legacy_body_form_keeps_200_for_unknown_actions(runtime):
    """老形式不改状态码：它的调用方读信封，不读 HTTP 状态。"""
    app = create_app(runtime)
    with TestClient(app) as client:
        response = client.post("/", json={"action": "no_such_action", "params": {}})
    assert response.status_code == 200
    assert response.json()["retcode"] == 1404


async def test_path_action_rejects_a_different_body_action(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"action": "get_login_info"})
    assert response.status_code == 400
    assert "disagrees" in response.json()["message"]


async def test_path_action_accepts_a_matching_envelope(runtime):
    async with await _client(runtime) as client:
        response = await client.post("/get_status", json={"action": "get_status", "params": {}})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_path_action_requires_the_token(config: RuntimeConfig):
    config.onebot.access_token = "secr"
    rt = Runtime(config)
    try:
        async with await _client(rt) as client:
            denied = await client.post("/get_status", json={})
            allowed = await client.post("/get_status", json={},
                                        headers={"Authorization": "Bearer secr"})
        assert denied.status_code == 401
        assert allowed.status_code == 200
    finally:
        await rt.stop()


def test_dynamic_route_cannot_shadow_the_specific_ones(config: RuntimeConfig):
    """`/{action}` 会吞掉所有剩余的 GET/POST，所以它必须最后注册。

    顺序反了的话，`GET /sse` 会被当成名为 `sse` 的动作、`POST /action` 也不再走 body 形式——
    两者都不会报错，只会安静地换一条语义。
    """
    app = create_app(Runtime(config))
    paths = [getattr(route, "path", "") for route in app.routes]
    dynamic = paths.index("/{action}/")
    for specific in ("/health", "/action", "/action/", "/sse", "/"):
        assert paths.index(specific) < dynamic, specific
    assert paths.index("/{action}/") < paths.index("/{action}")
