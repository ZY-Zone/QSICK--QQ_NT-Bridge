"""the reference implementation-compatible ``send_ark_share`` (actually a query, not a send)."""
from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action
from ._ark_share import share_peer


class SendArkShareAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await share_peer(ctx, **params)
