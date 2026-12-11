# QQ 频道 HTTP actions

These actions use the verified `pd.qq.com` HTTP API. They do not need the
native GPro session; cookies are minted through the existing QSICK
`domain_cookies` bridge.

## Cookies

```text
get_guild_cookies
```

Returns:

```json
{"uin":"...","p_uin":"...","p_skey":"...","cookies":"...","bkn":"..."}
```

The client uses `p_skey`, `uin` and `p_uin`; `bkn` is derived locally.

## Reads

```text
get_guild_and_channel      guild_id
get_guild_feeds            guild_id | guild_number, get_type, count, sort_option, attach_info
get_guild_feed_detail      feed_id, guild_id, channel_id
get_guild_feed_comments    feed_id, guild_id, channel_id, attach_info, list_num
get_guild_notices          guild_id, page_num, attach_info
get_guild_share_url        guild_id, feed_id
get_guild_admin_feeds      guild_id, channel_ids, limit, attach_info
```

## Writes

```text
send_guild_feed            guild_id, channel_id, content, poster_id
send_guild_feed_comment    feed_id, guild_id, content
send_guild_feed_reply      feed_id, guild_id, comment_id, content
prefer_guild_feed          feed_id, action (1 like, 3 unlike)
like_guild_comment         feed_id, comment_id, like
delete_guild_feed          guild_id, feed_id (channel admin cookie required)
```

## Events

Start a poller for one feed:

```text
watch_guild_feed           guild_id, feed_id, channel_id, interval
```

Stop it:

```text
unwatch_guild_feed         watch_id | guild_id + feed_id
```

Emitted OneBot notices:

```text
notice_type = guild_feed_comment
notice_type = guild_feed_reply
notice_type = guild_feed_like
notice_type = guild_feed_comment_like
```

The first poll records the current state and emits nothing; later new comments,
replies and like-count increases are emitted. Likes are count-based because the
web feed detail does not provide a stable user list for them.

Limitations:

- web endpoints only; no native GuildService fallback
- `delete_guild_feed` needs the channel administrator's cookie
- likes carry count/delta, not a guaranteed actor list
- the poller is polling, not a push stream
