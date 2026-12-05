"""设置好友/群置顶状态（Milky set_peer_pin）。"""

from __future__ import annotations

import time
from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


class SetPeerPinAction(Action):
    async def run(self, ctx: Any, message_scene: Any = "", peer_id: Any = None,
                  is_pinned: Any = True, **_: Any) -> Any:
        scene = str(message_scene or "").strip().lower()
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
