"""设置好友/群置顶状态（Milky set_peer_pin）。"""

from __future__ import annotations

import time
from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


class SetPeerPinAction(Action):
    async def run(self, ctx: Any, message_scene: Any = "", peer_id: Any = None,
                  is_pinned: Any = True, user_id: Any = None, group_id: Any = None,
                  pinned: Any = None, **_: Any) -> Any:
        # OB11 扩展参数：user_id / group_id 直接表达目标，不要求调用方先理解
        # Milky 的 message_scene + peer_id。两套写法同时给出时拒绝，避免猜目标。
        if user_id not in (None, "") and group_id not in (None, ""):
            raise ActionError("set_peer_pin: pass user_id or group_id, not both",
                              models.BAD_REQUEST)
        if user_id not in (None, ""):
            scene, peer_id = "friend", user_id
        elif group_id not in (None, ""):
            scene, peer_id = "group", group_id
        else:
            scene = str(message_scene or "").strip().lower()
        # `pinned` is an alias, but the registry passes every declared default.
        # Its schema default is null so an omitted alias cannot overwrite an
        # explicit is_pinned=false.
        if pinned is not None:
            is_pinned = pinned
        if scene not in ("friend", "group"):
            raise ActionError("set_peer_pin: message_scene must be friend or group",
                              models.BAD_REQUEST)
        if peer_id in (None, ""):
            raise ActionError("set_peer_pin: peer_id is required", models.BAD_REQUEST)
        result = await call(ctx, "peer.pin", {
            "message_scene": scene,
            "peer_id": peer_id,
            "is_pinned": bool(is_pinned),
        }, "set peer pin")
        publisher = getattr(getattr(ctx, "runtime", None), "_publish", None)
        if callable(publisher):
            await publisher({
                "post_type": "notice",
                "notice_type": "peer_pin",
                "time": int(time.time()),
                "self_id": ctx.self_id,
                "message_scene": scene,
                "peer_id": int(peer_id),
                "is_pinned": bool(is_pinned),
            })
        return result
