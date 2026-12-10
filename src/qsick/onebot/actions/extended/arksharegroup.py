"""the reference implementation-compatible ``ArkShareGroup`` (deprecated group share query)."""
from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action
from ._ark_share import share_group


class ArkShareGroupAction(Action):
    async def run(self, ctx: Any, group_id: int, **_: Any) -> Any:
        return await share_group(ctx, group_id)
