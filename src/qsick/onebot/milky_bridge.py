"""Stateful Milky identity bridging; native operations always use Runtime.invoke.

Sequence numbers are conversation-local, never internal message IDs. Unknown or
ambiguous identities fail closed rather than falling back to the primary account.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any

#: `(account, chat, peer, seq) -> message_id` for messages this process sent.
#:
#: A message this account sent is not in the store unless the network profile reports self
#: messages, and a history query anchored at its seq does not return the anchored message
#: itself -- so `recall_group_message` for one's own message always ended in -404 even though
#: the message existed. The send receipt already carries both the seq and the message ID, so
#: remembering them here resolves that case without changing what the store keeps.
#:
#: Bounded and process-local on purpose: it is a short-lived convenience, not a database. After
#: a restart, recall of an old self-sent message falls back to the store and history as before.
_SENT_SEQ_LIMIT = 4096
_sent_seqs: "OrderedDict[tuple[str, str, str, int], int]" = OrderedDict()

#: `message_id -> (account, chat, peer, seq)`，方向与上面相反。
#:
#: NapCat 维护一张双向索引（`message-unique`），所以它的 `set_essence_msg` 只收一个
#: `message_id` 就能反查出会话。这里缺的正是这个反向：内核对精华操作的入参里没有 msgId，只有
#: `{groupCode, msgSeq, msgRandom}`，而 `getMsgsIncludeSelf` 又要先知道群号才能查——对本进程
#: 自己发出的消息（不进消息缓存），这张表是唯一能补上群号的地方。
_sent_ids: "OrderedDict[int, tuple[str, str, str, int]]" = OrderedDict()


#: 需要先回查通知行、再回传内核的四个审批 API。
_GROUP_DECISIONS = frozenset({
    "accept_group_request", "reject_group_request",
    "accept_group_invitation", "reject_group_invitation",
})


def remember_sent(account: Any, kind: str, peer: Any, seq: Any, message_id: Any) -> None:
    """Record a send receipt's (seq, message ID) pair, if both are exact."""
    try:
        key = (str(account), str(kind), str(peer), int(seq))
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if not all(key[:3]) or key[3] <= 0 or mid <= 0:
        return
    _sent_seqs[key] = mid
    _sent_seqs.move_to_end(key)
    while len(_sent_seqs) > _SENT_SEQ_LIMIT:
        _sent_seqs.popitem(last=False)
    _sent_ids[mid] = key
    _sent_ids.move_to_end(mid)
    while len(_sent_ids) > _SENT_SEQ_LIMIT:
        _sent_ids.popitem(last=False)


def recall_sent(account: Any, kind: str, peer: Any, seq: Any) -> int | None:
    """The message ID this process sent under `seq`, if it still remembers it."""
    try:
        return _sent_seqs.get((str(account), str(kind), str(peer), int(seq)))
    except (TypeError, ValueError):
        return None


def recall_sent_peer(account: Any, message_id: Any) -> tuple[str, str, int] | None:
    """`(chat_type, peer, seq)` for a message this process sent, or None.

    The reverse of :func:`recall_sent`. Used where the caller only has the message ID -- the
    essence operations need the group code, and the kernel call has no field for a message ID.
    """
    try:
        got = _sent_ids.get(int(message_id))
    except (TypeError, ValueError):
        return None
    if got is None:
        return None
    owner, kind, peer, seq = got
    if str(account) and owner != str(account):
        return None
    return kind, peer, seq


async def run_milky(runtime: Any, pipelines: Any, api: str, body: dict[str, Any], echo: Any = None) -> dict[str, Any]:
    """Shared HTTP/WS/reverse entry; callers enforce authentication and bound account."""
    def failure(code: int, message: str) -> dict[str, Any]:
        reply = {"status": "failed", "retcode": code, "message": f"{api}: {message}", "data": None}
        if echo is not None:
            reply["echo"] = echo
        return reply
    if pipelines is None:
        return failure(-500, "no pipeline")
    try:
        adapter = pipelines.protocol("milky")
        local = getattr(adapter, "local_reply", None)
        answered = local(api, body) if callable(local) else None
        if answered is not None:
            return {**answered, **({"echo": echo} if echo is not None else {})}
    except Exception as exc:
        return failure(-500, str(exc) or type(exc).__name__)
    bridge = MilkyBridge(runtime)
    try:
        body = {**body, "account": bridge.account(body)}
        # A quoted message arrives as a sequence; the send path needs an ID. Done before `prepare`
        # so both paths see the same, already-resolved body.
        body = await bridge.resolve_reply_seqs(api, body)
        prepared = await bridge.prepare(api, body)
        name, params = prepared if prepared is not None else pipelines.decode_action("milky", api, body)
        params = {**params, "account": body["account"]}
    except BridgeError as exc:
        return failure(exc.code, str(exc))
    except Exception as exc:
        return failure(-400, str(exc) or type(exc).__name__)
    try:
        result = await runtime.invoke(name, params)
        try:
            result = await bridge.enrich(api, params, result)
        except Exception:
            # The formatter rejects missing receipt fields, without repeating the send.
            pass
        formatter = getattr(adapter, "format_api_reply", None)
        if callable(formatter):
            return formatter(api, result, echo=echo) if echo is not None else formatter(api, result)
        return pipelines.format_reply("milky", result, echo=echo)
    except Exception as exc:
        return failure(-500, str(exc) or type(exc).__name__)


class BridgeError(ValueError):
    def __init__(self, message: str, code: int = -400) -> None:
        super().__init__(message)
        self.code = code


def _positive(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise BridgeError(f"{field} must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise BridgeError(f"{field} must be a positive integer") from None
    if number <= 0 or str(number) != str(value):
        raise BridgeError(f"{field} must be a positive integer")
    return number



def _recent(store: Any, limit: int, account: str) -> list[Any]:
    """`store.recent(limit, account=...)`，对不认这个参数的实现退回旧调用再筛。

    旧签名只有 `limit`。测试替身和第三方实现可能还是旧的，**不能因为这个报错**——
    退回去虽然窗口会被别的账号挤占，但比"取最近消息"这一步直接崩掉好。
    """
    try:
        return store.recent(limit, account=account)
    except TypeError:
        return [m for m in store.recent(limit) if str(getattr(m, "account", "")) == account]


class MilkyBridge:
    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime

    async def group_decision(self, api: str, body: dict[str, Any], account: str) -> tuple[str, dict[str, Any]]:
        """群请求/邀请的同意与拒绝：按序列号回查真实通知行，再回传内核。

        为什么不能只按 Milky 的 `notification_type` 硬编码类型码：实机里同一个入群申请既有
        `type=7` 也有 `type=11`（见 `实测/20261202T153422`），后者的 `type` 给 7 会被客户端回
        `handle async message fail`。所以类型码一律取自通知行本身；查不到就明确失败，不猜。
        """
        seq = body.get("notification_seq")
        if seq in (None, ""):
            seq = body.get("invitation_seq")
        if seq in (None, ""):
            raise BridgeError("notification_seq is required")
        wanted = str(seq)
        filtered = bool(body.get("is_filtered"))
        reply = await self.runtime.invoke("get_group_notices",
                                          {"account": account, "count": 200, "doubt": filtered})
        data = reply.get("data") if isinstance(reply, dict) else None
        rows = (data or {}).get("notifies") or []
        row = next((item for item in rows
                    if str(item.get("flag") or item.get("seq") or "") == wanted), None)
        invite = (str(body.get("notification_type") or "") == "invited_join_request"
                  or api.endswith("invitation"))
        if row is None:
            # An invitation can arrive as an ark card whose msgseq is the kernel
            # sequence, while getSingleScreenNotifies (and even the 0x10C0
            # fallback on this build) does not list type 22. The card is still
            # actionable: operateSysNotify takes the seq and type directly.
            if invite and wanted.isdigit() and body.get("group_id") not in (None, ""):
                row = {"type": 1, "group_id": body["group_id"], "doubt": False}
            else:
                raise BridgeError(f"no pending group notification with seq {wanted}", -404)
        kind = int(row.get("type") or 0)
        # 11 = 成员退群、12 = 取消管理员：这些行只是通知，客户端不接受对它们的审批。
        # 只有 type 7（入群申请）和 type 22（邀请入群）可以审批。
        if kind not in (7, 22, 1):
            raise BridgeError(
                f"seq {wanted} is not a join request or invitation (kernel type {kind}); "
                "only type 7, 1 and 22 can be approved or refused", -400)
        params: dict[str, Any] = {
            "account": account,
            "flag": wanted,
            "approve": api.startswith("accept"),
            "type": kind,
        }
        if row.get("group_id") not in (None, ""):
            params["group_id"] = row["group_id"]
        # 桶标记必须与通知所在桶一致，否则客户端去另一个列表里找这条通知。
        params["doubt"] = bool(row.get("doubt", False)) if kind in (1, 22) else bool(row.get("doubt"))
        if not params["approve"] and body.get("reason"):
            params["reason"] = str(body["reason"])
        return "set_group_add_request", params

    def account(self, body: dict[str, Any]) -> str:
        active = getattr(self.runtime, "_active_accounts", None)
        accounts = set(map(str, active())) if callable(active) else set()
        if not accounts:
            accounts = {str(s.uin) for s in getattr(self.runtime, "_logins", {}).values()
                        if getattr(s, "logged_in", False) and str(s.uin) not in ("", "0")}
        requested = str(body.get("account") or "").strip()
        if requested:
            if requested not in accounts:
                raise BridgeError("selected account is not active", -409)
            return requested
        if len(accounts) == 1:
            return next(iter(accounts))
        profiles_for = getattr(self.runtime, "_network_profiles_for", None)
        if callable(profiles_for):
            owners = set()
            for profile in profiles_for(sorted(accounts)):
                if not profile.get("enabled") or profile.get("protocol") != "milky" or profile.get("kind") not in ("http", "ws_server"):
                    continue
                owner = str(profile.get("instance") or profile.get("account") or "")
                state = getattr(self.runtime, "_logins", {}).get(owner)
                owner = str(state.uin) if state is not None else owner
                if owner in accounts:
                    owners.add(owner)
            if len(owners) == 1:
                return owners.pop()
        raise BridgeError("Milky account is ambiguous or offline; select an active account", -409)

    def _stored(self, account: str) -> list[Any]:
        found = {}
        stores = [getattr(self.runtime, name, None) for name in ("store", "cache_store")]
        hub = getattr(self.runtime, "instances", None)
        if hub is not None:
            for name in hub.names():
                instance = hub.get(name)
                if instance is not None and str(instance.account) == account:
                    stores.append(instance.store)
        visited = set()
        for store in stores:
            if store is not None and id(store) not in visited:
                visited.add(id(store))
                # 按账号取窗口，而不是"取最新 2000 条再筛"：两个号共用一个库时，忙的那个会把窗口
                # 占满（实测 1921 / 79），安静的号于是几乎什么都查不到，按 seq 定位一律落到历史回退。
                for m in _recent(store, 2000, account):
                    if str(getattr(m, "account", "")) == account:
                        found[(m.message_id, m.chat_type, m.chat_id, m.seq)] = m
        return list(found.values())

    def _persisted_forward_contexts(self, account: str, forward_id: str) -> list[dict[str, Any]]:
        stores = [getattr(self.runtime, name, None) for name in ("store", "cache_store")]
        hub = getattr(self.runtime, "instances", None)
        if hub is not None:
            for name in hub.names():
                instance = hub.get(name)
                if instance is not None and str(instance.account) == account:
                    stores.append(instance.store)
        rows: dict[tuple[str, int], dict[str, Any]] = {}
        visited = set()
        for store in stores:
            if store is None or id(store) in visited:
                continue
            visited.add(id(store))
            lookup = getattr(store, "forward_contexts", None)
            if not callable(lookup):
                continue
            try:
                found = lookup(str(forward_id), account=account)
            except Exception:  # noqa: BLE001 - one store must not hide another
                continue
            for row in found or []:
                if not isinstance(row, dict):
                    continue
                try:
                    key = (str(row.get("chat_type")), int(row.get("chat_id")))
                except (TypeError, ValueError):
                    continue
                old = rows.get(key)
                if old is None or int(row.get("seen_at") or 0) >= int(old.get("seen_at") or 0):
                    rows[key] = row
        return sorted(rows.values(), key=lambda row: int(row.get("seen_at") or 0), reverse=True)

    @staticmethod
    def _preferred(candidates: list[Any]) -> Any:
        """Pick the row that is actually the message, when several share one sequence.

        Measured cause: QQ delivers some notices (native element type 8 -- a gray tip) as their own
        `message.group` event that **reuses the original message's seq**. It arrives with no sender
        and a single `unknown` element, so the store ends up with two rows for one sequence:
        1.6-2.7% of cached messages are affected, and every seq-based lookup then reported
        "ambiguous" even though only one of the two is a real message.

        Preference, in order: a known sender, then more elements, then **earlier**. Earlier rather
        than newer because the copy that is not the message is always a later artifact (a gray tip
        27 s after the original; a re-stored row with a synthetic id). Only a tie at the top stays
        ambiguous -- an incomplete answer is better than recalling the wrong message.
        """
        def rank(message: Any) -> tuple[int, int, int]:
            if isinstance(message, dict):
                sender_block = message.get("sender") if isinstance(message.get("sender"), dict) else {}
                sender = str(message.get("sender_uin") or sender_block.get("user_id") or "")
                elements = message.get("elements") or message.get("message") or []
                when = message.get("time") or 0
            else:
                sender = str(getattr(message, "sender_uin", "") or "")
                elements = getattr(message, "elements", []) or []
                when = getattr(message, "time", 0) or 0
            has_sender = 1 if sender not in ("", "0", "None") else 0
            # 负的时间：越早越大。真实消息先到，灰条/重存的行后到。
            return (has_sender, len(elements), -int(when or 0))

        if not candidates:
            return None
        best = max(candidates, key=rank)
        top = [c for c in candidates if rank(c) == rank(best)]
        return best if len(top) == 1 else None

    @staticmethod
    def _scope(api: str, body: dict[str, Any]) -> tuple[str, int]:
        if api in ("recall_group_message", "set_group_essence_message"):
            return "group", _positive(body.get("group_id"), "group_id")
        if api == "recall_private_message":
            return "private", _positive(body.get("user_id"), "user_id")
        scene = body.get("message_scene")
        if scene not in ("friend", "group"):
            raise BridgeError("message_scene must be friend or group; temp is unsupported")
        return ("private" if scene == "friend" else "group"), _positive(body.get("peer_id"), "peer_id")

    async def _resolve(self, account: str, kind: str, peer: int, seq: int) -> tuple[int, Any]:
        # A message this process sent: the receipt already told us both values, so there is
        # nothing to look up. This is the only path that works when the profile does not report
        # self messages, because then the message never enters the store.
        sent = recall_sent(account, kind, peer, seq)
        if sent is not None:
            primary = getattr(self.runtime, "store", None)
            cached = primary.get(sent) if primary is not None else None
            if cached is not None and (str(cached.account) != account or cached.chat_type != kind
                                       or cached.chat_id != peer or cached.seq != seq):
                raise BridgeError("message ID cache belongs to a different conversation/account", -409)
            return sent, cached
        matches = [m for m in await asyncio.to_thread(self._stored, account)
                   if m.chat_type == kind and m.chat_id == peer and m.seq == seq]
        if len(matches) > 1:
            # 同一 seq 有两条很常见：QQ 会把灰条（原生元素类型 8）作为独立事件再发一次，复用它那条
            # 消息的 seq，于是库里多出一条"无发送者、单 unknown 元素"的记录。只认"像消息的那条"，
            # 顶尖并列时才仍然拒绝。
            chosen = self._preferred(matches)
            if chosen is None:
                raise BridgeError("ambiguous message sequence", -409)
            matches = [chosen]
        if matches:
            match = matches[0]
            primary = getattr(self.runtime, "store", None)
            cached = primary.get(match.message_id) if primary is not None else None
            if cached is not None and (str(cached.account) != account or cached.chat_type != kind or cached.chat_id != peer or cached.seq != seq):
                raise BridgeError("message ID cache belongs to a different conversation/account", -409)
            return match.message_id, match
        key = "group_id" if kind == "group" else "user_id"
        try:
            result = await self.runtime.invoke(
                "get_group_msg_history" if kind == "group" else "get_friend_msg_history",
                {"account": account, key: peer, "message_seq": seq, "count": 20})
        except Exception as exc:  # noqa: BLE001 - a failed lookup is a refusal, not a crash
            # 让传输层异常也变成明确的拒绝：调用方要的是"这条序号定位不到"，
            # 不是一个从 bridge 里漏出去的 AttributeError/TransportError。
            raise BridgeError(f"message history lookup failed: {exc}", -404) from exc
        if not isinstance(result, dict):
            raise BridgeError("message history lookup returned no result", -404)
        if result.get("status") == "failed":
            raise BridgeError("message history lookup failed: " + str(result.get("message") or result.get("wording") or "unavailable"), -404)
        rows = (result.get("data") or {}).get("messages", [])
        matches = [r for r in rows if isinstance(r, dict)
                   and str(r.get("message_seq")) == str(seq)
                   and str(r.get(key)) == str(peer)
                   and r.get("message_type") == kind
                   and str(r.get("account", account)) == account]
        if len(matches) != 1:
            # 历史里也可能出现同 seq 的两条（同一个灰条问题），同样只认"像消息的那条"。
            chosen = self._preferred(matches) if len(matches) > 1 else None
            if chosen is None:
                raise BridgeError("message sequence not found unambiguously", -404)
            matches = [chosen]
        mid = _positive(matches[0].get("message_id"), "resolved message_id")
        store = getattr(self.runtime, "store", None)
        cached = store.get(mid) if store is not None else None
        if cached is not None and (str(cached.account) != account or cached.chat_type != kind or cached.chat_id != peer or cached.seq != seq):
            raise BridgeError("message ID cache belongs to a different conversation/account", -409)
        return mid, cached

    async def resolve_reply_seqs(self, api: str, body: dict[str, Any]) -> dict[str, Any]:
        """Rewrite Milky `reply` segments to carry the message ID the send path needs.

        The spec addresses a quoted message by `message_seq`, and the internal send path addresses
        it by message ID. Both are integers, which is exactly the trap: passing the sequence through
        as an ID produced "reply message_id must be an exact positive decimal string" for a message
        that existed, and sending it unchanged would in the worst case quote a *different* message.

        Resolved through the same lookup `recall_group_message` uses, so a sequence that cannot be
        pinned down fails closed instead of quoting something arbitrary.
        """
        message = body.get("message")
        if not isinstance(message, list) or not message:
            return body
        if api == "send_group_message":
            kind, field = "group", "group_id"
        elif api == "send_private_message":
            kind, field = "private", "user_id"
        else:
            return body

        rebuilt: list[Any] = []
        changed = False
        for segment in message:
            if not isinstance(segment, dict) or str(segment.get("type") or "") != "reply":
                rebuilt.append(segment)
                continue
            data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
            seq = data.get("message_seq")
            if seq in (None, ""):
                rebuilt.append(segment)
                continue
            try:
                peer = _positive(body.get(field), field)
                mid, _ = await self._resolve(body["account"], kind, peer,
                                             _positive(seq, "message_seq"))
            except BridgeError:
                raise
            except Exception as exc:  # noqa: BLE001 - surface lookup failures as a refusal
                raise BridgeError(f"reply message_seq could not be resolved: {exc}", -404) from exc
            rebuilt.append({**segment, "data": {"id": str(mid)}})
            changed = True
        if not changed:
            return body
        return {**body, "message": rebuilt}

    async def prepare(self, api: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        account = body["account"]
        if api in _GROUP_DECISIONS:
            return await self.group_decision(api, body, account)
        if api == "get_forwarded_messages":
            fid = str(body.get("forward_id") or "").strip()
            if not fid:
                raise BridgeError("forward_id is required")
            cached = await asyncio.to_thread(self._stored, account)
            contexts = set()
            roots: dict[tuple[str, int], Any] = {}
            for m in cached:
                for element in m.elements:
                    data = element.data
                    if element.type == "forward" and fid in {str(data.get(k) or "") for k in ("id", "res_id", "forward_id")}:
                        contexts.add((m.chat_type, m.chat_id))
                        roots[(m.chat_type, m.chat_id)] = m.message_id
            if not contexts and fid.isdigit():
                # 本客户端收到的转发元素 `res_id` 是空的（实测 `{"res_id": "", "summary": …}`），
                # 所以规范里的 forward_id 在我们这边只能是"这条转发消息自己的 id"。按消息 id 再找
                # 一次——底层动作 `get_forward_msg` 认这个用法，但要带上会话上下文。
                # 仍然找不到就照旧明确拒绝，不猜一个转发。
                for m in cached:
                    if str(getattr(m, "message_id", "")) == fid and any(
                            element.type == "forward" for element in m.elements):
                        contexts.add((m.chat_type, m.chat_id))
                        roots[(m.chat_type, m.chat_id)] = m.message_id
                        break
            if len(contexts) != 1:
                persisted = await asyncio.to_thread(
                    self._persisted_forward_contexts, account, fid)
                if persisted:
                    row = persisted[0]
                    contexts = {(str(row.get("chat_type")), row.get("chat_id"))}
                    roots = {(str(row.get("chat_type")), row.get("chat_id")): row.get("message_id")}
                else:
                    # No cached or persisted conversation. The LongMsg service
                    # can read the resource directly from its id, but that path
                    # is still experimental on this client.
                    return "get_forward_msg", {"account": account, "id": fid}
            kind, peer = contexts.pop()
            params = {"account": account, "id": fid, "chat_type": kind, "chat_id": peer}
            root = roots.get((kind, peer))
            if root not in (None, ""):
                params["root_msg_id"] = str(root)
            return "get_forward_msg", params
        if api == "send_group_message_reaction":
            # The spec names the message by `message_seq`; the emoji action wants `message_id`.
            #
            # Without this the call failed with "missing required parameter 'message_id'" on every
            # reaction -- the sequence was simply dropped on the way through.
            kind, peer = "group", _positive(body.get("group_id"), "group_id")
            seq = _positive(body.get("message_seq"), "message_seq")
            mid, _ = await self._resolve(account, kind, peer, seq)
            params = {
                "account": account,
                "message_id": mid,
                "emoji_id": body.get("reaction"),
                "group_id": peer,
                "message_seq": seq,
                "set": body.get("is_add", True),
            }
            return "set_msg_emoji_like", params
        if api not in {"recall_private_message", "recall_group_message", "get_message", "set_group_essence_message", "mark_message_as_read"}:
            return None
        kind, peer = self._scope(api, body)
        seq = _positive(body.get("message_seq"), "message_seq")
        mid, stored = await self._resolve(account, kind, peer, seq)
        params = {"account": account, "message_id": mid}
        if api == "get_message":
            # `get_msg` first checks its caches. Keep the sequence/chat so it can
            # read the anchored history row even when the native `messageRefs`
            # index (process-local) no longer has this message.
            params.update({
                "message_seq": str(seq),
                "group_id" if kind == "group" else "user_id": peer,
            })
        if api == "mark_message_as_read":
            # The native read receipt is per-conversation; include the scope so it can work even
            # when this process no longer has a messageRefs entry for the message.
            params["group_id" if kind == "group" else "user_id"] = peer
            params["message_seq"] = str(seq)
            # C2C read receipts need the anchored message's timestamp.
            if stored is not None and getattr(stored, "time", None):
                params["time"] = int(getattr(stored, "time"))
        if api == "set_group_essence_message":
            native = getattr(stored, "native", {}) or {}
            raw = getattr(stored, "raw", {}) or {}
            random = next((d[k] for d in (native, raw) for k in ("msgRandom", "msg_random", "random") if k in d), None)
            if random is None:
                raise BridgeError("essence requires the real msg_random; not present in message cache", -404)
            params.update(group_id=peer, msg_seq=seq, msg_random=random)
            enabled = body.get("is_set", True)
            if not isinstance(enabled, bool):
                raise BridgeError("is_set must be a boolean")
            return ("set_essence_msg" if enabled else "delete_essence_msg"), params
        return ({"get_message": "get_msg", "mark_message_as_read": "mark_msg_as_read"}.get(api, "delete_msg"), params)

    def friend_requests(self, result: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        """内部列表 -> Milky `FriendRequest[]`。

        内部行按 OneBot 的 `flag`/`user_id_uid` 组织，Milky 要 `initiator_uid`、
        `initiator_id`、`state` 等字段。列表动作已经解析过 uid -> uin（解析不到时
        `user_id` 为 0），这里只做形状映射；`target_user_uid` 从运行时的 uid 表反查，
        查不到就留空，不猜。
        """
        if result.get("status") == "failed":
            return result
        data = result.get("data")
        rows = data.get("requests") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return result
        account = str(params.get("account") or "")
        filtered = bool(params.get("is_filtered"))
        self_uid = ""
        table = getattr(self.runtime, "_uid_to_uin", None)
        if isinstance(table, dict):
            self_uid = next((str(uid) for uid, uin in table.items() if str(uin) == account), "")
        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            decided = bool(row.get("decided"))
            agreed = bool(row.get("agreed"))
            state = "accepted" if decided and agreed else ("rejected" if decided else "pending")
            try:
                created = int(row.get("req_time") or 0)
            except (TypeError, ValueError):
                created = 0
            try:
                initiator = int(row.get("user_id") or 0)
            except (TypeError, ValueError):
                initiator = 0
            out.append({
                "time": created,
                "initiator_id": initiator,
                "initiator_uid": str(row.get("user_id_uid") or ""),
                "target_user_id": int(account) if account.isdigit() else 0,
                "target_user_uid": self_uid,
                "state": state,
                "comment": str(row.get("message") or ""),
                "via": str(row.get("source") or ""),
                "is_filtered": bool(row.get("doubt")) or filtered,
            })
        try:
            limit = int(params.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        return {**result, "data": {"requests": out[:max(1, min(200, limit))]}}

    def group_notifications(self, result: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        """Internal pending group notifications -> Milky `GroupNotification[]`.

        The kernel stores several `GroupNotifyMsgType` values; the bridge maps
        them to the spec union (`join_request`, `invited_join_request`,
        `admin_change`, `kick`, `quit`) instead of dropping everything except
        join requests. Missing optional operator IDs are omitted, not written
        as zero.
        """
        if result.get("status") == "failed":
            return result
        data = result.get("data")
        rows = data.get("notifies") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return result
        table = getattr(self.runtime, "_uid_to_uin", None)
        uin_of = (lambda uid: str(table.get(uid) or "")) if isinstance(table, dict) else (lambda uid: "")
        states = {1: "pending", 2: "accepted", 3: "rejected", 4: "ignored"}

        def _int(value: Any, default: int = 0) -> int:
            try:
                return int(str(value or "0"))
            except (TypeError, ValueError):
                return default

        def _uid_to_uin(value: Any) -> int:
            try:
                return int(uin_of(str(value or "")) or 0)
            except (TypeError, ValueError):
                return 0

        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            kind = _int(row.get("type"))
            seq = _int(row.get("flag") or row.get("seq"))
            group = _int(row.get("group_id"))
            status = _int(row.get("status"))
            target = _int(row.get("user_id")) or _uid_to_uin(row.get("user_id_uid"))
            operator = _int(row.get("inviter_id")) or _uid_to_uin(row.get("inviter_uid"))

            item: dict[str, Any] | None = None
            if kind == 7:
                item = {
                    "type": "join_request",
                    "group_id": group,
                    "notification_seq": seq,
                    "is_filtered": bool(row.get("doubt")),
                    "initiator_id": target,
                    "state": states.get(status, "pending"),
                    "comment": str(row.get("comment") or ""),
                }
                if operator:
                    item["operator_id"] = operator
            elif kind in (1, 5):
                # INVITED_BY_MEMBER / INVITED_NEED_ADMINI_STRATOR_PASS.
                item = {
                    "type": "invited_join_request",
                    "group_id": group,
                    "notification_seq": seq,
                    "initiator_id": operator,
                    "target_user_id": target,
                    "state": states.get(status, "pending"),
                }
                if operator:
                    item["operator_id"] = operator
            elif kind in (8, 12, 13):
                # SET_ADMIN / CANCEL_ADMIN_NOTIFY_CANCELED / CANCEL_ADMIN_NOTIFY_ADMIN.
                item = {
                    "type": "admin_change",
                    "group_id": group,
                    "notification_seq": seq,
                    "target_user_id": target,
                    "is_set": kind == 8,
                    "operator_id": operator,
                }
            elif kind in (9, 10):
                # KICK_MEMBER_NOTIFY_ADMIN / KICK_MEMBER_NOTIFY_KICKED.
                item = {
                    "type": "kick",
                    "group_id": group,
                    "notification_seq": seq,
                    "target_user_id": target,
                    "operator_id": operator,
                }
            elif kind == 11:
                # MEMBER_LEAVE_NOTIFY_ADMIN.
                item = {
                    "type": "quit",
                    "group_id": group,
                    "notification_seq": seq,
                    "target_user_id": target,
                }
            if item is None:
                continue
            # Extra upstream facts are retained for diagnosis; they are not part of
            # GroupNotification and clients ignore unknown fields.
            item.update({
                "status": status,
                "nt_type": kind,
                "group_name": str(row.get("group_name") or ""),
                "initiator_uid": str(row.get("user_id_uid") or ""),
                "nickname": str(row.get("nickname") or ""),
                "inviter_uid": str(row.get("inviter_uid") or ""),
                "action_time": row.get("action_time", ""),
            })
            out.append(item)
        out.sort(key=lambda item: item["notification_seq"], reverse=True)
        start = params.get("start_notification_seq")
        if start not in (None, ""):
            try:
                cursor = int(start)
            except (TypeError, ValueError):
                cursor = 0
            out = [item for item in out if item["notification_seq"] < cursor]
        try:
            limit = int(params.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(200, limit))
        page = out[:limit]
        return {**result, "data": {
            "notifications": page,
            # 没有续页时给 null，而不是让调用方拿最后一条的序号去再问一次。
            "next_notification_seq": page[-1]["notification_seq"] if len(out) > limit else None,
        }}

    async def enrich(self, api: str, params: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        if api == "get_friend_requests":
            return self.friend_requests(result, params)
        if api == "get_group_notifications":
            return self.group_notifications(result, params)
        if api == "get_forwarded_messages":
            # 底层 `get_forward_msg` 回的是 OneBot 形状 `{message: [{type:'node', data:{…}}]}`，
            # Milky 的规范是 `{messages: [{message_seq, sender_name, avatar_url, time, segments}]}`。
            # 形状差异在这一层消掉：`data` 里的字段就是规范要的那些（载荷已补 message_seq/avatar_url）。
            data = result.get("data")
            nodes = data.get("message") if isinstance(data, dict) else None
            if result.get("status") == "failed" or not isinstance(nodes, list):
                return result
            messages = []
            for node in nodes:
                inner = node.get("data") if isinstance(node, dict) and isinstance(node.get("data"), dict) else node
                if isinstance(inner, dict):
                    messages.append(inner)
            patched = dict(result)
            patched["data"] = {"messages": messages}
            return patched
        if api == "get_custom_face_url_list":
            # 规范要 `{urls: string[]}`，底层 `fetch_custom_face` 给的是 `{count, faces}`。
            # 收藏表情项自带 `url`（`https://p.qpic.cn/qq_expression/…`，实机可用），所以这层
            # 只做投影；只收真正的 http(s) 地址——`emoPath` 是本机路径，不是 URL，宁可少给
            # 也不把本地盘符当链接发出去。
            data = result.get("data")
            faces = data.get("faces") if isinstance(data, dict) else None
            if result.get("status") == "failed" or not isinstance(faces, list):
                return result
            urls = []
            for face in faces:
                if not isinstance(face, dict):
                    continue
                url = str(face.get("url") or "")
                if url.startswith(("http://", "https://")) and url not in urls:
                    urls.append(url)
            patched = dict(result)
            patched["data"] = {"urls": urls}
            return patched
        if api not in ("send_private_message", "send_group_message") or result.get("status") == "failed":
            return result
        data = result.get("data")
        if not isinstance(data, dict):
            return result
        kind = "group" if api == "send_group_message" else "private"
        peer = params.get("group_id" if kind == "group" else "user_id")
        # Remember the receipt before anything can return early: it is what makes recall of one's
        # own message work at all (see `remember_sent`).
        remember_sent(params.get("account"), kind, peer, data.get("message_seq"), data.get("message_id"))
        if data.get("message_seq") and data.get("time"):
            return result
        mid = data.get("message_id")
        if not mid:
            return result
        store = getattr(self.runtime, "store", None)
        cached = store.get(int(mid)) if store is not None else None
        if cached is not None and (str(cached.account) != params["account"] or cached.chat_type != kind or str(cached.chat_id) != str(peer)):
            return result
        reply = await self.runtime.invoke("get_msg", {"account": params["account"], "message_id": mid})
        record = reply.get("data") or {}
        key = "group_id" if kind == "group" else "user_id"
        if reply.get("status") != "failed" and record.get("message_type") == kind and str(record.get(key)) == str(peer) and str(record.get("message_id")) == str(mid):
            if record.get("message_seq") and record.get("time"):
                remember_sent(params.get("account"), kind, peer, record["message_seq"], mid)
                return {**result, "data": {**data, "message_seq": record["message_seq"], "time": record["time"]}}
        return result
