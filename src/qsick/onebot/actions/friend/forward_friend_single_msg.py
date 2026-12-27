"""OneBot adapter for `forward_friend_single_msg`.

Core side: parameter validation + retcode mapping.
Payload side: implement the `forward_friend_single_msg` op (see docs/payload-ops.md).
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import PayloadAction, call
from qsick.onebot.actions.forward_source import signature_source_params


class ForwardFriendSingleMsgAction(PayloadAction):
    op = "forward_friend_single_msg"

    async def run(self, ctx: Any, **params: Any) -> Any:
        return await call(
            ctx, self.op, signature_source_params(ctx, params), self.name
        )
