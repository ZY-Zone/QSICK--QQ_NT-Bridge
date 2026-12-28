"""Wiring test for the sign_number action."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions.system.sign_number import SignNumberAction


class Ctx:
    account = "10001"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call(self, op: str, params: dict, *, timeout=None):
        self.calls.append((op, params))
        return SimpleNamespace(ok=True, data={"sign": "AABB"})


def test_sign_number_action_forwards_the_sign_protocol_op():
    ctx = Ctx()
    result = asyncio.run(SignNumberAction().run(ctx, number="75411"))
    assert ctx.calls == [
        ("sign.number", {"number": "75411", "account": "10001"})
    ]
    assert result == {"sign": "AABB"}
