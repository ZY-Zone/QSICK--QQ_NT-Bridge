"""生成空间分享卡片（`get_qzone_share_ark`）。

NapCat 4.18.42 没有这个动作，所以这里没有可对齐的形状；返回结构按 SnowLuma 的
`get_qzone_share_ark` 定：`{ark, ark_json, info}`。

卡片不是本地拼的——`trpc.qq.share.Service/CreateShare` 会把 Ark JSON 放在 `template_data`
里直接返回，实测 `app=com.tencent.miniapp.lua`、`prompt=[分享]空间说说`。所以这里不依赖
任何 Ark API。

不可分享的动态由 `cell_common.operate_mask` 的第 17 位标记，服务端会通过
`share_out_button_toast` 给出原因（"内容有权限，暂不支持分享"），原样抛给调用方。

调用方可以把列表项里的 `feed` 一起传进来，省掉一次详情请求。
"""

from __future__ import annotations

from typing import Any

from ._common import QzoneAction, client, resolve_ref


class GetQzoneShareArkAction(QzoneAction):
    async def handle(self, ctx: Any, **params: Any) -> Any:
        feed = params.get("feed")
        return await client(ctx).share_ark(
            await resolve_ref(ctx, params),
            feed=feed if isinstance(feed, dict) else None,
        )
