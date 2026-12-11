from __future__ import annotations

import asyncio

from qsick.channel_events import GuildEventWatcher


class FakeRuntime:
    def __init__(self) -> None:
        self.events = []

    async def _publish(self, event):
        self.events.append(event)


class FakeClient:
    def __init__(self) -> None:
        self.feed_like = 0
        self.comments = [
            {"id": "c1", "postUser": {"id": "1"}, "likeInfo": {"count": 0}, "vecReply": []}
        ]

    def get_feed_detail(self, feed_id, guild_id, channel_id=None):
        return {"retcode": 0, "data": {"feed": {"total_like": {"like_count": self.feed_like}}}}

    def get_feed_comments(self, feed_id, guild_id, channel_id=None, **kwargs):
        return {"retcode": 0, "data": {"vecComment": self.comments}}


def test_guild_watcher_emits_new_comment_reply_and_likes() -> None:
    runtime = FakeRuntime()
    client = FakeClient()
    watcher = GuildEventWatcher(runtime, "1", "g1", "f1", interval=5)
    asyncio.run(watcher._poll_once(client))
    assert runtime.events == []
    client.feed_like = 1
    client.comments.append({
        "id": "c2", "postUser": {"id": "2"}, "likeInfo": {"count": 0},
        "vecReply": [{"id": "r1", "postUser": {"id": "3"}}],
    })
    asyncio.run(watcher._poll_once(client))
    kinds = [event["notice_type"] for event in runtime.events]
    assert "guild_feed_comment" in kinds
    assert "guild_feed_reply" in kinds
    assert "guild_feed_like" in kinds
