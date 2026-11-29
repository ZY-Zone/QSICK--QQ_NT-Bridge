"""精华消息两个动作共用的参数补齐。

内核的 `addGroupEssence` / `removeGroupEssence` 入参是 `{groupCode, msgSeq, msgRandom}`——
**里面没有 msgId**。服务端按这三者定位一条消息，NapCat 的做法是先按 message_id 把它们查出来
（`apis/group.ts:396-409`，用 `getMsgsIncludeSelf`）。

分工：

* **群号**必须在载荷之前拿到，因为 `getMsgsIncludeSelf` 本身要用群号当 peer。本进程发出的消息
  不进消息缓存（除非开了自身消息上报），所以这里先查发送索引——那是唯一记得它的地方。
* **序号与随机数**交给载荷去查（见 `headless_actions.cjs` 的 `group.essence.set`）。载荷能直接
  调内核，比在 Python 侧猜可靠得多。

放在单独一个模块里，是因为两个动作的内核参数完全一样，分成两份代码只会让其中一份先漂。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import ActionError
from qsick.onebot.milky_bridge import recall_sent_peer

#: 消息记录里可能放随机数的字段名。来源不同（native / raw）拼写不同，都认。
_RANDOM_KEYS = ("msgRandom", "msg_random", "random")


def cached_message(ctx: Any, message_id: Any) -> Any:
    """按消息号取缓存记录；取不到返回 None。

    缓存是可选设施：它坏掉或没开，不该让动作以别的错误失败。
    """
    try:
        return ctx.store.get(int(message_id))
    except (TypeError, ValueError, AttributeError):
        return None
    except Exception:  # noqa: BLE001
        return None


def message_random(record: Any) -> str:
    """从一条缓存记录里取随机数，取不到返回空串。"""
    for source in (getattr(record, "native", None), getattr(record, "raw", None)):
        if not isinstance(source, dict):
            continue
        for key in _RANDOM_KEYS:
            value = source.get(key)
            if value not in (None, ""):
                return str(value)
    return ""


def essence_params(op: str, ctx: Any, message_id: Any, group_id: Any,
                   msg_seq: Any, msg_random: Any) -> dict[str, Any]:
    """补齐内核需要的参数。

    只有 `group_id` 是硬性前置：载荷要靠它当 peer 去查序号与随机数。序号与随机数能顺手带上就
    带上，带不上留给载荷，别在这里替它做判断。
    """
    if message_id in (None, ""):
        raise ActionError(f"{op}: message_id is required", models.BAD_REQUEST)

    seq = "" if msg_seq in (None, "") else str(msg_seq)
    random = "" if msg_random in (None, "") else str(msg_random)

    if group_id in (None, "") or not seq or not random:
        # 先看本进程的发送索引：自己发的消息不进缓存，但发送回执记下了它的会话。
        record = recall_sent_peer(getattr(ctx, "account", ""), message_id)
        if record is not None:
            kind, peer, sent_seq = record
            if group_id in (None, "") and kind == "group":
                group_id = peer
            if not seq:
                seq = str(sent_seq)
        cached = cached_message(ctx, message_id)
        if cached is not None:
            if group_id in (None, "") and getattr(cached, "chat_type", "") == "group":
                group_id = getattr(cached, "chat_id", "") or group_id
            if not seq and getattr(cached, "seq", 0):
                seq = str(cached.seq)
            if not random:
                random = message_random(cached)

    if group_id in (None, ""):
        raise ActionError(
            f"{op}: group_id is not available — the kernel identifies an essence message by "
            f"group_code + msg_seq + msg_random and has no message-id field, and message "
            f"{message_id} is neither in the send index nor in the message cache. "
            f"Pass group_id explicitly.",
            models.BAD_REQUEST)

    payload: dict[str, Any] = {"message_id": str(message_id), "group_id": _as_number(group_id)}
    if seq:
        payload["msg_seq"] = seq
    if random:
        payload["msg_random"] = random
    return payload


def _as_number(value: Any) -> Any:
    """群号是纯数字就转成整数。

    发送索引里存的是字符串（键元组要求可哈希且稳定），而显式传入的通常是整数。两种来源给出
    同一种类型，调用方才不必判断自己拿到的是哪一个。
    """
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text) if text.isdigit() else value
