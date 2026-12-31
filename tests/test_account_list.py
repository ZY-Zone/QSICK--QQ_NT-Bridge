"""The runtime's unified account list and its two consumers.

`Runtime.account_list()` is the single table behind the WebUI network page,
`/account_list` and both managers' quick-connect pickers. The tests pin the
required columns, the type/status vocabulary, and that the page/route really
read this function instead of assembling their own sources.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from qsick.transport.base import LoginState
from qsick.webui.app import create_app


REQUIRED_COLUMNS = {
    "uin", "type", "status", "nickname", "instance", "session", "session_id",
    "logged_in", "online", "running", "kicked", "reason", "phase",
}


def test_account_list_unifies_all_runtime_sources(runtime):
    runtime.signature._running = True
    runtime.signature._phase = "online"
    runtime.signature._set_login(
        LoginState(logged_in=True, uin="20002", nickname="Signature", online=True),
        emit=False,
    )
    runtime._logins["C7"] = LoginState(
        logged_in=False, uin="30003", nickname="Offline", online=False,
    )
    runtime._logins["C8"] = LoginState(
        logged_in=False, uin="40004", nickname="Kicked", online=False,
        kicked=True, kick_reason="test",
    )

    rows = runtime.account_list()
    by_uin = {row["uin"]: row for row in rows}
    assert all(REQUIRED_COLUMNS <= set(row) for row in rows)
    assert all(row["type"] in {"signature", "pipe", "headless"} for row in rows)
    assert all(row["status"] in {"online", "offline", "kicked"} for row in rows)

    signature = by_uin["20002"]
    assert signature["type"] == "signature"
    assert signature["status"] == "online"
    assert signature["instance"] == "signature"
    assert signature["session"] == "signature"
    assert signature["session_id"] == "signature"
    assert signature["nickname"] == "Signature"

    headless = next(row for row in rows
                    if row["type"] == "headless" and row["logged_in"])
    assert headless["status"] == "online"
    assert headless["account"] == headless["uin"] and headless["kind"] == "headless"

    assert by_uin["30003"]["type"] == "headless"
    assert by_uin["30003"]["status"] == "offline"
    assert by_uin["40004"]["status"] == "kicked"
    assert by_uin["40004"]["reason"] == "test"

    online = {row["uin"] for row in runtime.online_accounts()}
    assert "20002" in online
    assert headless["uin"] in online
    assert "30003" not in online and "40004" not in online


def test_account_list_endpoint_returns_json_and_enforces_webui_auth(runtime):
    token = "account-list-token"
    runtime.config.webui.access_token = token
    try:
        with TestClient(create_app(runtime)) as web:
            denied = web.get("/account_list", follow_redirects=False)
            assert denied.status_code == 401
            assert denied.json() == {"ok": False, "error": "unauthorized"}

            allowed = web.get("/account_list", headers={"X-Access-Token": token})
            assert allowed.status_code == 200
            payload = allowed.json()
            assert payload["ok"] is True
            assert payload["count"] == len(payload["accounts"])
            assert {row["uin"] for row in payload["accounts"]} == {
                row["uin"] for row in runtime.account_list()
            }
    finally:
        runtime.config.webui.access_token = ""


def test_network_page_gets_its_accounts_from_the_unified_list(runtime, monkeypatch):
    sentinel = {
        "uin": "777777777",
        "type": "signature",
        "status": "online",
        "nickname": "Network Sentinel",
        "instance": "signature",
        "session": "signature",
        "logged_in": True,
        "online": True,
        "running": True,
        "kicked": False,
        "reason": "",
        "phase": "online",
        "account": "777777777",
        "kind": "signature",
    }
    monkeypatch.setattr(runtime, "account_list", lambda: [sentinel])
    with TestClient(create_app(runtime)) as web:
        response = web.get("/network")
    assert response.status_code == 200
    assert "777777777" in response.text
    assert "signature" in response.text
