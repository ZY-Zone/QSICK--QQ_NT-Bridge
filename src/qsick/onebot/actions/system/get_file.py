"""获取文件 URL.

以前直接调载荷的 `media.url`，而它只实现语音（`media.url handles voice only`），所以
"只给 file/file_id"必然失败——尽管文件的两条取址命令（群 `group.file.download`、
私聊 `private.file.download_url`）都已经在 `protocol/media.py` 里实现、事件路径一直在用。

现在走同一条：跨库反查会话拿到元素，再按群/私聊分派。私聊那条要元素的 `file10MMd5`，
这也是必须读回元素而不只是拿 id 的原因。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, ActionError
from qsick.onebot.actions.media_resolve import resolve_identifier

WHERE = "get file"
KIND = "file"


async def _handle(
    ctx: Any,
    file: str = "",
    file_id: str = "",
    chat_type: str = "",
    chat_id: Any = None,
    **_: Any,
) -> dict[str, Any]:
    identifier = str(file_id or file or "").strip()
    if not identifier:
        raise ActionError(f"{WHERE}: requires file or file_id")
    try:
        return await resolve_identifier(ctx, KIND, identifier,
                                        chat_type=chat_type, chat_id=chat_id)
    except LookupError as exc:
        raise ActionError(f"{WHERE}: {exc}") from exc


class GetFileAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
