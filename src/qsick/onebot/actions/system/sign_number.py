"""Sign a decimal number with the signature instance's pure signer."""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


class SignNumberAction(Action):
    async def run(self, ctx: Any, number: str, **_: Any) -> Any:
        return await call(ctx, "sign.number", {"number": number}, "sign number")
