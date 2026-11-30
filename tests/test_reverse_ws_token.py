"""反向上游（ws_client）的 token。

规则：
1. 配置里写的 token 在连接目标时作为 `Authorization: Bearer <token>` 发出；
2. 没写就沿用全局 `onebot.access_token`（历史行为，不能让既有配置突然失去认证）；
3. token 随目标走，不是随进程走 —— 两条上游可以要不同的 token。
"""

from __future__ import annotations

from identities import ACCOUNTS

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qsick.onebot.reverse import ReverseWebSocketClient  # noqa: E402


class FakeRuntime:
    self_id = int(ACCOUNTS.account)

    def __init__(self, token: str = "") -> None:
        self.config = type("C", (), {"onebot": type("O", (), {"access_token": token})()})()


def _client(*targets, global_token: str = ""):
    return ReverseWebSocketClient(FakeRuntime(global_token), list(targets))


def test_a_profile_token_is_sent_as_a_bearer_header():
    client = _client(("ws://a/ws", "1", True, "onebotv11", "p1", "SECRET"))
    headers = client._headers(1, client._token_for("ws://a/ws", "1"))
    assert headers["Authorization"] == "Bearer SECRET"


def test_no_profile_token_falls_back_to_the_global_one():
    """Existing setups had no per-profile token and relied on this fallback."""
    client = _client(("ws://a/ws", "1", True, "onebotv11", "p1", ""), global_token="GLOBAL")
    assert client._token_for("ws://a/ws", "1") == "GLOBAL"


def test_no_token_anywhere_sends_no_authorization_header():
    client = _client(("ws://a/ws", "1", True, "onebotv11", "p1", ""))
    assert "Authorization" not in client._headers(1, client._token_for("ws://a/ws", "1"))


def test_two_upstreams_may_require_different_tokens():
    """The token belongs to the target, so it cannot be one value for the whole process."""
    client = _client(
        ("ws://a/ws", "1", True, "onebotv11", "p1", "AAA"),
        ("ws://b/ws", "1", True, "onebotv11", "p2", "BBB"),
    )
    assert client._token_for("ws://a/ws", "1") == "AAA"
    assert client._token_for("ws://b/ws", "1") == "BBB"


def test_a_legacy_five_field_target_still_works():
    """A flat URL list has no profile and therefore no token; it must not raise."""
    client = _client(("ws://a/ws", "", True, "", ""), global_token="GLOBAL")
    assert client.targets[0][5] == ""
    assert client._token_for("ws://a/ws", "") == "GLOBAL"


def test_the_legacy_flat_string_form_still_works():
    client = _client("ws://a/ws")
    assert client.urls == ["ws://a/ws"]
    assert client.targets[0][5] == ""


def test_a_changed_token_is_a_changed_target():
    """`reload_reverse` keeps the live connection when the target set is unchanged.

    The token is part of the target, so changing it forces a reconnect -- which is the point: a new
    token on an old connection would keep being rejected by the upstream.
    """
    before = _client(("ws://a/ws", "1", True, "onebotv11", "p1", "OLD"))
    after = _client(("ws://a/ws", "1", True, "onebotv11", "p1", "NEW"))
    assert sorted(before.targets) != sorted(after.targets)


def test_the_profile_store_round_trips_the_token(tmp_path):
    from qsick import network_profiles
    from qsick.config import RuntimeConfig

    config = RuntimeConfig(data_dir=str(tmp_path))
    profiles: list[dict] = []
    item = network_profiles.upsert(profiles, {
        "kind": "ws_client",
        "url": "ws://a/ws",
        "token": "SECRET",
        "instance": "C0",
    }, config)
    assert item["token"] == "SECRET"

    network_profiles.save(config, profiles)
    saved = network_profiles.load_for(config, "C0")
    matched = [p for p in saved if p.get("url") == "ws://a/ws"]
    assert matched and matched[0]["token"] == "SECRET"


def test_a_ws_client_without_a_token_stores_an_empty_string(tmp_path):
    """Absence must be stored explicitly: the connect path distinguishes it from "use the global"."""
    from qsick import network_profiles
    from qsick.config import RuntimeConfig

    config = RuntimeConfig(data_dir=str(tmp_path))
    item = network_profiles.upsert([], {"kind": "ws_client", "url": "ws://a/ws"}, config)
    assert item["token"] == ""
