"""按媒体标识找它所属的会话，跨所有库。

语音的地址只能通过 NTV2 富媒体取（群 OIDB 0x126E_200 / 私聊 0x126D_200），请求里必须带
`scope` + `group_id`/`user_id`。而调用方（例如 MaiBot 的 snowluma-adapter）只会给
`file`/`file_id`——会话得我们自己去查。

**为什么不能只查 `ctx.store`**：那是"默认实例"的库。多账号运行时语音落在各自的实例库
（`data/instances/<uin>/messages.db`）或全局消息缓存（`data/messages.db`）里，默认实例库
可能一条语音都没有。实测就是这个原因让 `get_record` 报
`group_id must be a positive canonical decimal ID`。

所以这里按"离调用方最近"的顺序把候选库列出来逐个查：
请求账号自己的实例库 → 请求上下文里的库 → 全局缓存 → 默认主实例 → 其余实例。
"""

from __future__ import annotations

import asyncio
from typing import Any


def candidate_stores(ctx: Any) -> list[Any]:
    """`get_record` 该去哪些库里反查归属，按优先级排好。"""
    ordered: list[Any] = []

    def add(store: Any) -> None:
        if store is None:
            return
        if any(store is existing for existing in ordered):
            return
        ordered.append(store)

    runtime = getattr(ctx, "runtime", None)
    wanted = str(getattr(ctx, "account", "") or "").strip()
    hub = getattr(runtime, "instances", None) if runtime is not None else None

    # 1. 请求账号自己的实例库：同一条语音被多个账号看到时，优先它自己那份。
    if hub is not None and wanted:
        try:
            for name in hub.names():
                context = hub.get(name)
                if context is not None and str(getattr(context, "account", "")) == wanted:
                    add(getattr(context, "store", None))
        except Exception:  # noqa: BLE001 - 实例登记表读不出来不该让整条请求失败
            pass

    # 2. 请求上下文自带的库（单账号部署就是实例库）。
    add(getattr(ctx, "store", None))
    if runtime is None:
        return ordered

    # 3. 全局消息缓存：转发进来的消息记在这里，也是最常见的"语音落点"。
    add(getattr(runtime, "cache_store", None))
    # 4. 主实例。
    add(getattr(runtime, "store", None))
    # 5. 其余实例。
    if hub is not None:
        try:
            for name in hub.names():
                context = hub.get(name)
                if context is not None:
                    add(getattr(context, "store", None))
        except Exception:  # noqa: BLE001
            pass
    return ordered


async def find_owner(ctx: Any, identifier: str) -> dict[str, Any] | None:
    """在候选库里找这段媒体的归属；都没有就返回 ``None``。"""
    needle = str(identifier or "").strip()
    if not needle:
        return None
    for store in candidate_stores(ctx):
        finder = getattr(store, "find_media_owner", None)
        if finder is None:
            continue
        # 空库直接跳过：反查是一次 LIKE 全扫，实例库大时单次要几百毫秒，
        # 而刚建的实例库/默认实例库常常一条消息都没有。
        try:
            if len(store) == 0:
                continue
        except Exception:  # noqa: BLE001 - 数不出来就照常查
            pass
        try:
            found = await asyncio.to_thread(finder, needle)
        except Exception:  # noqa: BLE001 - 某个库坏了不该挡住其它库
            continue
        if found:
            return found
    return None
