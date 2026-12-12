"""Gitignore: fetch the quoted message and render it in a chosen protocol shape.

The command is ``取``.  An optional, immediately attached protocol suffix selects
the output shape::

    取                    # OneBot v11
    取onebotv11 / 取obv11 / 取ob / 取onebot
    取milky

Only the text/elements of the command are parsed, so an incoming ``reply``
element before the text does not break command matching.  The replied-to message
is obtained from the message's ``reply`` data (including the native
``replyElement.sourceMsgIdInRecords`` fallback) or from ``get_msg`` when only an
id/sequence is available.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

DEFAULTS: dict[str, Any] = {
    # QQ numbers allowed to use the command.  Empty means "no restriction".
    "whitelist": [],
}

COMMAND = "取"
PROTOCOL_ALIASES = {
    "onebotv11": "onebotv11",
    "obv11": "onebotv11",
    "ob": "onebotv11",
    "onebot": "onebotv11",
    "milky": "milky",
}
MAX_OUTPUT = 3500


class GitignorePlugin:
    def __init__(self) -> None:
        self.ctx: Any = None
        self._warned_bad_config = False

    async def on_load(self, ctx: Any) -> None:
        self.ctx = ctx
        config = self._read_config(ctx)
        ctx.log.info(
            "gitignore ready",
            whitelist=len(self._ids(config.get("whitelist"))),
            command=COMMAND,
        )

    async def on_message(self, message: Any, ctx: Any) -> None:
        protocol = self._command_protocol(message)
        if protocol is None:
            return

        sender = int(getattr(message, "sender_uin", 0) or 0)
        account = str(getattr(message, "account", "") or "").strip()

        # Hard-coded self blacklist.  This wins over the configured whitelist:
        # a bot must never answer its own command.
        if sender <= 0:
            return
        if account and account.isdigit() and sender == int(account):
            ctx.log.debug("gitignore skipped: self message", account=account,
                          message_id=getattr(message, "message_id", 0))
            return

        config = self._read_config(ctx)
        whitelist = self._ids(config.get("whitelist"))
        if whitelist and sender not in whitelist:
            # Filtered users are silent: no reply, no error message.
            ctx.log.debug("gitignore skipped: sender not in whitelist",
                          sender=sender, message_id=getattr(message, "message_id", 0))
            return

        target = self._reply_target(message)
        if target is None:
            await self._reply(message, ctx, "请指定要取的消息")
            return

        data = await self._fetch_target(message, ctx, target, account)
        if data is None:
            await self._reply(message, ctx, "取不到这条消息，可能已被撤回或不在缓存中。")
            return

        text = self._pretty_message(data, protocol)
        await self._reply(message, ctx, text)

    # ------------------------------------------------------------ command

    def _command_protocol(self, message: Any) -> str | None:
        text = self._command_text(message)
        if not text or not text.startswith(COMMAND):
            return None
        suffix = text[len(COMMAND):]
        # The suffix must touch 取 directly.  A space belongs to a normal chat
        # message, not to this command's protocol argument.
        if suffix != suffix.strip() or any(char.isspace() for char in suffix):
            return None
        if not suffix:
            return "onebotv11"
        return PROTOCOL_ALIASES.get(suffix.lower())

    def _command_text(self, message: Any) -> str:
        parts: list[str] = []
        for element in getattr(message, "elements", None) or []:
            if self._element_type(element) == "text":
                parts.append(str(self._element_data(element).get("text") or ""))
        if parts:
            return "".join(parts).strip()
        # Test fixtures and older hosts may only expose the preview text.  Strip
        # the CQ reply marker so "[CQ:reply,id=...]取" still matches.
        text = str(getattr(message, "text", "") or "")
        text = re.sub(r"\[CQ:reply[^\]]*\]", "", text, flags=re.IGNORECASE)
        return text.strip()

    # ------------------------------------------------------------- target

    def _reply_target(self, message: Any) -> dict[str, Any] | None:
        raw = getattr(message, "raw", None)
        if isinstance(raw, dict):
            direct = self._direct_reply(raw)
            if direct is not None:
                return direct

        for element in getattr(message, "elements", None) or []:
            if self._element_type(element) != "reply":
                continue
            data = self._element_data(element)
            target: dict[str, Any] = {}
            object_msg = self._object_msg(data) or self._object_msg(
                getattr(element, "raw", None))
            if object_msg is not None:
                target["objectMsg"] = object_msg
            target["message_id"] = data.get("message_id") or data.get("id")
            target["message_seq"] = data.get("seq")
            raw_element = getattr(element, "raw", None)
            if isinstance(raw_element, dict):
                reply_element = raw_element.get("replyElement")
                if isinstance(reply_element, dict):
                    target["message_id"] = (target["message_id"] or
                                             reply_element.get("sourceMsgIdInRecords"))
                    target["message_seq"] = (target["message_seq"] or
                                              reply_element.get("replayMsgSeq"))
                    if target.get("objectMsg") is None:
                        preview = self._reply_preview(reply_element)
                        if preview:
                            target["objectMsg"] = preview
            if target.get("objectMsg") is not None or target.get("message_id") or target.get("message_seq"):
                return target
        return None

    def _direct_reply(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        for key in ("reply", "objectMsg", "object_msg"):
            value = raw.get(key)
            if value is None:
                continue
            target: dict[str, Any] = {}
            if isinstance(value, dict):
                segment_data = value.get("data") if value.get("type") == "reply" else None
                if isinstance(segment_data, dict):
                    target["message_id"] = segment_data.get("message_id") or segment_data.get("id")
                    target["message_seq"] = segment_data.get("seq")
                    if target.get("message_id") or target.get("message_seq"):
                        return target
                object_msg = self._object_msg(value)
                if object_msg is not None:
                    target["objectMsg"] = object_msg
                target["message_id"] = value.get("message_id") or value.get("id")
                target["message_seq"] = value.get("seq")
                if not target:
                    # A direct reply object may itself be the message payload.
                    target["objectMsg"] = value
            else:
                target["objectMsg"] = value
            if target:
                return target
        return None

    def _object_msg(self, value: Any, depth: int = 0) -> Any:
        if depth > 5:
            return None
        if isinstance(value, dict):
            for key in ("objectMsg", "object_msg"):
                if key in value:
                    return value[key]
            for key in ("message", "elements"):
                if key in value:
                    return value
            for child in value.values():
                found = self._object_msg(child, depth + 1)
                if found is not None:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = self._object_msg(child, depth + 1)
                if found is not None:
                    return found
        return None

    def _reply_preview(self, reply_element: dict[str, Any]) -> dict[str, Any] | None:
        text = str(reply_element.get("sourceMsgText") or "").strip()
        if not text:
            parts: list[str] = []
            for item in reply_element.get("sourceMsgTextElems") or []:
                if isinstance(item, dict) and item.get("textElemContent"):
                    parts.append(str(item["textElemContent"]))
            text = "".join(parts).strip()
        if not text:
            return None
        return {"message": [{"type": "text", "data": {"text": text}}]}

    async def _fetch_target(self, message: Any, ctx: Any, target: dict[str, Any],
                            account: str) -> Any:
        object_msg = target.get("objectMsg")
        if object_msg is not None:
            return object_msg

        message_id = target.get("message_id")
        params: dict[str, Any] = {}
        if message_id not in (None, "", 0, "0"):
            params["message_id"] = message_id
        else:
            seq = target.get("message_seq")
            if seq in (None, "", 0, "0"):
                return None
            params["message_seq"] = seq
            if getattr(message, "is_group", False):
                params["group_id"] = getattr(message, "chat_id", 0)
            else:
                params["user_id"] = getattr(message, "chat_id", 0)
        if account:
            params["account"] = account
        try:
            result = await ctx.call("get_msg", **params)
        except Exception as exc:  # noqa: BLE001 - report a short, user-facing failure
            ctx.log.warn("gitignore get_msg failed", error=f"{type(exc).__name__}: {exc}",
                         message_id=message_id)
            return None
        if self._failed(result):
            ctx.log.debug("gitignore get_msg returned failure", message_id=message_id)
            return None
        if isinstance(result, dict) and isinstance(result.get("data"), dict):
            return result["data"]
        return result

    @staticmethod
    def _failed(result: Any) -> bool:
        if not isinstance(result, dict):
            return False
        if str(result.get("status") or "").lower() == "failed":
            return True
        return result.get("retcode") not in (None, 0, "0")

    # ------------------------------------------------------------ render

    def _pretty_message(self, data: Any, protocol: str) -> str:
        if isinstance(data, str):
            content = data
            data = {"message": [{"type": "text", "data": {"text": content}}]}
        elif isinstance(data, list):
            data = {"message": data}
        if not isinstance(data, dict):
            data = {"message": [{"type": "text", "data": {"text": str(data)}}]}
        nested = data.get("data")
        if (isinstance(nested, dict) and
                ("message" in nested or "elements" in nested)):
            data = nested

        if protocol == "milky":
            return self._render_milky(data)
        return self._render_onebot(data)

    def _render_onebot(self, data: dict[str, Any]) -> str:
        sender = data.get("sender") if isinstance(data.get("sender"), dict) else {}
        uin = sender.get("user_id") or sender.get("uin") or data.get("user_id") or "未知"
        name = str(sender.get("card") or sender.get("nickname") or "").strip()
        who = f"{name}（{uin}）" if name else str(uin)
        lines = [
            "┌─ 取 · OneBot v11",
            f"│ 发送者：{who}",
            f"│ 时间：{self._time_text(data.get('time'))}",
            f"│ 会话：{self._chat_text(data)}",
            f"│ 消息ID：{data.get('message_id') or '—'}",
            "└─ 内容",
        ]
        lines.extend(self._content_lines(data.get("message") or data.get("elements") or []))
        return self._clip("\n".join(lines))

    def _render_milky(self, data: dict[str, Any]) -> str:
        sender = data.get("sender") if isinstance(data.get("sender"), dict) else {}
        uin = sender.get("user_id") or sender.get("uin") or data.get("user_id") or "未知"
        name = str(sender.get("card") or sender.get("nickname") or "").strip()
        who = f"{name}（{uin}）" if name else str(uin)
        is_group = str(data.get("message_type") or "").lower() == "group"
        scene = "group" if is_group else "friend"
        peer = data.get("group_id") if is_group else data.get("user_id")
        lines = [
            "┌─ 取 · Milky",
            f"│ 场景：{scene}",
            f"│ peer_id：{peer or '—'}",
            f"│ message_seq：{data.get('message_seq') or data.get('seq') or '—'}",
            f"│ 发送者：{who}",
            f"│ 时间：{self._time_text(data.get('time'))}",
            "└─ 内容",
        ]
        lines.extend(self._content_lines(data.get("message") or data.get("elements") or []))
        return self._clip("\n".join(lines))

    def _content_lines(self, segments: Any) -> list[str]:
        if isinstance(segments, str):
            return [segments] if segments else ["（空消息）"]
        if isinstance(segments, dict):
            segments = [segments]
        if not isinstance(segments, list):
            return ["（空消息）"]
        lines: list[str] = []
        text_buffer: list[str] = []

        def flush() -> None:
            if text_buffer:
                lines.append("".join(text_buffer))
                text_buffer.clear()

        for segment in segments:
            kind = self._element_type(segment)
            data = self._element_data(segment)
            if kind == "text":
                text_buffer.append(str(data.get("text") or ""))
                continue
            flush()
            lines.append(self._describe_segment(kind, data))
        flush()
        return lines or ["（空消息）"]

    def _describe_segment(self, kind: str, data: dict[str, Any]) -> str:
        if kind == "image":
            label = data.get("summary") or data.get("file_name") or "图片"
            url = data.get("url") or data.get("file") or ""
            return f"[图片] {label}" + (f"\n{url}" if url else "")
        if kind == "record":
            duration = data.get("duration")
            return "[语音]" + (f" {duration}s" if duration else "")
        if kind == "video":
            return "[视频]" + (f" {data.get('file_name')}" if data.get("file_name") else "")
        if kind == "file":
            return "[文件]" + (f" {data.get('name') or data.get('file_name')}" if
                              data.get("name") or data.get("file_name") else "")
        if kind == "at":
            return f"@{data.get('name') or data.get('qq') or data.get('user_id') or '全体成员'}"
        if kind == "face":
            return f"[表情 {data.get('id') or data.get('face_id') or ''}]"
        if kind == "reply":
            return "[回复]"
        if kind == "forward":
            return "[合并转发]"
        if kind == "markdown":
            return str(data.get("content") or "[Markdown]")
        if kind in ("json", "light_app", "xml"):
            return f"[{kind}]"
        return f"[{kind or '未知消息段'}]"

    @staticmethod
    def _clip(text: str) -> str:
        return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT - 1] + "…"

    @staticmethod
    def _time_text(value: Any) -> str:
        try:
            stamp = int(value or 0)
        except (TypeError, ValueError):
            stamp = 0
        if stamp <= 0:
            return "—"
        try:
            return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return str(stamp)

    @staticmethod
    def _chat_text(data: dict[str, Any]) -> str:
        if str(data.get("message_type") or "").lower() == "group":
            return f"群 {data.get('group_id') or '—'}"
        return f"私聊 {data.get('user_id') or data.get('peer_id') or '—'}"

    # ---------------------------------------------------------- transport

    async def _reply(self, message: Any, ctx: Any, text: str) -> None:
        segments: list[dict[str, Any]] = []
        message_id = int(getattr(message, "message_id", 0) or 0)
        if message_id:
            segments.append({"type": "reply", "data": {"id": str(message_id)}})
        segments.append({"type": "text", "data": {"text": text}})
        account = str(getattr(message, "account", "") or "")
        try:
            if getattr(message, "is_group", False):
                await ctx.send_group_msg(int(message.chat_id), segments, account=account)
            else:
                await ctx.send_private_msg(
                    int(getattr(message, "chat_id", 0) or getattr(message, "sender_uin", 0)),
                    segments, account=account,
                )
        except Exception as exc:  # noqa: BLE001
            ctx.log.warn("gitignore reply failed", error=f"{type(exc).__name__}: {exc}",
                         chat_id=getattr(message, "chat_id", 0))

    # ------------------------------------------------------------- config

    def _read_config(self, ctx: Any) -> dict[str, Any]:
        try:
            raw = ctx.read_config(DEFAULTS)
        except Exception as exc:  # noqa: BLE001 - host-visible permission/config error
            if not self._warned_bad_config:
                self._warned_bad_config = True
                ctx.log.warn("gitignore config read failed",
                             error=f"{type(exc).__name__}: {exc}")
            return dict(DEFAULTS)
        if not isinstance(raw, dict):
            return dict(DEFAULTS)
        merged = dict(DEFAULTS)
        merged.update(raw)
        return merged

    @staticmethod
    def _ids(values: Any) -> set[int]:
        if isinstance(values, dict):
            values = values.get("whitelist") or values.get("users") or []
        if not isinstance(values, (list, tuple, set)):
            return set()
        out: set[int] = set()
        for value in values:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                out.add(number)
        return out

    @staticmethod
    def _element_type(element: Any) -> str:
        if isinstance(element, dict):
            return str(element.get("type") or "")
        return str(getattr(element, "type", "") or "")

    @staticmethod
    def _element_data(element: Any) -> dict[str, Any]:
        if isinstance(element, dict):
            data = element.get("data")
            return data if isinstance(data, dict) else {}
        data = getattr(element, "data", None)
        return data if isinstance(data, dict) else {}
