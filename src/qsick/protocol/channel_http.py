#!/usr/bin/env python3
"""Standalone HTTP client for QQ channel feed endpoints.

This is intentionally independent of QSICK and of the native TRPC transport.
The only native/hook-provided inputs are:

    p_skey, uin, p_uin

Everything else (bkn, headers, URL, JSON body) is built here.  The channel
web app uses these endpoints under https://pd.qq.com/qunng/guild/gotrpc/auth/.

Verified read path:
    GetFeedDetail  -> 200 with a cookie + bkn (test account)

The DoComment request body is not yet fully known; pass ``body=`` explicitly
until it is captured/confirmed.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE = "https://pd.qq.com/qunng/guild/gotrpc/auth/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "QQEX/9.9.33-52230 Chrome/144.0.7559.60  Safari/537.36 "
    "OS/win32,x64 QQAppId/537379411 QQEXBrowser/1.0.0.0 QQWebContentView/1.0.0.0"
)


def bkn(p_skey: str) -> int:
    """The bkn derived from p_skey (verified against a captured value)."""
    value = 5381
    for char in p_skey:
        value = (value + ((value << 5) & 0x7FFFFFFF) + ord(char)) & 0x7FFFFFFF
    return value


class ChannelHTTP:
    def __init__(
        self,
        p_skey: str,
        uin: str,
        p_uin: str | None = None,
        appid: str = "537246381",
        proxy: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.p_skey = p_skey
        self.uin = str(uin)
        self.p_uin = p_uin or ("o" + self.uin)
        self.appid = appid
        self.timeout = timeout
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            # Do not silently inherit a broken environment proxy.
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)

    @classmethod
    def from_cookie_file(
        cls, path: str | Path, proxy: str | None = None, appid: str = "537246381"
    ) -> "ChannelHTTP":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            p_skey=str(payload.get("p_skey") or ""),
            uin=str(payload.get("uin") or ""),
            p_uin=str(payload.get("p_uin") or "") or None,
            appid=appid,
            proxy=proxy,
        )

    def request(
        self,
        service: str,
        method: str,
        service_type: int,
        body: dict[str, Any],
        referer: str = "https://pd.qq.com/",
        extra_headers: dict[str, str] | None = None,
        include_oidb: bool = True,
        path_prefix: str = "auth",
    ) -> dict[str, Any]:
        query = urllib.parse.urlencode({
            "bkn": bkn(self.p_skey),
            "_t": int(time.time() * 1000),
            "_v": "1.0.1",
            "client_platform": "pcqqexbrowser",
        })
        url = f"https://pd.qq.com/qunng/guild/gotrpc/{path_prefix}/{service}/{method}?{query}"
        headers = {
            "accept": "application/json",
            "content-type": "application/json",
            "origin": "https://pd.qq.com",
            "referer": referer,
            "user-agent": USER_AGENT,
            "x-qq-client-appid": self.appid,
            "cookie": f"p_uin={self.p_uin}; uin={self.uin}; p_skey={self.p_skey}",
        }
        if include_oidb:
            headers["x-oidb"] = json.dumps({
                "uint32_command": "",
                "uint32_service_type": service_type,
            }, separators=(",", ":"))
        if extra_headers:
            headers.update(extra_headers)
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
                return json.loads(raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            raise RuntimeError(f"HTTP {error.code}: {text[:500]}") from error

    def get_feed_detail(
        self,
        feed_id: str,
        guild_number: str | None = None,
        channel_id: str | None = None,
        user_id: str | None = None,
        create_time: int | None = None,
        referer: str | None = None,
        guild_id: str | None = None,
    ) -> dict[str, Any]:
        if not guild_number and not guild_id:
            raise ValueError("provide guild_number or guild_id")
        sign: dict[str, Any] = {}
        if guild_id:
            sign["guild_id"] = str(guild_id)
        else:
            sign["guild_number"] = str(guild_number)
        if channel_id:
            sign["channel_id"] = str(channel_id)
        body: dict[str, Any] = {
            "feedId": feed_id,
            "from": 2,
            "detail_type": 1,
            "channelSign": sign,
            "extInfo": {"mapInfo": [
                {"key": "qc-tabid", "value": "ark"},
                {"key": "qc-pageid", "value": "pc"},
            ]},
        }
        if user_id:
            body["userId"] = str(user_id)
        if create_time is not None:
            body["createTime"] = int(create_time)
        guild = guild_number or guild_id
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetFeedDetail",
            12,
            body,
            referer or f"https://pd.qq.com/g/{guild}/post/{feed_id}",
        )

    def get_feed_comments(
        self,
        feed_id: str,
        guild_number: str | None = None,
        channel_id: str | None = None,
        attach_info: str = "",
        referer: str | None = None,
        user_id: str | None = None,
        guild_id: str | None = None,
        list_num: int = 20,
        ranking_type: int = 1,
        reply_list_num: int = 1,
    ) -> dict[str, Any]:
        if not guild_number and not guild_id:
            raise ValueError("provide guild_number or guild_id")
        sign: dict[str, Any] = {}
        if guild_id:
            sign["guild_id"] = str(guild_id)
        else:
            sign["guild_number"] = str(guild_number)
        if channel_id:
            sign["channel_id"] = str(channel_id)
        body: dict[str, Any] = {
            "feedId": str(feed_id),
            "listNum": int(list_num),
            "from": 1,
            "src": 0,
            "attchInfo": attach_info,
            "needInsertCommentID": "",
            "needInsertReplyID": "",
            "channelSign": sign,
            "extInfo": {"mapInfo": [
                {"key": "qc-tabid", "value": ""},
                {"key": "qc-pageid", "value": ""},
            ]},
            "rankingType": int(ranking_type),
            "replyListNum": int(reply_list_num),
        }
        if user_id:
            body["userId"] = str(user_id)
        guild = guild_id or guild_number
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetFeedComments",
            16,
            body,
            referer or f"https://pd.qq.com/g/{guild}/post/{feed_id}",
        )

    def get_next_page_replies(
        self,
        feed_id: str,
        comment_id: str,
        attach_info: str,
        guild_id: str,
        channel_id: str | None = None,
        page_size: int = 5,
        referer: str | None = None,
    ) -> dict[str, Any]:
        sign: dict[str, Any] = {"guild_id": str(guild_id)}
        if channel_id:
            sign["channel_id"] = str(channel_id)
        body = {
            "comment_id": str(comment_id),
            "attach_info": attach_info,
            "feed_id": str(feed_id),
            "page_size": int(page_size),
            "channelSign": sign,
        }
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetNextPageReplies",
            2,
            body,
            referer or f"https://pd.qq.com/g/{guild_id}/post/{feed_id}",
        )

    def get_guild_feeds(
        self,
        guild_number: str | None = None,
        get_type: int = 1,
        sort_option: int = 0,
        count: int = 10,
        attach_info: str = "",
        referer: str | None = None,
        guild_id: str | None = None,
    ) -> dict[str, Any]:
        if not guild_number and not guild_id:
            raise ValueError("provide guild_number or guild_id")
        body = {
            "count": int(count),
            "from": 7,
            "get_type": int(get_type),
            "feedAttchInfo": attach_info,
            "sortOption": int(sort_option),
            "need_channel_list": False,
            "need_top_info": False,
        }
        if guild_id:
            body["guild_id"] = str(guild_id)
        else:
            body["guild_number"] = str(guild_number)
        guild = guild_id or guild_number
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetGuildFeeds",
            13,
            body,
            referer or f"https://pd.qq.com/g/{guild}",
        )

    def get_channel_timeline_feeds(
        self,
        guild_number: str | None,
        channel_id: str,
        sort_option: int = 0,
        count: int = 10,
        attach_info: str = "",
        referer: str | None = None,
        guild_id: str | None = None,
    ) -> dict[str, Any]:
        if not guild_number and not guild_id:
            raise ValueError("provide guild_number or guild_id")
        body: dict[str, Any] = {
            "count": int(count),
            "from": 7,
            "channelSign": {"channel_id": str(channel_id)},
            "feedAttchInfo": attach_info,
            "sortOption": int(sort_option),
            "need_top_info": False,
        }
        if guild_id:
            body["guild_id"] = str(guild_id)
        else:
            body["guild_number"] = str(guild_number)
        guild = guild_id or guild_number
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetChannelTimelineFeeds",
            11,
            body,
            referer or f"https://pd.qq.com/g/{guild}",
        )


    def get_guild_and_channel(
        self,
        guild_id: str,
        business_type: int = 0,
    ) -> dict[str, Any]:
        """Web channel/category aggregation for one guild."""
        return self.request(
            "trpc.group_pro.cmd0x1258.AggregationService",
            "GetGuildAndChannel",
            1,
            {"guild_id": str(guild_id), "business_type": int(business_type)},
            f"https://pd.qq.com/g/{guild_id}",
            extra_headers={"x-oidb": json.dumps({
                "uint32_command": "0x1258",
                "uint32_service_type": 1,
            }, separators=(",", ":"))},
        )

    def get_admin_feeds(
        self,
        guild_id: str,
        channel_ids: list[str],
        limit: int = 20,
        attach_info: str = "",
    ) -> dict[str, Any]:
        """Content-management feed list used by the admin page."""
        body = {
            "limit": int(limit),
            "feed_attach_info": attach_info,
            "filter_condition": {
                "feed_condition": {
                    "feed_data_filter": [],
                    "feed_type_filter": [{"feed_types": []}],
                },
                "user_condition": {
                    "user_type_filter": {"user_type": [0]},
                    "user_data_filter": [{"user_data": 2, "filter_value": []}],
                },
                "guild_id": str(guild_id),
                "channel_ids": [str(item) for item in channel_ids],
            },
        }
        return self.request(
            "trpc.qchannel.web_feeds_reader.WebFeedsReaderSvr",
            "GetChannelTimelineFeedsByCondition",
            1,
            body,
            f"https://pd.qq.com/admin/{guild_id}/content-manage",
            extra_headers={"x-oidb": json.dumps({
                "uint32_service_type": 1,
                "uint32_command": "0x931b",
            }, separators=(",", ":"))},
            path_prefix="v1",
        )

    def prefer_feed(
        self,
        feed_id: str,
        action: int = 1,
        referer: str = "https://pd.qq.com/",
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """action: 1 = like, 3 = unlike (captured DoFeedPrefer5)."""
        body = {
            "feed_id": str(feed_id),
            "action": int(action),
            "extInfo": {"mapInfo": [
                {"key": "re_page_id", "value": ""},
                {"key": "re_sgrp_pg_forum_type", "value": ""},
                {"key": "page_id", "value": "pg_sgrp_forum_detail"},
            ]},
        }
        return self.request(
            "trpc.qchannel.commwriter.ComWriter",
            "DoFeedPrefer5",
            0,
            body,
            referer,
            extra_headers=extra_headers,
            include_oidb=False,
        )

    def get_notices(
        self,
        guild_id: str,
        page_num: int = 15,
        attach_info: str = "",
        referer: str = "https://pd.qq.com/",
    ) -> dict[str, Any]:
        body = {
            "page_num": int(page_num),
            "guildID": str(guild_id),
            "attach_info": attach_info,
        }
        return self.request(
            "trpc.qchannel.commreader.ComReader",
            "GetNotices1",
            3,
            body,
            referer,
        )

    def get_notice_list(
        self,
        guild_id: str,
        offset: int = 0,
        limit: int = 15,
        private_msg_type: int = 6,
        referer: str = "https://pd.qq.com/",
    ) -> dict[str, Any]:
        body = {
            "guild_id": str(guild_id),
            "offset": int(offset),
            "limit": int(limit),
            "private_msg_type_v8992": int(private_msg_type),
        }
        return self.request(
            "trpc.group_pro.notice_list.Handler",
            "GetList",
            3,
            body,
            referer,
            extra_headers={"x-oidb": json.dumps({
                "uint32_service_type": 3,
                "uint32_command": "0xfc6",
            }, separators=(",", ":"))},
        )

    def like_comment(
        self,
        feed_detail: dict[str, Any],
        comment: dict[str, Any],
        like: bool = True,
        referer: str | None = None,
    ) -> dict[str, Any]:
        return self._do_like(feed_detail, comment, comment, 3 if like else 4, referer)

    def like_reply(
        self,
        feed_detail: dict[str, Any],
        comment: dict[str, Any],
        reply: dict[str, Any],
        like: bool = True,
        referer: str | None = None,
    ) -> dict[str, Any]:
        return self._do_like(feed_detail, comment, reply, 5 if like else 6, referer)

    def _do_like(
        self,
        feed_detail: dict[str, Any],
        comment: dict[str, Any],
        target: dict[str, Any],
        like_type: int,
        referer: str | None = None,
    ) -> dict[str, Any]:
        data = feed_detail.get("data") or {}
        feed = data.get("feed") or {}
        if not feed:
            raise ValueError("GetFeedDetail response has no data.feed")
        old_like = target.get("likeInfo") or {}
        count = int(old_like.get("count") or 0)
        status = 1 if like_type in (3, 5) else 0
        count = max(0, count + (1 if status else -1))
        like_info = {
            "id": str(target.get("id") or ""),
            "count": count,
            "vecUser": old_like.get("vecUser") or [],
            "hasLikedCount": old_like.get("hasLikedCount"),
            "ownerStatus": old_like.get("ownerStatus"),
            "status": status,
            "busiData": old_like.get("busiData"),
            "jumpUrl": old_like.get("jumpUrl"),
            "postUser": old_like.get("postUser"),
        }
        payload = {
            "feed": feed,
            "from": 1,
            "src": 0,
            "extInfo": {"mapInfo": [
                {"key": "qc-tabid", "value": ""},
                {"key": "qc-pageid", "value": ""},
            ]},
            "comment": comment,
            "like": like_info,
            "likeType": int(like_type),
        }
        return self.request(
            "trpc.qchannel.commwriter.ComWriter",
            "DoLike",
            3,
            payload,
            referer or "https://pd.qq.com/",
        )


    def get_share_url(
        self,
        guild_id: str,
        feed_id: str,
        business_type: int = 2,
        platform_source: str = "web",
        short_link: bool = True,
    ) -> dict[str, Any]:
        """Get the pd.qq.com share URL for a feed (Chrome captured shape)."""
        raw = b"\x0a" + bytes([len(feed_id)]) + feed_id.encode("utf-8")
        business_param = base64.b64encode(raw).decode("ascii")
        body = {
            "guildId": str(guild_id),
            "businessParam": {
                "businessType": int(business_type),
                "businessParam": business_param,
            },
            "urlParams": [{"key": "platformSource", "value": platform_source}],
            "isShortLink": bool(short_link),
        }
        return self.request(
            "trpc.group_pro.channel_share_svr.ChannelShareURLSvr",
            "GetShareURL10",
            0,
            body,
            "https://pd.qq.com/",
            include_oidb=False,
        )


    def do_comment(
        self,
        feed_id: str,
        feed_create_time: int,
        content: str,
        body: dict[str, Any] | None = None,
        referer: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a comment.

        If ``body`` is omitted, a minimal candidate is sent; use
        build_comment_body() with a GetFeedDetail response for the full shape.
        """
        payload = body or {
            "feedId": feed_id,
            "feedCreateTime": int(feed_create_time),
            "content": content,
        }
        return self.request(
            "trpc.qchannel.commwriter.ComWriter",
            "DoComment",
            8,
            payload,
            referer or f"https://pd.qq.com/g/0/post/{feed_id}",
            extra_headers=extra_headers,
        )

    def delete_feed(
        self,
        guild_id: str,
        feed_id: str,
        remove_poster: bool = False,
        select_channel: bool = False,
    ) -> dict[str, Any]:
        """Delete a feed through the channel admin BatchOperateSvr endpoint."""
        body = {
            "guild_id": str(guild_id),
            "operate_type": 2,
            "remove_poster": bool(remove_poster),
            "include": {
                "feed_ids": [str(feed_id)],
                "select_channel": bool(select_channel),
            },
        }
        return self.request(
            "trpc.group_pro.cmd0xf57.BatchOperateSvr",
            "HandleProcess",
            1,
            body,
            f"https://pd.qq.com/admin/{guild_id}/content-manage",
            extra_headers={"x-oidb": json.dumps({
                "uint32_service_type": 1,
                "uint32_command": "0x91f9",
            }, separators=(",", ":"))},
            path_prefix="v1",
        )


    def publish_feed(
        self,
        guild_id: str,
        channel_id: str,
        poster_id: str,
        content: str,
        feed_type: int = 1,
        guild_number: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Publish a plain-text channel post."""
        create_time = str(int(time.time()))
        feed = {
            "createTime": create_time,
            "poster": {"id": str(poster_id)},
            "channelInfo": {"sign": {
                "guild_id": str(guild_id),
                "channel_id": str(channel_id),
            }},
            "contents": {"contents": [
                {"type": 1, "text_content": {"text": content}},
            ]},
            "images": [],
            "videos": [],
            "title": {},
            "feedType": int(feed_type),
            "feed_risk_info": {
                "declaration_type": 0,
                "icon_url": "",
                "risk_content": "",
            },
        }
        payload = {
            "feed": feed,
            "jsonFeed": json.dumps(feed, ensure_ascii=False, separators=(",", ":")),
            "client_content": {
                "clientImageContents": [],
                "clientVideoContents": [],
            },
        }
        guild = guild_number or guild_id
        return self.request(
            "trpc.qchannel.commwriter.ComWriter",
            "PublishFeed",
            10,
            payload,
            f"https://pd.qq.com/g/{guild}",
            extra_headers=extra_headers,
        )

    def do_reply_from_detail(
        self,
        feed_detail: dict[str, Any],
        comment: dict[str, Any],
        content: str,
        reply_type: int = 1,
        referer: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Reply to a comment using a GetFeedComments comment object."""
        data = feed_detail.get("data") or {}
        feed = data.get("feed") or {}
        login_user = data.get("loginUser") or data.get("login_user")
        if not feed or not login_user:
            raise ValueError("GetFeedDetail response needs data.feed and data.loginUser")
        target_user = comment.get("postUser")
        if not target_user:
            raise ValueError("comment has no postUser")
        reply = {"targetUser": target_user, "postUser": login_user}
        payload = {
            "replyType": int(reply_type),
            "comment": comment,
            "reply": reply,
            "jsonReply": json.dumps({
                "contents": [{"type": 1, "text_content": {"text": content}}],
            }, ensure_ascii=False, separators=(",", ":")),
            "feed": feed,
            "from": 1,
            "src": 0,
            "extInfo": {"mapInfo": [
                {"key": "qc-tabid", "value": ""},
                {"key": "qc-pageid", "value": ""},
            ]},
        }
        channel = feed.get("channelInfo") or {}
        sign = channel.get("sign") or {}
        feed_id = str(feed.get("id") or "")
        guild_number = str(channel.get("guild_number") or "")
        channel_id = str(sign.get("channel_id") or "")
        default_referer = f"https://pd.qq.com/g/{guild_number}/post/{feed_id}"
        if channel_id:
            default_referer += f"?subc={channel_id}"
        return self.request(
            "trpc.qchannel.commwriter.ComWriter",
            "DoReply",
            8,
            payload,
            referer or default_referer,
            extra_headers=extra_headers,
        )

    def do_comment_from_detail(
        self,
        feed_detail: dict[str, Any],
        content: str,
        comment_type: int = 1,
        referer: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a comment using the full body shape captured from Chrome CDP."""
        body = build_comment_body(feed_detail, content, comment_type)
        data = feed_detail.get("data") or {}
        feed = data.get("feed") or {}
        channel = feed.get("channelInfo") or {}
        sign = channel.get("sign") or {}
        feed_id = str(feed.get("id") or "")
        guild_number = str(channel.get("guild_number") or "")
        channel_id = str(sign.get("channel_id") or "")
        default_referer = f"https://pd.qq.com/g/{guild_number}/post/{feed_id}"
        if channel_id:
            default_referer += f"?subc={channel_id}"
        return self.do_comment(
            feed_id,
            int(feed.get("createTime") or 0),
            content,
            body=body,
            referer=referer or default_referer,
            extra_headers=extra_headers,
        )


def build_comment_body(
    feed_detail: dict[str, Any],
    content: str,
    comment_type: int = 1,
) -> dict[str, Any]:
    """Build the full DoComment body observed in Chrome CDP.

    Required response fields:
      data.loginUser  -> comment.postUser
      data.feed       -> top-level feed (id/poster/createTime/channelInfo)
    """
    data = feed_detail.get("data") or {}
    feed = data.get("feed") or {}
    login_user = data.get("loginUser") or data.get("login_user")
    if not login_user:
        raise ValueError("GetFeedDetail response has no data.loginUser")
    if not feed:
        raise ValueError("GetFeedDetail response has no data.feed")
    feed_body = {
        key: feed.get(key)
        for key in ("id", "poster", "createTime", "channelInfo")
        if key in feed
    }
    return {
        "commentType": int(comment_type),
        "comment": {"postUser": login_user},
        "jsonComment": json.dumps({
            "contents": [{"type": 1, "text_content": {"text": content}}],
        }, ensure_ascii=False, separators=(",", ":")),
        "feed": feed_body,
        "from": 1,
        "src": 0,
        "extInfo": {"mapInfo": [
            {"key": "qc-tabid", "value": ""},
            {"key": "qc-pageid", "value": ""},
        ]},
    }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="Standalone QQ channel HTTP client")
    parser.add_argument("--p-skey", default="")
    parser.add_argument("--uin", default="")
    parser.add_argument("--cookie-json", type=Path, help="output of cookie_extract.py")
    parser.add_argument("--feed-id", required=True)
    parser.add_argument("--guild-number", required=True)
    parser.add_argument("--channel-id", default="")
    parser.add_argument("--proxy", default="")
    parser.add_argument("--app-id", default="537246381")
    parser.add_argument("--detail", action="store_true")
    parser.add_argument("--comments", action="store_true")
    parser.add_argument("--comment", default="", help="post this comment through the HTTP API")
    args = parser.parse_args(argv)
    if args.cookie_json:
        client = ChannelHTTP.from_cookie_file(
            args.cookie_json, proxy=args.proxy or None, appid=args.app_id)
    elif args.p_skey and args.uin:
        client = ChannelHTTP(
            args.p_skey, args.uin, appid=args.app_id, proxy=args.proxy or None)
    else:
        parser.error("provide --cookie-json or --p-skey/--uin")
    if args.detail:
        result = client.get_feed_detail(args.feed_id, args.guild_number, args.channel_id or None)
        print(json.dumps(result, ensure_ascii=False)[:2000])
    if args.comments:
        result = client.get_feed_comments(args.feed_id, args.guild_number, args.channel_id or None)
        print(json.dumps(result, ensure_ascii=False)[:2000])
    if args.comment:
        detail = client.get_feed_detail(args.feed_id, args.guild_number, args.channel_id or None)
        result = client.do_comment_from_detail(detail, args.comment)
        print(json.dumps(result, ensure_ascii=False)[:2000])
    if not args.detail and not args.comments and not args.comment:
        parser.error("choose --detail, --comments or --comment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
