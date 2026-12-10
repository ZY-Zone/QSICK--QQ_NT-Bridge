"""`format="h5"` 与 `get_qzone_share_ark`，都用实机响应的形状钉住。

这两块都不是猜出来的：

* `feeds3_html_more` 的响应是 JavaScript 对象字面量（未加引号的键、单引号串、`\\xNN`、`undefined`），
  正文在每条 feed 的 HTML 片段里；实测解析 155 KB 用 14 ms。
* 分享卡片由 `trpc.qq.share.Service/CreateShare` 返回，实测 `retcode 0`、`app=com.tencent.miniapp.lua`。

`js_literal` 只产出值、绝不执行内容；拒绝 function / new / 模板串这些真正需要解释器的输入，
这一点在这里被钉成测试，因为它就是不用 `eval` 的理由。
"""
from __future__ import annotations

from identities import ACCOUNTS

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from qsick.protocol import js_literal, qzone, qzone_html  # noqa: E402
from qsick.onebot.actions.qzone import get_qzone_feeds as feeds_action  # noqa: E402
from qsick.onebot.registry import ActionError  # noqa: E402


class TestGetQzoneFeedsFormat:
    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int, int, str]] = []

        async def feeds_snowluma(self, *, count: int, page_num: int, cursor: str):
            self.calls.append(("h5", count, page_num, cursor))
            return {"feeds": []}

        async def friend_feeds(self, *, count: int, cursor: str):
            self.calls.append(("native", count, 1, cursor))
            return {"feeds": []}

    async def test_h5_and_legacy_alias_share_one_route(self, monkeypatch):
        fake = self.FakeClient()
        monkeypatch.setattr(feeds_action, "client", lambda _ctx: fake)
        action = feeds_action.GetQzoneFeedsAction()

        await action.handle(object(), format="h5", count=3)
        await action.handle(object(), format="snowluma", count=4)
        assert fake.calls == [("h5", 3, 1, ""), ("h5", 4, 1, "")]

    async def test_native_remains_the_default(self, monkeypatch):
        fake = self.FakeClient()
        monkeypatch.setattr(feeds_action, "client", lambda _ctx: fake)
        await feeds_action.GetQzoneFeedsAction().handle(object())
        assert fake.calls == [("native", 10, 1, "")]

    async def test_unknown_format_is_rejected_and_lists_only_canonical_values(self, monkeypatch):
        monkeypatch.setattr(feeds_action, "client", lambda _ctx: self.FakeClient())
        with pytest.raises(ActionError, match="native/h5"):
            await feeds_action.GetQzoneFeedsAction().handle(object(), format="native-ish")


class TestJsLiteral:
    def test_the_shapes_the_cgi_actually_sends(self):
        text = "{code:0,subcode:0,message:'',default:0,data:{main:{hasMoreFeeds:true,attach:''}}}"
        assert js_literal.parse(text) == {
            "code": 0, "subcode": 0, "message": "", "default": 0,
            "data": {"main": {"hasMoreFeeds": True, "attach": ""}},
        }

    def test_undefined_and_null_both_become_none(self):
        assert js_literal.parse("{a:undefined,b:null,c:NaN}") == {"a": None, "b": None, "c": None}

    def test_single_quotes_and_hex_escapes(self):
        assert js_literal.parse(r"{s:'\x41\u0042\n\t'}") == {"s": "AB\n\t"}

    def test_nested_arrays_and_trailing_commas(self):
        assert js_literal.parse("[{a:1,},{b:[2,3,]},]") == [{"a": 1}, {"b": [2, 3]}]

    def test_numbers_including_exponents_and_signs(self):
        assert js_literal.parse("{a:-1,b:1.5e3,c:+.5}") == {"a": -1, "b": 1500.0, "c": 0.5}

    def test_comments_are_skipped(self):
        assert js_literal.parse("/* x */ {a:1} // tail") == {"a": 1}

    def test_a_callback_wrapper_is_unwrapped(self):
        assert js_literal.parse_callback('_preloadCallback({a:1});',
                                         name="_preloadCallback") == {"a": 1}

    def test_a_foreign_callback_is_refused(self):
        # A body naming another callback is not this endpoint's answer; accepting it would hide that.
        with pytest.raises(js_literal.JsLiteralError):
            js_literal.parse_callback("other({a:1})", name="_preloadCallback")

    @pytest.mark.parametrize("text", [
        "{a:function(){return 1}}", "{a:new Date()}", "{a:`template`}", "{a:1+2}",
        "{a:...b}", "{a:", "[]]",
    ])
    def test_code_is_refused_rather_than_executed(self, text):
        with pytest.raises(js_literal.JsLiteralError):
            js_literal.parse(text)


class TestFeedHtml:
    def test_the_post_body_is_read_out(self):
        html = ('<div class="f-single-content"><div class="txt-box">你好<br>世界</div></div>')
        assert qzone_html.parse_feed_html(html)["content"] == "你好\n世界"

    def test_the_comment_list_is_not_the_post(self):
        # Measured shape: the same fragment carries `.mod-comments`, which is not part of the body.
        html = ('<div class="f-single-content"><div class="txt-box">正文</div>'
                '<div class="mod-comments"><div class="comments-content">评论</div></div></div>')
        assert qzone_html.parse_feed_html(html)["content"] == "正文"

    def test_the_expand_button_marks_the_body_as_truncated(self):
        html = ('<div class="f-single-content"><div class="txt-box">前一半</div>'
                '<a data-cmd="qz_toggle">展开</a></div>')
        assert qzone_html.parse_feed_html(html)["content_complete"] is False

    def test_entities_are_decoded(self):
        html = '<div class="f-single-content"><div class="txt-box">a&amp;b</div></div>'
        assert qzone_html.parse_feed_html(html)["content"] == "a&b"

    def test_images_come_from_the_content_container(self):
        html = ('<div class="f-single-content"><div class="txt-box">x</div>'
                '<div class="img-box"><img src="https://m.qpic.cn/a.jpg">'
                '<img src="https://m.qpic.cn/b.jpg"></div></div>')
        assert qzone_html.parse_feed_html(html)["images"] == [
            "https://m.qpic.cn/a.jpg", "https://m.qpic.cn/b.jpg"]

    def test_the_tid_comes_from_the_item_attribute(self):
        html = '<div class="f-item" data-key="0cae399c"></div>'
        assert qzone_html.parse_feed_html(html)["tid"] == "0cae399c"

    def test_stray_markup_does_not_raise(self):
        assert qzone_html.parse_feed_html("<div><span>未闭合")["content"] == "未闭合"


class TestSnowlumaFeedMapping:
    def test_a_raw_item_becomes_the_native_shape(self):
        item = {"key": "k1", "uin": "2621025804", "nickname": "猫", "abstime": "1795927993",
                "appid": "311", "likecnt": "3", "commentcnt": "4",
                "html": '<i data-key="k1"></i><div class="f-single-content">'
                        '<div class="txt-box">图说</div></div>'}
        got = qzone._snowluma_feed(item)
        assert got["tid"] == "k1"
        assert got["user_id"] == "2621025804"
        assert got["time"] == 1795927993
        assert got["content"] == "图说"
        assert got["like_num"] == 3
        assert got["comment_num"] == 4

    def test_empty_counts_become_none_rather_than_zero(self):
        # Measured: the CGI sends `likecnt: ''` for a post nobody liked.
        got = qzone._snowluma_feed({"key": "k", "likecnt": "", "commentcnt": ""})
        assert got["like_num"] is None and got["comment_num"] is None


class TestSnowlumaNeedsACookieJar:
    async def test_without_a_jar_it_says_so_and_points_at_native(self):
        answers = []

        async def caller(op, params):
            return {"uin": "1", "pskey": "P" * 44, "g_tk": 1, "client_key": "", "available": {}}

        client = qzone.QzoneClient(caller, account="1")
        original = qzone.cookie_jar

        async def no_jar(*args, **kwargs):
            return {}

        qzone.cookie_jar = no_jar
        try:
            with pytest.raises(qzone.QzoneError) as caught:
                await client.feeds_snowluma()
        finally:
            qzone.cookie_jar = original
        assert "format=h5" in str(caught.value)
        assert "format=native" in str(caught.value)


class TestShareArk:
    def _feed(self, *, mask=None, busi="qzone_feed", resource="rid", transfer="tr", toast=None):
        share = {"share_access_resource": {"busi_id": busi, "resource_id": resource}}
        if toast:
            share["share_out_button_toast"] = toast
        raw = {"cell_operation": {"share_outside": share}, "cell_feed_transfer": transfer}
        if mask is not None:
            raw["cell_common"] = {"operate_mask": mask}
        return raw

    async def _client(self, answer):
        async def caller(op, params):
            return {"uin": "1", "pskey": "P" * 44, "g_tk": 1, "client_key": "", "available": {}}

        client = qzone.QzoneClient(caller, account="1")

        async def fake_request(method, url, *, headers, body=None):
            return 200, json.dumps(answer)

        client._request = fake_request  # type: ignore[assignment]
        return client

    async def test_bit_17_refuses_with_the_servers_own_reason(self):
        client = await self._client({})
        with pytest.raises(qzone.QzoneError) as caught:
            await client.share_ark({"union_id": {}},
                                   feed=self._feed(mask=(1 << 17), toast="内容有权限，暂不支持分享"))
        assert "内容有权限，暂不支持分享" in str(caught.value)

    async def test_a_feed_without_a_share_resource_is_refused(self):
        client = await self._client({})
        with pytest.raises(qzone.QzoneError) as caught:
            await client.share_ark({"union_id": {}}, feed=self._feed(resource=""))
        assert "share resource" in str(caught.value)

    async def test_the_card_is_parsed_out_of_template_data(self):
        card = {"app": "com.tencent.miniapp.lua", "prompt": "[分享]空间说说", "meta": {}}
        client = await self._client({"template_data": json.dumps(card), "info": {"busi_id": "qzone_feed"}})
        got = await client.share_ark({"union_id": {}}, feed=self._feed())
        assert got["ark"] == card
        assert json.loads(got["ark_json"])["app"] == "com.tencent.miniapp.lua"

    async def test_a_missing_card_is_an_error_not_an_empty_result(self):
        client = await self._client({"template_data": ""})
        with pytest.raises(qzone.QzoneError) as caught:
            await client.share_ark({"union_id": {}}, feed=self._feed())
        assert "no card" in str(caught.value)

class TestSnowlumaPaging:
    """翻页靠响应自己交回的续页参数，游标就是那份参数的 JSON。"""

    def _answers(self):
        import json as _json

        def page(more, begintime, keys):
            items = [{"key": key, "uin": "1", "abstime": "1", "html": ""} for key in keys]
            body = {"code": 0, "subcode": 0, "message": "", "data": {
                "data": items,
                "main": {"hasMoreFeeds": more, "begintime": begintime, "endtime": "",
                         "dayspac": "1", "pagenum": "2", "aisortNextTime": "0"},
            }}
            return (200, "_preloadCallback(" + _json.dumps(body) + ");")

        return [page(True, "111", ["a1", "a2"]), page(False, "222", ["b1"])]

    async def _client(self):
        import json as _json

        answers = self._answers()
        jar = {"uin": "o1", "p_skey": "KP", "skey": "S"}

        async def caller(op, params):
            return {"uin": "1", "pskey": "P" * 44, "g_tk": 1, "client_key": "CK",
                    "key_index": 19, "available": {}}

        client = qzone.QzoneClient(caller, account="1")
        original = qzone.cookie_jar

        async def jar_fetcher(*args, **kwargs):
            return dict(jar)

        qzone.cookie_jar = jar_fetcher

        async def fake_request(method, url, *, headers, body=None):
            client.urls.append(url)
            return answers.pop(0)

        client.urls = []
        client._request = fake_request  # type: ignore[assignment]
        client._restore = lambda: setattr(qzone, "cookie_jar", original)
        return client

    async def test_one_page_returns_its_items_and_a_cursor(self):
        client = await self._client()
        try:
            got = await client.feeds_snowluma(count=10)
        finally:
            client._restore()
        assert [feed["tid"] for feed in got["feeds"]] == ["a1", "a2"]
        assert got["has_more"] is True
        cursor = json.loads(got["next_cursor"])
        assert cursor["page"] == 2
        # 续页参数必须来自响应本身，不是猜的
        assert cursor["begintime"] == "111"

    async def test_the_cursor_continues_from_where_it_stopped(self):
        client = await self._client()
        try:
            first = await client.feeds_snowluma(count=10)
            second = await client.feeds_snowluma(cursor=first["next_cursor"])
        finally:
            client._restore()
        assert [feed["tid"] for feed in second["feeds"]] == ["b1"]
        assert second["has_more"] is False
        assert second["next_cursor"] is None
        # 第二页要把第一页给的 begintime 带上
        assert "begintime=111" in client.urls[1]

    async def test_a_broken_cursor_is_refused_rather_than_ignored(self):
        client = await self._client()
        try:
            with pytest.raises(qzone.QzoneError):
                await client.feeds_snowluma(cursor="not json")
        finally:
            client._restore()

    async def test_page_num_and_cursor_must_agree(self):
        client = await self._client()
        try:
            cursor = json.dumps({"page": 3})
            with pytest.raises(qzone.QzoneError):
                await client.feeds_snowluma(cursor=cursor, page_num=7)
        finally:
            client._restore()

    async def test_a_cached_pskey_only_credential_is_refreshed(self):
        # 先走一次 native（缓存里没有 jar），再走 兼容实现：必须重新取。
        # 不重新取的话，任何一次 native 读之后的整个 TTL 内 兼容实现 都会必然失败，
        # 而报错看起来会像"兼容实现 不可用"，不是"缓存里没有 jar"。
        client = await self._client()
        original = qzone.cookie_jar
        calls = {"n": 0}

        async def no_jar_then_jar(*args, **kwargs):
            calls["n"] += 1
            return {} if calls["n"] == 1 else {"uin": "o1", "p_skey": "KP", "skey": "S"}

        qzone.cookie_jar = no_jar_then_jar
        try:
            await client.credentials()                 # 第一次：没有 jar
            assert not client._credentials.cookies
            got = await client.feeds_snowluma(count=10)  # 必须强制刷新才拿得到
        finally:
            qzone.cookie_jar = original
            client._restore()
        assert got["feeds"], "刷新后应该拿得到数据"
        assert calls["n"] >= 2, "snowluma 必须重新取凭证，而不是复用没有 jar 的缓存"

class TestDeleteOwnComment:
    """删自己空间评论：route 与 body 都是实测的，接错形状服务端会明确拒绝。"""

    async def _client(self, retcode=0):
        async def caller(op, params):
            return {"uin": ACCOUNTS.account, "pskey": "P" * 44, "g_tk": 1, "client_key": "", "available": {}}

        client = qzone.QzoneClient(caller, account=ACCOUNTS.account)
        client.sent = []

        async def fake_request(method, url, *, headers, body=None):
            client.sent.append((url, body))
            return 200, json.dumps({"retcode": retcode, "data": {}})

        client._request = fake_request  # type: ignore[assignment]
        return client

    async def test_the_body_is_the_small_shape_not_the_whole_object(self):
        client = await self._client()
        ref = {"union_id": {"feed_id": "f"}, "cell_feed_transfer": "t"}
        await client.delete_comment(ref, "2")
        url, body = client.sent[0]
        assert "InteractionWriter/DeleteComment" in url
        sent = json.loads(body)
        # 传完整 comment 对象时服务端回 retcode 1 服务器错误；只有这个形状能成功。
        assert sent["comment"] == {"id": "2", "user": {"uin": ACCOUNTS.account}}
        assert sent["union_id"] == {"feed_id": "f"}
        assert sent["cell_feed_transfer"] == "t"

    async def test_a_reply_uses_the_same_compact_shape(self):
        # 实测：父评论传完整对象 -> retcode 1 服务器错误；紧凑 {id,user} -> retcode 0。
        client = await self._client()
        ref = {"union_id": {"feed_id": "f"}}
        await client.delete_reply(ref, "9", "11")
        url, body = client.sent[0]
        assert "InteractionWriter/DeleteReply" in url
        sent = json.loads(body)
        assert sent["comment"] == {"id": "9", "user": {"uin": ACCOUNTS.account}}
        assert sent["reply"] == {"id": "11", "user": {"uin": ACCOUNTS.account}}

class TestContentWritesUseTheOidbPskey:
    """内容写入（发说说 / 改可见性）要用 OIDB 下发的 p_skey，不是 ptlogin2 jar 里那个。

    两个 pskey 是不同的 token：前者来自 `TipOff.getPskey`，后者来自 jump。今晚实测，写 CGI 在
    jar 的 token 上一律回 `-10001 非法请求`，而同一份代码在引入 jar 之前用 OIDB token 是成功的。
    """

    async def _client(self):
        async def caller(op, params):
            return {"uin": ACCOUNTS.account, "pskey": "OIDB-" + "P" * 40, "g_tk": 7,
                    "client_key": "CK", "key_index": 19, "available": {}}

        client = qzone.QzoneClient(caller, account=ACCOUNTS.account)
        client.requests = []

        async def fake_request(method, url, *, headers, body=None):
            client.requests.append((url, headers))
            return 200, '{"code":0,"tid":"tid-1","data":{}}'

        client._request = fake_request  # type: ignore[assignment]
        original = qzone.cookie_jar

        async def jar_fetcher(*args, **kwargs):
            return {"uin": "o%s" % ACCOUNTS.account, "p_skey": "JUMP-TOKEN", "skey": "S"}

        qzone.cookie_jar = jar_fetcher
        client._restore = lambda: setattr(qzone, "cookie_jar", original)
        return client

    async def test_publish_sends_the_oidb_token(self):
        client = await self._client()
        try:
            await client.publish("测试正文")
        finally:
            client._restore()
        _url, headers = client.requests[-1]
        assert "p_skey=OIDB-" in headers["Cookie"]
        assert "JUMP-TOKEN" not in headers["Cookie"]
        assert "skey=S" not in headers["Cookie"]

    async def test_set_msg_right_sends_the_oidb_token_over_post(self):
        client = await self._client()
        detail = {"tid": "tid-1", "uin": ACCOUNTS.account, "ugcright_id": "tid-1",
                  "content": "test", "conlist": [{"con": "test"}], "ugc_right": 1}
        async def fake_detail(tid):
            return detail

        client.own_msg_detail = fake_detail  # type: ignore[assignment]
        try:
            await client.set_msg_right("tid-1", 4)
        finally:
            client._restore()
        url, headers = client.requests[-1]
        assert "InteractionWriter" not in url and "emotion_cgi_update" in url
        assert "p_skey=OIDB-" in headers["Cookie"], "改可见性要用 OIDB token"
        assert "JUMP-TOKEN" not in headers["Cookie"]
        assert headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded")

    async def test_reads_still_use_the_jar(self):
        client = await self._client()
        try:
            await client.capabilities()
        finally:
            client._restore()
        _url, headers = client.requests[-1]
        # trpc 走 jar（里面有 skey 等），与写入分开
        assert "JUMP-TOKEN" in headers["Cookie"]

class TestRightGuardFollowsNapcat:
    """守卫条件与参考实现的 `assertSupportedMedia` / `hasMediaValue` 对齐。

    关键例外：普通文字/图片说说，旧版详情 CGI 会回 `rt_con = {"conlist": null, "content": ""}`。
    把任何 `rt_con` 都当成转发，会把每一条普通说说都拒掉。
    """

    def _client(self):
        async def caller(op, params):
            return {"uin": ACCOUNTS.account, "pskey": "P" * 44, "g_tk": 1, "client_key": "", "available": {}}

        return qzone.QzoneClient(caller, account=ACCOUNTS.account)

    def _detail(self, **extra):
        detail = {"tid": "t1", "uin": ACCOUNTS.account, "ugcright_id": "t1", "content": "test",
                  "conlist": [{"con": "test"}], "ugc_right": 1,
                  # 普通说说的实测形状
                  "rt_tid": "", "rt_uin": 0, "rt_source": 0,
                  "rt_con": {"conlist": None, "content": ""}}
        detail.update(extra)
        return detail

    async def test_the_empty_forward_block_is_not_a_forward(self):
        client = self._client()

        async def fake_detail(tid):
            return self._detail()

        client.own_msg_detail = fake_detail  # type: ignore[assignment]
        sent = []

        async def fake_request(method, url, *, headers, body=None):
            sent.append((url, body))
            return 200, '{"code":0}'

        client._request = fake_request  # type: ignore[assignment]
        await client.set_msg_right("t1", 4)
        assert sent, "普通说说应当通过守卫并发出请求"

    async def test_a_real_forward_is_refused(self):
        client = self._client()

        async def fake_detail(tid):
            return self._detail(rt_tid="other-tid", rt_uin=12345)

        client.own_msg_detail = fake_detail  # type: ignore[assignment]
        with pytest.raises(qzone.QzoneError) as caught:
            await client.set_msg_right("t1", 4)
        assert "cannot be rebuilt" in str(caught.value)

    async def test_a_voice_note_is_refused(self):
        client = self._client()

        async def fake_detail(tid):
            return self._detail(voice={"url": "x"})

        client.own_msg_detail = fake_detail  # type: ignore[assignment]
        with pytest.raises(qzone.QzoneError):
            await client.set_msg_right("t1", 4)

    async def test_a_non_qzone_appid_is_refused(self):
        client = self._client()

        async def fake_detail(tid):
            return self._detail(appid=999)

        client.own_msg_detail = fake_detail  # type: ignore[assignment]
        with pytest.raises(qzone.QzoneError) as caught:
            await client.set_msg_right("t1", 4)
        assert "311" in str(caught.value)

    async def test_the_detail_request_asks_for_the_right_block(self):
        client = self._client()
        seen = []

        async def fake_request(method, url, *, headers, body=None):
            seen.append(url)
            return 200, '{"code":0,"tid":"t1","uin":"%s","conlist":[{"con":"x"}]}' % ACCOUNTS.account

        client._request = fake_request  # type: ignore[assignment]
        await client.own_msg_detail("t1")
        # 参考实现对同一读请求带这四个，缺了 need_right 详情就不带权限块
        for param in ("need_right=1", "not_trunc_con=1", "t1_source=1", "not_adapt_outpic=1"):
            assert param in seen[0], param
