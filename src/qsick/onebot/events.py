"""Payload event -> OneBot v11 event JSON.

Suppression policy lives here: noise (typing/input status) is logged at TRACE and
never forwarded unless ``forward_noise`` is on, so clients do not wake up for
something a human never sees.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from .. import log as logmod
from ..config import RuntimeConfig
from ..protocol import elements as E
from ..protocol.media import MediaResolver
from ..protocol.message import Message
from ..storage import MessageStore
from ..transport.base import PacketEvent

log = logmod.get_logger("OneBot.Events")
noise_log = logmod.get_logger("Noise")

NOISE_CMDS = {"noise.typing", "noise.input_status", "noise.typing_state"}


class EventMapper:
    def __init__(
        self,
        config: RuntimeConfig,
        store: MessageStore,
        media: MediaResolver,
        *,
        self_id: int,
    ) -> None:
        self.config = config
        self.store = store
        self.media = media
        self.self_id = self_id
        # Set by the runtime so heartbeat/lifecycle reflect the real login state
        # instead of always reporting a healthy connection.
        self.login: Any = None
        #: Called with a uin, returns that account's status (`Runtime.account_status`).
        #: Set by the runtime; `login` above answers for the runtime as a whole and is only the
        #: fallback when this is absent.
        self.account_status: Any = None
        #: 成员事实缓存：`(account|group|uin) -> {nickname, card, role, sex, age, level, title}`。
        #:
        #: OneBot 的 `sender` 除 user_id 外还有昵称/名片/角色和 sex/age/level/title，而消息
        #: 事件本身不一定带齐（ExtraInfo 缺失时尤其如此）。它们只出现在群成员列表/成员详情里，
        #: 所以由运行时的成员缓存提供：查得到就补上，查不到就不编一个默认值出来。
        #: 设置者：`Runtime`（见 `note_members`）。
        self.member_facts: Any = None
        #: uid → uin。设置者：`Runtime`（`_resolve_uid`）。
        #:
        #: 输入状态这类事件在内核回调里只给 **uid**（实抓：`onInputStatusPush` 的 `fromUin` 是
        #: `u_...`），载荷侧的 uid→uin 表是按会话逐步学到的、经常还不够；运行时那张表见过每一条
        #: 消息，更全。所以解析放在这一侧：查得到就给号码，查不到就**丢弃**这条事件——发一条
        #: `user_id: 0` 的"有人在输入"没有任何用处。
        self.uid_to_uin: Any = None

    async def map(self, event: PacketEvent) -> list[dict[str, Any]]:
        cmd = event.cmd
        if cmd in NOISE_CMDS:
            return self._noise(event)
        if cmd == "login":
            return [self._lifecycle("enable")]
        if cmd in ("heartbeat", "runtime.heartbeat"):
            return [self._heartbeat()]
        if cmd in ("message.group", "message.private", "message.sent"):
            return [await self.message(Message.from_payload(event.json()), sent=cmd == "message.sent")]
        if cmd.startswith("notice."):
            built = await self._notice(cmd, event.json())
            return [] if built is None else [built]
        if cmd in ("trace.call", "trace.send", "trace.recv"):
            payload = event.json()
            log.trace(
                "payload capture",
                kind=payload.get("kind", "?"),
                body_len=len(str(payload.get("body_hex", ""))) // 2,
            )
            return []
        if cmd.startswith("request."):
            return [self._request(cmd, event.json())]
        log.debug("unmapped payload event", cmd=cmd)
        return []

    # ------------------------------------------------------------------ noise

    def _noise(self, event: PacketEvent) -> list[dict[str, Any]]:
        payload = event.json()
        # Always TRACE: searching for "typing" should be possible, but it must
        # never be an INFO line or a client event by default.
        noise_log.trace(
            "input activity",
            chat=payload.get("chat"),
            user_id=payload.get("user_id"),
            cmd=event.cmd,
        )
        if not self.config.forward_noise:
            return []
        resolved = dict(payload)
        if event.cmd == "noise.input_status":
            uid = str(resolved.get("user_uid") or "")
            uin = int(resolved.get("user_id") or 0) or 0
            if not uin and uid and self.uid_to_uin is not None:
                try:
                    uin = int(self.uid_to_uin(uid) or 0)
                except (TypeError, ValueError):
                    uin = 0
            # 解析不出来就不发：一条不知道谁在输入的事件没有用。
            if not uin:
                return []
            resolved["user_id"] = uin
        return [
            {
                "post_type": "notice",
                "notice_type": "notify",
                "sub_type": "input_status",
                "time": int(time.time()),
                "self_id": self.self_id,
                **resolved,
            }
        ]

    # ---------------------------------------------------------------- message

    async def message(self, message: Message, *, sent: bool = False) -> dict[str, Any]:
        if not message.account:
            message.account = str(self.self_id)
        scope = "group" if message.is_group else "private"
        # The message's own account, because a media URL is only valid for the account that received it.
        # `peer` matters for voice, and `message_id` for video: `getVideoPlayUrlV2` takes both the
        # conversation and the message that owns the element.
        await E.resolve_media(message.elements,
                              lambda el: self.media.url_for(el, scope=scope,
                                                            account=str(message.account),
                                                            peer=message.chat_id,
                                                            message_id=message.message_id))
        # 写库挪到线程池：store.put 是同步 SQLite 事务，直接在事件循环里跑会
        # 阻塞随后要处理的每一条消息与动作（发送和接收都会排队等它提交）。
        await asyncio.to_thread(self.store.put, message)

        out: dict[str, Any] = {
            "post_type": "message_sent" if sent else "message",
            "message_type": message.chat_type,
            "sub_type": "normal" if message.is_group else "friend",
            # `message_id` is a number only while a number can hold it exactly.
            #
            # QQ message ids are 64-bit and routinely exceed 2^53, where JavaScript numbers stop being exact.
            # A consumer that received 771069947330992833 as a number quoted back 7710699473099050000, an id
            # that does not exist -- and the reply was rejected. Strings round-trip exactly in every language;
            # numbers only do while they fit. Below the boundary the number is kept, so consumers that insist on
            # a numeric id for ordinary messages still get one.
            "message_id": (message.message_id if message.message_id <= 9007199254740991
                           else str(message.message_id)),
            "message_id_str": str(message.message_id),
            "real_id": str(message.message_id),
            # `message_seq` 是本仓库的**真实序列号**，不是 message_id：内部的 `set_msg_emoji_like`、
            # `get_msg`、缓存重建都按它定位消息（见 runtime.py 里 `Message.from_payload({"seq":
            # event["message_seq"]})`）。参考实现把 `message_seq` 直接写成 message_id，
            # 而真实序列号放在 `real_seq`——两边对同一个字段的用法不同，所以这里补上 `real_seq`
            # 让按参考实现 schema 读的客户端也能拿到序列号，同时不动 `message_seq` 的语义。
            "message_seq": message.seq,
            "real_seq": str(message.seq) if message.seq else "",
            "user_id": message.sender_uin,
            "time": message.time,
            "self_id": self.self_id,
            "message": [E.to_onebot(element) for element in message.elements],
            "raw_message": E.to_cq_string(message.elements),
            # `message_format` is required in practice: clients expect `'array' | 'string'`. It tells the
            # consumer whether `message` is a list of segments or a CQ string. Omitting it left clients to
            # guess; this payload always carries segments.
            "message_format": "array",
            # The reference implementation reports 14 (see its `initializeMessage`). QQ NT has no font concept, so the value only
            # matters to consumers that echo it back -- matching keeps their logs free of a spurious
            # difference.
            "font": 14,
            "sender": {
                "user_id": message.sender_uin,
                "nickname": message.sender_name,
                "card": message.card,
                "role": message.role,
            },
        }
        if message.is_group:
            out["group_id"] = message.chat_id
            # 参考实现从 `msg.peerName` 填它；载荷现在也把同一个名字带进来了（`chat.name`），
            # 以前不带，客户端只能再查一次。取不到就不写——不编一个群名出来。
            if message.chat_name:
                out["group_name"] = message.chat_name
            out["anonymous"] = None
            # sender 的 sex/age/level/title 不在消息里，只能来自成员缓存；有就补，没有就不写。
            facts = None
            if self.member_facts is not None:
                try:
                    facts = self.member_facts(message.account, message.chat_id, message.sender_uin)
                except Exception:  # noqa: BLE001 - 缓存读不出来不该挡住整条事件
                    facts = None
            if facts:
                for key in ("sex", "age", "level", "title"):
                    value = facts.get(key)
                    if value not in (None, "", 0):
                        out["sender"][key] = value
                sender = out["sender"]
                # Message.from_payload uses the card as nickname when the native
                # nickname is empty.  If the member cache knows the actual
                # nickname, replace that fallback; never replace an explicit
                # nickname.
                cached_nickname = str(facts.get("nickname") or "")
                if cached_nickname and (
                    not sender.get("nickname")
                    or sender.get("nickname") == sender.get("card")
                ):
                    sender["nickname"] = cached_nickname
                cached_card = str(facts.get("card") or "")
                if cached_card and not sender.get("card"):
                    sender["card"] = cached_card
                cached_role = str(facts.get("role") or "").lower()
                if cached_role and str(sender.get("role") or "").lower() in (
                    "",
                    "member",
                ):
                    sender["role"] = cached_role
        else:
            out["target_id"] = message.chat_id
        return out

    # ---------------------------------------------------------------- notices

    #: notice_type that exist only as this program's internal vocabulary.
    #:
    #: OneBot v11 has no notice for a whole-group mute or for a disband: the reference implementation reports a disband as
    #: `group_decrease` with `sub_type=disband`, and says nothing at all about a whole-group mute. The
    #: internal event bus still carries both under these names because **Milky does** have
    #: `group_whole_mute` and `group_disband` events, and dropping them here would lose information
    #: that one of the two protocols can express.
    #:
    #: So they are filtered on the way *out* to a OneBot client rather than never produced. A client
    #: that received them would have to ignore an unknown `notice_type` anyway -- the same event would
    #: be arriving only to be discarded, which is worse than not sending it.
    NOT_ONEBOT_NOTICES = frozenset({"group_whole_ban"})

    async def _notice(self, cmd: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        notice_type = cmd.split(".", 1)[1] if "." in cmd else "unknown"
        if notice_type in self.NOT_ONEBOT_NOTICES:
            return None
        if notice_type in ("essence", "group_msg_emoji_like"):
            await self._enrich_seq_notice(payload, notice_type)
        out: dict[str, Any] = {
            "post_type": "notice",
            "notice_type": notice_type,
            "time": int(time.time()),
            "self_id": self.self_id,
        }
        out.update(payload)
        return out

    async def _enrich_seq_notice(self, payload: dict[str, Any], notice_type: str) -> None:
        """Resolve the message id a reaction/essence tip only carries by seq.

        QQ's group reaction and essence gray tips name the target message by
        ``msgSeq``; the reference implementation enriches them from its message cache, and the
        the other reference implementation adapter expects ``message_id`` (and, for essence,
        ``sender_id``). QSICK has the same cache, so resolve it here instead
        of emitting the otherwise-unavoidable sentinel 0.
        """
        group_id = payload.get("group_id")
        seq = payload.get("message_seq", payload.get("seq"))
        try:
            group_number = int(group_id)
            sequence = int(seq)
        except (TypeError, ValueError):
            return
        if group_number <= 0 or sequence <= 0:
            return
        finder = getattr(self.store, "find_seq", None)
        if not callable(finder):
            return
        try:
            message = await asyncio.to_thread(finder, "group", group_number, sequence)
        except Exception:  # noqa: BLE001 - notice enrichment is best effort
            return
        if message is None:
            return
        message_id = int(getattr(message, "message_id", 0) or 0)
        if message_id > 0:
            payload["message_id"] = message_id if message_id <= 9007199254740991 else str(message_id)
        payload["message_seq"] = str(sequence)
        if notice_type == "essence":
            sender = int(getattr(message, "sender_uin", 0) or 0)
            if sender > 0:
                payload["sender_id"] = sender

    def _request(self, cmd: str, payload: dict[str, Any]) -> dict[str, Any]:
        request_type = cmd.split(".", 1)[1] if "." in cmd else "unknown"
        out: dict[str, Any] = {
            "post_type": "request",
            "request_type": request_type,
            "time": int(time.time()),
            "self_id": self.self_id,
        }
        out.update(payload)
        return out

    # ------------------------------------------------------------------- meta

    def _lifecycle(self, sub_type: str) -> dict[str, Any]:
        return {
            "post_type": "meta_event",
            "meta_event_type": "lifecycle",
            "sub_type": sub_type,
            "time": int(time.time()),
            "self_id": self.self_id,
        }

    def _heartbeat(self) -> dict[str, Any]:
        # 与 `get_status` 同一个口径：按这条事件自己的账号问状态，而不是"运行时至少有一个号
        # 在线"。两处曾经各算一套，结果是同一个号在动作里说离线、在心跳里说在线。
        status = None
        resolver = getattr(self, "account_status", None)
        if callable(resolver):
            try:
                status = resolver(self.self_id)
            except Exception as exc:  # noqa: BLE001 - a heartbeat must still be sent
                log.debug("heartbeat could not resolve the account status", error=str(exc))
                status = None
        if not isinstance(status, dict):
            # 没有按账号的状态来源时退回整体登录态：宁可粗一点，也不要漏发心跳。
            online = bool(getattr(self, "login", None) and self.login.logged_in)
            status = {"online": online, "good": online}
        return {
            "post_type": "meta_event",
            "meta_event_type": "heartbeat",
            "time": int(time.time()),
            "self_id": self.self_id,
            "status": {
                "online": bool(status.get("online")),
                "good": bool(status.get("good")),
            },
            "interval": 15000,
        }
