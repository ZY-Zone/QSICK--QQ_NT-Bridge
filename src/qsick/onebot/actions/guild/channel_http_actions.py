"""QSICK OneBot/Milky actions backed by the channel HTTP client.

The native GPro path is not reachable from the normal session, so these
actions use the same pd.qq.com HTTP endpoints verified in
``probes/qq_guild/channel_http.py``: cookies are minted through the existing
``domain_cookies`` bridge (clientKey + ptlogin2 jump), then every read/write is
performed with plain HTTP.
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action
from qsick.onebot.actions.system._cookies import domain_cookies
from qsick.onebot.registry import ActionError
from qsick.channel_events import GuildEventWatcher
from qsick.protocol.channel_http import ChannelHTTP, bkn


async def _client(ctx: Any) -> ChannelHTTP:
    jar = await domain_cookies(ctx, "pd.qq.com")
    uin = str(jar.get("uin") or getattr(ctx, "account", "") or "")
    p_skey = str(jar.get("p_skey") or jar.get("skey") or "")
    if not uin or not p_skey:
        raise ActionError(
            "channel cookies: pd.qq.com returned no uin/p_skey (log in again)",
            models.UPSTREAM,
        )
    p_uin = str(jar.get("p_uin") or f"o{uin}")
    return ChannelHTTP(p_skey=p_skey, uin=uin, p_uin=p_uin)


def _checked(result: dict[str, Any], what: str) -> dict[str, Any]:
    retcode = result.get("retcode")
    if retcode not in (None, 0):
        message = result.get("message") or (result.get("error") or {}).get("message") or ""
        raise ActionError(f"{what}: retcode={retcode} {str(message)[:300]}", models.UPSTREAM)
    return result


def _feed_detail(client: ChannelHTTP, feed_id: str, guild_id: str,
                 channel_id: str = "", guild_number: str = "") -> dict[str, Any]:
    return _checked(
        client.get_feed_detail(
            feed_id, guild_number=guild_number or None, channel_id=channel_id or None,
            guild_id=guild_id or None,
        ),
        "get guild feed detail",
    )


def _guild(guild_id: str = "", guild_number: str = "") -> tuple[str, str]:
    guild_id = str(guild_id or "").strip()
    guild_number = str(guild_number or "").strip()
    if not guild_id and not guild_number:
        raise ActionError("guild_id or guild_number is required")
    return guild_id, guild_number


class GetGuildCookiesAction(Action):
    async def run(self, ctx: Any, **_: Any) -> Any:
        jar = await domain_cookies(ctx, "pd.qq.com")
        value = bkn(str(jar.get("p_skey") or jar.get("skey") or ""))
        return {
            "uin": str(jar.get("uin") or getattr(ctx, "account", "") or ""),
            "p_uin": str(jar.get("p_uin") or ""),
            "p_skey": str(jar.get("p_skey") or ""),
            "cookies": "; ".join(f"{k}={v}" for k, v in jar.items()),
            "bkn": str(value) if value else "",
        }


class GetGuildAndChannelAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", **_: Any) -> Any:
        if not guild_id:
            raise ActionError("guild_id is required")
        client = await _client(ctx)
        return _checked(client.get_guild_and_channel(guild_id), "get guild and channel")


class GetGuildFeedsAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", guild_number: str = "",
                  get_type: int = 1, count: int = 10, sort_option: int = 0,
                  attach_info: str = "", **_: Any) -> Any:
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        return _checked(client.get_guild_feeds(
            guild_number=gnum or None,
            get_type=int(get_type), count=int(count), sort_option=int(sort_option),
            attach_info=attach_info, guild_id=gid or None,
        ), "get guild feeds")


class GetGuildFeedDetailAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", guild_id: str = "",
                  guild_number: str = "", channel_id: str = "", **_: Any) -> Any:
        if not feed_id:
            raise ActionError("feed_id is required")
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        return _feed_detail(client, feed_id, gid, channel_id, gnum)


class GetGuildFeedCommentsAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", guild_id: str = "",
                  guild_number: str = "", channel_id: str = "",
                  attach_info: str = "", list_num: int = 20, **_: Any) -> Any:
        if not feed_id:
            raise ActionError("feed_id is required")
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        return _checked(client.get_feed_comments(
            feed_id, guild_number=gnum or None, channel_id=channel_id or None,
            guild_id=gid or None, attach_info=attach_info, list_num=int(list_num),
        ), "get guild feed comments")


class GetGuildNoticesAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", page_num: int = 15,
                  attach_info: str = "", **_: Any) -> Any:
        if not guild_id:
            raise ActionError("guild_id is required")
        client = await _client(ctx)
        return _checked(client.get_notices(guild_id, page_num=int(page_num),
                                          attach_info=attach_info), "get guild notices")


class GetGuildShareUrlAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", feed_id: str = "", **_: Any) -> Any:
        if not guild_id or not feed_id:
            raise ActionError("guild_id and feed_id are required")
        client = await _client(ctx)
        return _checked(client.get_share_url(guild_id, feed_id), "get guild share url")


class GetGuildAdminFeedsAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", channel_ids: list[str] | None = None,
                  limit: int = 20, attach_info: str = "", **_: Any) -> Any:
        if not guild_id:
            raise ActionError("guild_id is required")
        client = await _client(ctx)
        return _checked(client.get_admin_feeds(
            guild_id, list(channel_ids or []), limit=int(limit), attach_info=attach_info,
        ), "get guild admin feeds")


class SendGuildFeedAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", channel_id: str = "",
                  content: str = "", poster_id: str = "", feed_type: int = 1,
                  **_: Any) -> Any:
        if not guild_id or not channel_id or not content:
            raise ActionError("guild_id, channel_id and content are required")
        poster = str(poster_id or getattr(ctx, "account", "") or "")
        if not poster:
            raise ActionError("poster_id is required (no account on the context)")
        client = await _client(ctx)
        return _checked(client.publish_feed(
            guild_id, channel_id, poster, content, feed_type=int(feed_type),
        ), "send guild feed")


class SendGuildFeedCommentAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", guild_id: str = "",
                  guild_number: str = "", channel_id: str = "", content: str = "",
                  **_: Any) -> Any:
        if not feed_id or not content:
            raise ActionError("feed_id and content are required")
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        detail = _feed_detail(client, feed_id, gid, channel_id, gnum)
        return _checked(client.do_comment_from_detail(detail, content), "send guild feed comment")


class SendGuildFeedReplyAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", guild_id: str = "",
                  guild_number: str = "", channel_id: str = "", comment_id: str = "",
                  content: str = "", **_: Any) -> Any:
        if not feed_id or not comment_id or not content:
            raise ActionError("feed_id, comment_id and content are required")
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        detail = _feed_detail(client, feed_id, gid, channel_id, gnum)
        comments = _checked(client.get_feed_comments(
            feed_id, guild_number=gnum or None, channel_id=channel_id or None,
            guild_id=gid or None,
        ), "get guild feed comments")
        vectors = ((comments.get("data") or {}).get("vecComment") or [])
        target = next((item for item in vectors if str(item.get("id")) == str(comment_id)), None)
        if target is None:
            raise ActionError(f"comment {comment_id} not found on feed", models.NOT_FOUND)
        return _checked(client.do_reply_from_detail(detail, target, content), "send guild feed reply")


class PreferGuildFeedAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", action: int = 1, **_: Any) -> Any:
        if not feed_id:
            raise ActionError("feed_id is required")
        client = await _client(ctx)
        return _checked(client.prefer_feed(feed_id, action=int(action)), "prefer guild feed")


class LikeGuildCommentAction(Action):
    async def run(self, ctx: Any, feed_id: str = "", comment_id: str = "",
                  guild_id: str = "", guild_number: str = "", channel_id: str = "",
                  like: bool = True, **_: Any) -> Any:
        if not feed_id or not comment_id:
            raise ActionError("feed_id and comment_id are required")
        gid, gnum = _guild(guild_id, guild_number)
        client = await _client(ctx)
        detail = _feed_detail(client, feed_id, gid, channel_id, gnum)
        comments = _checked(client.get_feed_comments(
            feed_id, guild_number=gnum or None, channel_id=channel_id or None,
            guild_id=gid or None,
        ), "get guild feed comments")
        vectors = ((comments.get("data") or {}).get("vecComment") or [])
        target = next((item for item in vectors if str(item.get("id")) == str(comment_id)), None)
        if target is None:
            raise ActionError(f"comment {comment_id} not found on feed", models.NOT_FOUND)
        return _checked(client.like_comment(detail, target, like=bool(like)), "like guild comment")


class DeleteGuildFeedAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", feed_id: str = "", **_: Any) -> Any:
        if not guild_id or not feed_id:
            raise ActionError("guild_id and feed_id are required")
        client = await _client(ctx)
        return _checked(client.delete_feed(guild_id, feed_id), "delete guild feed")


class WatchGuildFeedAction(Action):
    async def run(self, ctx: Any, guild_id: str = "", feed_id: str = "",
                  channel_id: str = "", interval: float = 20, **_: Any) -> Any:
        if not guild_id or not feed_id:
            raise ActionError("guild_id and feed_id are required")
        runtime = ctx.runtime
        watchers = getattr(runtime, "_guild_watchers", None)
        if watchers is None:
            watchers = {}
            setattr(runtime, "_guild_watchers", watchers)
        key = f"{ctx.account or ''}:{guild_id}:{feed_id}"
        if key in watchers:
            return {"watch_id": key, "started": False}
        # Fail the action, rather than returning started=true for a task that
        # will die before its first poll, when the channel cookie bridge is
        # unavailable.
        await _client(ctx)
        watcher = GuildEventWatcher(
            runtime, ctx.account or "", guild_id, feed_id, channel_id,
            interval=float(interval), self_id=ctx.self_id, context=ctx,
        )
        watchers[key] = watcher
        watcher.start()
        if watcher.task is not None and hasattr(runtime, "_tasks"):
            runtime._tasks.append(watcher.task)
        return {"watch_id": key, "started": True, "interval": watcher.interval}


class UnwatchGuildFeedAction(Action):
    async def run(self, ctx: Any, watch_id: str = "", guild_id: str = "",
                  feed_id: str = "", **_: Any) -> Any:
        watchers = getattr(ctx.runtime, "_guild_watchers", None) or {}
        key = watch_id or f"{ctx.account or ''}:{guild_id}:{feed_id}"
        watcher = watchers.pop(key, None)
        if watcher is None:
            return {"watch_id": key, "stopped": False}
        await watcher.stop()
        return {"watch_id": key, "stopped": True}
