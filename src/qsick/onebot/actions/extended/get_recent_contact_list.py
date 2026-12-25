"""最近会话列表 (QSICK 扩展, not OneBot v11 standard).

Returns contacts in QQ's own recency order. Only C2C and group chats are
representable; other native chat kinds are dropped rather than relabelled.
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, ActionError, call
from qsick.onebot.recent_fallback import build_recent_contacts


class GetRecentContactListAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        try:
            data = await call(ctx, "recent.list", params, "get recent contacts")
        except ActionError as exc:
            if "does not implement recent.list" not in str(exc):
                raise
            return await build_recent_contacts(ctx, params.get("count", 50))
        return data if isinstance(data, list) else data.get("contacts", [])
