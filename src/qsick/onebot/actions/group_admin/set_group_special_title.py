"""设置群头衔.

返回值里带 `applied`：请求被接受不等于头衔变成了你要的样子。

`applied` 靠回读判断，而**回读必须走强制刷新**。早前用缓存路径读回，于是空标题看起来"被接受
但没生效"，还据此写下了"空串清不掉头衔"的结论——强制刷新后可以证明空串确实生效，成员最终没有
头衔文本，与 QQ 客户端自己清除时显示的一致。

规范里没有"撤销"这个动作：客户端是把头衔内容改成空，而不是取消，所以没有一种独立的"已取消"
状态可复现。回读把这个事实摆出来，而不是编一个服务端并不存在的语义。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


async def _handle(
    ctx: Any, group_id: int, user_id: int, special_title: str = "", duration: int = -1, **_: Any
) -> dict[str, Any]:
    result = await call(
        ctx,
        "group.special_title",
        {"group_id": group_id, "user_id": user_id,
         "special_title": special_title, "duration": duration},
        "set special title",
    )
    out: dict[str, Any] = {"group_id": group_id, "user_id": user_id,
                           "special_title": special_title}
    if isinstance(result, dict):
        for key in ("title_after", "applied"):
            if key in result:
                out[key] = result[key]
    return out


class SetGroupSpecialTitleAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
