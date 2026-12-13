"""Poll a QQ channel feed over HTTP and publish comment/like/reply events.

The native GPro session is not reachable from the normal session, so this
watcher uses the verified pd.qq.com HTTP reads instead.  It is deliberately
poll-based: there is no push channel between QSICK and the channel web API.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from . import log as logmod
from .onebot import models
from .onebot.actions.system._cookies import domain_cookies
from .onebot.registry import ActionError
from .protocol.channel_http import ChannelHTTP

log = logmod.get_logger("Guild.Events")


async def _client(account: str = "", context: Any = None) -> ChannelHTTP:
    # The action context carries .call() for qzone.credentials; a bare account
    # is only useful for callers that already hold a context elsewhere.
    ctx = context if context is not None else _AccountContext(account)
    jar = await domain_cookies(ctx, "pd.qq.com")
    uin = str(jar.get("uin") or account or "")
    p_skey = str(jar.get("p_skey") or jar.get("skey") or "")
    if not uin or not p_skey:
        raise ActionError("guild watch: pd.qq.com returned no uin/p_skey", models.UPSTREAM)
    return ChannelHTTP(p_skey, uin, str(jar.get("p_uin") or f"o{uin}"))


class _AccountContext:
    """Minimal context accepted by domain_cookies (it only reads .account)."""

    def __init__(self, account: str) -> None:
        self.account = account


def _comments(detail: dict[str, Any]) -> list[dict[str, Any]]:
    return list(((detail.get("data") or {}).get("vecComment") or []))


def _replies(comment: dict[str, Any]) -> list[dict[str, Any]]:
    return list(comment.get("vecReply") or [])


def _like_count(value: Any) -> int:
    if isinstance(value, dict):
        for key in ("count", "like_count", "total_custom_like_count", "cnt"):
            if key in value and value.get(key) is not None:
                try:
                    return int(value[key])
                except (TypeError, ValueError):
                    pass
    return 0


class GuildEventWatcher:
    def __init__(self, runtime: Any, account: str, guild_id: str, feed_id: str,
                 channel_id: str = "", interval: float = 20.0,
                 self_id: int = 0, context: Any = None) -> None:
        self.runtime = runtime
        self.account = str(account or "")
        self.context = context
        self.guild_id = str(guild_id)
        self.feed_id = str(feed_id)
        self.channel_id = str(channel_id or "")
        self.interval = max(5.0, float(interval))
        self.self_id = int(self_id or 0)
        self.task: asyncio.Task[Any] | None = None
        self._seen_comments: set[str] = set()
        self._seen_replies: set[str] = set()
        self._comment_likes: dict[str, int] = {}
        self._feed_like = -1
        self._first = True
        self._stopping = False
        self.last_error = ""

    def start(self) -> None:
        if self.task is not None and not self.task.done():
            return
        self.task = asyncio.create_task(self._run(), name=f"guild-watch-{self.feed_id}")

    async def stop(self) -> None:
        self._stopping = True
        task = self.task
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.task = None

    async def _emit(self, notice_type: str, payload: dict[str, Any]) -> None:
        event = {
            "post_type": "notice",
            "notice_type": notice_type,
            "time": int(time.time()),
            "self_id": self.self_id,
            **payload,
        }
        try:
            await self.runtime._publish(event)
        except Exception:  # noqa: BLE001 - a watcher must not kill the runtime
            pass

    async def _poll_once(self, client: ChannelHTTP) -> None:
        detail = await asyncio.to_thread(client.get_feed_detail,
                                         self.feed_id, channel_id=self.channel_id or None,
                                         guild_id=self.guild_id)
        if detail.get("retcode") not in (None, 0):
            return
        comments_response = await asyncio.to_thread(
            client.get_feed_comments, self.feed_id, guild_number=None,
            channel_id=self.channel_id or None, guild_id=self.guild_id,
            reply_list_num=10)
        comments = _comments(comments_response)
        feed = (detail.get("data") or {}).get("feed") or {}
        feed_like = _like_count(feed.get("total_like") or feed.get("likeInfo"))

        if self._first:
            self._seen_comments = {str(item.get("id")) for item in comments if item.get("id")}
            self._seen_replies = {
                str(reply.get("id"))
                for comment in comments for reply in _replies(comment) if reply.get("id")
            }
            self._comment_likes = {
                str(comment.get("id")): _like_count(comment.get("likeInfo"))
                for comment in comments if comment.get("id")
            }
            self._feed_like = feed_like
            self._first = False
            return

        for comment in comments:
            cid = str(comment.get("id") or "")
            if cid and cid not in self._seen_comments:
                self._seen_comments.add(cid)
                user = (comment.get("postUser") or {}).get("id")
                await self._emit("guild_feed_comment", {
                    "guild_id": self.guild_id,
                    "feed_id": self.feed_id,
                    "channel_id": self.channel_id,
                    "comment_id": cid,
                    "user_id": int(user) if str(user or "").isdigit() else 0,
                    "comment": comment,
                })
            current = _like_count(comment.get("likeInfo"))
            previous = self._comment_likes.get(cid, current)
            if cid and current > previous:
                await self._emit("guild_feed_comment_like", {
                    "guild_id": self.guild_id,
                    "feed_id": self.feed_id,
                    "channel_id": self.channel_id,
                    "comment_id": cid,
                    "like_count": current,
                    "delta": current - previous,
                })
            if cid:
                self._comment_likes[cid] = current
            for reply in _replies(comment):
                rid = str(reply.get("id") or "")
                if rid and rid not in self._seen_replies:
                    self._seen_replies.add(rid)
                    user = (reply.get("postUser") or {}).get("id")
                    await self._emit("guild_feed_reply", {
                        "guild_id": self.guild_id,
                        "feed_id": self.feed_id,
                        "channel_id": self.channel_id,
                        "comment_id": cid,
                        "reply_id": rid,
                        "user_id": int(user) if str(user or "").isdigit() else 0,
                        "reply": reply,
                    })

        if self._feed_like >= 0 and feed_like > self._feed_like:
            await self._emit("guild_feed_like", {
                "guild_id": self.guild_id,
                "feed_id": self.feed_id,
                "channel_id": self.channel_id,
                "like_count": feed_like,
                "delta": feed_like - self._feed_like,
            })
        self._feed_like = feed_like

    async def _run(self) -> None:
        try:
            client = await _client(self.account, self.context)
        except Exception as exc:  # noqa: BLE001 - surface a dead watcher at once
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warn("guild watcher failed to start",
                     account=self.account, guild_id=self.guild_id,
                     feed_id=self.feed_id, error=self.last_error)
            return
        while not self._stopping:
            try:
                await self._poll_once(client)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - transient HTTP error, retry next tick
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warn("guild watcher poll failed",
                         account=self.account, guild_id=self.guild_id,
                         feed_id=self.feed_id, error=self.last_error)
            try:
                await asyncio.sleep(self.interval)
            except asyncio.CancelledError:
                raise
