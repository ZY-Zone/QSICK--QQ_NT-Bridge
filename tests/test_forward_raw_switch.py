"""`forward_raw_snapshot` controls raw snapshots in merged-forward action results."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from qsick.config import RuntimeConfig
from qsick.onebot.actions.message import get_forward_msg as forward_action
from qsick.transport.base import SendResult


def _has_key(value: object, wanted: str) -> bool:
    if isinstance(value, dict):
        return wanted in value or any(_has_key(item, wanted) for item in value.values())
    if isinstance(value, list):
        return any(_has_key(item, wanted) for item in value)
    return False


def _raw_node() -> dict:
    return {
        "type": "node",
        "data": {
            "user_id": 9,
            "nickname": "bob",
            "time": 5,
            "message_seq": 6,
            "content": [
                {
                    "type": "text",
                    "data": {"text": "hi"},
                    "raw": {"elementType": 1, "textElement": {"content": "hi"}},
                },
                {
                    "type": "reply",
                    "data": {"message_id": "1", "seq": "2"},
                    "raw": {"elementType": 7, "replyElement": {"replayMsgId": "1"}},
                },
                {
                    "type": "unknown",
                    "data": {"original_type": "999", "raw": {"elementType": 999, "payload": {"x": 1}}},
                },
                {
                    "type": "node",
                    "data": {"content": [
                        {"type": "text", "data": {"text": "nested"}, "raw": {"elementType": 1}},
                    ]},
                },
            ],
        },
    }


def _ctx(enabled: bool | None, calls: list) -> SimpleNamespace:
    async def fake_call(op: str, params: dict, *, timeout: float | None = None):
        calls.append((op, dict(params)))
        return SendResult(ok=True, status=0, data={"message": [json.loads(json.dumps(_raw_node()))]})

    config = None if enabled is None else SimpleNamespace(forward_raw_snapshot=enabled)
    return SimpleNamespace(call=fake_call, config=config)


def test_the_switch_defaults_to_off() -> None:
    assert RuntimeConfig().forward_raw_snapshot is False


def test_forward_get_honours_the_switch_on_and_off() -> None:
    calls: list = []
    kept = asyncio.run(forward_action._handle(
        _ctx(True, calls), id="resid_abcdefgh", chat_type="group", chat_id=1))
    assert calls[-1][0] == "forward.get"
    assert calls[-1][1]["keep_raw"] is True
    assert _has_key(kept["message"], "raw")
    assert _has_key(kept["messages"], "raw")

    stripped = asyncio.run(forward_action._handle(
        _ctx(False, calls), id="resid_abcdefgh", chat_type="group", chat_id=1))
    assert calls[-1][0] == "forward.get"
    assert calls[-1][1]["keep_raw"] is False
    assert not _has_key(stripped["message"], "raw")
    assert not _has_key(stripped["messages"], "raw")
    content = stripped["message"][0]["data"]["content"]
    assert content[0] == {"type": "text", "data": {"text": "hi"}}
    assert content[2]["data"] == {"original_type": "999"}


def test_forward_get_by_resid_sends_and_enforces_the_switch() -> None:
    calls: list = []
    out = asyncio.run(forward_action._handle(_ctx(False, calls), id="resid_abcdefgh"))
    assert calls[-1][0] == "forward.get.by_resid"
    assert calls[-1][1]["keep_raw"] is False
    assert not _has_key(out["message"], "raw")
    assert not _has_key(out["messages"], "raw")


def test_missing_config_keeps_the_default_off_behaviour() -> None:
    calls: list = []
    out = asyncio.run(forward_action._handle(
        _ctx(None, calls), id="resid_abcdefgh", chat_type="group", chat_id=1))
    assert calls[-1][1]["keep_raw"] is False
    assert not _has_key(out["message"], "raw")
