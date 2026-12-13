"""QZone (QQ 空间) client: pskey + g_tk in, HTTP out.

## Why this lives in Python

The credential is the only part that has to come from inside QQ: `p_skey` for `qzone.qq.com` sits behind
`TipOffService`, so the injected script exposes it as the `qzone.credentials` op. Everything after that is plain
HTTPS, which belongs on this side -- it can be tested without a session, and a new route costs no DLL rebuild.

## The two transports

Both are reachable and neither is optional, because the routes split between them:

    trpc   POST https://h5.qzone.qq.com/http2rpc/gotrpc/v1/{service}/{method}?g_tk=…
           headers: Cookie, x-oidb {"uint32_command":"0x…","uint32_service_type":"0|1"}, x-web-qua
           request and response bodies are JSON

    cgi    GET  https://h5.qzone.qq.com/proxy/domain/{host}/{path}?g_tk=…
           headers: Cookie only; the response is JSONP-wrapped and has to be unwrapped

The `x-oidb` header is not decoration: without it the gateway answers `retcode 4001 not authorized` for every
request, which was once mistaken for "this client is refused". It is the routing key.

## What is measured, and what is guessed

Reachable and verified (2026-11-23, account 390***8034):

    EntranceCtrl/BatchEntranceWhitelist   0x9741/0     retcode 0
    FeedsReader/GetFriendFeeds            0x97e5/0     retcode 0, feeds present
    FeedsReader/GetShuoshuoList           0x9a97/1     retcode 0
    FeedsReader/GetPublicRecomFeeds       0x9a38/0     retcode 0 but total 0 (account not whitelisted)
    InteractionWriter/DeleteComment       0x9989/0     retcode 10000 -> routed and authorized
    old CGI cgi_userinfo_get_all                       code 0 "获取成功", real profile

Everything else -- the exact body fields for detail/comments/likes/publishing -- is inferred from the shape of the
responses, because the server is tolerant: `GetFriendFeeds` answered `retcode 0` for a body of `{}` and for one
carrying plausible fields alike. Where a field is guesswork it is marked as such, so a failure here reads as "wrong
guess" rather than "no permission".

## Feed identifiers are nested

A feed's top level is entirely `cell_*` keys. The identifiers sit one level down, as `feed_id` (hex) and `app_id`.
Looking for `feed.id` finds nothing, and the server answers an empty-id request with `retcode 0` plus empty data --
a silent false success. :func:`normalize_feed` walks for them.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from ..log import get_logger

from . import js_literal, qzone_html

log = get_logger("Protocol.Qzone")

#: The gateway and the h5 CGIs are the ones the PC Qzone page talks to; a browser-like agent is part of
#: being accepted there. Shared so the cookie jump and every CGI request present the same identity.
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

TRPC_ROOT = "https://h5.qzone.qq.com/http2rpc/gotrpc/v1/"
WEB_ROOT = "https://h5.qzone.qq.com/proxy/domain/"
#: The legacy feed CGI. h5-only: it answers to a cookie jar, not to a pskey.
FEEDS_SNOWLUMA_URL = ("https://h5.qzone.qq.com/proxy/domain/ic2.qzone.qq.com/cgi-bin/feeds/"
                      "feeds3_html_more")
#: Writes go through a different gateway. Measured: the publish CGI on the `h5` root answers 403, while the same
#: path on `user` answers; the read CGIs are the other way round. So the root is chosen per route, not globally.
USER_ROOT = "https://user.qzone.qq.com/proxy/domain/"
#: Routes that must use `USER_ROOT`.
#: Routes that answer on `user.qzone.qq.com`.
#:
#: `set_msg_right` is listed here after testing the alternative: the reference implementation sends `emotion_cgi_update`
#: to the `h5.qzone.qq.com/proxy/domain/` root, but measured here the h5 root answers `403` to both
#: the pskey cookie and the full jar, and `user.` root at least accepts `ugc_right=1`. Moving it
#: bought nothing, so it stays where something works.
USER_ROOT_ROUTES = frozenset({"publish", "delete_msg", "set_profile", "set_ban", "set_msg_right"})
#: The picture upload endpoint is not behind /proxy/domain -- it is its own host.
UP_URL = "https://up.qzone.qq.com/cgi-bin/upload/cgi_upload_image"
#: The client identifier the H5 pages send. The server may grey-release on it, so it is a constant to be updated
#: together with the client version, not a value to invent per request.
WEB_QUA = "V1_HT5_QZ_9.9.32_001_IDC_B"
ORIGIN = "https://h5.qzone.qq.com"
REFERER = "https://h5.qzone.qq.com/pc-qzone/index.html"
REQUEST_TIMEOUT = 20.0
#: A ticket is good for a while; re-asking per request would spam the kernel and the server.
CREDENTIAL_TTL = 300.0

#: route key -> (service, method, command, service_type). Service types come from the route table in
#: `QQ空间-ds/附录B` §B.4.1 and were confirmed by the three reads above.
TRPC_ROUTES: dict[str, tuple[str, str, str, str]] = {
    "capabilities": ("trpc.public_qzone.entrance_ctrl.EntranceCtrl", "BatchEntranceWhitelist", "0x9741", "0"),
    "friend_feeds": ("trpc.qzone.feeds_reader.FeedsReader", "GetFriendFeeds", "0x97e5", "0"),
    "shuoshuo_list": ("trpc.qzone.feeds_reader.FeedsReader", "GetShuoshuoList", "0x9a97", "1"),
    "feed_detail": ("trpc.qzone.feeds_reader.FeedsReader", "GetFeedDetail", "0x97b1", "1"),
    "comments": ("trpc.qzone.feeds_reader.FeedsReader", "GetComment", "0x9bfd", "1"),
    "replies": ("trpc.qzone.feeds_reader.FeedsReader", "GetReplies", "0x9bfe", "1"),
    "publish": ("trpc.qzone.feeds_writer.FeedsWriter", "PublishFeed", "0x9775", "1"),
    "forward": ("trpc.qzone.feeds_writer.FeedsWriter", "ForwardFeed", "0x969a", "1"),
    "like": ("trpc.qzone.interaction_writer.InteractionWriter", "DoLike", "0x9699", "1"),
    "unlike": ("trpc.qzone.interaction_writer.InteractionWriter", "UnLike", "0x969c", "1"),
    "add_comment": ("trpc.qzone.interaction_writer.InteractionWriter", "AddComment", "0x9676", "1"),
    "add_reply": ("trpc.qzone.interaction_writer.InteractionWriter", "AddReply", "0x9677", "1"),
    "delete_comment": ("trpc.qzone.interaction_writer.InteractionWriter", "DeleteComment", "0x9989", "0"),
    "delete_reply": ("trpc.qzone.interaction_writer.InteractionWriter", "DeleteReply", "0x998a", "0"),
    # Public qzone ("空友爱看"). Reachable, but this account answers total 0: not on the whitelist.
    "public_feeds": ("trpc.qzone.feeds_reader.FeedsReader", "GetPublicRecomFeeds", "0x9a38", "0"),
    "public_upvote": ("trpc.public_qzone.interaction.UFOComment", "Upvote", "0x9d18", "1"),
    "public_downvote": ("trpc.public_qzone.interaction.UFOComment", "Downvote", "0x9d19", "1"),
    "public_follow": ("trpc.public_qzone.relation.RelationService", "Follow", "0x9d1a", "1"),
    "public_unfollow": ("trpc.public_qzone.relation.RelationService", "Unfollow", "0x9d1b", "1"),
    # Share cards. `CreateShare` is what the Qzone pages call for "分享到…"; it answers with the
    # Ark JSON in `template_data`, so no local Ark builder is needed.
    "share_ark": ("trpc.qq.share.Service", "CreateShare", "0x9409", "1"),
}

#: Old CGI routes: key -> (host + path, needs g_tk). Bodies are form-encoded on writes and query strings on reads.
CGI_ROUTES: dict[str, str] = {
    "profile": "base.qzone.qq.com/cgi-bin/user/cgi_userinfo_get_all",
    "set_profile": "w.qzone.qq.com/cgi-bin/user/cgi_apply_updateuserinfo_new",
    "own_msg_detail": "taotao.qq.com/cgi-bin/emotion_cgi_msgdetail_v6",
    "set_msg_right": "taotao.qzone.qq.com/cgi-bin/emotion_cgi_update",
    "set_ban": "w.qzone.qq.com/cgi-bin/right/cgi_black_action_new",
    "msg_list": "taotao.qzone.qq.com/cgi-bin/emotion_cgi_msglist_v6",
    "publish": "taotao.qzone.qq.com/cgi-bin/emotion_cgi_publish_v6",
    "delete_msg": "taotao.qzone.qq.com/cgi-bin/emotion_cgi_delete_v6",
    "upload_image": "up.qzone.qq.com/cgi-bin/upload/cgi_upload_image",
}

_JSONP = re.compile(r"^\s*[A-Za-z_$][\w$]*\s*\((.*)\)\s*;?\s*$", re.S)


class QzoneError(Exception):
    """A QZone call that the server answered with a non-zero retcode."""

    def __init__(self, message: str, *, retcode: int = 0, route: str = "", payload: Any = None) -> None:
        super().__init__(message)
        self.retcode = retcode
        self.route = route
        self.payload = payload


async def cookie_jar(client_key: str, key_index: int, uin: str, domain: str = "qzone.qq.com",
                     landing: str = "") -> dict[str, str]:
    """Swap a `clientKey` for a real cookie set via ptlogin2, or return {} on failure.

    `p_skey` alone carries the trpc gateway and the `emotion_cgi_*` endpoints, which is why Qzone
    worked without this. The browser-shaped h5 endpoints (`feeds3_html_more` …) want the fuller set
    ptlogin2 hands out in exchange for the client key:

        OIDB 0x102A_1 → keyIndex + clientKey
          → https://ssl.ptlogin2.qq.com/jump?ptlang=1033&clientuin=…&clientkey=…&u1=…&keyindex=…
          → 302; the cookies arrive across the redirect chain, so it has to be followed

    Measured on a live session: following yields 11 cookies including `p_skey` (44 chars), `skey`,
    `p_uin`, `pt4_token`, `RK`, `ptcz`. The landing page itself answers 404 — that is the `u1` path
    not existing, not a failure: the cookies are already set by then.

    Never raises: a cookie jar is an optimisation, and losing it must leave the pskey path intact.
    """
    token = str(client_key or "").strip()
    if not token:
        return {}
    uin_text = str(uin or "").strip()
    if not uin_text.isdigit():
        return {}
    # 参考实现的 UserApi.getCookies(domain) 把 u1 指向请求的那个域名；不校验的话调用方可以把
    # 任意字符串塞进 URL。只接受主机名字符，等价于参考实现对 qzone/qq.com 各域的行为。
    if not re.fullmatch(r"[A-Za-z0-9.-]+", domain or ""):
        return {}
    target = landing or f"https://{domain}/{uin_text}/infocenter"
    url = ("https://ssl.ptlogin2.qq.com/jump?ptlang=1033"
           f"&clientuin={uin_text}&clientkey={quote(token, safe='')}"
           f"&u1={quote(target, safe='')}&keyindex={int(key_index or 19)}")
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            await client.get(url, headers={"User-Agent": BROWSER_UA})
            jar = {name: value for name, value in client.cookies.items() if name and value}
    except Exception as exc:  # noqa: BLE001 - see the docstring: this is best effort
        log.debug("qzone cookie jump failed", error=f"{type(exc).__name__}: {exc}")
        return {}
    # A positive signal as well as a negative one: without it, "the jar was used" and
    # "the jar was never obtained" look identical in a log that only records failures.
    log.debug("qzone cookie jar obtained", names=len(jar), has_pskey=bool(jar.get("p_skey")))
    if not jar.get("p_skey"):
        # ptlogin2 omits p_skey on some paths; the caller falls back to the OIDB-issued one.
        log.debug("qzone cookie jump returned no p_skey", names=len(jar))
    return jar


@dataclass(slots=True)
class Credentials:
    uin: str
    pskey: str
    g_tk: int
    available: dict[str, int] = field(default_factory=dict)
    #: The full cookie set from the ptlogin2 jump, when one could be had. Empty means "not obtained",
    #: and the pskey-only cookie below stays in charge.
    cookies: dict[str, str] = field(default_factory=dict)

    @property
    def cookie(self) -> str:
        """The `Cookie` header.

        With a jar, send the jar: the h5 endpoints check more than `p_skey`. Without one, the
        pskey-only triple is what every trpc and `emotion_cgi_*` route has been running on.
        """
        if self.cookies:
            return "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        return self.pskey_cookie

    @property
    def g_tk_pskey(self) -> int:
        """`g_tk` derived from the **OIDB-issued** `p_skey`.

        Different from :attr:`g_tk`, which follows the cookie jar. Measured on `set_msg_right`: the
        jar's cookies with the jar's `g_tk` answer `-10001`, the OIDB cookie alone answers `403`, so
        the working combination is the jar's cookies with this token's `g_tk`.
        """
        return hash33(self.pskey)

    @property
    def pskey_cookie(self) -> str:
        """The OIDB-issued `p_skey` on its own.

        Kept separate from :attr:`cookie` because the two are different tokens: this one comes from
        `TipOff.getPskey`, the jar's comes from the ptlogin2 jump. Content writes (publish / update)
        worked on this token before the jar existed, so they get it back explicitly rather than
        silently switching to the other one.
        """
        return f"uin=o{self.uin}; p_uin=o{self.uin}; p_skey={self.pskey}"


def hash33(text: str) -> int:
    """`g_tk`. Three accumulation variants agree on this value, so the shape is not in doubt."""
    value = 5381
    for character in text:
        value += (value << 5) + ord(character)
        value &= 0xFFFFFFFF
    return value & 0x7FFFFFFF


def unwrap_jsonp(text: str) -> Any:
    """CGI answers arrive wrapped: `_Callback({...})`. Some answer bare JSON."""
    stripped = (text or "").strip()
    match = _JSONP.match(stripped)
    if match:
        stripped = match.group(1)
    return json.loads(stripped)


#: The picture upload answers in QQ's `jsonhtml` format: a whole HTML page whose script calls
#: `frameElement.callback({...})`. Nothing else in the CGI surface does this, so it gets its own unwrapper rather
#: than making `unwrap_jsonp` guess between three shapes.
_UPLOAD_CALLBACK = re.compile(r"frameElement\.callback\s*\(\s*(\{.*?\})\s*\)\s*;", re.S)


def unwrap_upload_response(text: str) -> Any:
    body = text or ""
    match = _UPLOAD_CALLBACK.search(body)
    if match:
        return json.loads(match.group(1))
    # Fall back to the plain shapes, so a future change of wrapper does not look like a failed upload.
    return unwrap_jsonp(body)


def _walk_id(feed: dict[str, Any]) -> tuple[str, str]:
    """The (feed_id, app_id) of a feed, which are nested rather than top level.

    Measured: the top level of a `feed` object is 43 `cell_*` keys, and the identifiers live one level down. Sending
    an empty id is not an error to the server -- it answers retcode 0 with empty data -- so this has to be right or
    the failure hides.
    """
    # Measured: the identifiers sit two levels down (`cell_common.union_id.feed_id`), so a one-level walk finds
    # nothing. Breadth-limited recursion rather than a fixed path, because the wrapper name has changed before.
    candidates: list[tuple[dict[str, Any], str]] = [(feed, "")]
    for key, value in feed.items():
        if isinstance(value, dict):
            candidates.append((value, f"{key}."))
            for inner_key, inner in value.items():
                if isinstance(inner, dict):
                    candidates.append((inner, f"{key}.{inner_key}."))
    feed_id = ""
    app_id = ""
    for mapping, prefix in candidates:
        for name in ("feed_id", "feedid", "tid", "id"):
            value = mapping.get(name)
            if isinstance(value, str) and value and not feed_id:
                feed_id = value
        for name in ("app_id", "appid"):
            value = mapping.get(name)
            if value not in (None, "") and not app_id:
                app_id = str(value)
    return feed_id, app_id


def feed_ref_of(feed: Any) -> dict[str, Any]:
    """The action handle a feed carries, which writes and detail both need.

    Measured on a live response: `cell_common.union_id` is the identity the trpc routes accept, and a plain `tid`
    is **not** enough -- `GetFeedDetail` answers `retcode 10023 无权限访问` for one. `like_key` and
    `cell_feed_transfer` are optional companions that the like route requires.
    """
    if not isinstance(feed, dict):
        return {}
    common = feed.get("cell_common") if isinstance(feed.get("cell_common"), dict) else {}
    union = common.get("union_id")
    if not isinstance(union, dict):
        return {}
    ref: dict[str, Any] = {"union_id": union}
    transfer = feed.get("cell_feed_transfer")
    if transfer not in (None, ""):
        ref["cell_feed_transfer"] = transfer
    like_key = common.get("cur_like_key")
    if isinstance(like_key, str) and like_key:
        ref["like_key"] = like_key
    domain = common.get("domain_type")
    ref["feed_action_domain_type"] = domain if isinstance(domain, int) and 1 <= domain <= 3 else 1
    return ref


def normalize_feed(raw: Any) -> dict[str, Any]:
    """One feed in the reference implementation's `native` shape (`QzoneFeedItem`).

    Field names follow `the reference implementation` exactly, because a caller migrating from
    the reference implementation reads these keys:

        tid · user_id · content · time · comment_num · like_num · images · feed_ref · feed

    `images` is a list of bare URL strings there, not objects, and `feed` carries the untouched response. Anything
    a caller might want beyond those lives in `feed` -- that is the reference implementation's own answer to the same question, and
    inventing extra top-level keys would make the two disagree.

    The source response does not use these names (its author is `cell_user_info.user.uin`, its timestamp
    `cell_common.time`, its like count `cell_like.num`, and a picture's address `image.default_url.url`), so the
    mapping is the whole job here. Getting it wrong does not raise -- it yields nulls -- which is why every name
    below is pinned by a test.
    """
    if not isinstance(raw, dict):
        return {"tid": None, "user_id": None, "content": None, "time": None, "comment_num": None,
                "like_num": None, "images": None, "feed_ref": None, "feed": raw}
    feed = raw.get("feed") if isinstance(raw.get("feed"), dict) else raw
    feed_id, _app_id = _walk_id(feed)
    common = feed.get("cell_common") if isinstance(feed.get("cell_common"), dict) else {}
    user = (feed.get("cell_user_info") or {}).get("user") if isinstance(feed.get("cell_user_info"), dict) else {}
    if not isinstance(user, dict):
        user = {}
    like = feed.get("cell_like") if isinstance(feed.get("cell_like"), dict) else {}
    comment = feed.get("cell_comment") if isinstance(feed.get("cell_comment"), dict) else {}

    summary = (feed.get("cell_summary") or {}).get("summary") if isinstance(feed.get("cell_summary"), dict) else None
    fragments = summary if isinstance(summary, list) else []
    content = "".join(str(part.get("content") or "") for part in fragments if isinstance(part, dict)).strip()

    urls: list[str] = []
    sources: list[Any] = []
    media = feed.get("cell_media") if isinstance(feed.get("cell_media"), dict) else {}
    sources.extend(media.get("media_items") or [])
    for part in fragments:
        if isinstance(part, dict):
            sources.extend(part.get("media_items") or [])
    for item in sources:
        if not isinstance(item, dict):
            continue
        # A media entry carries *either* a picture or a clip, and the absent one is an explicit null rather than a
        # missing key -- so chaining `.get(...)` through it raises. Found by running this against a real feed.
        picture = item.get("image") if isinstance(item.get("image"), dict) else {}
        clip = item.get("video") if isinstance(item.get("video"), dict) else {}
        # Measured: the address is one level deeper, under `default_url`. `image.url` does not exist, which is why
        # an attached picture first looked like no picture at all.
        best = picture.get("default_url") if isinstance(picture.get("default_url"), dict) else {}
        if not best:
            best = clip.get("default_url") if isinstance(clip.get("default_url"), dict) else {}
        url = best.get("url") or picture.get("url") or clip.get("url") or ""
        if url:
            urls.append(url)

    ref = feed_ref_of(feed)
    return {
        "tid": feed_id or None,
        "user_id": str(user.get("uin") or "") or None,
        "content": content or None,
        "time": _as_int(common.get("time")) or None,
        "comment_num": _as_int(comment.get("num")) or None,
        "like_num": _as_int(like.get("num")) or None,
        "images": urls or None,
        "feed_ref": ref or None,
        "feed": feed,
    }


def _picture_bo(picture: dict[str, Any]) -> str | None:
    """The `bo=` fragment a picture URL carries, which the rewrite echoes back.

    Only the first match is used and an ambiguous URL (two different `bo=`) counts as unknown rather than a guess.
    """
    import urllib.parse

    for key in ("smallurl", "url1", "url2", "url3"):
        value = picture.get(key)
        if not isinstance(value, str) or not value:
            continue
        found = re.findall(r"[?&]bo=([^&#]*)", value)
        if len(found) > 1:
            return None
        if not found:
            continue
        decoded = urllib.parse.unquote(found[0])
        if decoded and not any(ch in decoded for ch in "\t\r\n"):
            return decoded
    return None


def _has_media_value(value: Any) -> bool:
    """the reference implementation's `hasMediaValue`: is this detail field actually carrying something?

    `0`, `"0"`, `""`, `None`, `False` and `{}` all mean "absent" -- the CGI fills those in for
    ordinary posts. An empty list is absent; a non-empty one is not; anything else present is.
    """
    if value is None or value is False or value == 0 or value == "" or value == "0":
        return False
    if isinstance(value, (list, tuple)):
        return len(value) > 0
    if isinstance(value, dict):
        return len(value) > 0
    return True


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class QzoneClient:
    """Calls QZone on behalf of one account.

    `caller` is the action layer's transport bridge: ``await caller("qzone.credentials", {"account": …})``. Keeping
    it as a callable rather than importing the action module lets this be tested without a session.
    """

    def __init__(self, caller, *, account: str = "", timeout: float = REQUEST_TIMEOUT) -> None:
        self._caller = caller
        self._account = str(account or "")
        self._timeout = timeout
        self._credentials: Credentials | None = None
        self._credentials_at = 0.0

    # ---------------------------------------------------------------- credentials
    async def credentials(self, *, refresh: bool = False) -> Credentials:
        if (not refresh and self._credentials is not None
                and time.monotonic() - self._credentials_at < CREDENTIAL_TTL):
            return self._credentials
        payload = await self._caller("qzone.credentials", {"account": self._account})
        if not isinstance(payload, dict) or not payload.get("pskey"):
            raise QzoneError("the session returned no p_skey for qzone.qq.com")
        uin = str(payload.get("uin") or self._account)
        # Exchange the client key for a cookie jar, once per refresh.
        #
        # This is the only way to reach the browser-shaped h5 endpoints; every trpc / CGI route
        # keeps working on the pskey alone if this returns nothing, so a failure here is a lost
        # capability rather than a broken client.
        cookies = await cookie_jar(str(payload.get("client_key") or ""),
                                   int(payload.get("key_index") or 19), uin)
        if cookies:
            # The OIDB-issued p_skey is authoritative when the jump omits one.
            cookies.setdefault("p_skey", str(payload["pskey"]))
        # `g_tk` must be the hash33 of the SAME token that goes into the cookie.
        #
        # Measured: sending the jar's `p_skey` while deriving `g_tk` from the OIDB-issued one
        # answered HTTP 403 on every CGI; matching the two answers 200. Two sources for one
        # credential was the entire failure, so when a jar exists its token decides.
        pskey = str(payload["pskey"])
        g_tk = int(payload.get("g_tk") or hash33(pskey))
        if cookies:
            g_tk = hash33(str(cookies.get("p_skey") or pskey))
        self._credentials = Credentials(
            uin=uin,
            pskey=pskey,
            g_tk=g_tk,
            available=dict(payload.get("available") or {}),
            cookies=cookies,
        )
        self._credentials_at = time.monotonic()
        return self._credentials

    # ---------------------------------------------------------------- transports
    def _headers(self, credentials: Credentials, *, oidb: tuple[str, str] | None) -> dict[str, str]:
        headers = {
            "Cookie": credentials.cookie,
            "Origin": ORIGIN,
            "Referer": REFERER,
            # A browser-like agent: the gateway is the one the H5 page talks to.
            "User-Agent": BROWSER_UA,
        }
        if oidb is not None:
            headers["x-oidb"] = json.dumps({"uint32_command": oidb[0], "uint32_service_type": oidb[1]})
            headers["x-web-qua"] = WEB_QUA
        return headers

    async def _request(self, method: str, url: str, *, headers: dict[str, str],
                       body: bytes | None = None) -> tuple[int, str]:
        import httpx

        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            if body is None:
                response = await client.request(method, url, headers=headers)
            else:
                response = await client.request(method, url, headers=headers, content=body)
            return response.status_code, response.text

    async def trpc(self, route: str, body: dict[str, Any] | None = None, *,
                   refresh: bool = False) -> dict[str, Any]:
        """POST one trpc route and return its `data`.

        A non-zero `retcode` raises with the server's own message: those numbers are the only thing that separates
        "wrong body" from "no permission", and flattening them loses that.
        """
        service, method, command, service_type = TRPC_ROUTES[route]
        credentials = await self.credentials(refresh=refresh)
        url = f"{TRPC_ROOT}{service}/{method}?g_tk={credentials.g_tk}"
        payload = json.dumps(body if body is not None else {})
        status, text = await self._request(
            "POST", url,
            headers={**self._headers(credentials, oidb=(command, service_type)),
                     "Content-Type": "application/json"},
            body=payload.encode("utf-8"),
        )
        if status != 200:
            raise QzoneError(f"{route}: HTTP {status}: {text[:160]}", route=route)
        try:
            answer = json.loads(text)
        except ValueError:
            raise QzoneError(f"{route}: response is not JSON: {text[:160]}", route=route) from None
        if not isinstance(answer, dict):
            raise QzoneError(f"{route}: response is not an object", route=route, payload=answer)
        retcode = _as_int(answer.get("retcode"))
        if retcode != 0:
            message = answer.get("message") or answer.get("msg") or ""
            raise QzoneError(f"{route}: retcode {retcode} {message}".strip(), route=route,
                             retcode=retcode, payload=answer)
        data = answer.get("data")
        return data if isinstance(data, dict) else answer

    async def cgi(self, route: str, params: dict[str, Any], *, post: bool = False,
                  full: bool = False, use_pskey: bool = False,
                  g_tk: int | None = None) -> Any:
        """One old-CGI call. The answer is JSONP-wrapped, so it is unwrapped before parsing.

        `use_pskey` sends the OIDB-issued `p_skey` instead of the cookie jar. Content writes need it:
        measured, publish/update answer `-10001 非法请求` on the jar's token and answered `code 0`
        on the OIDB one before the jar was introduced.
        """
        target = CGI_ROUTES[route]
        credentials = await self.credentials()
        root = USER_ROOT if route in USER_ROOT_ROUTES else WEB_ROOT
        url = f"{root}{target}"
        query = {"g_tk": credentials.g_tk if g_tk is None else g_tk,
                 "uin": credentials.uin, **params}
        headers = self._headers(credentials, oidb=None)
        if use_pskey:
            headers["Cookie"] = credentials.pskey_cookie
        if post:
            import urllib.parse

            body = urllib.parse.urlencode(query).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            status, text = await self._request("POST", url, headers=headers, body=body)
        else:
            import urllib.parse

            status, text = await self._request("GET", f"{url}?{urllib.parse.urlencode(query)}", headers=headers)
        if status != 200:
            raise QzoneError(f"{route}: HTTP {status}: {text[:160]}", route=route)
        try:
            # Some of these answer in `jsonhtml` -- a whole HTML page calling `frameElement.callback({...})` --
            # which is why the jsonp unwrapper alone reported "response is not JSON" for `set_ban`.
            answer = unwrap_upload_response(text)
        except ValueError:
            raise QzoneError(f"{route}: response is not JSON: {text[:160]}", route=route) from None
        code = _as_int(answer.get("code")) if isinstance(answer, dict) else 0
        if code != 0:
            message = answer.get("message") or answer.get("subcode") or ""
            raise QzoneError(f"{route}: code {code} {message}".strip(), route=route,
                             retcode=code, payload=answer)
        if full:
            return answer
        return answer.get("data") if isinstance(answer, dict) else answer

    # ---------------------------------------------------------------- reads
    async def capabilities(self) -> dict[str, Any]:
        credentials = await self.credentials()
        data = await self.trpc("capabilities", {"uins": [credentials.uin], "entrance_types": [1, 15]})
        results = data.get("results") if isinstance(data, dict) else None
        return (results[0] if results else {}) if isinstance(results, list) else data

    async def friend_feeds(self, *, count: int = 10, cursor: str = "") -> dict[str, Any]:
        """Friend feed page in the reference implementation's `native` shape.

        `cursor` is whatever the previous page returned as `next_cursor`; H5 accepts it back as `attach_info`.
        """
        body: dict[str, Any] = {}
        if cursor:
            body["attach_info"] = cursor
        data = await self.trpc("friend_feeds", body)
        return _feed_page(data, count=count, key="feeds")

    async def shuoshuo_list(self, *, uin: str = "", count: int = 10, pos: int = 0,
                            cursor: str = "") -> dict[str, Any]:
        """One account's posts. the reference implementation calls this listing `msglist`, not `feeds`, and so does this."""
        credentials = await self.credentials()
        host = uin or credentials.uin
        # `hostUin`/`uin` both appear in responses; sending both is harmless and covered the one measured shape.
        body: dict[str, Any] = {"hostUin": host, "uin": host, "pos": pos, "num": count}
        if cursor:
            body["attach_info"] = cursor
        data = await self.trpc("shuoshuo_list", body)
        page = _feed_page(data, count=count, key="msglist")
        seal = data.get("seal_off_memory") if isinstance(data, dict) else None
        if isinstance(seal, dict):
            # The reference implementation passes this through untouched; it says whether the space is sealed.
            page["seal_off_memory"] = seal
        return page

    async def feed_detail(self, ref: dict[str, Any], *, cursor: str = "") -> dict[str, Any]:
        """One feed plus its comments, in the reference implementation's `QzoneDetailReturnSchema` shape.

        That schema is the feed item with `comments` / `comment_has_more` / `comment_next_cursor` added, not a
        `{feed, raw}` pair, so the fields are spread at the top level here too.
        """
        data = await self.trpc("feed_detail", {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
            "feed_action_domain_type": ref.get("feed_action_domain_type", 1),
            "from_page": 1,
        })
        inner = data.get("feed") if isinstance(data.get("feed"), dict) else {}
        feed = inner.get("feed") if isinstance(inner.get("feed"), dict) else inner
        item = normalize_feed({"feed": feed})
        cell = feed.get("cell_comment") if isinstance(feed.get("cell_comment"), dict) else {}
        raw_comments = cell.get("comments") if isinstance(cell.get("comments"), list) else []
        item["comments"] = [_normalize_comment(entry) for entry in raw_comments]
        item["comment_has_more"] = bool(data.get("has_more"))
        attach = str(data.get("attach_info") or "") or None
        item["comment_next_cursor"] = attach
        return item

    async def comments(self, ref: dict[str, Any], *, attach_info: str = "") -> dict[str, Any]:
        """Comment page for one feed, in the reference implementation's `QzoneCommentPage` shape."""
        body: dict[str, Any] = {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
        }
        if attach_info:
            body["attach_info"] = attach_info
        data = await self.trpc("comments", body)
        cell = data.get("cell_comment") if isinstance(data.get("cell_comment"), dict) else {}
        items = cell.get("comments") if isinstance(cell.get("comments"), list) else []
        return {
            "feed_ref": ref,
            "comment_num": _as_int(cell.get("num")) or None,
            "comments": [comment_item(entry) for entry in items],
            "has_more": bool(data.get("has_more")),
            "next_cursor": str(data.get("attach_info") or "") or None,
            "raw": data,
        }

    async def replies(self, ref: dict[str, Any], comment_id: str, **_: Any) -> dict[str, Any]:
        """Replies under one comment, in the reference implementation's `QzoneReplyPage` shape."""
        data = await self.trpc("replies", {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
            "comment_id": comment_id,
        })
        cell = data.get("cell_comment") if isinstance(data.get("cell_comment"), dict) else {}
        items = cell.get("replies") if isinstance(cell.get("replies"), list) else []
        return {
            "feed_ref": ref,
            "comment_id": str(comment_id),
            "replies": [reply_item(entry) for entry in items],
            "reply_num": _as_int(cell.get("reply_num") or cell.get("num")) or None,
            "has_more": bool(data.get("has_more")),
            "next_cursor": str(data.get("attach_info") or "") or None,
            "raw": data,
        }

    async def like(self, ref: dict[str, Any], *, remove: bool = False) -> dict[str, Any]:
        """Like or unlike. The like route insists on `like_key`, which only a fresh read of the feed carries."""
        like_key = ref.get("like_key")
        if not isinstance(like_key, str) or not like_key:
            raise QzoneError("this feed carries no like_key; read the feed again before liking it")
        data = await self.trpc("unlike" if remove else "like", {
            "like_key": like_key, "union_id": ref.get("union_id"), "like_type": 1,
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
        })
        return {"liked": not remove, "raw": data}

    async def add_comment(self, ref: dict[str, Any], content: str, *,
                          parent: dict[str, Any] | None = None) -> dict[str, Any]:
        """Comment, or reply when `parent` (a comment object) is given."""
        credentials = await self.credentials()
        me = {"uin": credentials.uin, "uid": "", "nick": ""}
        segments = [{"content": content, "media_items": [], "name": "", "type": 0, "uid": "", "uin": "",
                     "url": "", "who": 0}]
        body: dict[str, Any] = {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
        }
        if parent is None:
            body["comment"] = {"user": me, "content": segments}
        else:
            target = parent.get("user") if isinstance(parent.get("user"), dict) else me
            body["comment"] = parent
            body["reply"] = {"content": segments, "target_user": target, "user": me}
        data = await self.trpc("add_reply" if parent is not None else "add_comment", body)
        result = data.get("reply" if parent is not None else "comment")
        if not isinstance(result, dict):
            raise QzoneError("the server accepted the comment but returned no object for it", route="add_comment")
        return {"comment_id": str(result.get("id") or ""), "comment": result, "raw": data}

    async def delete_comment(self, ref: dict[str, Any], comment_id: str, *,
                             uin: str = "") -> dict[str, Any]:
        """Delete one comment from a feed this account owns.

        The body is small on purpose. Measured against `InteractionWriter/DeleteComment` (0x9989):
        a `comment` object carrying the full comment answers `retcode 1 [backend] 服务器错误`, while
        `{id, user:{uin}}` answers `retcode 0` and the comment is really gone. Replaying the whole
        object looks more faithful and is simply wrong.
        """
        credentials = await self.credentials()
        data = await self.trpc("delete_comment", {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
            "comment": {"id": str(comment_id), "user": {"uin": str(uin or credentials.uin)}},
        })
        return {"comment_id": str(comment_id), "deleted": True, "raw": data}

    async def delete_reply(self, ref: dict[str, Any], comment_id: str,
                           reply_id: str, *, uin: str = "") -> dict[str, Any]:
        """Delete one reply under a comment.

        Same lesson as :meth:`delete_comment`, measured on a live post: passing the **full** parent
        comment object answers `retcode 1 [backend] 服务器错误`, while
        `comment: {id, user:{uin}}` + `reply: {id, user:{uin}}` answers `retcode 0` and the reply is
        gone. The fuller body reads as more faithful and is simply rejected.
        """
        credentials = await self.credentials()
        owner = str(uin or credentials.uin)
        data = await self.trpc("delete_reply", {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
            "comment": {"id": str(comment_id), "user": {"uin": owner}},
            "reply": {"id": str(reply_id), "user": {"uin": owner}},
        })
        return {"reply_id": str(reply_id), "comment_id": str(comment_id), "deleted": True,
                "raw": data}

    async def profile(self, uin: str = "") -> dict[str, Any]:
        """Space profile. `uin` reads someone else's; empty reads this account's.

        The parameter is `uin`, not `vuin` -- measured: `vuin` is ignored and the answer describes the logged-in
        account regardless, which looked like "reading another user's space works" until the reply was compared
        against the requested id.
        """
        credentials = await self.credentials()
        data = await self.cgi("profile", {"uin": uin or credentials.uin, "fupdate": 1})
        return data if isinstance(data, dict) else {"raw": data}

    async def shenfen(self) -> dict[str, Any]:
        """The account's own identifier pair, which some writes need."""
        credentials = await self.credentials()
        return {"uin": credentials.uin}

    # ---------------------------------------------------------------- writes
    async def publish(self, content: str, *, images: list[str] | None = None, ugc_right: int = 1,
                      target_uins: list[str] | None = None) -> dict[str, Any]:
        """Publish a shuoshuo. `images` are richval strings from :meth:`upload_image`.

        The CGI route is used rather than `PublishFeed` over trpc because it takes the media in the same call and
        answers with the new `tid`, which a caller then needs for likes, comments and deletion.
        """
        text = str(content or "").strip()
        if not text:
            raise QzoneError("a shuoshuo needs content")
        credentials = await self.credentials()
        fields: dict[str, Any] = {
            "syn_tweet_verson": "1", "paramstr": "1", "con": text, "feedversion": "1", "ver": "1",
            "ugc_right": str(ugc_right), "to_sign": "0", "hostuin": credentials.uin,
            "code_version": "1", "format": "json",
            "qzreferrer": f"https://user.qzone.qq.com/{credentials.uin}/main",
        }
        if images:
            fields["richtype"] = "1"
            fields["richval"] = "\t".join(images)
        if target_uins:
            fields["allow_uins"] = "|".join(target_uins)
            fields["who"] = "1"
        # The publish CGI puts `tid` at the top level and leaves `data` null, so the whole answer is needed.
        # `use_pskey`: content writes need the OIDB-issued token, not the cookie jar.
        answer = await self.cgi("publish", fields, post=True, full=True, use_pskey=True)
        data = answer if isinstance(answer, dict) else {}
        tid = str(data.get("tid") or data.get("t1_tid") or "")
        return {"tid": tid, "content": text, "ugc_right": ugc_right,
                "images": len(images or []), "raw": data}

    async def upload_image(self, path: str) -> str:
        """Upload one picture and return its `richval`.

        `richval` is what the publish call embeds: `,albumid,lloc,lloc,type,height,width,,height,width`.
        """
        import base64
        import pathlib

        file = pathlib.Path(path)
        if not file.is_file():
            raise QzoneError(f"no such image: {path}")
        payload = base64.b64encode(file.read_bytes()).decode("ascii")
        credentials = await self.credentials()
        back = (f"http://upbak.photo.qzone.qq.com/cgi-bin/upload/cgi_upload_image,"
                f"http://119.147.64.75/cgi-bin/upload/cgi_upload_image&url="
                f"https://up.qzone.qq.com/cgi-bin/upload/cgi_upload_image?g_tk={credentials.g_tk}")
        fields = {
            "filename": "filename", "uin": credentials.uin,
            # `skey` is part of the shape the reference implementation sends, but this session exposes no skey getter -- only p_skey. It is
            # sent empty rather than omitted so the field count matches what the endpoint expects.
            "skey": "", "zzpaneluin": credentials.uin,
            "p_uin": credentials.uin, "p_skey": credentials.pskey,
            "uploadtype": "1", "albumtype": "7", "exttype": "0", "refer": "shuoshuo",
            "output_type": "jsonhtml", "charset": "utf-8", "output_charset": "utf-8",
            "upload_hd": "1", "hd_width": "2048", "hd_height": "10000", "hd_quality": "96",
            "backUrls": back, "base64": "1", "jsonhtml_callback": "callback", "picfile": payload,
            "qzreferrer": f"https://user.qzone.qq.com/{credentials.uin}/main",
        }
        import urllib.parse

        body = urllib.parse.urlencode(fields).encode("utf-8")
        status, text = await self._request(
            "POST", f"{UP_URL}?g_tk={credentials.g_tk}",
            headers={**self._headers(credentials, oidb=None),
                     "Content-Type": "application/x-www-form-urlencoded"},
            body=body,
        )
        if status != 200:
            raise QzoneError(f"upload_image: HTTP {status}: {text[:160]}", route="upload_image")
        try:
            answer = unwrap_upload_response(text)
        except ValueError:
            raise QzoneError(f"upload_image: response is not JSON: {text[:160]}",
                             route="upload_image") from None
        code = _as_int(answer.get("code")) if isinstance(answer, dict) else 0
        if code != 0:
            raise QzoneError(f"upload_image: code {code} {answer.get('msg') or answer.get('message') or ''}".strip(),
                             route="upload_image", retcode=code, payload=answer)
        data = answer.get("data") if isinstance(answer, dict) else None
        if not isinstance(data, dict):
            raise QzoneError("upload_image: response carries no data", route="upload_image", payload=answer)
        return richval_of(data)

    async def delete_msg(self, tid: str, *, uin: str = "") -> dict[str, Any]:
        credentials = await self.credentials()
        answer = await self.cgi("delete_msg",
                                {"tid": tid, "hostuin": uin or credentials.uin, "format": "json"},
                                post=True, use_pskey=True)
        return {"tid": tid, "deleted": True, "raw": answer}

    async def set_profile(self, *, name: str = "", description: str = "") -> dict[str, Any]:
        """Rename the space or change its description.

        The CGI takes a **bitmap** of which fields are being set -- 2048 for the name, 4096 for the
        description -- and ignores anything not flagged. Measured: sending `spacename` without `mb`
        answers `code 0` and changes nothing, which reads like success until the profile is read back.
        The field names are `spacename` and `desc`, not `name`/`signature`.

        It must be a **GET**. Measured on a live session, the same fields:
            POST body              -> HTTP 500, empty body
            POST with query string -> {"ret":"error","type":"illegality","msg":"非法操作"}
            GET  with query string -> code 0, message 修改成功, and the space really is renamed
        `qdrefer` and `qzreferrer` are part of the form the page itself sends.
        """
        if not name and not description:
            raise QzoneError("set_profile needs a name or a description")
        credentials = await self.credentials()
        uin = credentials.uin
        fields: dict[str, Any] = {
            "pageindex": "3",
            "fupdate": "1",
            "format": "json",
            "hostuin": uin,
            "qdrefer": f"https://user.qzone.qq.com/{uin}",
            "qzreferrer": f"https://user.qzone.qq.com/{uin}",
        }
        bitmap = 0
        if name:
            fields["spacename"] = str(name).replace("\r", "")
            bitmap |= 2048
        if description:
            fields["desc"] = str(description).replace("\r", "")
            bitmap |= 4096
        fields["mb"] = str(bitmap)
        answer = await self.cgi("set_profile", fields, full=True)
        return {"name": name, "description": description, "mb": bitmap, "raw": answer}


    async def own_msg_detail(self, tid: str) -> dict[str, Any]:
        """The legacy detail of one of *this account's* posts, read via `emotion_cgi_msgdetail_v6`.

        Needed because the visibility CGI resubmits the whole post: it carries `con`, `pic`, `richtype`,
        `ugcright_id` and the rest, none of which a listing has. Measured: `taotao.qq.com` answers while
        `taotao.qzone.qq.com` refuses with `code -3 参数错误`, so the host matters.
        """
        credentials = await self.credentials()
        import urllib.parse

        query = urllib.parse.urlencode({
            "tid": tid, "uin": credentials.uin, "format": "json",
            "inCharset": "utf-8", "outCharset": "utf-8", "g_tk": credentials.g_tk,
            # These four are what the reference implementation sends for the same read, and they are not cosmetic:
            # `need_right` is what makes the answer carry the permission block, and a resubmit
            # built from a right-less detail is refused for the non-public rights. `not_trunc_con`
            # keeps the body whole (the default answer truncates long posts).
            "t1_source": "1", "not_trunc_con": "1", "need_right": "1", "not_adapt_outpic": "1",
        })
        url = f"{WEB_ROOT}taotao.qq.com/cgi-bin/emotion_cgi_msgdetail_v6?{query}"
        status, text = await self._request("GET", url, headers=self._headers(credentials, oidb=None))
        if status != 200:
            raise QzoneError(f"own_msg_detail: HTTP {status}: {text[:160]}", route="own_msg_detail")
        try:
            answer = unwrap_jsonp(text)
        except ValueError:
            raise QzoneError(f"own_msg_detail: response is not JSON: {text[:160]}",
                             route="own_msg_detail") from None
        code = _as_int(answer.get("code")) if isinstance(answer, dict) else 0
        if code != 0:
            raise QzoneError(f"own_msg_detail: code {code} {answer.get('message') or ''}".strip(),
                             route="own_msg_detail", retcode=code, payload=answer)
        return answer if isinstance(answer, dict) else {}

    async def set_msg_right(self, tid: str, ugc_right: int, *, target_uins: list[str] | None = None,
                            uin: str = "") -> dict[str, Any]:
        """Change who can see one of this account's posts.

        This endpoint **resubmits the whole post**, so everything it carries has to be rebuilt and sent back:
        measured, sending only `tid`/`con`/`ugc_right` succeeded and silently dropped the attached picture. The
        detail read supplies the pieces; a post carrying media we cannot reconstruct is refused rather than
        rewritten into something smaller.
        """
        if ugc_right not in (1, 4, 16, 64, 128):
            raise QzoneError("ugc_right must be one of 1/4/16/64/128")
        credentials = await self.credentials()
        owner = uin or credentials.uin
        detail = await self.own_msg_detail(tid)
        if str(detail.get("tid") or "") != tid:
            raise QzoneError("the detail does not describe the post that was asked for")
        if str(detail.get("uin") or "") not in ("", str(credentials.uin)):
            raise QzoneError("only this account's own posts can have their visibility changed")
        # The field list and the "is this value really media?" rule follow the reference implementation's
        # `assertSupportedMedia` / `hasMediaValue`: a clip, a voice note or a forward cannot be
        # rebuilt from this detail, and rewriting it would silently drop the content.
        #
        # `rt_con` needs one exception: the legacy CGI answers ordinary text and image posts with the
        # exact empty object `{"conlist": null, "content": ""}`, so treating any `rt_con` as a forward
        # would refuse every normal post.
        empty_forward = (detail.get("rt_tid") == "" and detail.get("rt_uin") == 0
                         and detail.get("rt_source") == 0
                         and isinstance(detail.get("rt_con"), dict)
                         and set(detail["rt_con"]) == {"conlist", "content"}
                         and detail["rt_con"].get("conlist") is None
                         and detail["rt_con"].get("content") == "")
        for field in ("video", "videos", "video_info", "video_url", "videoid", "video_id", "vid",
                      "music", "music_info", "audio", "voice", "voice_info",
                      "rt_tid", "rt_uin", "rt_con", "rt_source", "forward", "forward_info",
                      "forward_tid", "origin", "origin_tid", "origin_feed", "cell_origin"):
            if field == "rt_con" and empty_forward and _has_media_value(detail.get(field)):
                continue
            if _has_media_value(detail.get(field)):
                raise QzoneError(f"this post carries `{field}`, which cannot be rebuilt; refusing to rewrite it")
        for field in ("appid", "app_id"):
            if detail.get(field) is not None and str(detail.get(field)) != "311":
                raise QzoneError("only ordinary Qzone posts (appid 311) can have their visibility changed")
        if str(detail.get("special_url") or "") != "":
            raise QzoneError("this post carries special share content; refusing to rewrite it")

        conlist = detail.get("conlist")
        if isinstance(conlist, list) and conlist:
            content = "".join(str(part.get("con") or "") for part in conlist if isinstance(part, dict))
        else:
            content = str(detail.get("content") or "")
        if not content:
            raise QzoneError("the detail carries no text to resubmit")

        pictures = detail.get("pic") if isinstance(detail.get("pic"), list) else []
        rich_parts: list[str] = []
        bo_parts: list[str | None] = []
        for picture in pictures:
            if not isinstance(picture, dict):
                continue
            pic_id = str(picture.get("pic_id") or "")
            fields = pic_id.split(",")
            album = fields[1] if len(fields) > 1 else ""
            lloc = fields[2] if len(fields) > 2 else ""
            if not album.strip() or not lloc.strip():
                raise QzoneError("a picture of this post cannot be rebuilt from its metadata")
            # 22 was the observed legacy picture type; the dimensions are on the detail.
            picture_type = _as_int(picture.get("pictype") or picture.get("type")) or 22
            height = _as_int(picture.get("height") or picture.get("b_height")) or 1
            width = _as_int(picture.get("width") or picture.get("b_width")) or 1
            rich_parts.append(f",{album},{lloc},{lloc},{picture_type},{height},{width},,0,0")
            bo_parts.append(_picture_bo(picture))

        rich_type = str(detail.get("richtype") or ("1" if pictures else ""))
        if pictures and rich_type != "1":
            raise QzoneError("this post's picture type cannot be rebuilt")
        if bo_parts and any(part is None for part in bo_parts):
            bo_parts = []
        bo_group = ",".join(part for part in bo_parts if part) if bo_parts else ""

        fields_out: dict[str, Any] = {
            "syn_tweet_verson": "1",
            "tid": tid,
            "paramstr": "1",
            "pic_template": str(detail.get("pic_template") or ""),
            "richtype": rich_type,
            "richval": "\t".join(rich_parts),
            "special_url": "",
            "subrichtype": str(detail.get("t1_subtype") or detail.get("subrichtype") or ""),
            "pic_bo": f"{bo_group}\t{bo_group}" if bo_group else "",
            "con": content,
            "feedversion": str(detail.get("feedversion") or "1"),
            "ver": str(detail.get("ver") or "1"),
            "ugc_right": str(ugc_right),
            "to_sign": str(detail.get("to_sign") or "0"),
            "ugcright_id": str(detail.get("ugcright_id") or tid),
            "hostuin": owner,
            "code_version": str(detail.get("code_version") or "1"),
            # Not `json`: this endpoint answers in QQ's `fs` framing.
            "format": "fs",
            "qzreferrer": f"https://user.qzone.qq.com/{owner}",
        }
        if ugc_right in (16, 128):
            if not target_uins:
                raise QzoneError("ugc_right 16/128 needs target_uins")
            fields_out["allow_uins"] = "|".join(target_uins)
        # GET, not POST: measured on a live post, the same fields as a POST body answer `HTTP 500`
        # with an empty body, and the identical query as a GET answers `code 0`. `set_profile` on
        # the same `user.qzone.qq.com` gateway had exactly the same requirement.
        # POST with the **OIDB-issued** cookie. Measured on a live post, four combinations:
        #
        #     jar cookie   + GET  -> -10001 非法请求
        #     jar cookie   + POST -> HTTP 500
        #     OIDB cookie  + GET  -> -10001 非法请求
        #     OIDB cookie  + POST -> code 0, and the post is updated
        #
        # The earlier "this CGI must be a GET" note came from testing it with the jar cookie, where
        # POST answers 500 for an unrelated reason: the token was wrong all along.
        answer = await self.cgi("set_msg_right", fields_out, post=True, full=True, use_pskey=True)
        return {"tid": tid, "ugc_right": ugc_right, "images": len(rich_parts), "raw": answer}

    async def set_ban(self, target_uin: str, *, banned: bool = True) -> dict[str, Any]:
        fields = {"fuid": target_uin, "action": "1" if banned else "0", "format": "json"}
        answer = await self.cgi("set_ban", fields, post=True)
        return {"uin": target_uin, "banned": banned, "raw": answer}

    async def public_call(self, route: str, *, ref: dict[str, Any] | None = None,
                          extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """One public-qzone route ("空友爱看").

        These share the trpc gateway and differ only in route and body. Measured on this account: every
        `public_qzone_*` entrance flag is false and `GetPublicRecomFeeds` answers `total 0`, so the calls are
        reachable but there is nothing to act on -- the answers say so rather than pretending to work.
        """
        body: dict[str, Any] = {}
        if ref:
            body["union_id"] = ref.get("union_id")
            if ref.get("cell_feed_transfer") is not None:
                body["cell_feed_transfer"] = ref.get("cell_feed_transfer")
            if ref.get("like_key"):
                body["like_key"] = ref.get("like_key")
        if extra:
            body.update(extra)
        return await self.trpc(route, body)

    # ---------------------------------------------------------------- h5 friend feeds
    async def feeds_snowluma(self, *, count: int = 10, page_num: int = 1,
                             cursor: str = "") -> dict[str, Any]:
        """Friend feeds over the h5 route (`format="h5"`).

        `feeds3_html_more` is an h5-only endpoint: it answers only to a real cookie set, which is why
        this needs the ptlogin2 jar and refuses honestly when there is none. The body is a JavaScript
        object literal, so it goes through :mod:`qsick.protocol.js_literal` (never `eval`), and each
        feed arrives as an HTML fragment that :mod:`qsick.protocol.qzone_html` turns into text.

        Paging continues through the parameters the answer itself hands back (`begintime`, `endtime`,
        `dayspac`, the `aisort*` triple), carried in `next_cursor` as JSON.
        """
        # `refresh=True` on purpose: a cached `Credentials` from an earlier native call carries no
        # cookie jar, and returning it unchanged would make this path fail for the whole TTL after
        # any other Qzone read -- a failure that looks like "the h5 route does not work" rather than
        # "the cache was full".
        credentials = self._credentials
        if credentials is None or not credentials.cookies:
            credentials = await self.credentials(refresh=True)
        if not credentials.cookies:
            raise QzoneError(
                "qzone: format=h5 needs the cookie jar from the ptlogin2 jump, and this "
                "session did not get one; use format=native, which runs on the pskey alone")

        count = max(1, min(int(count or 10), 50))
        page_num = max(1, int(page_num or 1))

        state: dict[str, Any] = {
            "page": 1, "begintime": "0", "endtime": "", "dayspac": "0",
            "aisortEndTime": "0", "aisortBeginTime": "0", "aisortOffset": "0",
            "getAisort": "0", "pagenum": "0",
        }
        if cursor:
            try:
                decoded = json.loads(cursor)
            except ValueError:
                raise QzoneError("qzone: next_cursor is not the JSON this action returned") from None
            if not isinstance(decoded, dict):
                raise QzoneError("qzone: next_cursor must be a JSON object")
            state.update({key: decoded[key] for key in state if key in decoded})

        target = page_num
        if cursor and page_num not in (1, int(state.get("page") or 1)):
            raise QzoneError("qzone: page_num and cursor disagree on which page to read")
        if cursor:
            target = int(state.get("page") or 1)

        feeds: list[dict[str, Any]] = []
        has_more = False
        for _ in range(max(1, target - int(state.get("page") or 1) + 1)):
            main, items = await self._snowluma_page(count=count, state=state)
            for item in items:
                feeds.append(_snowluma_feed(item))
            has_more = bool(main.get("hasMoreFeeds"))
            state = {
                "page": int(state.get("page") or 1) + 1,
                "begintime": str(main.get("begintime") or "0") or "0",
                "endtime": str(main.get("endtime") or ""),
                "dayspac": str(main.get("dayspac") or "0") or "0",
                "aisortEndTime": str(main.get("aisortEndTime") or "0") or "0",
                "aisortBeginTime": str(main.get("aisortBeginTime") or "0") or "0",
                "aisortOffset": str(main.get("aisortOffset") or "0") or "0",
                "getAisort": str(main.get("aisortNextTime") or "0") or "0",
                "pagenum": str(main.get("pagenum") or "0") or "0",
            }
            if not has_more:
                break

        return {
            "feeds": feeds,
            "has_more": has_more,
            "next_cursor": json.dumps(state) if has_more else None,
        }

    async def _snowluma_page(self, *, count: int, state: dict[str, Any]
                             ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """One `feeds3_html_more` request. Returns its `main` block and the feed items."""
        import random
        import time as _time
        import urllib.parse

        credentials = await self.credentials()
        query = {
            "uin": credentials.uin, "scope": "0", "view": "1", "gid": "", "flag": "1",
            "filter": "all", "applist": "all", "refresh": "0", "firstGetGroup": "0",
            "mixnocache": "0", "scene": "0", "sidomain": "qzonestyle.gtimg.cn",
            "count": str(count),
            "aisortEndTime": str(state.get("aisortEndTime") or "0"),
            "aisortOffset": str(state.get("aisortOffset") or "0"),
            "aisortBeginTime": str(state.get("aisortBeginTime") or "0"),
            "begintime": str(state.get("begintime") or "0"),
            "endtime": str(state.get("endtime") or ""),
            "dayspac": str(state.get("dayspac") or "0"),
            "getAisort": str(state.get("getAisort") or "0"),
            "g_tk": str(credentials.g_tk),
            "callback": "_preloadCallback", "format": "jsonp", "useutf8": "1",
            "outputhtmlfeed": "1",
            "usertime": str(int(_time.time() * 1000)),
            "rd": str(random.random()), "windowId": str(random.random()),
        }
        url = FEEDS_SNOWLUMA_URL + "?" + urllib.parse.urlencode(query)
        status, text = await self._request("GET", url,
                                           headers=self._headers(credentials, oidb=None))
        if status != 200:
            raise QzoneError(f"feeds_snowluma: HTTP {status}: {text[:160]}", route="feeds_snowluma")
        try:
            answer = js_literal.parse_callback(text, name="_preloadCallback")
        except ValueError as exc:
            raise QzoneError(f"feeds_snowluma: the body is not the expected literal: {exc}",
                             route="feeds_snowluma") from None
        if not isinstance(answer, dict):
            raise QzoneError("feeds_snowluma: the answer is not an object", route="feeds_snowluma")
        code = _as_int(answer.get("code"))
        if code != 0:
            raise QzoneError(f"feeds_snowluma: code {code} {answer.get('message') or ''}".strip(),
                             route="feeds_snowluma", retcode=code, payload=answer)
        body = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        main = body.get("main") if isinstance(body.get("main"), dict) else {}
        items = [item for item in (body.get("data") or []) if isinstance(item, dict)] \
            if isinstance(body.get("data"), list) else []
        return main, items

    async def raw_feed(self, ref: dict[str, Any]) -> dict[str, Any]:
        """The **unnormalised** feed, `cell_*` keys and all.

        `feed_detail` maps a feed into the reference implementation's schema, which drops `cell_operation` / `cell_common` /
        `cell_feed_transfer`. Share cards are built out of exactly those, so they need the raw object.
        """
        data = await self.trpc("feed_detail", {
            "union_id": ref.get("union_id"),
            "cell_feed_transfer": ref.get("cell_feed_transfer"),
            "feed_action_domain_type": ref.get("feed_action_domain_type", 1),
            "from_page": 1,
        })
        inner = data.get("feed") if isinstance(data, dict) else None
        if isinstance(inner, dict) and isinstance(inner.get("feed"), dict):
            return inner["feed"]
        return inner if isinstance(inner, dict) else {}

    async def share_ark(self, ref: dict[str, Any], *,
                        feed: dict[str, Any] | None = None) -> dict[str, Any]:
        """Build the share card ("分享到…") for one feed.

        The card is not assembled locally: `trpc.qq.share.Service/CreateShare` returns it as JSON in
        `template_data`, and that is exactly what a caller needs to hand to a send action. Measured on a
        live session: retcode 0, `app=com.tencent.miniapp.lua`, `prompt=[分享]空间说说`.

        A feed whose `cell_common.operate_mask` has bit 17 set may not be shared. The server says so
        through `share_out_button_toast` ("内容有权限，暂不支持分享" / "该内容暂不支持分享"), which is the
        only useful message here -- so it is raised verbatim rather than replaced with a generic failure.
        """
        raw = feed if isinstance(feed, dict) and feed.get("cell_operation") else None
        if raw is None:
            raw = await self.raw_feed(ref)
        if not isinstance(raw, dict) or not raw:
            raise QzoneError("share: the feed could not be read, so there is nothing to share")

        share = (raw.get("cell_operation") or {}).get("share_outside") \
            if isinstance(raw.get("cell_operation"), dict) else {}
        share = share if isinstance(share, dict) else {}
        resource = share.get("share_access_resource")
        resource = resource if isinstance(resource, dict) else {}
        mask = (raw.get("cell_common") or {}).get("operate_mask") \
            if isinstance(raw.get("cell_common"), dict) else None

        if isinstance(mask, int) and (mask & (1 << 17)):
            toast = share.get("share_out_button_toast")
            raise QzoneError(str(toast or "该空间动态暂不支持分享"))

        busi_id = str(resource.get("busi_id") or "")
        resource_id = str(resource.get("resource_id") or "")
        transfer = str(raw.get("cell_feed_transfer") or "")
        if not (busi_id and resource_id and transfer):
            raise QzoneError("share: this feed carries no share resource; read it from a listing or detail")

        data = await self.trpc("share_ark", {"info": {
            "busi_id": busi_id,
            "resource_id": resource_id,
            "template": "ark_busi_select",
            "busi_data": transfer,
            "plat": 1,
            "target": 3,
        }})
        error = data.get("err") if isinstance(data, dict) else None
        if isinstance(error, dict):
            code = _as_int(error.get("code"))
            if code:
                raise QzoneError(f"share: {code} {error.get('msg') or ''}".strip(),
                                 route="share_ark", retcode=code, payload=data)
        template = data.get("template_data") if isinstance(data, dict) else None
        if not isinstance(template, str) or not template.strip():
            raise QzoneError("share: the server returned no card", route="share_ark", payload=data)
        try:
            ark = json.loads(template)
        except ValueError:
            raise QzoneError("share: the card is not JSON", route="share_ark") from None
        return {"ark": ark, "ark_json": template, "info": data.get("info"), "raw": data}

    # ---------------------------------------------------------------- public qzone
    async def public_feeds(self, *, count: int = 10) -> dict[str, Any]:
        data = await self.trpc("public_feeds", {})
        page = _feed_page(data, count=count, key="feeds")
        # `total` only says whether the account is inside the public-qzone whitelist; the reference implementation does not expose it, so
        # it is not part of the page shape -- `available` answers the same question in one key.
        total = _as_int(data.get("total")) if isinstance(data, dict) else 0
        page["available"] = bool(page["feeds"]) or total > 0
        return page


def richval_of(data: dict[str, Any]) -> str:
    """`,albumid,lloc,lloc,type,height,width,,height,width` -- the shape the publish call embeds."""
    album = data.get("albumid") or ""
    lloc = data.get("lloc") or ""
    picture_type = data.get("type") or ""
    height = data.get("height") or ""
    width = data.get("width") or ""
    return f",{album},{lloc},{lloc},{picture_type},{height},{width},,{height},{width}"


def _feed_page(data: Any, *, count: int, key: str = "feeds") -> dict[str, Any]:
    """A page in the reference implementation's `native` wrapper: `{feeds | msglist, has_more, next_cursor}`."""
    if not isinstance(data, dict):
        return {key: [], "has_more": False, "next_cursor": None}
    feeds = data.get("feeds") if isinstance(data.get("feeds"), list) else []
    if count:
        feeds = feeds[:count]
    return {
        key: [normalize_feed(item) for item in feeds],
        "has_more": bool(data.get("has_more")),
        # The reference implementation issues its own opaque cursor; the value H5 hands back is the same kind of thing, so it is passed
        # through rather than re-encoded. A cursor is only meaningful for the same account and listing.
        "next_cursor": str(data.get("attach_info") or "") or None,
    }


def comment_item(item: Any) -> dict[str, Any]:
    """A comment in the reference implementation's `QzoneCommentItem` shape -- the one `get_qzone_comment_list` returns.

    Note this is a *different* shape from the `comments` inside a detail response, which the reference implementation leaves raw
    (`{id, user, content[]}`). Both exist because the two actions answer different questions, and a caller reading
    one gets what it expects from that action rather than a compromise.
    """
    raw = item if isinstance(item, dict) else {}
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    body = raw.get("content")
    if isinstance(body, list):
        text = "".join(str(part.get("content") or "") for part in body if isinstance(part, dict))
    else:
        text = str(body or "")
    like = raw.get("like") if isinstance(raw.get("like"), dict) else {}
    replies = raw.get("replys") if isinstance(raw.get("replys"), list) else []
    images: list[str] = []
    for media in raw.get("media_items") or []:
        if isinstance(media, dict) and isinstance(media.get("url"), str) and media["url"]:
            images.append(media["url"])
    return {
        "comment_id": str(raw.get("id") or raw.get("commentid") or "") or None,
        "user_id": str(user.get("uin") or "") or None,
        "uid": str(user.get("uid") or "") or None,
        "nickname": user.get("nick") or user.get("nickname") or None,
        "time": _as_int(raw.get("time")) or None,
        "content": text or None,
        "images": images or None,
        "like_count": _as_int(like.get("count")) or None,
        "liked": bool(like.get("status")) if like else None,
        "reply_num": _as_int(raw.get("reply_num")) or None,
        "has_more_replies": bool(raw.get("has_more_reply")) if raw.get("has_more_reply") is not None else None,
        "replies": [reply_item(entry) for entry in replies],
        "comment": raw,
    }


def reply_item(item: Any) -> dict[str, Any]:
    """A reply in the reference implementation's `QzoneReplyItem` shape: the comment fields plus who it answers."""
    raw = item if isinstance(item, dict) else {}
    made = comment_item(raw)
    target = raw.get("target") if isinstance(raw.get("target"), dict) else {}
    if not target:
        target = raw.get("reply_user") if isinstance(raw.get("reply_user"), dict) else {}
    made["reply_id"] = made.pop("comment_id")
    made["target_user_id"] = str(target.get("uin") or "") or None
    made["target_uid"] = str(target.get("uid") or "") or None
    made["target_nickname"] = target.get("nick") or target.get("nickname") or None
    made["reply"] = raw
    return made


def _normalize_comment(item: Any) -> dict[str, Any]:
    """One comment, in the reference implementation's `QzoneCommentSchema` shape: `id` / `user` / `content`, everything else kept.

    `content` stays the rich segment list it arrives as -- flat-tening it to a string would lose the structure
    the reference implementation hands back, and a caller that wants the text can join it.
    """
    if not isinstance(item, dict):
        return {"raw": item}
    out = dict(item)
    out["id"] = item.get("id") or item.get("commentid") or ""
    return out





def _snowluma_feed(item: dict[str, Any]) -> dict[str, Any]:
    """One `feeds3_html_more` entry in the same shape the native route returns."""
    parsed = qzone_html.parse_feed_html(str(item.get("html") or ""))
    key = str(item.get("key") or "")
    return {
        "tid": parsed["tid"] or key,
        "key": key,
        "user_id": str(item.get("uin") or ""),
        "nickname": str(item.get("nickname") or ""),
        "time": _as_int(item.get("abstime")),
        "appid": str(item.get("appid") or ""),
        "content": parsed["content"] or None,
        "content_complete": parsed["content_complete"],
        "images": parsed["images"] or None,
        "like_num": _as_int(item.get("likecnt")) or None,
        "comment_num": _as_int(item.get("commentcnt")) or None,
    }
