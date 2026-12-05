"""获取置顶的好友和群列表（Milky get_peer_pins）。"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


class GetPeerPinsAction(Action):
    async def run(self, ctx: Any, **_: Any) -> Any:
        # The pin flag lives on RecentContact (`topFlag`), not on the buddy/group cache.
        # Those caches are still the source of the full Friend/Group entities required by
        # Milky, so combine both: recent contact decides *which* peers are pinned.
        recent = await call(ctx, "recent.list", {"count": 500}, "peer pins: recent")
        rows = recent.get("contacts") if isinstance(recent, dict) else recent
        pinned = [row for row in (rows or [])
                  if isinstance(row, dict) and row.get("is_top")]
        friend_ids = {str(row.get("peer_uin") or "") for row in pinned
                      if str(row.get("chat_type") or "") == "private"}
        group_ids = {str(row.get("peer_uin") or "") for row in pinned
                     if str(row.get("chat_type") or "") == "group"}

        friends = await call(ctx, "get_friend_list", {}, "peer pins: friends")
        groups = await call(ctx, "get_group_list", {}, "peer pins: groups")
        friend_rows = friends.get("friends") if isinstance(friends, dict) else friends
        group_rows = groups.get("groups") if isinstance(groups, dict) else groups
        # Group pins are visible on the group entity (`is_top`); friend pins are accepted by
        # Buddy.setTop but are not exposed in the buddy cache on this client. Keep both sources:
        # the entity flag covers groups, RecentContact covers whatever the client chooses to expose.
        return {
            "friends": [row for row in (friend_rows or [])
                        if isinstance(row, dict)
                        and (row.get("is_top") or str(row.get("user_id")) in friend_ids)],
            "groups": [row for row in (group_rows or [])
                       if isinstance(row, dict)
                       and (row.get("is_top") or str(row.get("group_id")) in group_ids)],
        }
