"""设置 QQ 资料（昵称 / 个性签名 / 性别）."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


class SetQqProfileAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        allowed = ("nickname", "personal_note", "sex")
        payload = {key: params[key] for key in allowed if params.get(key) is not None}
        if not payload:
            raise ActionError("set_qq_profile: provide nickname, personal_note or sex",
                              models.BAD_REQUEST)
        return await call(ctx, "set_qq_profile", payload, "set qq profile")
