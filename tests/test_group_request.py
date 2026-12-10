"""Group requests: the flag, the applicant, and the op that never existed.

Three defects are pinned here, all measured rather than imagined:

1. `set_group_add_request` called `request.group`, which the payload does not implement — so every
   call answered `Unsupported operation: request.group`. Same class as `download_file` and
   `oidb_call`: the action was listed as implemented and did nothing.

2. The `request` event for a join application carried `user_id: 0`. Measured in the operator's own
   consumer log: `[390***8034 <= 216***0946, 0]`. The applicant is identified by *uid* in the frame,
   and a stranger applying to join has never appeared in our traffic, so the uid->uin table cannot
   answer — writing 0 there invented a user.

3. There was no way to get a request's `flag`, which is the kernel's `GroupNotify.seq`. It is not in
   the OLPush frame at all; it only comes from the notification list.
"""
from __future__ import annotations

from identities import ACCOUNTS

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qsick.onebot.actions.group_admin.get_group_notices import GetGroupNoticesAction  # noqa: E402
from qsick.onebot.actions.request.set_group_add_request import SetGroupAddRequestAction  # noqa: E402
from qsick.onebot.registry import ActionError  # noqa: E402

MODULE = ROOT / "src" / "qsick" / "headless_actions.cjs"


class Ctx:
    account = ACCOUNTS.account

    def __init__(self, reply=None) -> None:
        self.seen: list[tuple[str, dict]] = []
        self._reply = reply or {}

    async def call(self, op, params, label="", **kwargs):
        self.seen.append((op, dict(params)))
        return SimpleNamespace(ok=True, data=dict(self._reply))


# ------------------------------------------------------------------ the notice list


async def test_the_notice_list_reports_flag_and_uid():
    ctx = Ctx({"doubt": False, "count": 1, "notifies": [{
        "flag": "7786745039323557773", "type": 7, "status": 1, "group_id": ACCOUNTS.group,
        "group_name": "test", "user_id_uid": "u_abc", "nickname": "申请人",
        "comment": "我填的验证信息",
    }]})
    result = await GetGroupNoticesAction().run(ctx)
    assert result["count"] == 1
    row = result["notifies"][0]
    # The two things nothing else can supply.
    assert row["flag"] == "7786745039323557773"
    assert row["user_id_uid"] == "u_abc"
    assert row["comment"] == "我填的验证信息"
    # The applicant number is *not* claimed: only the uid is known.
    assert "user_id" not in row


async def test_the_notice_list_never_invents_a_user_id():
    """`user_id_uid` is named that way on purpose -- it must not read like a QQ number."""
    ctx = Ctx({"notifies": [{"flag": "1", "user_id_uid": "", "type": 7}]})
    result = await GetGroupNoticesAction().run(ctx)
    assert result["notifies"][0]["user_id_uid"] == ""
    assert result["notifies"][0].get("user_id") is None


async def test_group_id_filters_the_notice_list():
    ctx = Ctx({"notifies": [
        {"flag": "1", "type": 7, "group_id": 11},
        {"flag": "2", "type": 7, "group_id": 22},
    ]})
    result = await GetGroupNoticesAction().run(ctx, group_id=22)
    assert [row["flag"] for row in result["notifies"]] == ["2"]
    assert result["count"] == 1


async def test_it_calls_the_new_op():
    ctx = Ctx({"notifies": []})
    await GetGroupNoticesAction().run(ctx)
    assert [op for op, _ in ctx.seen] == ["group.notices"]


# -------------------------------------------------------------------- the operation


async def test_approving_passes_the_flag_and_the_agree_code():
    ctx = Ctx({"seq": "7786745039323557773", "action": "agree", "result": None})
    result = await SetGroupAddRequestAction().run(
        ctx, flag="7786745039323557773", approve=True, sub_type="add", group_id=ACCOUNTS.group)
    op, payload = ctx.seen[0]
    assert op == "group.request.operate"
    assert payload["seq"] == "7786745039323557773"
    assert payload["action"] == "agree"
    assert payload["group_code"] == ACCOUNTS.group_text
    assert result["action"] == "agree"


async def test_refusing_carries_the_reason():
    ctx = Ctx({"result": None})
    await SetGroupAddRequestAction().run(
        ctx, flag="1", approve=False, reason="不加人")
    payload = ctx.seen[0][1]
    assert payload["action"] == "refuse"
    assert payload["postscript"] == "不加人"


async def test_the_doubt_bucket_travels_from_the_listing_to_the_operation():
    """`operateSysNotify(doubt, ...)` looks the notification up in the list that flag selects.

    A row found in the `doubt: true` bucket must be approved with `doubt: true`, otherwise the client
    searches a list the notification is not in. `get_group_notices` reports the bucket on every row
    for exactly this round trip.
    """
    ctx = Ctx({"result": None})
    await SetGroupAddRequestAction().run(ctx, flag="1", approve=True, doubt=True)
    assert ctx.seen[0][1]["doubt"] is True


async def test_omitting_doubt_keeps_the_old_behaviour():
    """Every earlier caller sent no `doubt`; they must keep getting `false` on the payload side."""
    ctx = Ctx({"result": None})
    await SetGroupAddRequestAction().run(ctx, flag="1", approve=True)
    assert "doubt" not in ctx.seen[0][1]


async def test_a_missing_flag_is_refused_before_calling_out():
    """The flag cannot be guessed: it is a server-side handle, not derivable from the message."""
    ctx = Ctx()
    with pytest.raises(ActionError, match="flag is required"):
        await SetGroupAddRequestAction().run(ctx, approve=True)
    assert ctx.seen == []


async def test_a_numeric_type_is_forwarded_but_a_word_is_not():
    """`type` is the OneBot sub-type *and* the kernel's notify type; only the number means the latter."""
    ctx = Ctx({"result": None})
    await SetGroupAddRequestAction().run(ctx, flag="1", approve=True, type=7)
    assert ctx.seen[0][1]["type"] == 7

    ctx = Ctx({"result": None})
    await SetGroupAddRequestAction().run(ctx, flag="1", approve=True, type="add")
    assert "type" not in ctx.seen[0][1]
    assert ctx.seen[0][1]["action"] == "agree"


def test_the_op_this_action_calls_really_exists():
    """The exact defect this action had: it called `request.group`, which is not declared."""
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("const REQUIREMENTS = Object.freeze({")
    end = source.index("});", start)
    declared = source[start:end]
    assert "'group.request.operate':" in declared
    assert "'group.notices':" in declared
    assert "op === 'group.request.operate'" in source
    assert "op === 'group.notices'" in source


# ------------------------------------------------------- the event that had user_id 0


def test_an_unresolvable_applicant_omits_the_number_and_keeps_the_uid():
    """The operator's log showed `user_id: 0` for a real application.

    A stranger applying to join has never been in our traffic, so no uid->uin fact exists. `0` is not
    a QQ number, and a consumer that reads it addresses nobody -- so the field is omitted rather than
    filled with a placeholder, and the uid travels instead.
    """
    from qsick.olpush import PushEventMapper

    mapper = PushEventMapper(lambda _uid: "", self_uin=ACCOUNTS.account)
    event = mapper._group_request(ACCOUNTS.group, "u_stranger", "我填的验证信息")
    assert event is not None
    assert "user_id" not in event, "an unresolved applicant must not be reported as user 0"
    assert event["user_id_uid"] == "u_stranger"
    assert event["comment"] == "我填的验证信息"
    assert event["request_type"] == "group"


def test_a_resolvable_applicant_still_gets_a_number():
    from qsick.olpush import PushEventMapper

    mapper = PushEventMapper(lambda uid: ACCOUNTS.peer_text if uid == "u_known" else "",
                             self_uin=ACCOUNTS.account)
    event = mapper._group_request(ACCOUNTS.group, "u_known", "")
    assert event["user_id"] == ACCOUNTS.peer
    assert event["user_id_uid"] == "u_known"


def test_doubt_is_captured_from_the_callback_and_not_referenced_out_of_scope():
    """Measured failure: `doubt is not defined`, thrown *after* the call had already succeeded.

    `groupEvent`'s selector receives `(flag, seq, notifies)` and returns the list; the rows are built
    outside that closure, so the flag has to be captured. A working request that then throws is the
    worst shape of bug -- the notifications were fetched and the caller saw an error.
    """
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.notices')")
    end = source.index("if (op === 'group.request.operate')")
    body = source[start:end]
    assert "let echoed = doubt;" in body, "回调的 doubt 必须先在闭包里接住"
    assert "echoed = Boolean(flag);" in body
    assert "doubt: Boolean(bucket.doubt)" in body
    # And it must not reference the bare name in the returned object.
    assert "doubt: Boolean(doubt)" not in body


def test_both_doubt_buckets_are_queried():
    """A join request can live in the `doubt: true` bucket.

    the reference implementation's `findNotify` asks `false` then `true`; its `get_group_add_request` asks `true` only.
    Querying just `false` is what made a genuinely pending request report `count: 0` -- and an empty
    list then read as "nothing pending" instead of "wrong bucket".
    """
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.notices')")
    end = source.index("if (op === 'group.request.operate')")
    body = source[start:end]
    assert "await query(false)" in body
    assert "await query(true)" in body
    # Pinning one bucket stays possible, which is what keeps the "ask both" cost opt-out-able.
    assert "pinnedDoubt" in body


def test_each_row_says_which_bucket_it_came_from():
    """`operateSysNotify(doubt, ...)` looks the notification up in the list that flag selects.

    Approving a row from the `true` bucket while passing `false` asks the client to act on something
    that is not in the list it is reading.
    """
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.notices')")
    end = source.index("if (op === 'group.request.operate')")
    assert "doubt: Boolean(bucket.doubt)" in source[start:end]

    python = (Path(ROOT) / "src" / "qsick" / "onebot" / "actions" / "group_admin"
              / "get_group_notices.py").read_text(encoding="utf-8")
    assert '"doubt": bool(raw.get("doubt"))' in python, "Python 侧必须把 doubt 一起交出去"


def test_the_list_comes_from_the_pair_napcat_uses():
    """`getSingleScreenNotifies(doubt, '', count)` + `onGroupSingleScreenNotifies(doubt, seq, list)`.

    The `fetchGroupNotify` / `onGroupNotifiesUpdated` pair answered an empty list on a session that
    had a pending request, so it is not interchangeable with this one.
    """
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.notices')")
    end = source.index("if (op === 'group.request.operate')")
    # Comments are allowed to name the rejected pair -- that note is why it is rejected. Only the
    # executable lines are checked.
    code = "\n".join(line for line in source[start:end].splitlines()
                      if not line.strip().startswith("//"))
    assert "getSingleScreenNotifies" in code
    assert "onGroupSingleScreenNotifies" in code
    assert "fetchGroupNotify" not in code
    # The count is a parameter of the call, not a fixed literal.
    assert "integer(p.count" in code


def test_the_deadline_can_be_overridden_per_call():
    """One deadline does not fit every call.

    Measured: `getSingleScreenNotifies` reported TIMEOUT at the dispatcher-wide 5 s while a request
    was genuinely pending, and the same call answered immediately when nothing was pending. So the
    deadline is not evidence about whether the request exists.
    """
    source = MODULE.read_text(encoding="utf-8")
    # groupEvent accepts an override and uses it for its own deadline.
    # The trailing parameter names the listener pair; group notices keep the default, the buddy
    # requests (pending friend requests) pass the Buddy pair instead.
    assert "async function groupEvent(svc, method, args, eventName, select, timeoutOverrideMs," in source
    assert "listenerMethods = ['addKernelGroupListener', 'removeKernelGroupListener']" in source
    assert "const eventTimeoutMs = timeoutOverrideMs === undefined ? timeoutMs" in source
    assert "timeoutMs: eventTimeoutMs" in source
    start = source.index("if (op === 'group.notices')")
    end = source.index("if (op === 'group.request.operate')")
    body = source[start:end]
    # The notices call asks for longer than the default and lets a caller ask for longer still.
    assert "15000" in body
    assert "integer(p.timeout_ms" in body
    assert "}, deadlineMs);" in body


async def test_the_action_forwards_count_and_timeout():
    ctx = Ctx({"notifies": []})
    await GetGroupNoticesAction().run(ctx, count=20, timeout_ms=30000)
    payload = ctx.seen[0][1]
    assert payload["count"] == 20
    assert payload["timeout_ms"] == 30000


async def test_the_action_sends_only_the_account_by_default():
    """No arguments means the payload's own defaults, not a wall of nulls.

    `account` is stamped by the shared `call` helper for every handler, so it is expected here.
    """
    ctx = Ctx({"notifies": []})
    await GetGroupNoticesAction().run(ctx)
    assert set(ctx.seen[0][1]) == {"account"}


# ------------------------------------------------------- the composite flag round trip


async def test_the_composite_flag_is_resolved_through_the_notice_list():
    """事件里发的是 `group:<群号>:<uid>`；审批前要换成内核的 seq（顺带拿到 doubt 桶）。"""
    # `doubt` 是**每一行**的字段（载荷按来源桶逐行写入），不是响应的顶层字段。
    ctx = Ctx({"notifies": [{
        "flag": "7786745039323557773", "type": 7, "status": 0, "doubt": True,
        "group_id": ACCOUNTS.group, "user_id_uid": "u_applicant",
    }]})
    result = await SetGroupAddRequestAction().run(
        ctx, flag="group:%s:u_applicant" % ACCOUNTS.group_text, approve=True)
    ops = [op for op, _ in ctx.seen]
    assert ops == ["group.notices", "group.request.operate"]
    payload = ctx.seen[1][1]
    assert payload["seq"] == "7786745039323557773"
    # 桶来自列表本身：`operateSysNotify(doubt, ...)` 要在同一条列表里找这条通知。
    assert payload["doubt"] is True
    assert result["flag"] == "7786745039323557773"


async def test_a_composite_flag_with_no_matching_notification_fails_loudly():
    ctx = Ctx({"notifies": []})
    with pytest.raises(ActionError) as caught:
        await SetGroupAddRequestAction().run(ctx, flag="group:7:u_nobody", approve=True)
    assert "no pending group notification" in str(caught.value)
    # 不去猜一个 seq 出来：审批一条不存在的申请会失败，而失败的原因会指向错误的地方。
    assert [op for op, _ in ctx.seen] == ["group.notices"]


async def test_a_malformed_composite_flag_is_refused():
    ctx = Ctx({"notifies": []})
    with pytest.raises(ActionError):
        await SetGroupAddRequestAction().run(ctx, flag="group:7", approve=True)
    assert ctx.seen == []


async def test_the_pending_row_wins_when_history_also_matches():
    """同一申请人既有历史行又有待处理行时，取待处理那条（`status` 非空的是历史）。"""
    ctx = Ctx({"notifies": [
        {"flag": "old", "status": 1, "group_id": ACCOUNTS.group, "user_id_uid": "u_a"},
        {"flag": "new", "status": 0, "group_id": ACCOUNTS.group, "user_id_uid": "u_a"},
    ]})
    await SetGroupAddRequestAction().run(ctx, flag="group:%s:u_a" % ACCOUNTS.group_text, approve=True)
    assert ctx.seen[1][1]["seq"] == "new"


def test_invite_approval_uses_napcat_type_one():
    import asyncio
    from types import SimpleNamespace
    from qsick.onebot.actions.request import set_group_add_request as module

    async def fake_call(ctx, op, payload, what=""):
        assert op == "group.request.operate"
        assert payload["type"] == 1
        assert payload["doubt"] is False
        return {}

    original = module.call
    module.call = fake_call
    try:
        out = asyncio.run(module._handle(SimpleNamespace(), flag="123",
                                          sub_type="invite", approve=True,
                                          group_id="456"))
    finally:
        module.call = original
    assert out["action"] == "agree"
    assert out["sub_type"] == "invite"
