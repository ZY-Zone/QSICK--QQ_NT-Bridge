"""Runtime wiring: transport -> messages -> plugins -> OneBot -> clients."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import uvicorn

from . import __version__, metrics as metricsmod, quotes as quotesmod, log as logmod
from . import network_profiles as netprofiles
from .config import RuntimeConfig, load_config
from .runtime_env import PLATFORM
from .instances import InstanceContext, InstanceHub
from .onebot import actions as action_mod
from .onebot.cache import TTLCache
from .onebot.dedupe import EventDeduper
from .onebot.context import ActionContext
from .onebot.events import EventMapper
from .onebot.registry import ActionRegistry
from .onebot.reverse import ReverseWebSocketClient
from .onebot.pipeline import ProtocolPipelines, protocol_of
from .onebot.server import EventHub, create_app as create_onebot_app
from .plugins.host import PluginHost
from .protocol.media import MediaResolver
from .protocol.message import Message
from .protocol.rkey import RKeyManager
from .storage import MessageStore, create_store, store_info
from .transport.session_link import SessionLink
from .transport.base import LoginState, PacketEvent, SendResult, Transport, TransportError

log = logmod.get_logger("Runtime")

MESSAGE_CMDS = {"message.group", "message.private", "message.sent"}
_PIPE_PACKET_CMD = "trpc.msg.olpush.OlPushService.MsgPush"
_PIPE_PACKET_MAX_BYTES = 1024 * 1024


def _inspect_packet(body_hex: str, length: int) -> tuple[bytes, str, str, str]:
    """Decode and validate one OLPush frame; runs in a worker thread, never on the loop.

    Returns `(bytes, toUin, fromUin, fromUid)`. Raises `ValueError` for a frame the mapper
    cannot read.

    `decode_push` is pure-Python protobuf parsing over up to 1 MiB and `frame_identity` walks the
    same bytes again. Inline, that stalls every coroutine for the duration -- which a consumer sees
    as a late websocket pong or an action that "did not answer in time", never as a decode problem.
    Both pieces are pure functions of the bytes, so a thread is safe.
    """
    from .olpush import DecodeError, decode_push, frame_identity

    data = bytes.fromhex(body_hex)
    if len(data) != length:
        raise ValueError("packet byte_length does not match body_hex")
    # The mapper intentionally ignores undecodable/unsupported pushes. Validate the envelope here
    # so a malformed wire frame is observable, while well-formed unknown message types stay quiet.
    try:
        decode_push(data)
    except DecodeError as exc:
        raise ValueError(f"invalid packet protobuf: {exc}") from exc
    identity = frame_identity(data)
    return (
        data,
        str(identity.get("self_uin") or ""),
        str(identity.get("from_uin") or ""),
        str(identity.get("from_uid") or ""),
    )


SEND_ACTIONS = {
    "send_msg",
    "send_group_msg",
    "send_private_msg",
    "send_group_forward_msg",
    "send_private_forward_msg",
}

#: How often the session state is re-read, in seconds.
_ACCOUNT_POLL_SECONDS = 3

#: How long an account must have been logged in before its network config is activated, in seconds.
#:
#: A session reports itself logged in before its client can answer: the login arrives, then the listener
#: attaches, then the message services come up. Binding a listener in that window gives the consumer a connection
#: that fails every action with "Data Not Existed" or times out, and it reconnects looking for a working one.
#:
#: Configurable as `network_activation_delay`; this is only the fallback for a config that does not set it.
NETWORK_ACTIVATION_DELAY = 15.0


def network_activation_delay(config: Any) -> float:
    """The configured settling delay, sanitised.

    Read through one function so a bad value in `qsick.json` (a string, a negative number, a typo) cannot stop the
    runtime from starting: anything unusable falls back to the default, and a negative delay means "no delay"
    rather than an exception.
    """
    try:
        value = float(getattr(config, "network_activation_delay", NETWORK_ACTIVATION_DELAY))
    except (TypeError, ValueError):
        return NETWORK_ACTIVATION_DELAY
    if value != value or value in (float("inf"), float("-inf")):  # NaN / infinities
        return NETWORK_ACTIVATION_DELAY
    return max(0.0, value)

#: Retries after a missed poll, as seconds to wait before each extra attempt.
#:
#: One attempt per second for the following two seconds -- not two in a row. A session that misses the
#: scheduled poll gets a second chance one second later and a third two seconds after that. A single slow
#: reply is therefore never mistaken for a logout: `login.info` is answered on QQ's JS thread, which also
#: drains the action queue, and under load it can easily outlast one timeout.
#:
#: If all three miss, the session is treated as not running and polling for it stops until the operator starts
#: it again. That is deliberate: a dead session is not worth a probe every three seconds, and the UI keeps
#: saying 已停止 instead of flickering.
_PROBE_RETRY_DELAYS: tuple[float, ...] = (1.0, 1.0)

#: Consecutive failed polls a session that has never answered is allowed before it is judged dead.
#:
#: QQ needs a minute or two from launch to a listening action API, and the retry ladder is measured in
#: seconds. Without a startup allowance, pressing 启动 would mark the session dead during its own startup and
#: stop polling it. 60 polls at the three-second cadence is several minutes, which outlasts a cold start.
_STARTUP_MISS_LIMIT = 60

#: Consecutive failed polls that still count as "asked and answered". Kept at one because the retry ladder
#: above already provides the tolerance.
_OFFLINE_MISSES = 1

#: Read-only lookups worth caching, with their TTL in seconds.
#:
#: These are the actions `throttle.SENSITIVE_INTERVALS` spaces out because a high request rate is what gets an
#: account flagged. Caching the answer satisfies that intent -- the outbound rate is unchanged, since a cached
#: read never reaches the client -- while keeping the caller responsive.
#:
#: Only genuinely read-only actions belong here. Anything that changes state must never be served from cache,
#: and a mutation should invalidate what it affects (see `_invalidate_action_cache`).
_ACTION_CACHE_TTL: dict[str, float] = {
    "get_group_list": 60.0,
    "get_group_info": 60.0,
    "get_group_member_list": 60.0,
    "get_group_member_info": 60.0,
    "get_group_shut_list": 60.0,
    "get_friend_list": 60.0,
    "get_stranger_info": 60.0,
    "get_recent_contact": 60.0,
}

#: Mutations that make a cached lookup stale, mapped to the prefixes to drop.
_CACHE_INVALIDATIONS: dict[str, tuple[str, ...]] = {
    "set_group_card": ("action:get_group_member_list", "action:get_group_member_info"),
    "set_group_kick": ("action:get_group_member_list", "action:get_group_member_info", "action:get_group_info"),
    "set_group_ban": ("action:get_group_shut_list", "action:get_group_member_info"),
    "set_group_admin": ("action:get_group_member_list", "action:get_group_member_info"),
    "set_group_leave": ("action:get_group_list", "action:get_group_info"),
    "set_group_name": ("action:get_group_list", "action:get_group_info"),
    "set_friend_remark": ("action:get_friend_list", "action:get_stranger_info"),
    "delete_friend": ("action:get_friend_list",),
}


def _human_uptime(seconds: int) -> str:
    days, rest = divmod(max(0, seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    if days:
        return f"{days}天 {hours}小时 {minutes}分 {seconds}秒"
    if hours:
        return f"{hours}小时 {minutes}分 {seconds}秒"
    if minutes:
        return f"{minutes}分 {seconds}秒"
    return f"{seconds}秒"


def _pipe_event_root(config: Any) -> str:
    """Where the pipe sessions write their event stream.

    A separate function so tests can redirect it. The default, `headlessClient`, is relative to the process
    working directory -- the repository -- so a runtime started in a test read the *developer's* live
    `Pipe/owndata/events.jsonl` and counted those messages as its own. That is what made
    `test_duplicate_message_events_are_dropped` fail only when a real session had recently run: the assertion
    was `events_seen == 3`, and the poller had quietly added the real ones.
    """
    from . import headless as headless_mod

    return str(getattr(config, "headless_root", "") or headless_mod.ROOT_NAME)


def _message_to_parts(message: Message) -> list[dict[str, Any]]:
    """``Message`` -> 协议层的"内部部件"。

    这一层刻意只做结构搬运，不补全任何东西：协议层要什么由它自己决定，
    这里替它猜就是替它裁剪。
    """
    parts: list[dict[str, Any]] = []
    for element in message.elements:
        etype = str(getattr(element, "type", "") or "")
        data = getattr(element, "data", None) or {}
        if etype == "text":
            parts.append({"kind": "text", "text": str(data.get("text") or "")})
        elif etype in ("face", "mface"):
            parts.append({"kind": "emotion", "emotion": dict(data)})
        else:
            # 其它元素原样带过：协议层要么认得，要么按 unknown 保留。
            parts.append({"kind": "unknown", "type": etype, "data": dict(data)})
    return parts or [{"kind": "text", "text": message.text}]


class _LoginView:
    """``mapper.login`` 需要的只读视图：只要有实例在线就算 online。

    消息监听下放到实例后，"是否在线"是逐实例的事实；心跳是全局的，
    因此这里回答的是"是否至少有一个实例已登录"。
    """

    __slots__ = ("_runtime",)

    def __init__(self, runtime: "Runtime") -> None:
        self._runtime = runtime

    @property
    def logged_in(self) -> bool:
        return any(state.logged_in for state in self._runtime._logins.values())

    @property
    def online(self) -> bool:
        return any(state.online for state in self._runtime._logins.values())

    @property
    def kicked(self) -> bool:
        return any(state.kicked for state in self._runtime._logins.values())

    @property
    def security_kicked(self) -> bool:
        return any(state.security_kicked for state in self._runtime._logins.values())

    @property
    def kick_reason(self) -> str:
        for state in self._runtime._logins.values():
            if state.kicked and state.kick_reason:
                return state.kick_reason
        return ""

    @property
    def uin(self) -> str:
        return str(self._runtime.self_id)

    @property
    def nickname(self) -> str:
        return self._runtime.login.nickname


class Runtime:
    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self.config = config or load_config()
        logmod.configure(
            self.config.log.level,
            capacity=self.config.webui.log_buffer,
            file=self.config.log.file or None,
            json_lines=self.config.log.json,
        )
        # 每实例一套：独立数据库（maxStore）+ 独立处理器 + 归属它的网络配置。
        self.instances = InstanceHub(self.config)
        # 账号从登录状态来（宿主亲口告知的事实），而不是靠读某个文件里的字段。
        # getattr：建库发生在 __init__ 早期，_logins 那时可能还没就位。
        self.instances.set_account_source(
            lambda name: (getattr(self, "_logins", {}).get(name).uin
                          if getattr(self, "_logins", {}).get(name) else ""))
        # ``self.store`` 必须是**主实例自己的库对象**，不能另建一个。
        #
        # 以前这里是独立的全局库：消息写进实例库，而 WebUI、插件、测试读
        # ``runtime.store``，两边逐渐分叉——读到的永远是空的。共享同一个对象
        # 之后，"主实例的库"就只是 C0 那个库的别名，不存在第二份真相。
        self.store: MessageStore = self.instances.instance(netprofiles.DEFAULT_INSTANCE).store
        # The message cache's own database. Separate from the per-account stores on purpose: the cache is
        # fed by forwarding and is meant to be readable whether or not any session is running, so its
        # records must not live somewhere that only exists once an instance context does.
        self.cache_store: MessageStore = create_store(self.config)
        #: Kernel-level account restrictions, keyed by uin, valued "in", "out" or "both".
        #:
        #: Distinct from a plugin's own `accounts` scope, which only narrows what that plugin participates in. These
        #: reach everyone: an inbound restriction stops the message before any plugin or client sees it, and an
        #: outbound one refuses the send action no matter who asked -- plugin, OneBot client or the WebUI. Only a
        #: core-tier plugin may set them, and they live for this process only: a restriction is state a plugin
        #: re-applies on load, not configuration that quietly outlives the plugin that wrote it.
        self._account_restrictions: dict[str, str] = {}
        #: CPU/memory samples for the dashboard, trimmed by age (see metrics.History).
        self.metrics = metricsmod.History()
        #: `(monotonic 时刻, chart_data 结果)`。图表的输入每 5 秒才变一次，而它是每个页面都要拿的
        #: `info()` 里最贵的一块（见 `chart_data`）。`sample_metrics` 会把它清掉。
        self._chart_cache: tuple[float, dict[str, Any]] | None = None
        #: First sample is free -- `cpu_percent` needs a baseline delta, so an immediate one would read 0 anyway.
        self._metrics_task: asyncio.Task[None] | None = None
        #: One sentence, chosen once per launch. Re-picking it per render would make the dashboard shuffle its own
        #: text every two seconds, which reads as a glitch rather than as a greeting.
        self.quote: tuple[str, str] | None = quotesmod.pick()
        self.registry: ActionRegistry = action_mod.build_registry()
        # 三条流水线共用一个实例：协议适配器要缓存，编码失败的原因也要汇到一处。
        self.pipelines = ProtocolPipelines()
        #: uid (`u_...`) -> uin。包推送里的每个主体都是 uid，OneBot 的 `user_id` 要号，所以必须
        #: 有一张反查表。由传输层在学到新映射时补充（`note_uid`），查不到就返回空 —— 编一个 0
        #: 会让客户端看到一个不存在的用户。
        self._uid_to_uin: dict[str, str] = {}
        self.hub = EventHub(self.pipelines)
        # 服务端连接（http / ws_server / sse）没有"自己的" profile 对象，只能按 kind 与 path 反查。
        # 交给 hub 而不是让它自己读配置：hub 不该 import 配置层。
        self.hub.resolve_protocol = self._server_protocol
        self.plugins = PluginHost(
            self, [str(path) for path in self.config.plugins.dirs], max_tier=self.config.plugins.max_tier
        )
        # The signature manager exists in every mode.  In signature mode it is
        # the whole transport; in normal mode it runs beside the injected
        # instances and the router below sends only its account's requests to
        # it.
        from .signature.manager import SignatureManager

        self.signature = SignatureManager(self.config)
        self.transport: Transport = self._make_transport()
        if str(self.config.transport.mode).lower() != "signature":
            from .transport.signature_router import SignatureRouter

            self.transport = SignatureRouter(
                self.transport,
                self.signature,
                primary_account=lambda: self.primary_account,
            )
        # 必须先于 self.login 的属性赋值存在：login 的 setter 会写入这里。
        self._logins: dict[str, LoginState] = {}
        self._primary_instance: str = ""
        self.login: LoginState = LoginState()
        self.rkey = RKeyManager(self.transport, provider_url=self.config.rkey_url)
        self.media = MediaResolver(self.transport, self.rkey)
        self.mapper = EventMapper(self.config, self.store, self.media, self_id=0)
        # mapper.login 是运行时级视图（"至少有一个实例在线"），只够表达"整体还能不能用"。
        # 心跳里的 status 与 `get_status` 的动作回答必须是同一个口径，所以这里给它一个按账号
        # 取状态的函数——否则同一个号在动作里说离线、在心跳里说在线。
        self.mapper.account_status = self.account_status
        # OneBot 的 `sender` 里 sex/age/level/title 只在群成员列表/成员详情里有，消息事件本身
        # 不带。把成员事实缓存交给 mapper：查得到就补，查不到就不写。
        self.mapper.member_facts = self.member_facts
        # 输入状态等内核回调只给 uid；解析用它（见过每一条消息的那张表比载荷侧更全）。
        self.mapper.uid_to_uin = self._resolve_uid
        # mapper.login 决定心跳里的 online 字段。实例化时还一无所知，
        # 交给一个视图对象，登录状态变化后不需要重新赋值。
        self.mapper.login = _LoginView(self)
        self._tasks: list[asyncio.Task[Any]] = []
        self._servers: list[uvicorn.Server] = []
        self._server_tasks: dict[uvicorn.Server, asyncio.Task[None]] = {}
        #: Last startup failure per server. uvicorn reports a bind problem via SystemExit inside its
        #: task; left uncaught, that would cancel the request task that happened to await it.
        self._server_task_errors: dict[uvicorn.Server, str] = {}
        self._onebot_server: uvicorn.Server | None = None
        #: All protocol listeners, one per enabled `(host, port)`. `_onebot_server` remains the
        #: first entry for legacy status callers; lifecycle operations use this complete list.
        self._onebot_servers: list[uvicorn.Server] = []
        self._onebot_listeners: list[Any] = []
        #: True only once this process is actually serving the cache ingress. The copy is what feeds
        #: *our* cache; posting to a port nobody here owns would be somebody else's process.
        self._cache_started = False
        self.last_network_apply: dict[str, Any] | None = None
        self.last_onebot_errors: list[str] = []
        # Which accounts the network listeners are currently serving.
        #
        # Kept as state rather than recomputed per event so a login transition is a *change* and can be acted
        # on once: recomputing alone cannot tell "already serving this account" from "just started to".
        self._network_accounts: set[str] = set()
        self._network_lock = asyncio.Lock()
        #: When each account was first seen logged in, and the one timer that activates the config once it has
        #: had `NETWORK_ACTIVATION_DELAY` seconds to settle.
        self._login_seen_at: dict[str, float] = {}
        self._network_timer: asyncio.Task[None] | None = None
        self.last_account_network: dict[str, Any] | None = None
        # Per-session poll state, keyed by tmp_id, plus the last session list read.
        #
        # The three-second poll is the only thing that probes; the UI reads this state. That is what makes
        # "stop polling a session that stopped answering" hold -- a page refresh cannot revive it.
        # One state link per session, keyed by tmp_id. The link owns the WebSocket that the session pushes to.
        self._links: dict[str, SessionLink] = {}
        self._session_list: list[dict[str, Any]] = []
        # True once the WebUI (and therefore the ability to serve) is up. Network listeners are only ever
        # managed when this is set, so `start(serve=False)` never binds anything.
        self._serving = False
        self.reverse = ReverseWebSocketClient(
            self,
            list(self.config.onebot.reverse_ws_urls),
            self.config.onebot.reverse_reconnect_seconds,
        )
        self._started_at = time.time()
        self._stopping = asyncio.Event()
        #: 停机后是否要由入口重新拉起自己（WebUI 的「重启」）。只由 `request_shutdown` 置位，
        #: `__main__.run()` 在 `stop()` 之后读它。
        self.restart_requested = False
        #: 重启时是否以无窗口方式拉起（对应 start.bat 的「隐藏窗口启动」）。
        self.restart_hidden = False
        self.last_event_at = 0.0
        self.events_seen = 0
        self.events_dropped = 0
        self.events_duplicate = 0
        #: Event-loop responsiveness, in milliseconds: `now`, `p95` and `max` over the last window.
        #:
        #: A consumer that reports "the pong came too late" or an action that "did not answer in time"
        #: is usually describing this number. While the loop is stalled nothing on it runs -- not the
        #: websocket ping reply, not the action dispatch -- so measuring the stall is the only way to
        #: tell "the loop is blocked" from "that subsystem is slow". Kept cheap: one sleep plus two
        #: clock reads per sample.
        self.loop_lag: dict[str, float] = {"now": 0.0, "p95": 0.0, "max": 0.0}
        #: 账号 -> {群号: 本号经包推送入群的时刻}。见 `feed_packet`。
        self._olpush_self_joins: dict[str, dict[int, float]] = {}
        #: `(账号, 群号, 号码)` -> `{nickname, card, role, sex, age, level, title}`。
        #: 见 `note_members`。
        self._member_facts: dict[tuple[str, int, int], dict[str, Any]] = {}
        self.deduper = EventDeduper(self.config.onebot.dedupe_seconds, self.config.onebot.dedupe_max)
        # 通知类事件有**两条**来源：灰条消息与包推送（olpush）。两者会对同一件事各报一次
        # （例如本号入群：灰条 MEMBER_ADD 与包推送 85；退群：灰条 QUIT 与包推送 34；好友申请：
        # 灰条 fd 与 528）。消息去重只对消息生效（键里有 message_id），所以通知必须自己挡一次。
        #
        # 窗口取 3 秒：两条通道的到达间隔是毫秒级，而"同一个成员在 3 秒内退群两次""同一好友
        # 申请重复两次"都不成立。`notify` 子类（戳一戳、输入状态）**不**参与去重——它们本来
        # 就可以连续出现。
        self.notice_deduper = EventDeduper(3.0, 2048)
        self.cache = TTLCache()
        self._send_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._action_stats: dict[str, dict[str, float]] = {}
        # (instance, message_id) -> {(element_id, local path)}，用于"下载完成事件
        # 早于消息入库"的情形。键里必须带实例：两个实例的 message_id 会撞车，
        # 只按 message_id 存会让 C0 的图片路径写进 C1 的消息里（写错数据，而且
        # C0 自己那条永远补不上）。
        self._pending_media: dict[tuple[str, int], set[tuple[str, str]]] = {}
        self._headless_manager = None
        self._headless_started = False

    # ------------------------------------------------------------------ setup

    def _make_transport(self) -> Transport:
        mode = self.config.transport.mode.lower()
        if mode == "mock":
            from .transport.mock import MockTransport

            return MockTransport()
        if mode == "pipe":
            from .transport.pipe import PipeTransport

            return PipeTransport(self.config.transport)
        if mode == "headless":
            from .transport.headless import HeadlessTransport

            return HeadlessTransport(self.config.transport.headless_port, host_root=self.config.headless_root)
        if mode == "signature":
            from .signature.transport import SignatureTransport

            return SignatureTransport(self.signature)
        raise TransportError(f"unknown transport mode {mode!r}")

    @property
    def session_id(self) -> int:
        try:
            return int(self.login.uin)
        except (TypeError, ValueError):
            return 0

    @property
    def self_id(self) -> int:
        return self.session_id

    @property
    def primary_account(self) -> str:
        """The uin of the account a call with no `account` lands on, or "" when nothing is logged in.

        Named separately from `self_id` because that returns an int and 0-as-unknown; a plugin composing a payload
        wants to know whether there *is* a primary account, not to compare against zero.
        """
        uin = str(getattr(self.login, "uin", "") or "").strip()
        return uin if uin.isdigit() and uin != "0" else ""

    @property
    def login(self) -> LoginState:
        """"当前账号"的登录状态。

        多实例下这是"主实例"（最近登录成功的那个）的状态，供顶栏、心跳、
        未指定账号的动作使用。需要精确到某个实例时用 :meth:`login_for`。
        """
        if self._primary_instance and self._primary_instance in self._logins:
            return self._logins[self._primary_instance]
        if self._logins:
            return next(reversed(self._logins.values()))
        return LoginState()

    @login.setter
    def login(self, state: LoginState) -> None:
        # 兼容启动阶段的赋值（transport.start() 之后会回填一次），
        # 把它记到主实例名下，避免出现"属性被覆盖、_logins 却没有"的半状态。
        key = self._primary_instance or "C0"
        self._logins[key] = state
        if state.logged_in:
            self._primary_instance = key

    def login_for(self, instance: str) -> LoginState:
        return self._logins.get(instance) or LoginState()

    def logins(self) -> dict[str, LoginState]:
        return dict(self._logins)

    # ------------------------------------------------------- account restrictions

    def restrict_account(self, account: Any, *, direction: str = "both") -> str:
        """Apply a kernel-level restriction to one account and return the resulting state.

        `direction` is ``in``, ``out`` or ``both``; restrictions merge, so restricting inbound on an account that is
        already outbound-restricted leaves it fully blocked rather than replacing one with the other.
        """
        wanted = str(account or "").strip()
        if not wanted.isdigit():
            raise ValueError(f"restrict_account needs a QQ number, got {account!r}")
        wanted_direction = str(direction or "both").strip().lower()
        if wanted_direction not in ("in", "out", "both"):
            raise ValueError(f"direction must be in/out/both, got {direction!r}")
        current = self._account_restrictions.get(wanted, "")
        merged = wanted_direction
        if current and current != wanted_direction:
            merged = "both"
        self._account_restrictions[wanted] = merged
        log.warn("account restricted at the kernel level", account=wanted, direction=merged)
        return merged

    def unrestrict_account(self, account: Any, *, direction: str = "both") -> str:
        """Lift a restriction (all of it, or just one direction). Returns what is left."""
        wanted = str(account or "").strip()
        wanted_direction = str(direction or "both").strip().lower()
        current = self._account_restrictions.get(wanted, "")
        if not current:
            return ""
        if wanted_direction == "both" or wanted_direction == current:
            left = ""
        elif current == "both":
            left = "out" if wanted_direction == "in" else "in"
        else:
            left = current
        if left:
            self._account_restrictions[wanted] = left
        else:
            self._account_restrictions.pop(wanted, None)
        if left != current:
            log.info("account restriction lifted", account=wanted, direction=wanted_direction, left=left or "-")
        return left

    def account_restricted(self, account: Any, direction: str) -> bool:
        """Whether `direction` (``in`` or ``out``) is blocked for `account`."""
        state = self._account_restrictions.get(str(account or "").strip(), "")
        side = "in" if str(direction).lower().startswith("in") else "out"
        return state in (side, "both")

    def account_restrictions(self) -> dict[str, str]:
        return dict(self._account_restrictions)

    def clear_account_restrictions(self) -> None:
        self._account_restrictions.clear()

    def instances_online(self) -> list[dict[str, str]]:
        """每个实例的登录摘要，供 WebUI 展示多账号状态。"""
        return [
            {"instance": name, "uin": state.uin, "nickname": state.nickname,
             "logged_in": state.logged_in, "online": state.online,
             "kicked": state.kicked, "reason": state.kick_reason}
            for name, state in sorted(self._logins.items())
        ]

    # ------------------------------------------------------------ online accounts

    @staticmethod
    def _account_status(*, logged_in: bool, online: bool, kicked: bool) -> str:
        if kicked:
            return "kicked"
        if logged_in and online:
            return "online"
        return "offline"

    def account_list(self) -> list[dict[str, Any]]:
        """Every account the runtime currently knows, in one table.

        This is the single source behind the WebUI network page, ``/account_list`` and the
        managers' quick-connect picker. Rows are keyed by uin and deduplicated: one QQ
        number may be reported by two transports at once, and listing it twice would make
        an operator think they are two accounts. The online row wins; when both are online
        the order signature > pipe > headless decides, matching the network page's old
        source order.

        The required columns are ``uin``, ``type`` and ``status``:

        * ``type``    -- ``signature`` / ``pipe`` / ``headless``
        * ``status``  -- ``online`` / ``offline`` / ``kicked``

        ``logged_in`` / ``online`` / ``running`` are kept separately because they answer
        different questions (credentials present, transport usable, process alive) and
        the WebUI renders a different badge for each. ``account`` and ``kind`` are kept as
        aliases for older plugin readers of :meth:`online_accounts`.

        Built from in-memory state only, so it is cheap enough to call from a page render
        or an event filter. Accounts that exist only in ``network_profiles`` are not
        runtime accounts; the network page adds those as configured-only rows itself.
        """
        rows: dict[str, dict[str, Any]] = {}
        type_order = {"signature": 0, "pipe": 1, "headless": 2}

        def rank(item: dict[str, Any]) -> tuple[int, int]:
            return (0 if item.get("status") == "online" else 1,
                    type_order.get(str(item.get("type") or ""), 9))

        def offer(row: dict[str, Any]) -> None:
            uin = str(row.get("uin") or "").strip()
            if not uin or uin == "0":
                return
            row["uin"] = uin
            # Compatibility aliases: plugin code and older readers use these two names.
            row["account"] = uin
            row["kind"] = row["type"]
            current = rows.get(uin)
            if current is None or rank(row) < rank(current):
                rows[uin] = row

        signature = getattr(self, "signature", None)
        if signature is not None:
            try:
                sig = signature.status()
            except Exception as exc:  # noqa: BLE001 - a broken status must not hide other accounts
                log.debug("signature status unavailable for account list",
                          error=f"{type(exc).__name__}: {exc}")
                sig = {}
            account = sig.get("account") if isinstance(sig.get("account"), dict) else {}
            uin = str(account.get("uin") or sig.get("uin") or "").strip()
            if uin and uin != "0":
                logged_in = bool(sig.get("logged_in"))
                kicked = bool(sig.get("kicked"))
                online = logged_in and bool(sig.get("online")) and not kicked
                offer({
                    "uin": uin,
                    "type": "signature",
                    "status": self._account_status(logged_in=logged_in, online=online, kicked=kicked),
                    "nickname": str(account.get("nickname") or ""),
                    "instance": signature.INSTANCE_ID,
                    "session": signature.INSTANCE_ID,
                    "session_id": signature.INSTANCE_ID,
                    "logged_in": logged_in,
                    "online": online,
                    "running": bool(sig.get("running")),
                    "kicked": kicked,
                    "reason": str(sig.get("kick_reason") or ""),
                    "phase": str(sig.get("phase") or ""),
                    "primary": self._primary_instance == signature.INSTANCE_ID,
                })

        try:
            session_rows = self.session_rows()
        except Exception as exc:  # noqa: BLE001
            log.debug("session rows unavailable for account list",
                      error=f"{type(exc).__name__}: {exc}")
            session_rows = []
        for row in session_rows:
            info = row.get("account") if isinstance(row.get("account"), dict) else {}
            uin = str(info.get("uin") or "").strip()
            if not uin or uin == "0":
                continue
            logged_in = bool(row.get("logged_in"))
            kicked = bool(row.get("kicked"))
            online = logged_in and not kicked
            session_id = str(row.get("tmp_id") or "").strip()
            offer({
                "uin": uin,
                "type": "pipe",
                "status": self._account_status(logged_in=logged_in, online=online, kicked=kicked),
                "nickname": str(info.get("nickname") or row.get("nickname") or ""),
                # A pipe action is addressed by its account, not by the on-disk tmp id.
                "instance": uin,
                # `session` keeps the old online_accounts() meaning (the login-map key);
                # the session directory id lives in session_id.
                "session": uin,
                "session_id": session_id or uin,
                "logged_in": logged_in,
                "online": online,
                "running": bool(row.get("running")),
                "kicked": kicked,
                "reason": str(row.get("kick_reason") or ""),
                "phase": str(row.get("phase") or ""),
                "primary": self._primary_instance == uin,
            })

        for name, state in sorted(self._logins.items()):
            uin = str(state.uin or "").strip()
            if not uin or uin == "0":
                continue
            if signature is not None and name == signature.INSTANCE_ID:
                kind = "signature"
            elif name == uin:
                kind = "pipe"
            else:
                kind = "headless"
            logged_in = bool(state.logged_in)
            kicked = bool(state.kicked)
            online = logged_in and bool(state.online) and not kicked
            offer({
                "uin": uin,
                "type": kind,
                "status": self._account_status(logged_in=logged_in, online=online, kicked=kicked),
                "nickname": str(state.nickname or ""),
                "instance": name,
                "session": name,
                "session_id": name,
                "logged_in": logged_in,
                "online": online,
                "running": logged_in,
                "kicked": kicked,
                "reason": str(state.kick_reason or ""),
                "phase": "",
                "primary": self._primary_instance == name,
            })

        status_order = {"online": 0, "offline": 1, "kicked": 2}
        return sorted(rows.values(), key=lambda item: (
            status_order.get(str(item.get("status") or ""), 9),
            type_order.get(str(item.get("type") or ""), 9),
            str(item.get("uin") or ""),
        ))

    def online_accounts(self) -> list[dict[str, Any]]:
        """The accounts that are logged in **right now** — the same line the 账户管理 page draws.

        That page lists a session as usable when `logged_in` is true, and so does this: an instance that is
        registered but never signed in, a stopped session, and a network profile with no live login are all absent.
        Anything a plugin is allowed to act on has to be an account it could actually reach, so this is the roster
        the plugin API hands out *and* the set it validates against.

        This is the logged-in slice of :meth:`account_list`, so the plugin roster, the
        network page and the managers' quick-connect picker all describe the same accounts
        with the same type/status vocabulary. An account that is logged in but whose
        transport is currently offline stays here (as it did before); callers that need
        reachability read ``status == "online"`` from :meth:`account_list`.
        """
        found = [dict(item) for item in self.account_list()
                 if item.get("logged_in") and not item.get("kicked")]
        found.sort(key=lambda item: (item["kind"] != "pipe", item["account"]))
        return found

    def is_account_online(self, account: Any) -> bool:
        wanted = str(account or "").strip()
        if not wanted:
            return False
        return any(item["account"] == wanted for item in self.online_accounts())

    def is_instance_online(self, instance: str) -> bool:
        name = str(instance or "").strip()
        state = self._logins.get(name)
        if state is not None:
            return bool(state.logged_in and str(state.uin or "").strip() not in ("", "0"))
        # A pipe session reports its login under the uin, so the instance id and the account are the same string.
        return self.is_account_online(name)

    def network_cards(self) -> list[dict[str, Any]]:
        """Every **enabled** network endpoint, one row each, for the dashboard's network panel.

        Disabled endpoints are left out entirely rather than shown greyed: this panel answers "what is supposed to be
        listening, and is it", and a row saying "未启用" answers neither. Three rows fit without scrolling; past
        that the panel scrolls.
        """
        cfg = self.config.onebot
        hub = self.hub.stats()
        cards: list[dict[str, Any]] = []
        listeners = self._onebot_listeners or ([cfg] if (
            cfg.enable_http or cfg.enable_ws or cfg.enable_sse) else [])

        for index, listener in enumerate(listeners):
            server = (self._onebot_servers[index] if index < len(self._onebot_servers)
                      else (self._onebot_server if index == 0 else None))
            started = bool(server and getattr(server, "started", False))
            suffix = f"-{index}" if index else ""
            if listener.enable_http:
                cards.append({
                    "id": f"http{suffix}", "label": f"{listener.http_protocol} HTTP", "kind": "http",
                    "tone": "green" if started else "gray",
                    "state": "监听中" if started else "未启动",
                    "detail": f"http://{listener.host}:{listener.port}{listener.http_path}",
                    # HTTP has no connection to count; in-flight requests and the running total are what can honestly
                    # be shown, and the template labels them as requests rather than implying a socket count.
                    "connections": int(hub.get("http_requests", 0)),
                    "active": int(hub.get("http_active", 0)),
                    "connection_kind": "request",
                    "show_connections": True,
                })
            if listener.enable_ws:
                cards.append({
                    "id": f"ws{suffix}", "label": f"{listener.ws_protocol} WebSocket", "kind": "ws",
                    "tone": "green" if started else "gray",
                    "state": "监听中" if started else "未启动",
                    "detail": f"ws://{listener.host}:{listener.port}{listener.ws_path}",
                    "connections": int(hub.get("websockets", 0)) if started else 0,
                    "connection_kind": "connection",
                    "show_connections": True,
                })
            if listener.enable_sse:
                cards.append({
                    "id": f"sse{suffix}", "label": f"{listener.http_protocol} SSE", "kind": "sse",
                    "tone": "green" if started else "gray",
                    "state": "监听中" if started else "未启动",
                    "detail": f"http://{listener.host}:{listener.port}{listener.sse_path}",
                    "connections": int(hub.get("sse", 0)) if started else 0,
                    "connection_kind": "connection",
                    "show_connections": True,
                })

        for index, target in enumerate(self._reverse_targets()):
            # 目标元组从三元组扩到五元组，再扩到六元组（加了上游 token）。
            # 这里按下标取，避免每次加字段都要改解包——面板只需要前几项。
            url, account = target[0], target[1]
            protocol = target[3]
            status = self.reverse.status()
            connected = bool(status.get("connected"))
            cards.append({
                "id": f"reverse-{index}", "label": "Reverse WS", "kind": "reverse",
                "tone": "green" if connected else "gray",
                "state": "已连接" if connected else "未连接",
                "detail": f"{url} · {protocol or '默认协议'}",
                "account": account,
                "connections": 1 if connected else 0,
                "show_connections": False,
            })

        return cards

    def _last_error(self) -> dict[str, Any] | None:
        for record in reversed(logmod.BUFFER.tail(300)):
            if record.level >= logmod.ERROR:
                return record.to_dict()
        return None

    def now(self) -> int:
        return int(time.time())

    def context(self, account: str = "") -> ActionContext:
        return ActionContext(
            account=str(account or "").strip(),
            runtime=self,
            transport=self.transport,
            config=self.config,
            store=self.store,
            rkey=self.rkey,
            media=self.media,
            # 传视图而不是快照：动作执行期间账号可能切换/重登，快照会让
            # ctx.self_id 停在旧账号上（多实例下尤其明显）。
            login=_LoginView(self),
            cache=self.cache,
        )

    # ---------------------------------------------------------------- lifecycle

    async def start(self, *, serve: bool = True) -> None:
        # First startup fact: the platform read synchronously at package import.
        # Every later branch (QQNT acquisition, sessions, fetch windows) must use
        # this instead of re-deriving the host OS.
        log.info("runtime environment", platform=PLATFORM)
        signature_mode = self.config.transport.mode.lower() == "signature"
        if signature_mode:
            await self._start_signature(serve=serve)
            return
        # Clear the session port overrides before anything starts.
        #
        # The operator wants that file to be scratch space for the current run: pins from a previous
        # run must not silently apply to a session that has since been recreated. Clearing it here,
        # before any session is launched, means a pin written through the UI during this run survives
        # until the next start.
        try:
            from . import headless as _headless

            # The queues and event streams are transport: nothing in them outlives the process that wrote them.
            # Left in place, the event streams are replayed from offset zero (every message stored again) and an
            # unanswered task is retried against a session that has since restarted.
            # Use the same root as the reader. Test isolation redirects this seam; bypassing it
            # deleted a live session's queues while the isolated pytest runtime was starting.
            cleared = await asyncio.to_thread(_headless.reset_queue_files, _pipe_event_root(self.config))
            if cleared.get("files") or cleared.get("dirs"):
                log.info("cleared the queue and event files", files=cleared.get("files", 0),
                         dirs=cleared.get("dirs", 0))

            _headless.reset_port_override()
            # `Pipe/dll/` is deliberately NOT cleared here.
            #
            # It is the session list: one directory per session, holding that session's DLL copy and its
            # port. Wiping it on startup would erase the record of every session, including the ports they
            # were given, so nothing would be left to show or to close. Leaving it means sessions survive a
            # restart as entries whose process is gone -- which is what the list should say.
        except Exception as exc:  # noqa: BLE001 - a scratch file must not stop startup
            log.warn("session port override reset failed", error=f"{type(exc).__name__}: {exc}")

        # Trim the message cache once, here, rather than on every insert.
        #
        # A per-insert prune turns the retention limit into a hard ceiling that eats history as it is written; the
        # operator asked for "the cache is cleaned when QSICK starts", so a long-running session keeps what it
        # recorded until the next restart. Both stores are trimmed because both can be the one holding the cache.
        for label, store in (("cache", self.cache_store), ("instance", self.store)):
            try:
                removed = await asyncio.to_thread(store.prune)
                if removed:
                    log.info("pruned the message store at startup", store=label, removed=int(removed or 0))
            except Exception as exc:  # noqa: BLE001 - a full disk must not stop startup
                log.warn("startup prune failed", store=label, error=f"{type(exc).__name__}: {exc}")
            cleaner = getattr(store, "prune_placeholders", None)
            if callable(cleaner):
                try:
                    removed = await asyncio.to_thread(cleaner)
                    if removed:
                        log.info("removed empty message placeholders at startup",
                                 store=label, removed=int(removed or 0))
                except Exception as exc:  # noqa: BLE001
                    log.warn("startup placeholder cleanup failed", store=label,
                             error=f"{type(exc).__name__}: {exc}")

        await self.transport.start()
        # 先同步传输层已经知道的逐实例状态（headless 场景）。
        #
        # 顺序很重要：``transport.login`` 返回的是"活动实例"的那一份，把它
        # 当成主实例状态写下去，会把 C0 真实的 uin 覆盖成 C1 的——实测
        # `_logins == {'C0': '222', 'C1': '222'}`，两个实例串号。
        # 所以先按实例铺好，再决定主实例。
        sync = getattr(self.transport, "logins", None)
        per_instance = callable(sync)
        if per_instance:
            for name, state in sync().items():
                self._logins[name] = state
        # 单通道载具（mock/pipe）只有一份状态，直接采用它的。
        #
        # 判断依据必须是"有没有逐实例能力"，而不是"``_logins`` 是不是空的"：
        # ``__init__`` 里 setter 已经写入过 C0 的空状态，用空判断永远为假，
        # mock 模式的登录信息就再也没机会进来，``info()['online']`` 一直是 0。
        if not per_instance:
            self.login = self.transport.login
        elif not self._primary_instance:
            # 有逐实例状态但还没确定主实例：挑一个已登录的，而不是无条件覆盖。
            for name, state in self._logins.items():
                if state.logged_in:
                    self._primary_instance = name
                    break
        self.mapper.self_id = self.self_id
        if self.config.plugins.enabled:
            await self.plugins.load_all()
        self._tasks.append(asyncio.create_task(self._consume(), name="qsick-consume"))
        # In normal mode the signature manager is no longer the primary
        # transport, so its login/message events need their own consumer.
        # Signature mode consumes the same events through SignatureTransport.
        self._tasks.append(asyncio.create_task(
            self._consume_signature(), name="qsick-consume-signature"))
        self._tasks.append(asyncio.create_task(self._heartbeat(), name="qsick-heartbeat"))
        # Pipe sessions report messages to a file rather than pushing them here, so something has to
        # read it. Without this task a pipe session could call every action but never deliver a message:
        # the injected side has no HTTP callback into QSICK, only the task queue it reads from.
        #
        # The cutoff is read here, synchronously, before the task can run: everything already in the stream
        # belongs to a previous run. Reading it inside the coroutine would race with anything appended
        # between `create_task` and its first iteration.
        from . import headless as _headless_mod

        # Rotate the event stream before anything opens it.
        #
        # Nothing prunes this file: every session appends to it for as long as it runs, and a busy account had it
        # at 9 MB after a day of testing. Rotation happens here, at start-up, because this is the one moment with
        # no writer -- renaming a file another process is appending to would either fail or silently redirect its
        # writes into the renamed handle.
        try:
            _headless_mod.rotate_pipe_events(_pipe_event_root(self.config))
        except Exception as exc:  # noqa: BLE001 - an unrotated log is not a reason to refuse to start
            log.debug("could not rotate the pipe event stream", error=str(exc))

        try:
            pipe_start = _headless_mod.pipe_event_offset(_pipe_event_root(self.config))
        except Exception as exc:  # noqa: BLE001 - falling back to 0 replays history, which still works
            log.debug("could not locate the end of the pipe event stream", error=str(exc))
            pipe_start = 0
        if not signature_mode:
            self._tasks.append(asyncio.create_task(
                self._poll_pipe_events(pipe_start), name="qsick-pipe-events"))
        if self.config.plugins.enabled and self.config.plugins.watch:
            self._tasks.append(asyncio.create_task(self._watch_plugins(), name="qsick-plugins"))
        if serve:
            await self._start_servers()
        # Find out which accounts are logged in before deciding anything.
        #
        # Asking is necessary, not convenient: a pipe session reports nothing on its own, so an account that
        # logged in before this process started is invisible until it happens to send a message. Probing here
        # makes a restart adopt the sessions that are already running instead of waiting for traffic.
        if not signature_mode:
            try:
                await self.learn_session_accounts(reason="startup")
            except Exception as exc:  # noqa: BLE001 - startup must not fail over a probe
                log.debug("startup account probe failed", error=str(exc))
        # Network listeners follow the accounts that are logged in. Anything already logged in gets its
        # profiles activated now.
        #
        # `force`: with nothing logged in the account set is empty and unchanged, which would look like
        # "nothing to do". But the config still carries whatever the previous run left in `qsick.json`, so the
        # listener flags and reverse URLs have to be cleared explicitly -- otherwise a stale reverse client
        # would still be described as configured and the first login would have to reconcile it.
        await self.sync_account_network(force=True, reason="startup")
        # The account watcher always runs.
        #
        # It is not part of the auto-start opt-in: it is what keeps the network config truthful about which
        # sessions are logged in, and an installation that never auto-starts anything still needs a session it
        # started by hand to activate its connection -- and to lose it when it logs out.
        self._tasks.append(asyncio.create_task(
            self._watch_account_network(), name="qsick-net-watch"))
        # 客户端已经放进 headlessClient/Pipe 时，启动即接管为 pipe 实例（只写元数据，
        # 不复制、不下载）；没有客户端就什么都不做，等 manager 放好再重启。
        try:
            from .headless import HeadlessManager

            await asyncio.to_thread(
                HeadlessManager(self.config.headless_root).ensure_pipe_client)
        except Exception as exc:  # noqa: BLE001 - 接管失败不能拖垮启动
            log.warn("pipe 客户端接管失败", error=f"{type(exc).__name__}: {exc}")
        if self.config.headless_auto_start:
            self._tasks.append(asyncio.create_task(self._auto_headless(), name="qsick-headless"))
        if self.config.pipe_auto_start and self.config.pipe_auto_start_session:
            self._tasks.append(asyncio.create_task(
                self._auto_pipe_session(), name="qsick-pipe-autostart"))
        # The dashboard's history has to have been collecting before anyone opens the page -- a chart that starts
        # when you look at it shows nothing, which is the one thing it must not do.
        if metricsmod.available():
            self._metrics_task = asyncio.create_task(self._metrics_loop(), name="qsick-metrics")
            self._tasks.append(self._metrics_task)
        # Always started, unlike the metrics sampler: loop lag is the measurement that tells a
        # consumer's "pong was late" apart from "that subsystem is slow", and it must be available
        # even where psutil is missing.
        self._tasks.append(asyncio.create_task(self._loop_lag_loop(), name="qsick-loop-lag"))
        # "auto login" means the saved signature session should be picked up on
        # boot in normal mode too, just as it is in signature mode.  Wait one
        # loop turn first so the event consumer above has entered its stream
        # before an engine can emit an immediate login callback.
        if self.signature.configured and self.signature.config.auto_login:
            await asyncio.sleep(0)
            try:
                await self.signature.start()
            except Exception as exc:  # noqa: BLE001 - injected instances must still run
                log.warn(
                    "signature auto-start failed",
                    error=f"{type(exc).__name__}: {exc}",
                )
        log.info(
            "runtime started",
            transport=self.transport.name,
            uin=self.login.uin,
            actions=len(self.registry._actions),
            plugins=len(self.plugins._loaded),
        )

    async def _start_signature(self, *, serve: bool) -> None:
        """Signature-mode startup that never touches QQNT/pipe state.

        The ordinary startup path performs pipe-session bookkeeping (queue
        reset, event-file rotation/polling, client takeover, auto-start).  None
        of that exists in signature mode, so this path repeats only the shared
        runtime pieces and skips the hook-specific work entirely.
        """
        for label, store in (("cache", self.cache_store), ("instance", self.store)):
            try:
                removed = await asyncio.to_thread(store.prune)
                if removed:
                    log.info("pruned the message store at startup", store=label, removed=int(removed or 0))
            except Exception as exc:  # noqa: BLE001
                log.warn("startup prune failed", store=label, error=f"{type(exc).__name__}: {exc}")
            cleaner = getattr(store, "prune_placeholders", None)
            if callable(cleaner):
                try:
                    removed = await asyncio.to_thread(cleaner)
                    if removed:
                        log.info("removed empty message placeholders at startup",
                                 store=label, removed=int(removed or 0))
                except Exception as exc:  # noqa: BLE001
                    log.warn("startup placeholder cleanup failed", store=label,
                             error=f"{type(exc).__name__}: {exc}")

        await self.transport.start()
        # A signature login can complete before the event consumer starts; the
        # transport exposes its current state so startup adopts it either way.
        for name, state in self.transport.logins().items():
            self._logins[name] = state
        if not self._primary_instance:
            for name, state in self._logins.items():
                if state.logged_in:
                    self._primary_instance = name
                    break
        self.mapper.self_id = self.self_id
        if self.config.plugins.enabled:
            await self.plugins.load_all()
        self._tasks.append(asyncio.create_task(self._consume(), name="qsick-consume"))
        self._tasks.append(asyncio.create_task(self._heartbeat(), name="qsick-heartbeat"))
        if self.config.plugins.enabled and self.config.plugins.watch:
            self._tasks.append(asyncio.create_task(self._watch_plugins(), name="qsick-plugins"))
        if serve:
            await self._start_servers()
        await self.sync_account_network(force=True, reason="startup")
        self._tasks.append(asyncio.create_task(
            self._watch_account_network(), name="qsick-net-watch"))
        if metricsmod.available():
            self._metrics_task = asyncio.create_task(self._metrics_loop(), name="qsick-metrics")
            self._tasks.append(self._metrics_task)
        self._tasks.append(asyncio.create_task(self._loop_lag_loop(), name="qsick-loop-lag"))
        log.info(
            "runtime started",
            transport=self.transport.name,
            uin=self.login.uin,
            actions=len(self.registry._actions),
            plugins=len(self.plugins._loaded),
        )

    async def _auto_pipe_session(self) -> None:
        """Launch the one pipe session the operator nominated for startup.

        Deliberately narrow:

        * only the session whose id is stored. Launching "a" session would create a second one alongside the
          configured one, with a new id and a new port, which is never what "start this session on boot" means.
        * a session that is already running is left alone. Restarting it would interrupt a live login and a
          live connection for no reason.
        * a missing directory is reported and nothing is launched: the operator's choice refers to a session
          that no longer exists, and inventing one under a different id would silently change their config.
        """
        from . import headless as headless_mod

        tmp_id = str(self.config.pipe_auto_start_session or "").strip()
        if not tmp_id:
            return
        try:
            sessions = await asyncio.to_thread(headless_mod.read_session_dirs)
        except Exception as exc:  # noqa: BLE001 - a broken session list must not fail startup
            log.warn("pipe auto-start could not read the session list", error=str(exc))
            return
        target = next((item for item in sessions if str(item.get("tmp_id")) == tmp_id), None)
        if target is None:
            log.warn("pipe auto-start: the chosen session does not exist", tmp_id=tmp_id)
            return
        port = int(target.get("nowport") or target.get("port") or 0)
        probe = await asyncio.to_thread(headless_mod.probe_session_login, port) if port else {}
        if probe.get("running"):
            log.info("pipe auto-start: session is already running", tmp_id=tmp_id, port=port)
            return
        if self._headless_manager is None:
            from .headless import HeadlessManager

            self._headless_manager = HeadlessManager(self.config.headless_root)
        try:
            result = await asyncio.to_thread(
                self._headless_manager.start_session, port, self.config.webui.port, tmp_id)
            log.info("pipe auto-start launched the session", tmp_id=tmp_id, port=port,
                     pid=(result or {}).get("pid"))
        except Exception as exc:  # noqa: BLE001 - startup must not die over this
            log.warn("pipe auto-start failed", tmp_id=tmp_id, error=f"{type(exc).__name__}: {exc}")

    async def _auto_headless(self) -> None:
        """按实例的 autoStart 开关拉起实例，绝不自作主张。

        三条刻意的约束：

        * **不自动启动任何实例**：QSICK 起来时只有服务在听端口，QQ 一个都不拉起。
          每个实例是否随启动自开，由账户管理页的开关逐实例决定（``autoStart``）。
        * **首次初始化建一个 pipe 实例**：设备上一个实例都没有时，创建 pipe 实例并
          打开它的 autoStart，这样刚拿到项目的人立刻有可用的客户端。
        * **pipe 只保留一个**：QQ 客户端本身支持多开，但 pipe 实例共用同一份系统
          配置的数据根，多开会互相争抢登录态，所以全局只留一个。

        全部过程不阻塞核心：任何一步失败只记日志。
        """
        try:
            from .headless import HeadlessManager

            manager = HeadlessManager(self.config.headless_root)
            self._headless_manager = manager
            if not self.config.headless_auto_start:
                return


            for item in manager.instances():
                if not item.get("autoStart") or item.get("running"):
                    continue
                try:
                    account = await asyncio.to_thread(
                        manager.start, item["id"], self.config.webui.port)
                    log.info("实例已自动启动", instance=item["id"],
                             phase=account.get("phase"))
                except Exception as exc:  # noqa: BLE001 - 一个实例失败不能拖垮其它
                    log.warn("实例自动启动失败", instance=item["id"],
                             error=f"{type(exc).__name__}: {exc}")
            self._headless_started = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - headless is optional
            log.warn("实例自动启动流程失败", error=f"{type(exc).__name__}: {exc}")

    def _spawn_server(self, app: Any, host: str, port: int, label: str) -> uvicorn.Server:
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                log_level="warning",
                lifespan="off",
                access_log=False,
            )
        )
        async def serve() -> None:
            try:
                await server.serve()
            except SystemExit as exc:
                # A failed bind (commonly "port already in use") makes uvicorn call sys.exit() in
                # its own task. If that SystemExit is left in the task, asyncio may cancel the
                # unrelated request task currently awaiting the listener, and the WebUI turns a
                # simple profile toggle into a bare 500 response. Catch it here and remember why.
                self._server_task_errors[server] = (
                    f"启动失败（退出码 {getattr(exc, 'code', '?')}，端口可能已被占用）"
                )
                log.warn("server exited during startup", kind=label, host=host, port=port,
                         code=getattr(exc, "code", None))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - an unexpected server failure must stay in its task
                self._server_task_errors[server] = f"{type(exc).__name__}: {exc}"
                log.warn("server task failed", kind=label, host=host, port=port,
                         error=f"{type(exc).__name__}: {exc}")
        task = asyncio.create_task(serve(), name=f"qsick-uvicorn-{label}-{port}")
        self._tasks.append(task)
        self._server_tasks[server] = task
        self._servers.append(server)
        return server

    async def _start_servers(self) -> None:
        # The WebUI always starts: it is how the operator sees state and configures everything else, so
        # gating it on a login would leave no way in.
        #
        # The message-cache ingress is unconditional: it is a data feed, not a bot, and it has nothing to answer
        # that depends on an account. Failing to bind it must not stop the rest of the runtime.
        cache_config = self.config.message_cache
        if cache_config.enabled and int(cache_config.port or 0) > 0:
            try:
                from .cache_server import create_app as create_cache_app

                self._spawn_server(create_cache_app(self), str(cache_config.host or "127.0.0.1"),
                                   int(cache_config.port), "cache")
                self._cache_started = True
                log.info("message cache listening", host=cache_config.host, port=int(cache_config.port))
            except Exception as exc:  # noqa: BLE001 - a bad port must not take the runtime down
                log.warn("could not start the message cache listener", error=str(exc))

        # The OneBot listener is deliberately NOT started here. It follows the logged-in accounts (see
        # `sync_account_network`), because a listener with no account behind it answers nothing and looks
        # like a working integration until the first action fails.
        from .webui.app import create_app as create_webui_app

        self._serving = True
        self._spawn_server(create_webui_app(self), self.config.webui.host, self.config.webui.port, "webui")
        await asyncio.sleep(0.2)
        for server in self._servers:
            if not getattr(server, "started", False):
                log.warn("server not confirmed started yet", port=server.config.port)
            else:
                log.info("server listening", port=server.config.port)

    async def restart_onebot(self, listeners: list[Any] | None = None) -> bool:
        """Re-bind every configured protocol listener, one per `(host, port)`.

        `listeners` comes from `network_profiles.derive_listeners`. With no argument the flat
        `config.onebot` view is used, preserving the embedded/test call pattern.
        """
        previous = list(self._onebot_servers)
        if self._onebot_server is not None and self._onebot_server not in previous:
            previous.append(self._onebot_server)
        self.last_onebot_errors = []
        for server in previous:
            task = self._server_tasks.pop(server, None)
            server.should_exit = True
            if task is not None:
                try:
                    await asyncio.wait_for(task, timeout=10)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                    task.cancel()
                if task in self._tasks:
                    self._tasks.remove(task)
            self._server_task_errors.pop(server, None)
            if server in self._servers:
                self._servers.remove(server)
        self._onebot_server = None
        self._onebot_servers = []

        if listeners is None:
            listeners = [self.config.onebot] if (
                self.config.onebot.enable_http or self.config.onebot.enable_ws
                or self.config.onebot.enable_sse) else []
        self._onebot_listeners = list(listeners)
        if not listeners:
            return False

        http_log = logmod.get_logger("OneBot.HTTP")
        started_count = 0
        for listener in listeners:
            endpoints = [name for name, on in (("http", listener.enable_http),
                                               ("ws", listener.enable_ws),
                                               ("sse", listener.enable_sse)) if on]
            if not endpoints:
                continue
            server = self._spawn_server(
                create_onebot_app(self, listener), listener.host, listener.port, "onebot"
            )
            task = self._server_tasks.get(server)
            for _ in range(30):
                if getattr(server, "started", False):
                    break
                if task is not None and task.done():
                    break
                await asyncio.sleep(0.1)
            self._onebot_servers.append(server)
            if self._onebot_server is None:
                self._onebot_server = server
            started = bool(getattr(server, "started", False))
            started_count += int(started)
            detail = f"{listener.host}:{listener.port}"
            if started:
                log.info("onebot listener restarted", host=listener.host, port=listener.port)
                http_log.info("onebot listener ready", host=listener.host, port=listener.port,
                              endpoints=",".join(endpoints), http_protocol=listener.http_protocol,
                              ws_protocol=listener.ws_protocol)
            else:
                reason = self._server_task_errors.get(server) or "启动超时或端口被占用"
                message = f"{detail} 无法监听：{reason}"
                self.last_onebot_errors.append(message)
                log.warn("onebot listener did not start", host=listener.host, port=listener.port,
                         error=reason)
                http_log.error("onebot listener failed to bind", address=detail,
                               endpoints=",".join(endpoints), error=reason)
        return started_count == len(self._onebot_servers) and started_count > 0

    def _server_protocol(self, kind: str, path: str = "") -> str:
        """Which protocol a server-side connection speaks.

        服务端端口只有一套路由（`config.onebot` 那一个），但配置里可以有同 kind 的多条记录，
        各自选了协议。规则按"越具体越优先"：

        1. kind 与 path 都匹配的启用配置；
        2. 只有 kind 匹配的启用配置；
        3. 都没有 -> 默认协议。

        取第一个匹配而不是合并：一条连接只能说一种协议。多条同 kind 配置各选不同协议时，
        只有第一条真正决定这条连接说什么——这是这套配置模型的固有限制，写在这里而不是
        让它静默发生。
        """
        if not kind:
            return self.pipelines.default()
        wanted = str(path or "").strip()
        matched_kind = ""
        try:
            for profile in netprofiles.load(self.config):
                if not profile.get("enabled") or profile.get("kind") != kind:
                    continue
                chosen = protocol_of(profile, self.pipelines.default())
                if wanted and str(profile.get("path") or "").strip() == wanted:
                    return chosen
                if not matched_kind:
                    matched_kind = chosen
        except Exception as exc:  # noqa: BLE001 - 配置读不出来时用默认协议，别拒绝连接
            log.warn("could not resolve server protocol from the profile store", kind=kind, error=str(exc))
        return matched_kind or self.pipelines.default()

    def _reverse_targets(self) -> list[tuple[str, str, bool, str, str]]:
        """`(url, account, report_self_message)` for every reverse connection that should exist now.

        A reverse connection belongs to one account: its handshake names that account, and only that account's
        events travel over it. The profile store is the source, because ownership is written there; the flat
        `reverse_ws_urls` list is kept as a fallback for a configuration that predates the store.

        `report_self_message` travels with the target because the decision is per profile: it used to be stored
        and never read, so the switch did nothing, and one filtered stream for everybody could not let two
        profiles disagree -- which is exactly what the option is for. The legacy fallback has no per-profile
        option, so it keeps reporting everything.

        This is not cosmetic. With a flat URL list every connection received every account's events, so a
        consumer holding bots for two accounts discarded the ones whose `self_id` it did not expect
        ("找不到对应Bot，忽略消息"), and the reply it then attempted was built against the wrong account.
        """
        from . import network_profiles as netprofiles

        targets: list[tuple[str, str, bool, str, str, str]] = []
        try:
            for account in self._active_accounts():
                for profile in netprofiles.load_for(self.config, account):
                    if profile.get("kind") != "ws_client" or not profile.get("enabled"):
                        continue
                    url = str(profile.get("url") or "").strip()
                    if url.startswith(("ws://", "wss://")):
                        targets.append((
                            url,
                            account,
                            bool(profile.get("report_self_message")),
                            # 这条连接说什么协议，由它的配置决定。以前这个字段被读出来就丢了，
                            # 于是所有反向连接收到的 JSON 一模一样。
                            protocol_of(profile, self.pipelines.default()),
                            str(profile.get("id") or ""),
                            # Token the upstream requires. Empty means "fall back to the global
                            # access_token", which is what every reverse connection used before.
                            str(profile.get("token") or "").strip(),
                        ))
        except Exception as exc:  # noqa: BLE001 - a broken store must not stop the runtime starting
            log.warn("could not read reverse ws targets from the profile store", error=str(exc))
        if targets:
            return targets
        # 老配置没有 profile，也就没有协议和 token：留空表示"用默认"。
        return [(str(url).strip(), "", True, "", "", "")
                for url in self.config.onebot.reverse_ws_urls if str(url).strip()]

    async def reload_reverse(self) -> bool:
        """Drop the current Reverse WS task and reconnect with the current URLs."""
        targets = self._reverse_targets()
        # Keep a working connection when the target set is unchanged.
        #
        # This runs on every login transition, and rebuilding unconditionally dropped the consumer's socket
        # mid-request. Its pending-request table is per-connection, so the answers already in flight arrived on
        # the replacement connection where nothing was waiting for them -- the consumer logged them as
        # "未知消息" and then timed out re-asking. Reconnecting is only justified when the set of connections
        # actually changes.
        current = getattr(self.reverse, "targets", None)
        if current is not None and sorted(current) == sorted(targets) and self.reverse.alive():
            return bool(targets)
        await self.reverse.stop()
        self.reverse = ReverseWebSocketClient(
            self,
            targets,
            self.config.onebot.reverse_reconnect_seconds,
        )
        if targets:
            self.reverse.start()
            return True
        return False

    async def apply_network(self) -> dict[str, Any]:
        onebot = await self.restart_onebot()
        reverse = await self.reload_reverse()
        enabled = (
            self.config.onebot.enable_http
            or self.config.onebot.enable_ws
            or self.config.onebot.enable_sse
        )
        self.last_network_apply = {
            "onebot": onebot,
            "onebot_enabled": enabled,
            "reverse_ws": reverse,
            "at": time.time(),
        }
        log.info("network settings applied", onebot=onebot, reverse_ws=reverse)
        return self.last_network_apply

    # ------------------------------------------------------- per-account network

    #: 成员事实缓存的上限。一个号能见到的成员数量级是"所有群的人数"，几万足够，超出淘汰最早的
    #: —— 它只是为了让事件里的 sender 少一次查询，不是账本。
    MEMBER_FACTS_MAX = 20000

    def note_members(self, account: Any, group_id: Any, members: Any) -> int:
        """记住一批成员事实（nickname/card/role/sex/age/level/title）。

        这些字段**只**出现在群成员列表/成员详情里；消息事件里没有，所以事件想带上它们就得有人
        先查过一次。这里在每次成员查询返回时顺手记下，之后同一个人的消息事件就能补上。

        键里带账号：同一个群被两个号看到时，两份成员数据是各自会话的事实。
        """
        key_account = str(account or "").strip()
        try:
            group = int(group_id)
        except (TypeError, ValueError):
            return 0
        if not key_account or group <= 0 or not isinstance(members, (list, tuple)):
            return 0
        stored = 0
        table = self._member_facts
        for row in members:
            if not isinstance(row, dict):
                continue
            uin = row.get("user_id", row.get("uin"))
            try:
                number = int(uin)
            except (TypeError, ValueError):
                continue
            if number <= 0:
                continue
            facts = {
                "nickname": row.get("nickname"),
                "sex": row.get("sex"),
                "age": row.get("age"),
                "level": row.get("level"),
                "title": row.get("title", row.get("special_title")),
                # 名片也记下来：群名片变更事件（`notice/group_card`）靠它比较前后值。
                "card": row.get("card"),
                "role": row.get("role"),
            }
            if all(value in (None, "", 0) for value in facts.values()):
                continue
            key = (key_account, group, number)
            table.pop(key, None)          # 重新插入以刷新淘汰顺序
            table[key] = facts
            stored += 1
        while len(table) > self.MEMBER_FACTS_MAX:
            table.pop(next(iter(table)))
        return stored

    def observe_card(self, account: Any, group_id: Any, uin: Any, card: Any) -> str | None:
        """记下消息里带来的群名片；有变化时返回**旧名片**，否则返回 None。

        群名片变更没有独立通知：QQ 不会为"某人改了名片"发事件，只能从**消息自带的当前名片**与
        已知旧值比较出来（参考实现的 `parseCardChangedEvent` 就是这么做）。所以：

        * 只有这个成员被查过成员列表/成员详情、缓存里有旧名片时，才判得出变更——尽力而为，
          查不到就当没变化，**不猜**；
        * 旧值是空串（没设过名片）时不算变更：从"无"到"有"在客户端看来不是一次改名事件。
        """
        current = str(card or "").strip()
        if not current:
            return None
        try:
            key = (str(account or "").strip(), int(group_id), int(uin))
        except (TypeError, ValueError):
            return None
        if not key[0] or key[1] <= 0 or key[2] <= 0:
            return None
        entry = self._member_facts.get(key)
        if entry is None:
            self._member_facts[key] = {"card": current}
            while len(self._member_facts) > self.MEMBER_FACTS_MAX:
                self._member_facts.pop(next(iter(self._member_facts)))
            return None
        previous = entry.get("card")
        entry["card"] = current
        if isinstance(previous, str) and previous.strip() and previous != current:
            return previous
        return None

    def member_facts(self, account: Any, group_id: Any, uin: Any) -> dict[str, Any] | None:
        """取一个成员的事实；没有就返回 None（调用方据此**不写**那几个字段）。"""
        try:
            key = (str(account or "").strip(), int(group_id), int(uin))
        except (TypeError, ValueError):
            return None
        return self._member_facts.get(key)

    def account_status(self, account: Any) -> dict[str, Any]:
        """One account's status, from the snapshot the WebUI renders.

        The single place this question is answered: `get_status` (OneBot), the heartbeat's
        `status` block and the accounts page all end up here, so they cannot disagree the way
        an aggregate view and a per-session row used to.

        Falls back to the login map for a runtime with no session rows (another transport), and
        reports "not online" for an account nothing knows about -- an absent session is not
        evidence of being online.
        """
        wanted = str(account or "").strip()
        number = int(wanted) if wanted.isdigit() else 0
        for row in self.session_rows():
            if str((row.get("account") or {}).get("uin") or "") != wanted:
                continue
            logged_in = bool(row.get("logged_in"))
            return {
                # `online` means "this account can be used": a session that is up but not logged
                # in is not online, whatever its connection state says.
                "online": bool(row.get("running")) and logged_in,
                "good": logged_in,
                "user_id": number,
                "nickname": str((row.get("account") or {}).get("nickname") or ""),
            }
        for state in self._logins.values():
            if str(getattr(state, "uin", "")) != wanted:
                continue
            logged_in = bool(state.logged_in)
            return {
                # `LoginState.online` defaults to True and is only cleared on logout, so it must be
                # combined with `logged_in`.
                "online": logged_in and bool(state.online),
                "good": logged_in,
                "user_id": number,
                "nickname": str(state.nickname or ""),
            }
        return {"online": False, "good": False, "user_id": number, "nickname": ""}

    def _active_accounts(self) -> list[str]:
        """Accounts that are logged in right now.

        The answer comes from the session rows the WebUI renders, so the overview and the accounts page
        cannot disagree. Before this, the rows said one thing (a session is logged in) and this said
        another (the login map, which is event-driven and keeps an account after its session goes away).

        Falls back to the login map when there are no session rows at all -- a runtime served by another
        transport still records logins there, and an empty list would read as "nothing is logged in".
        """
        accounts: set[str] = set()
        # The signature transport owns one account whose login state is not a
        # pipe session row.  It can also be reached through the _logins
        # fallback below, but inclusion here keeps it visible in the mixed
        # account views the WebUI builds.
        signature = getattr(self, "signature", None)
        signature_row = signature.online_row() if signature is not None else None
        if signature_row and str(signature_row.get("qq") or "").strip():
            accounts.add(str(signature_row["qq"]))
        for row in self.session_rows():
            if not row.get("logged_in"):
                continue
            uin = str((row.get("account") or {}).get("uin") or "").strip()
            if uin and uin != "0":
                accounts.add(uin)
        if accounts:
            return sorted(accounts)
        for state in self._logins.values():
            if not state.logged_in:
                continue
            uin = str(state.uin or "").strip()
            if not uin or uin == "0":
                continue
            accounts.add(uin)
        return sorted(accounts)

    def _persist_network_profiles(self, profiles: list[dict[str, Any]]) -> None:
        """Write the profile store the first time an account logs in.

        The operator's rule is "look up the account's network config when it logs in; if there is none, create
        an empty json". This is that step, and it has to be careful about what "none" means:

        * nothing configured anywhere -> the derived set is empty and `[]` is written, so nothing activates
          for an account that has not been configured. That is the other half of the requirement.
        * `qsick.json` already describes listeners -> `load()` derives those into profiles, and they are
          written out as they are. Writing `[]` over them instead would silently stop a reverse connection
          that worked before the operator ever opened the settings page, which is the opposite of helpful.

        Only writes when the file is absent: an existing store is the operator's and is never touched here.
        """
        # Any layout counts as "the operator has a store": judging by the legacy file name alone recreated that
        # file on every start once profiles moved into per-account files, leaving a second copy of the truth.
        if netprofiles.store_exists(self.config):
            return
        try:
            # Defaults derived from `qsick.json` are owned by the instance name (`C0`). Writing them out that way
            # persists an owner nobody has, and an ownerless profile is activated for whichever account is
            # serving -- the leak the per-account layout exists to prevent. With a single signed-in account the
            # adoption is unambiguous, so the profile is filed under that account instead.
            #
            # The instance does not have to be the signed-in one: the defaults carry `C0` whether or not anything
            # is logged in on `C0`, so keying the rewrite on the login registry missed every default profile.
            active = self._active_accounts()
            sole_owner = active[0] if len(active) == 1 else ""
            instance_names = {str(name) for name in self._logins} | {netprofiles.DEFAULT_INSTANCE}
            adopted: list[dict[str, Any]] = []
            for profile in profiles:
                item = dict(profile)
                if sole_owner and str(item.get("instance") or "") in instance_names:
                    item["instance"] = sole_owner
                adopted.append(item)
            # `save` writes one file per owning account, which is the layout the settings page reads. Writing the
            # legacy single file here instead produced a store the page never opens again.
            netprofiles.save(self.config, adopted)
            log.info("created the network profile store",
                     path=str(self.config.path(netprofiles.PROFILE_DIR)), profiles=len(adopted))
        except OSError as exc:  # noqa: BLE001 - a missing store is not fatal, load() falls back
            log.warn("could not create the network profile store", error=str(exc))

    def _network_profiles_for(self, accounts: list[str],
                              profiles: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Every profile owned by one of `accounts`, de-duplicated by id.

        A profile's owner is either a QQ number (what the settings page writes, because one connection cannot
        belong to two accounts) or an instance name (`C0`, which is what the built-in defaults carry). Both
        must match, and an instance name counts as the account currently logged in on it -- otherwise the
        default profiles would never match anything and the listener they describe would silently never open.

        `profiles` lets a caller resolve a *candidate* set it is about to save. Without it the store is
        re-read from disk, which is right for the running state and wrong for validating a save that has
        not happened yet: the new profile would not be in the reloaded list, so nothing about it would be
        checked -- including the path collision the settings page rejects.

        Only logged-in accounts contribute: a profile for an account that is offline must not keep a listener
        open.
        """
        wanted = set(accounts)
        for instance, state in self._logins.items():
            if state.logged_in and str(state.uin or "") in wanted:
                # The instance name is an alias for this account right now.
                wanted.add(str(instance))
        # A store that does not exist yet means every profile was *derived* from the single global config
        # (`qsick.json`), not written by an account. Those are not attributable to one account, so they are
        # adopted by whichever accounts are logging in -- otherwise the first login would persist an empty
        # store and silently drop a reverse connection that was working before anyone opened the settings page.
        #
        # A caller passing a candidate set has already loaded it, so the question does not arise there.
        adopting_defaults = profiles is None and not netprofiles.store_exists(self.config)
        merged: dict[str, dict[str, Any]] = {}
        for profile in (netprofiles.load(self.config) if profiles is None else profiles):
            owner = str(profile.get("instance") or profile.get("account") or netprofiles.DEFAULT_INSTANCE)
            if owner not in wanted and not adopting_defaults:
                continue
            key = str(profile.get("id") or f"{profile.get('kind')}:{profile.get('port') or profile.get('url')}")
            merged[key] = dict(profile)
        return list(merged.values())

    def _settle_accounts(self, accounts: list[str]) -> tuple[list[str], float | None]:
        """Split `accounts` into the ones old enough to serve, and how long until the rest are.

        A session reports itself logged in well before its client is usable: the login frame arrives, then the
        listener attaches, then the message services come up. Activating a network config on the first of those
        means binding listeners for an account that cannot answer yet -- and every consumer action during that
        window fails with "Data Not Existed" or times out. Five seconds is enough for a normal login to settle
        and short enough that nobody waits for it.

        An account only counts as young the first time it is seen: the registry is dropped when the account goes
        away, so a re-login waits again while a later sync does not.
        """
        now = time.monotonic()
        for account in list(self._login_seen_at):
            if account not in accounts:
                self._login_seen_at.pop(account, None)
        mature: list[str] = []
        wait: float | None = None
        for account in accounts:
            seen = self._login_seen_at.setdefault(account, now)
            remaining = network_activation_delay(self.config) - (now - seen)
            if remaining <= 0:
                mature.append(account)
            elif wait is None or remaining < wait:
                wait = remaining
        return mature, wait

    def _schedule_network_activation(self, delay: float) -> None:
        """Run one `sync_account_network` after `delay`, unless one is already scheduled.

        Not debounced by resetting: `sync_account_network` reads live state, so a single pending run covers every
        transition that happened before it fires. Resetting would let a busy login postpone activation forever.
        """
        if self._network_timer is not None and not self._network_timer.done():
            return

        async def run() -> None:
            await asyncio.sleep(max(0.0, delay))
            await self.sync_account_network(reason="login settled")

        self._network_timer = asyncio.create_task(run(), name="qsick-net-activate")

    async def sync_account_network(self, *, force: bool = False, reason: str = "",
                                   settle: bool = True) -> dict[str, Any]:
        """Bring the network listeners in line with which accounts are logged in.

        Called on every login transition (and by the network settings page after a save). The rule it
        implements:

        * an account that just logged in has its profiles read and activated -- but only after it has been
          logged in for `NETWORK_ACTIVATION_DELAY` seconds, see `_settle_accounts`
        * an account that is not logged in contributes nothing, so nothing is listening for it
        * when the last logged-in account that had profiles goes away, the listener is closed

        `force` re-applies even when the account set looks unchanged, which is what the settings page needs
        after editing a profile. `settle=False` skips the activation delay, which that same page wants: the
        operator clicked save, so waiting five seconds to honour it would just look broken.

        Everything runs under one lock: two accounts logging in at the same instant would otherwise each
        start a listener, and `restart_onebot` stops the previous one -- so the second start would tear down
        the first's socket.
        """
        async with self._network_lock:
            accounts = self._active_accounts()
            if settle:
                accounts, wait = self._settle_accounts(accounts)
                if wait is not None:
                    # Scheduled before the early return below: on the first call after a login the settled set
                    # still equals the previous one, so returning here would otherwise leave nothing to do the
                    # activation later.
                    self._schedule_network_activation(wait)
            if not force and accounts == sorted(self._network_accounts):
                return {
                    "accounts": accounts,
                    "changed": False,
                    "onebot_enabled": bool((self.last_network_apply or {}).get("onebot_enabled")),
                    "reverse_ws": bool((self.last_network_apply or {}).get("reverse_ws")),
                    "reason": reason,
                }
            previous = sorted(self._network_accounts)
            self._network_accounts = set(accounts)
            # Read first, persist afterwards: `load()` derives profiles from `qsick.json` when the store is
            # absent, and creating the file before reading would throw that derivation away.
            profiles = self._network_profiles_for(accounts)
            if accounts:
                self._persist_network_profiles(profiles)
            else:
                # No account is logged in. Keep reading from the same place, so the next login sees the
                # operator's real configuration rather than an emptied one.
                profiles = []
            # Keep the legacy flat view for status, but start the complete set of listeners: profiles
            # on different ports are independent servers, not candidates for one surviving socket.
            listeners, warnings = netprofiles.derive_listeners(self.config, profiles)
            _, _legacy_warnings = netprofiles.apply_to_config(self.config, profiles)
            # Local listeners only when this runtime is actually serving. The reverse client is different: it
            # is an outbound connection, so it has nothing to do with whether a local port is bound -- gating
            # it on `_serving` would leave embedded runs unable to reach their consumer at all.
            onebot = await self.restart_onebot(listeners) if self._serving else False
            if self._serving and self.last_onebot_errors:
                warnings = list(warnings) + list(self.last_onebot_errors)
            reverse = await self.reload_reverse()
            enabled = any(listener.enable_http or listener.enable_ws or listener.enable_sse
                          for listener in listeners)
            self.last_network_apply = {
                "onebot": onebot,
                "onebot_enabled": enabled,
                "reverse_ws": reverse,
                "at": time.time(),
            }
            state = {
                "accounts": accounts,
                "previous_accounts": previous,
                "changed": True,
                "profiles": len(profiles),
                "warnings": warnings,
                "onebot_enabled": bool(enabled),
                "reverse_ws": bool(reverse),
                "reason": reason,
            }
            self.last_account_network = state
            log.info(
                "network state follows the logged-in accounts",
                accounts=accounts, previous=previous, profiles=len(profiles),
                onebot=state["onebot_enabled"], reverse=state["reverse_ws"], reason=reason,
            )
            return state

    def mark_account_offline(self, account: str, *, reason: str = "") -> bool:
        """Record that an account is no longer logged in, and let the network config follow.

        Called from the paths that *know* an account went away -- an explicit session close, a logout frame --
        so those do not have to wait for the periodic backstop in `_watch_account_network`.

        Returns True when this call is what changed the state, so a caller can log the transition once.
        """
        key = str(account or "").strip()
        if not key:
            return False
        state = self._logins.get(key)
        if state is None:
            return False
        if not state.logged_in:
            return False
        self._logins[key] = LoginState(
            logged_in=False,
            uin=state.uin or key,
            nickname=state.nickname,
            online=False,
            kicked=state.kicked,
            kick_reason=state.kick_reason,
            security_kicked=state.security_kicked,
        )
        if self._primary_instance == key:
            self._primary_instance = next(
                (name for name, other in self._logins.items() if other.logged_in), None)
        log.info("account went offline", account=key, reason=reason or "unspecified")
        self._tasks.append(asyncio.create_task(
            self.sync_account_network(reason=f"offline:{key}"),
            name=f"qsick-net-off-{key}",
        ))
        return True
    # ------------------------------------------------------------ session state links
    #
    # One WebSocket per session, opened by the session's DLL on the same port the action API uses. The session
    # tells us when it logs in, when its listener attaches, and when it is shutting down; we no longer ask.
    #
    # This replaced a three-second poll of `login.info` with a retry ladder. The ladder existed only because a
    # poll cannot distinguish "busy" from "gone" -- the session can, and says so.

    def session_rows(self) -> list[dict[str, Any]]:
        """The current known state of every session, as its link last reported it."""
        rows: list[dict[str, Any]] = []
        for item in self._session_list:
            tmp_id = str(item.get("tmp_id") or "")
            link = self._links.get(tmp_id)
            row = dict(item)
            if link is None:
                row.update({"running": False, "logged_in": False, "closed": False,
                            "detail": "尚未连接", "account": {}, "probed": False})
            else:
                row.update(link.state.as_row())
            rows.append(row)
        return rows

    def status_command_accounts(self) -> set[str]:
        """The uins whose session has the `#QS` responder switched on.

        Read from the session rows the three-second poll already maintains: re-reading the config
        files per message would put file I/O on the inbound path, and the answer only has to be
        fresh to within a poll.

        A session that is switched on but not logged in contributes nothing -- there is no account to
        attribute the reply to, and the message that arrives carries a uin regardless.
        """
        allowed: set[str] = set()
        signature = getattr(self, "signature", None)
        if signature is not None:
            allowed.update(signature.status_command_uins())
        for row in self.session_rows():
            if not row.get("status_command"):
                continue
            account = row.get("account") or {}
            uin = str(account.get("uin") or "").strip()
            if uin:
                allowed.add(uin)
        return allowed

    async def answer_status_command(self, event: dict[str, Any]) -> bool:
        """Answer one `#QS` message, if this account should.

        Returns whether a reply was attempted, which is what the tests assert on -- "nothing
        happened" and "a reply was sent elsewhere" must not look the same.

        The reply goes out through `invoke`, so it is an ordinary send: the account's own session
        carries it, plugin outbound restrictions apply, and it appears in the message cache like any
        other message the account sends.
        """
        from .status_command import build_reply, is_status_command_segments

        if str(event.get("post_type") or "") != "message":
            return False
        uin = str(event.get("self_id") or "").strip()
        if not uin or uin not in self.status_command_accounts():
            return False
        if not is_status_command_segments(event.get("message")):
            return False

        info = self.info()
        reply = build_reply(version=str(__version__), uptime=str(info.get("uptime_human") or ""),
                            account=uin)
        params: dict[str, Any] = {"message": reply, "account": uin}
        if str(event.get("message_type") or "") == "group" and event.get("group_id") is not None:
            action = "send_group_msg"
            params["group_id"] = event["group_id"]
        else:
            # A private message's sender is `user_id`; `target_id` is what the event uses for the
            # conversation, and both are present on a real event. Prefer the sender: replying to
            # `target_id` would answer the wrong side of a self-conversation.
            peer = event.get("user_id") or event.get("target_id")
            if peer in (None, ""):
                return False
            action = "send_private_msg"
            params["user_id"] = peer
        try:
            await self.invoke(action, params)
        except Exception as exc:  # noqa: BLE001 - a status reply must never disturb the event flow
            log.warn("status command reply failed", account=uin, error=f"{type(exc).__name__}: {exc}")
        return True

    def _on_link_change(self, link: Any) -> None:
        """React to a state push without blocking the link's own task."""
        if self._stopping.is_set():
            return
        self._tasks.append(asyncio.create_task(
            self._apply_link_state(link), name="qsick-link-state"))

    async def _apply_link_state(self, link: Any) -> None:
        account = str(link.state.uin or "").strip()
        if account and account != "0" and not link.state.closing:
            state = self._logins.get(account)
            kicked = bool(getattr(link.state, "kicked", False))
            if kicked:
                reason = str(getattr(link.state, "kick_reason", "") or "")
                security = bool(getattr(link.state, "security_kicked", False))
                # A kick must replace a stale logged-in state and must not be
                # mistaken for a normal login on the next state frame.
                if (state is None or state.logged_in or not state.kicked
                        or state.kick_reason != reason or state.security_kicked != security):
                    self._logins[account] = LoginState(
                        logged_in=False, uin=account,
                        nickname=str(link.state.nickname or ("" if state is None else state.nickname)),
                        online=False, kicked=True, kick_reason=reason,
                        security_kicked=security)
                    if self._primary_instance is None:
                        self._primary_instance = account
                    self.instances.refresh_accounts()
                    log.info("account is kicked offline", account=account, reason=reason)
            elif state is None or not state.logged_in:
                self._logins[account] = LoginState(
                    logged_in=True, uin=account,
                    nickname=str(link.state.nickname or ("" if state is None else state.nickname)),
                    online=True, kicked=False, kick_reason="", security_kicked=False)
                if self._primary_instance is None or self.self_id == 0:
                    self._primary_instance = account
                self.instances.refresh_accounts()
                log.info("account reported by its session", account=account)
                await self.sync_account_network(reason="session state link")
            # 昵称是"补"出来的：状态帧里没有它（登录回调只给 uin/uid），所以每账号问一次会话自己。
            # 拿到后同时写进 link 状态与 _logins——WebUI 的行与 get_status 因此读到同一个值。
            if not kicked and not link.state.nickname and getattr(link, "_nickname_pulled_for", "") != account:
                link._nickname_pulled_for = account
                nickname = await link.fetch_nickname()
                if nickname:
                    current = self._logins.get(account)
                    if current is not None:
                        current.nickname = nickname
                    log.debug("account nickname learned from its session", account=account)
        self.publish_account_sessions()
        await self.sync_account_network(reason="session state")

    def _known_accounts(self) -> set[str]:
        """Accounts the links say are logged in right now."""
        found: set[str] = set()
        for link in self._links.values():
            account = str(link.state.uin or "").strip()
            if (account and account != "0" and not link.state.closing
                    and not getattr(link.state, "kicked", False)):
                found.add(account)
        return found

    def publish_account_sessions(self) -> None:
        """Tell the transport which session serves which account, as `uin -> tmp_id`.

        The pairing comes from each session's own state link, which reports the account it is logged in as. It
        costs no request, which is the point: resolving this by asking the session meant putting a request on the
        endpoint a send may already be occupying, and a busy session answers "not running".
        """
        publish = getattr(self.transport, "set_account_sessions", None)
        if publish is None:
            return
        ports: dict[str, str] = {}
        for item in self._session_list:
            tmp_id = str(item.get("tmp_id") or "")
            port = int(item.get("nowport") or 0)
            if not tmp_id or port <= 0:
                continue
            link = self._links.get(tmp_id)
            state = getattr(link, "state", None)
            uin = str(getattr(state, "uin", "") or "").strip()
            # The same condition this class already uses to treat a session as logged in (`_apply_link_state`):
            # it has an account, and it is not closing. Requiring `connected`/`logged_in` here as well made the
            # table stricter than the code that registers the account -- a session would count as logged in for
            # the UI and be missing from routing, and a send with that account then failed with "no running pipe
            # session is serving account X" while the session was demonstrably serving.
            if not uin or uin == "0":
                continue
            if getattr(state, "closing", False) or getattr(state, "kicked", False):
                continue
            ports[uin] = tmp_id
        try:
            publish(ports)
            log.debug("account -> session table", table=ports)
        except Exception as exc:  # noqa: BLE001 - a bad table must not stop anything else
            log.debug("could not publish the account->port table", error=str(exc))

    async def sync_session_links(self) -> None:
        """Match the set of links to the set of sessions on disk.

        Enumerating is all this does on the happy path: no probing, no requests. A session's state arrives on
        its own connection, which is the point of the redesign.
        """
        from . import headless as headless_mod

        root = _pipe_event_root(self.config)
        try:
            self._session_list = await asyncio.to_thread(headless_mod.read_session_dirs, root)
        except Exception as exc:  # noqa: BLE001 - a broken session list must not break anything
            log.debug("session enumeration failed", error=str(exc))
            return

        wanted: dict[str, tuple[int, str]] = {}
        for item in self._session_list:
            tmp_id = str(item.get("tmp_id") or "")
            if not tmp_id:
                continue
            config = await asyncio.to_thread(headless_mod.read_session_config, tmp_id, root)
            port = int(item.get("nowport") or 0)
            token = str((config or {}).get("ws_token") or "")
            wanted[tmp_id] = (port, token)

        # Drop links whose session is gone.
        for tmp_id in list(self._links):
            if tmp_id not in wanted:
                await self._links.pop(tmp_id).stop()
        self.publish_account_sessions()

        for tmp_id, (port, token) in wanted.items():
            link = self._links.get(tmp_id)
            if port <= 0:
                # Nothing is bound: the session is stopped. Keep the link and its last state -- rebuilding it
                # would reset exactly the information the UI needs, and there is nothing to connect to.
                if link is not None:
                    await link.stop()
                    link.state.closing = True
                    link.state.connected = False
                    # uin is left as it was: the row needs to say "stopped, was logged in as X", and
                    # clearing it here made a stopped session look like one that had never logged in.
                    link.state.detail = link.state.detail or "已停止"
                continue
            if link is not None and (link.port, link.token) == (port, token):
                continue
            # A different port or token means a different process: the old link belongs to the previous launch
            # and would keep reporting its state as if it were this one's.
            if link is not None:
                await link.stop()
            link = SessionLink(port, token, name=tmp_id)
            link.on_change = self._on_link_change
            self._links[tmp_id] = link
            # A brand-new link may be a launch in progress: give it the startup window, which reports 未启动
            # rather than retrying forever if the session never answers.
            link.start(starting=True)
            log.info("session state link opened", session=tmp_id, port=port)

    def resume_session_polling(self, tmp_id: str) -> None:
        """Re-open the state link for a session the operator just started."""
        link = self._links.get(str(tmp_id or ""))
        if link is not None:
            link.state.closing = False
            link.state.connected = False
            link.state.detail = ""
            # 启动 is what opens the five-attempt window; everything else reconnects on the short backoff.
            link.start(starting=True)

    def stop_session_polling(self, tmp_id: str, *, detail: str = "已关闭") -> None:
        """Stop a session's link: the process is gone, so there is nothing left to listen to."""
        link = self._links.get(str(tmp_id or ""))
        if link is not None:
            link.state.closing = True
            link.state.connected = False
            link.state.detail = detail
            # The account is kept on purpose: the row should read "已停止（原账号 3905…）" rather than
            # implying the session never had one. Whether it counts as online is decided by closing.

    async def probe_session_accounts(self) -> set[str]:
        """Accounts currently reported by live links.

        Kept async so callers that treated session discovery as an operation still read the same way; the
        answer now comes from the links rather than from a probe.
        """
        await self.sync_session_links()
        return self._known_accounts()

    async def learn_session_accounts(self, *, reason: str = "") -> bool:
        """Mark every account a live session reports as logged in. True when that changed anything."""
        discovered = await self.probe_session_accounts()
        if not discovered:
            return False
        changed = False
        for account in sorted(discovered):
            state = self._logins.get(account)
            if state is not None and state.logged_in:
                continue
            self._logins[account] = LoginState(
                logged_in=True, uin=account,
                nickname="" if state is None else state.nickname, online=True)
            if self._primary_instance is None or self.self_id == 0:
                self._primary_instance = account
            log.info("account learned from its session", account=account, reason=reason or "probe")
            changed = True
        if changed:
            self.instances.refresh_accounts()
        return changed

    async def _watch_account_network(self) -> None:
        """Keep the set of state links in step with the session directories on disk.

        Deliberately does *not* decide any session's state. That question is answered by the session, over its
        own link: `state` when its login changes and `closing` when it shuts down. An earlier version also
        recomputed the account set here and marked anything missing as offline -- a poll overruling a report,
        which showed up as a logged-in session flipping to 未登录 about eight seconds after login while the
        DLL, correctly, sent nothing because nothing had changed for it.

        What is left is the part nobody pushes: a session directory added or removed.
        """
        while not self._stopping.is_set():
            await asyncio.sleep(_ACCOUNT_POLL_SECONDS)
            if self._stopping.is_set():
                return
            try:
                await self.sync_session_links()
            except Exception as exc:  # noqa: BLE001 - the watcher must keep running
                log.debug("session link sync failed", error=str(exc))

    def request_shutdown(self, reason: str = "", *, restart: bool = False,
                         hidden: bool = False) -> None:
        """Ask the process owner to stop: `wait()` returns and the launcher's finally runs `stop()`.

        The WebUI's red 退出 button posts here. Only the stop event is set -- teardown stays on
        the task that owns the runtime, so the running uvicorn server can still flush the response
        that told the browser what happened, and `stop()` keeps its single, ordered exit path.
        """
        if self._stopping.is_set():
            return
        # 先记意图再置事件：`wait()` 一返回，入口就会去 stop() 并检查这个标记，
        # 两者之间没有别的同步点，晚一行就可能读到旧值。
        self.restart_requested = bool(restart)
        self.restart_hidden = bool(restart) and bool(hidden)
        log.info("restart requested" if restart else "shutdown requested",
                 reason=reason or "unspecified")
        self._stopping.set()

    async def stop(self) -> None:
        self._stopping.set()
        if self._headless_manager is not None:
            try:
                await asyncio.to_thread(self._headless_manager.stop_all)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass
        await self.reverse.stop()
        # A pending activation timer would fire into a shutting-down runtime. Awaited, not just cancelled: the
        # cancellation is only delivered at the next loop iteration, so returning immediately would leave a task
        # that still runs once more before it dies.
        if self._network_timer is not None:
            self._network_timer.cancel()
            try:
                await self._network_timer
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._network_timer = None
        for server in self._servers:
            server.should_exit = True
        self._server_tasks.clear()
        if self.config.plugins.enabled:
            await self.plugins.stop()
        if str(self.config.transport.mode).lower() != "signature":
            try:
                # The primary transport does not own the signature manager in
                # normal mode.  Stop it explicitly so its engine cannot outlive
                # the runtime.
                await self.signature.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                log.warn("stopping signature instance failed", error=str(exc))
        await self.transport.stop()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks.clear()
        try:
            self.store.close()
        except Exception:  # noqa: BLE001 - 关库失败不该掩盖真正的退出异常
            pass
        # 每个实例各有自己的 SQLite 句柄与 WAL，逐个刷盘关闭；以前只关主库，
        # 其它实例的句柄一直挂着，进程退出时 WAL 未必落盘。
        try:
            self.instances.close()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
        log.info("runtime stopped")

    async def wait(self) -> None:
        await self._stopping.wait()

    # ------------------------------------------------------------------ events

    async def _feed_pipe_packet(self, item: dict[str, Any]) -> None:
        """Validate a DLL packet envelope before allowing it to warm identities or publish events."""
        from .olpush import DecodeError

        uin = item.get("uin")
        if not isinstance(uin, str) or re.fullmatch(r"[1-9][0-9]*", uin) is None:
            raise ValueError("packet uin must be a positive decimal string")
        if item.get("cmd") != _PIPE_PACKET_CMD:
            raise ValueError("unsupported packet cmd")
        if item.get("truncated") is True:
            raise ValueError("truncated packet refused")
        length = item.get("byte_length")
        if type(length) is not int or length <= 0:
            raise ValueError("packet byte_length must be a positive integer")
        body_hex = item.get("body_hex")
        if not isinstance(body_hex, str):
            raise ValueError("packet body_hex must be a string")
        # Check both lengths before decoding. Never accept a clipped prefix of an oversized frame.
        if length > _PIPE_PACKET_MAX_BYTES or len(body_hex) > _PIPE_PACKET_MAX_BYTES * 2:
            raise ValueError("packet exceeds 1 MiB limit; refused without truncation")
        if not body_hex or len(body_hex) % 2 or re.fullmatch(r"[0-9a-fA-F]+", body_hex) is None:
            raise ValueError("packet body_hex must contain complete hexadecimal byte pairs")
        if len(body_hex) // 2 != length:
            raise ValueError("packet byte_length does not match body_hex")
        # Decode and validate off the loop. `decode_push` is pure-Python protobuf parsing over up to
        # 1 MiB, and `frame_identity` walks the same bytes again: together they are the heaviest
        # thing on this path, and doing it inline stalls every other coroutine for its duration.
        data, recipient, sender, sender_uid = await asyncio.to_thread(
            _inspect_packet, body_hex, length)
        if recipient and recipient != uin:
            # 收件帧：字段 5/6 是本号，字段 1/2 是来源。本号自发帧（例如本号发出的图片/文件
            # 系统推送）反过来：字段 1/2 是本号、5/6 是对方。本号出现在来源侧同样说明这一帧
            # 属于它，不能按“toUin 不一致”丢掉并刷 WARN；只有两侧都不是本号才是别的账号的帧。
            if sender != uin or not sender_uid:
                raise ValueError("packet ResponseHead toUin does not match uin")
        await self.feed_packet(data, instance=uin, account=uin)

    async def _poll_pipe_events(self, initial_offset: int = 0) -> None:
        """Feed messages reported by pipe sessions into the normal event pipeline.

        Each pipe session writes JS events and native packets to separate `events.jsonl` and
        `packet-events.jsonl` streams under `<headless root>/Pipe/dll/<sessionid>/`. The reader also accepts
        the legacy shared event stream. Packets go to `feed_packet`; ordinary events still use
        `transport.push`, the same entry point `/api/headless/event` uses for headless instances.

        Attributes each event to its **account**, not to the client directory: using `Pipe` as the instance
        would put every account's messages in one context, while network configs are owned per account.
        The uin is carried in each line, written by the injected side where it knows which process it is.

        `push` may be absent (the mock and named-pipe transports do not implement it); in that case there is
        nothing to feed and the task simply idles.
        """
        from . import headless as headless_mod

        push = getattr(self.transport, "push", None)
        if not callable(push):
            return
        offsets: dict[str, int] = {}
        # Follow the configured location rather than the module default: the root is configurable, and a
        # poller reading one directory while sessions are created in another would silently see nothing.
        root = _pipe_event_root(self.config)
        # Start at the end of the stream, not at the beginning.
        #
        # The cutoff is computed by `start()` and handed in, never here: this coroutine does not run until the
        # loop gets control, and anything appended in between would be counted as history. See
        # `headless.pipe_event_offset` for why history must not be read as a login.
        offsets["pipe"] = int(initial_offset or 0)
        while not self._stopping.is_set():
            try:
                # Off the loop: this stats and reads every session's event files. A burst of lines
                # (or a session that just flushed a few thousand) would otherwise be parsed inline,
                # and while that runs nothing else does -- not the websocket ping reply, not an
                # action dispatch, which is what a consumer reports as a late pong or a timeout.
                result = await asyncio.to_thread(
                    headless_mod.read_pipe_events, root, offsets)
            except Exception as exc:  # noqa: BLE001 - never let bookkeeping stop the loop
                log.debug("pipe event read failed", error=str(exc))
                result = {"events": [], "error": ""}
            if result.get("error"):
                log.debug("pipe event read error", error=result["error"])
            for item in result.get("events") or []:
                if item.get("type") == "packet":
                    try:
                        await self._feed_pipe_packet(item)
                    except Exception as exc:  # noqa: BLE001 - one bad packet must not stop polling
                        log.warn("pipe packet rejected", error=f"{type(exc).__name__}: {exc}")
                    continue
                uin = str(item.get("uin") or "").strip()
                if not uin:
                    continue
                event_type = str(item.get("type") or "message")
                if event_type in ("message", "sent"):
                    payload = item.get("protocol")
                    if not isinstance(payload, dict):
                        # Normalisation failed inside the session (the raw message is still in the line for
                        # diagnosis). Nothing to dispatch: a protocol layer needs the mapped shape.
                        continue
                    kind = "message_sent" if event_type == "sent" else "message"
                    try:
                        push({"kind": kind, "instance": uin, "payload": payload})
                    except Exception as exc:  # noqa: BLE001 - one bad message must not stop the rest
                        log.warn("pipe event rejected", error=str(exc))
                    continue
                # Notices and requests carry their own `cmd` and body rather than a normalised message.
                #
                # The session writes them to the same stream -- a recall, a member leaving -- and dropping
                # them here is why a pipe instance reported no such events at all while the identical
                # wrappers in `HeadlessTransport` worked: only the message case was handled.
                cmd = str(item.get("cmd") or "").strip()
                body = item.get("payload")
                if not cmd.startswith(event_type + ".") or not isinstance(body, dict):
                    continue
                try:
                    push({"kind": event_type, "cmd": cmd, "instance": uin, "payload": body})
                except Exception as exc:  # noqa: BLE001
                    log.warn("pipe event rejected", error=str(exc), cmd=cmd)
            # Poll faster while there is work and back off when idle.
            #
            # A fixed 0.4 s meant every inbound message waited up to 400 ms before anything saw it --
            # latency, not throughput, and it is on top of the consumer's own polling. The fast
            # interval only applies when the last read returned something, so an idle instance costs
            # the same as before.
            await asyncio.sleep(self.PIPE_POLL_FAST if result.get("events") else self.PIPE_POLL_IDLE)

    async def _consume(self) -> None:
        try:
            async for event in self.transport.events():
                try:
                    await self._handle(event)
                except Exception as exc:  # noqa: BLE001 - one bad event must not stop the loop
                    log.error("event handling failed", cmd=event.cmd, error=f"{type(exc).__name__}: {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("event loop stopped", error=f"{type(exc).__name__}: {exc}")

    async def _consume_signature(self) -> None:
        """Consume the signature instance's events in normal (mixed) mode.

        In signature mode these events arrive through ``SignatureTransport``
        and the main ``_consume`` loop above.  In normal mode the signature
        manager runs beside the injected transport, so it gets its own event
        loop.  Both feed the same ``_handle`` pipeline.
        """

        try:
            async for event in self.signature.events():
                try:
                    await self._handle(event)
                except Exception as exc:  # noqa: BLE001 - one bad event must not stop the loop
                    log.error(
                        "signature event handling failed",
                        cmd=getattr(event, "cmd", ""),
                        error=f"{type(exc).__name__}: {exc}",
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("signature event loop stopped", error=f"{type(exc).__name__}: {exc}")

    async def _handle(self, event: PacketEvent) -> None:
        self.events_seen += 1
        self.last_event_at = time.time()
        # 事件属于哪个实例，就由哪个实例的处理器与数据库处理。以前这里做的是
        # "按账号过滤、共用一个库"；现在是分派，不是过滤——每个实例本来就该有
        # 自己的消息数据库。
        instance = str(getattr(event, "instance", "") or "C0")
        context = self.instances.instance(instance)
        if event.cmd == "message.media":
            # A late media download completed; attach the local path and wake the UI.
            payload = event.json()
            try:
                message_id = int(payload.get("message_id"))
            except (TypeError, ValueError):
                return
            element_id = str(payload.get("element_id") or "")
            path = str(payload.get("path") or "")
            if not element_id or not path:
                return
            updated = context.store.set_media_path(message_id, element_id, path)
            if not updated:
                # 宿主在收到消息后立刻开始下载，``message_media`` 可能比消息入库
                # 更早到达（两条独立的 HTTP 请求，顺序不受控）。以前这里只写一条
                # debug 就把路径丢掉——于是自动下载"看起来经常失败"，而手动点击
                # 总是成功：手动那条路是等消息已经在库里才去要图的。
                # 暂存起来，等消息落库后再补写。
                self._pending_media.setdefault((instance, message_id), set()).add((element_id, path))
                log.debug("media path deferred until the message is stored",
                          instance=instance, message_id=message_id, element_id=element_id)
            else:
                log.debug("media path attached", message_id=message_id, updated=updated)
            return
        if event.cmd in MESSAGE_CMDS:
            payload = event.json()
            message_id = payload.get("message_id")
            if message_id:
                chat = payload.get("chat") or {}
                # 去重键按"事件归属的实例"计算：两个实例可能各有同名群、各自的
                # message_id 也可能相同，只按 chat_id 去重会把合法消息当重复丢掉。
                key = (str(getattr(event, "instance", "") or "C0"),
                       str(chat.get("type", payload.get("chat_type", ""))),
                       str(chat.get("id", payload.get("chat_id", ""))), str(message_id))
                if self.deduper.is_duplicate(key):
                    self.events_duplicate += 1
                    log.debug("duplicate message event skipped", message_id=message_id, chat_id=payload.get("chat_id"))
                    return
        if event.kind == "login":
            payload = event.json()
            instance = getattr(event, "instance", "") or "C0"
            previous = self._logins.get(instance) or LoginState()
            kicked = bool(payload.get("kicked", False))
            kick_reason = str(payload.get("reason") or payload.get("kick_reason") or "")
            security_kicked = bool(payload.get("security_kicked_type")
                                   or payload.get("security_kicked", False))
            # Older Linux hosts send a bare `disconnected` login frame after
            # the kick frame. Do not let that second frame erase why the
            # session went away.
            if (not kicked and payload.get("disconnected") and "kicked" not in payload
                    and previous.kicked):
                kicked = True
                kick_reason = kick_reason or previous.kick_reason
                security_kicked = security_kicked or previous.security_kicked
            state = LoginState(
                logged_in=bool(payload.get("logged_in", True)) and not kicked,
                uin=str(payload.get("uin", previous.uin)),
                nickname=str(payload.get("nickname", previous.nickname)),
                online=bool(payload.get("online", payload.get("logged_in", False))) and not kicked,
                kicked=kicked,
                kick_reason=kick_reason if kicked else "",
                security_kicked=security_kicked if kicked else False,
            )
            # 登录状态按实例保存：两个号同时在线时，后一个登录不该覆盖前一个。
            self._logins[instance] = state
            if state.logged_in:
                self._primary_instance = instance
            log.info("login state", instance=instance, uin=state.uin, nickname=state.nickname)
            # 登录之后实例才知道自己的 QQ 号，这里同步给实例中心：WebUI 按账号
            # 找库、动作按实例路由都依赖 ``context.account``。
            self.instances.refresh_accounts()
            # Follow the account in or out with its network config.
            #
            # Both directions arrive as this one event, so one call handles both: `sync_account_network`
            # recomputes which accounts are logged in and opens or closes the listeners to match. Not awaited
            # inline -- a listener restart takes as long as uvicorn needs, and the event loop that carries
            # every other message must not wait for it.
            self._tasks.append(asyncio.create_task(
                self.sync_account_network(reason=f"login:{instance}"),
                name=f"qsick-net-login-{instance}",
            ))

        # 这条事件的 self_id 必须是它所属实例的账号。多实例下全局 self_id
        # 会给 C1 的消息打上 C0 的号，客户端据此认错账号。
        # getattr：合成事件（测试、插件）可能只带 cmd/body/kind。
        event_instance = str(getattr(event, "instance", "") or "")
        event_account = str(getattr(event, "account", "") or "")
        if not event_account and event_instance in self._logins:
            event_account = self._logins[event_instance].uin
        # A message attributed to an account proves that account is logged in, and the runtime's global
        # `self_id` -- which is what the reverse-WS `X-Self-ID` header and every heartbeat report -- is
        # derived from it.
        #
        # Pipe sessions never send a login frame: the injected side has no callback into QSICK, only the task
        # queue it reads from, so a session's account is only ever visible in what it reports. Without this
        # the header stayed "0" while every event carried the real uin, and a OneBot consumer registered the
        # bot under 0 and then dropped every message with "找不到对应Bot".
        #
        # Keyed by instance id, which for a pipe event *is* the uin (`PipeTransport.push` sets both), so this
        # only fires for transports that report no separate login. A headless instance reports `instance="C0"`
        # with `account="111111"` and already has its login recorded under "C0" -- keying that by uin as well
        # would leave a second entry for the same account and break "which instance is this" lookups.
        pipe_account = event_instance and event_instance == event_account
        if pipe_account and event_account.isdigit() and event_account != "0" and (
                event_account not in self._logins or not self._logins[event_account].logged_in):
            self._logins[event_account] = LoginState(
                logged_in=True, uin=event_account, nickname="", online=True)
            if self.self_id == 0 or self._primary_instance is None:
                self._primary_instance = event_account
            log.info("pipe account learned from its first event",
                     instance=event_account, self_id=self.self_id)
            # This is the only "login" a pipe session ever reports, so it is also the moment its network
            # config has to be read and activated. Until now nothing here touched the listeners, which is
            # why a pipe account could be fully usable yet have no OneBot connection of its own.
            self._tasks.append(asyncio.create_task(
                self.sync_account_network(reason=f"pipe-login:{event_account}"),
                name=f"qsick-net-pipe-{event_account}",
            ))
        previous_self_id = self.mapper.self_id
        if event_account:
            try:
                self.mapper.self_id = int(event_account)
            except (TypeError, ValueError):
                pass

        try:
            await self._dispatch_event(event)
        finally:
            # self_id 是"当前事件归属的账号"，用完必须还原：下一轮如果忘了
            # 重新赋值，别的实例的消息就会沿用上一个号的 identity。
            self.mapper.self_id = previous_self_id

    async def _dispatch_event(self, event: PacketEvent) -> None:
        if event.cmd == "signature.meta":
            # The signature engine's lifecycle / signature_push meta events are
            # already OneBot-shaped; they only skipped the mapper. Run them
            # through the same plugin hook and fan-out as every other event.
            payload = event.json()
            if str(payload.get("post_type") or "") != "meta_event":
                return
            item = await self.plugins.dispatch_event(payload)
            if item is None:
                return
            await self._publish(item)
            return
        if event.cmd == "olpush.push":
            payload = event.json()
            raw_hex = str(payload.get("data_hex") or "")
            try:
                raw = bytes.fromhex(raw_hex)
            except ValueError:
                log.warn("signature olpush bridge carried invalid hex")
                return
            if raw:
                await self.feed_packet(
                    raw,
                    instance=str(getattr(event, "instance", "") or ""),
                    account=str(getattr(event, "account", "") or ""),
                    gray_tip_channel=False,
                )
            return
        if event.cmd in MESSAGE_CMDS:
            message = Message.from_payload(event.json())
            # Some login/history edges deliver a message envelope with only id/seq/chat. It has no
            # content, sender or time; storing it creates the "未知 / 1970" phantom rows. Drop it at
            # the source so it never reaches a store, plugin or protocol client.
            if not getattr(message, "elements", None):
                self.events_dropped += 1
                log.debug("message event skipped: no elements", message_id=message.message_id,
                          instance=str(getattr(event, "instance", "") or ""))
                return
            # Kernel-level inbound restriction, checked before the plugin chain and before storage. A core plugin
            # that restricted an account means "nothing from this account reaches anything" -- the message cache
            # included, which is the same consequence `events.drop` has and therefore the same meaning to expect.
            blocked_account = str(getattr(message, "account", "") or "")
            if blocked_account and self.account_restricted(blocked_account, "in"):
                self.events_dropped += 1
                log.warn("message refused: account restricted at the kernel level",
                         account=blocked_account, message_id=message.message_id)
                return
            if not await self.plugins.dispatch_message(message):
                self.events_dropped += 1
                return
            # 先把原始 payload 完整写进该实例的 maxStore 库，再谈分发。
            # 顺序不能反：分发是"按协议裁剪成对方能懂的形状"，一旦先裁剪再存，
            # 历史数据就只剩当时那个协议要的字段，将来别的协议要别的字段时
            # 已经无从找回。这就是 maxStore 存在的理由。
            self.note_uid(message.sender_uid, message.sender_uin)
            context = self.instances.instance(str(getattr(event, "instance", "") or "C0"))
            # 写库只有一处：实例自己的 maxStore 库。mapper.message 内部会调
            # store.put，所以把它的目标临时指到实例库，写完立即还原——事件
            # 归属逐条变化，绝不能让它停在某个实例上。
            #
            # 这样"先完整落盘、再按协议分发"的次序天然成立：put 发生在
            # mapper.message 的开头，返回的 OneBot 事件是落盘之后才构造的。
            previous_store = self.mapper.store
            self.mapper.store = context.store
            try:
                ob_event = await self.mapper.message(message, sent=event.cmd == "message.sent")
            finally:
                self.mapper.store = previous_store
            self._apply_pending_media(message.message_id, context)
            # 群名片变更没有独立通知：消息自带发送者**当前**名片，与已知旧值一比就知道改没改。
            # 只有这个成员被查过成员列表时才判得出（缓存里有旧值），所以它是尽力而为的事件。
            if message.is_group and message.card and message.sender_uin:
                previous = self.observe_card(message.account, message.chat_id,
                                             message.sender_uin, message.card)
                if previous is not None and previous != message.card:
                    account_text = str(message.account or "")
                    await self._publish({
                        "post_type": "notice",
                        "notice_type": "group_card",
                        "time": int(time.time()),
                        "self_id": int(account_text) if account_text.isdigit() else 0,
                        "group_id": message.chat_id,
                        "user_id": message.sender_uin,
                        "card_new": message.card,
                        "card_old": previous,
                    })
        else:
            # Notice mapping may need the message cache to resolve a
            # reaction/essence target. The mapper's default store belongs to
            # the primary instance; bind the event's own instance for the
            # duration of the mapping so a second account's cache is used.
            previous_store = self.mapper.store
            try:
                event_instance = str(getattr(event, "instance", "") or "C0")
                self.mapper.store = self.instances.instance(event_instance).store
                mapped = await self.mapper.map(event)
            finally:
                self.mapper.store = previous_store
            if not mapped:
                return
            # 通知可能自带一批 uid -> uin 事实（宿主每次都会带上它已经知道的那些）。先并进表，
            # 再分发：同一条事件里可能有别的字段要靠它解析。
            self._merge_uid_table(event.json().get("uin_by_uid"))
            for item in mapped:
                item = await self.plugins.dispatch_event(item)
                # `None` means a plugin dropped it: the event is consumed, nothing reaches a client.
                if item is None:
                    continue
                await self._publish(item)
            return

        ob_event = await self.plugins.dispatch_event(ob_event)
        if ob_event is None:
            return
        # 把内部消息一起交下去：缓存要的是裁剪之前的元素，不是事件里那份段。
        await self._publish(ob_event, message=message)

    async def _group_request_seq(self, account: str, event: dict[str, Any]) -> Any:
        """Correlate an OLPush group request with its pending notification row.

        The push frame names the group/applicant, while `notification_seq`
        exists only in the pending notification list. For an 87 invite the
        frame also names inviter and target, distinguishing a third-party
        invitation from an invitation to this account.
        """
        invite = str(event.get("sub_type") or "") == "invite"
        wanted_type = 22 if invite else 7
        try:
            reply = await self.invoke("get_group_notices", {
                "account": account or "",
                "count": 200,
                "include_all": True,
            })
        except Exception:  # noqa: BLE001 - an unavailable list means "cannot emit safely"
            return None
        data = reply.get("data") if isinstance(reply, dict) else None
        rows = data.get("notifies") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None
        group = str(event.get("group_id") or "")
        inviter = str(event.get("user_id_uid") or "")
        target = str(event.get("target_user_uid") or "")
        for row in rows:
            if not isinstance(row, dict) or int(row.get("type") or 0) != wanted_type:
                continue
            if str(row.get("group_id") or "") != group:
                continue
            if invite:
                if str(row.get("inviter_uid") or "") != inviter:
                    continue
                if str(row.get("user_id_uid") or "") != target:
                    continue
            elif str(row.get("user_id_uid") or "") != inviter:
                continue
            seq = row.get("flag") or row.get("seq")
            if seq not in (None, ""):
                return seq
        return None

    async def feed_packet(
        self,
        data: bytes,
        *,
        instance: str = "",
        account: str = "",
        gray_tip_channel: bool = True,
    ) -> int:
        """一帧 OLPush -> 事件 -> 三条流水线。返回产出的事件数。

        这是包推送的**唯一入口**：挪到这里而不是塞进传输层，是因为它要和灰条事件走完全相同的
        后续路径 —— 插件过滤（`dispatch_event`）、协议分流（`_publish`）、各连接的编码。包推送
        与灰条的区别只在于"消息怎么来的"，从这一行往下不该有任何分叉。

        `account` 决定用哪个号的 uid 映射表；不传就用该实例的登录号。解不出来的事件直接丢弃，
        不做补全 —— 见 `olpush.PushEventMapper`。
        """
        from .olpush import PushEventMapper, frame_identity

        owner = str(account or "").strip()
        if not owner and instance:
            state = self._logins.get(str(instance))
            owner = str(getattr(state, "uin", "") or "")
        # ResponseHead 两侧都带身份：收件帧里字段 5/6 = 本号、1/2 = 来源；自发帧反过来
        # （1/2 = 本号、5/6 = 对方）。两对都补进 uid->uin 表，谁在本号一侧、谁在对方一侧
        # 由方向决定，映射本身都是对的。33/85 这类"主体是本号"的事件在 fresh login 时若解析
        # 不出 uin 会被整条丢弃，紧随其后的 87 余波还会被误报成一条待审批的入群邀请。群事件
        # 里字段 1/2 是群号，`frame_identity` 已按 `u_` 前缀把非用户 uid 挡掉。
        identity = frame_identity(data)
        if identity.get("self_uid") and identity.get("self_uin"):
            self.note_uid(identity["self_uid"], identity["self_uin"])
        if identity.get("from_uid") and identity.get("from_uin"):
            self.note_uid(identity["from_uid"], identity["from_uin"])
        # 33 -> 87 的去重要跨帧记住"本号刚进了哪个群"，按账号分开存，两个号的入群互不干扰。
        joins = self._olpush_self_joins.setdefault(owner, {})
        mapper = PushEventMapper(
            self._resolve_uid,
            self_uin=owner,
            now=self.now,
            self_joins=joins,
            gray_tip_channel=gray_tip_channel,
        )
        published = 0
        for event in mapper.map_bytes(data):
            if (str(event.get("post_type") or "") == "request"
                    and str(event.get("request_type") or "") == "group"
                    and str(event.get("sub_type") or "") in ("add", "invite")):
                # 84/87 carry no notification/invitation sequence; the sequence
                # lives only in the pending notification list. Do not emit an
                # unapprovable group request when no matching pending row exists.
                seq = await self._group_request_seq(owner, event)
                if seq is None:
                    continue
                if (str(event.get("sub_type") or "") == "invite"
                        and event.get("target_user_id")
                        and str(event.get("target_user_id")) == str(event.get("self_id"))):
                    event["invitation_seq"] = seq
                else:
                    event["notification_seq"] = seq
            item = await self.plugins.dispatch_event(event)
            if item is None:
                # A plugin dropped it. Counted the same way灰条 events are, so "插件吃掉了多少"
                # 的统计在两条通道上是可比的。
                self.events_dropped += 1
                continue
            await self._publish(item)
            published += 1
        return published

    def _merge_uid_table(self, pairs: Any) -> None:
        """把宿主交来的 `{uid: uin}` 并进反查表。形状不对就整批忽略。"""
        if not isinstance(pairs, dict):
            return
        for uid, uin in pairs.items():
            self.note_uid(uid, uin)

    def note_uid(self, uid: str, uin: Any) -> None:
        """记住一条 uid -> uin 事实。

        包推送里的主体全是 uid，而 OneBot 的 `user_id` 是号。学习点只放在"消息里同时带上两者"
        的地方：一条消息的 `sender` 正是这种记录，所以每收到一条消息就多一组已知事实，不需要
        额外的查询。

        表会无限增长，所以设了上限：一个号能见到的 uid 数量级是"好友 + 群成员"，几千足够，
        超出后淘汰最早的——它只是一张缓存，不是账本。
        """
        key = str(uid or "").strip()
        value = str(uin or "").strip()
        if not key or not value or value == "0" or key == value:
            return
        table = self._uid_to_uin
        table.pop(key, None)          # 重新插入以刷新顺序
        table[key] = value
        while len(table) > 20000:
            table.pop(next(iter(table)))

    def _resolve_uid(self, uid: str) -> str:
        """uid -> uin。取不到就返回空串。

        映射表是逐实例的（`InstanceContext` 里那份），这里按"任一实例认得就行"查：同一个
        uid 在不同实例上指向同一个号，所以先命中先用不会张冠李戴。
        """
        key = str(uid or "")
        if not key:
            return ""
        lookup = getattr(self, "_uid_to_uin", None)
        if lookup is None:
            return ""
        try:
            return str(lookup.get(key) or "")
        except Exception:  # noqa: BLE001 - 映射表坏了不该让包推送断掉
            return ""

    def _store_message(self, context: "InstanceContext", message: Message) -> None:
        """先把原始 payload 完整写进该实例的 maxStore 库（同步版本）。

        顺序不能反：分发是"按协议裁剪成对方能懂的形状"，一旦先裁剪再存，历史
        数据就只剩当时那个协议要的字段，将来别的协议要别的字段时已经无从找回。
        这就是 maxStore 存在的理由——保留尽量多的信息。
        """
        try:
            context.store.put(message)
        except Exception as exc:  # noqa: BLE001 - 存库失败要吵，但不能吞掉消息本身
            log.error("maxStore append failed", instance=context.name,
                      error=f"{type(exc).__name__}: {exc}")
            raise

    async def _store_message_async(self, context: "InstanceContext", message: Message) -> None:
        """写库挪到线程池。

        以前这一步是同步的，而它就在事件循环里：每条消息都要等 SQLite 提交
        （BEGIN IMMEDIATE + 一次摊平插入），期间循环被完全占住——后面排队的
        消息、动作、WebUI 请求全都得等。这是"收到消息和发送消息都慢"的直接原因。
        """
        await asyncio.to_thread(self._store_message, context, message)

    # 这里曾有 `encode_for_instance`：按实例把一条消息编码成"该实例所有在用协议"的段数组。
    #
    # 它从来没有调用方，而且在分流按连接做之后它也不再是正确的东西：一条消息该编成什么形状，
    # 取决于**具体那一条连接**的协议，而不是该实例的协议集合。实例级的集合仍然有用（下发给
    # 插件、显示在状态页），所以 `InstanceContext.protocols_in_use()` 保留。

    def _apply_pending_media(self, message_id: int, context: "InstanceContext | None" = None) -> None:
        """Apply a download that completed before its message was stored.

        宿主收到消息就先发 ``message_media``、随后才发 ``message``；两条请求各自
        独立抵达，先到的那条以前会被直接丢掉。这里在消息落库后补写，并对同一个
        消息的多个元素都生效（一条消息可以有多张图）。

        键里带实例名：两个实例的 message_id 会撞车，只按 message_id 取会把别的
        实例的路径写进这条消息。
        """
        instance = context.name if context is not None else "C0"
        pending = self._pending_media.pop((instance, message_id), None)
        if not pending:
            return
        target = context.store if context is not None else self.store
        for element_id, path in pending:
            try:
                updated = target.set_media_path(message_id, element_id, path)
            except Exception as exc:  # noqa: BLE001 - a store hiccup must not kill the loop
                log.warn("deferred media path failed", message_id=message_id, error=str(exc))
                continue
            if updated:
                log.debug("deferred media path attached", message_id=message_id, element_id=element_id)

    #: 会被两条通道同时报出来的通知类型。`notify`（戳一戳、输入状态、头衔…）不在其中：
    #: 那些本来就可以连续出现，去重会把真实事件吃掉。
    NOTICE_DEDUPE_TYPES = frozenset({
        "group_increase", "group_decrease", "group_admin", "friend_add",
        "group_ban", "group_whole_ban", "essence", "group_recall", "friend_recall",
        "group_msg_emoji_like",
    })

    #: 这些类型的 `sub_type` 在两条通道上可能是**不同**的推断结果（同一件事，灰条说
    #: `approve`、包推送按类型码说 `invite`），所以键里不能带它，否则挡不住重复。
    NOTICE_SUBTYPE_UNRELIABLE = frozenset({"group_increase", "group_decrease", "group_admin"})

    def _store_for_uin(self, uin: Any) -> MessageStore:
        """Best-effort store for the account that produced an event."""
        wanted = str(uin or "").strip()
        if wanted and wanted != "0":
            for item in self.instances_online():
                if str(item.get("uin") or "").strip() == wanted:
                    name = str(item.get("instance") or "").strip()
                    if name:
                        return self.instances.instance(name).store
            if wanted in self.instances.names():
                return self.instances.instance(wanted).store
        return self.store

    async def _enrich_notice_seq(self, event: dict[str, Any]) -> None:
        """Resolve message_id/sender_id for notices that only carry message_seq.

        Some notice paths (notably the olpush channel) produce an OneBot event
        directly, bypassing EventMapper.  The message cache still has the
        target by sequence, so fill the two reference implementations' fields here as well.
        """
        if str(event.get("post_type") or "") != "notice":
            return
        kind = str(event.get("notice_type") or "")
        if kind not in (
            "essence",
            "group_msg_emoji_like",
            "group_recall",
            "friend_recall",
        ):
            return
        if kind == "friend_recall":
            try:
                chat_id = int(event.get("user_id") or 0)
                sequence = int(
                    event.get("message_seq") or event.get("seq") or 0
                )
            except (TypeError, ValueError):
                return
            if chat_id <= 0 or sequence <= 0:
                return
            candidates: list[Any] = [self._store_for_uin(event.get("self_id"))]
            candidates.extend([self.store, self.cache_store])
            for name in self.instances.names():
                candidates.append(self.instances.instance(name).store)
            seen: set[int] = set()
            message = None
            for store in candidates:
                if id(store) in seen:
                    continue
                seen.add(id(store))
                finder = getattr(store, "find_seq", None)
                if not callable(finder):
                    continue
                try:
                    message = await asyncio.to_thread(
                        finder, "private", chat_id, sequence
                    )
                except Exception:  # noqa: BLE001 - enrichment is best effort
                    message = None
                if message is not None:
                    break
            if message is None:
                return
            message_id = int(getattr(message, "message_id", 0) or 0)
            if message_id > 0:
                event["message_id"] = (
                    message_id if message_id <= 9007199254740991 else str(message_id)
                )
            event["message_seq"] = str(sequence)
            return
        try:
            group_id = int(event.get("group_id") or 0)
            sequence = int(event.get("message_seq") or event.get("seq") or 0)
        except (TypeError, ValueError):
            return
        if group_id <= 0 or sequence <= 0:
            return
        if kind == "essence" and event.get("operator_id") in (None, "", 0, "0"):
            mapping = event.get("uin_by_uid")
            target = str(event.get("sender_id") or "")
            operators: set[int] = set()
            if isinstance(mapping, dict):
                for uin in mapping.values():
                    text = str(uin or "").strip()
                    if text.isdigit() and text not in ("0", target):
                        operators.add(int(text))
            if len(operators) == 1:
                event["operator_id"] = next(iter(operators))
            elif str(event.get("self_id") or "").isdigit():
                event["operator_id"] = int(str(event["self_id"]))
        if kind == "group_recall" and event.get("user_id") in (
            None,
            "",
            0,
            "0",
        ):
            sender = int(getattr(message, "sender_uin", 0) or 0)
            if sender > 0:
                event["user_id"] = sender
        # The event's instance attribution is not always populated on the
        # dict paths (notably olpush), so try the account's store first and
        # then the remaining instance stores/cache. Notice traffic is rare;
        # correctness is worth the extra lookup.
        candidates: list[Any] = [self._store_for_uin(event.get("self_id"))]
        candidates.extend([self.store, self.cache_store])
        for name in self.instances.names():
            candidates.append(self.instances.instance(name).store)
        seen: set[int] = set()
        message = None
        for store in candidates:
            if id(store) in seen:
                continue
            seen.add(id(store))
            finder = getattr(store, "find_seq", None)
            if not callable(finder):
                continue
            try:
                message = await asyncio.to_thread(finder, "group", group_id, sequence)
            except Exception:  # noqa: BLE001 - enrichment is best effort
                message = None
            if message is not None:
                break
        if message is None:
            return
        message_id = int(getattr(message, "message_id", 0) or 0)
        if message_id > 0:
            event["message_id"] = message_id if message_id <= 9007199254740991 else str(message_id)
        event["message_seq"] = str(sequence)
        if kind == "essence" and event.get("sender_id") in (None, "", 0, "0"):
            sender = int(getattr(message, "sender_uin", 0) or 0)
            if sender > 0:
                event["sender_id"] = sender
        if kind == "essence" and event.get("operator_id") in (None, "", 0, "0"):
            # The gray tip's sender is often a system identity, but the
            # accompanying uid table contains the real participants. When
            # exactly one participant differs from the target sender, that is
            # the operator; otherwise leave it unknown rather than guess.
            mapping = event.get("uin_by_uid")
            target = str(event.get("sender_id") or "")
            candidates: set[int] = set()
            if isinstance(mapping, dict):
                for uin in mapping.values():
                    text = str(uin or "").strip()
                    if text.isdigit() and text not in ("0", target):
                        candidates.add(int(text))
            if len(candidates) == 1:
                event["operator_id"] = next(iter(candidates))
            elif str(event.get("self_id") or "").isdigit():
                event["operator_id"] = int(str(event["self_id"]))

    def _notice_dedupe_key(self, event: dict[str, Any]) -> tuple[Any, ...] | None:
        """给会被重复上报的通知算一个去重键；不参与去重的通知返回 None。"""
        if str(event.get("post_type") or "") != "notice":
            return None
        kind = str(event.get("notice_type") or "")
        if kind not in self.NOTICE_DEDUPE_TYPES:
            return None
        parts: list[Any] = [str(event.get("self_id") or 0), kind,
                            str(event.get("group_id") or 0),
                            "" if kind == "group_msg_emoji_like" else str(event.get("user_id") or 0)]
        # 撤回按被撤回的消息区分；禁言按方向（ban / lift_ban）区分——同一个人先禁后解是两件事。
        if kind in ("group_recall", "friend_recall", "essence"):
            parts.append(event.get("message_id") or 0)
        if kind == "group_msg_emoji_like":
            # The gray-tip and olpush copies can disagree on whether the
            # sequence/id is a string. Normalize both and include the
            # reaction payload so two different emoji stay distinct.
            parts.append(str(event.get("message_seq") or event.get("message_id") or ""))
            likes = event.get("likes")
            if isinstance(likes, list):
                normalized = []
                for item in likes:
                    if isinstance(item, dict):
                        normalized.append((str(item.get("emoji_id", "")),
                                           int(item.get("count", 1) or 1)))
                parts.append(tuple(sorted(normalized)))
        if kind in ("group_ban", "group_whole_ban"):
            parts.append(event.get("sub_type") or "")
        if kind not in self.NOTICE_SUBTYPE_UNRELIABLE:
            parts.append(event.get("sub_type") or "")
        return tuple(parts)

    async def _publish(self, event: dict[str, Any], *, message: "Any | None" = None) -> None:
        """Fan one event out along every pipeline that wants it.

        The order is the design, not an accident:

        1. **maxStore** — the cache copy. It gets the event in its canonical internal shape, before any protocol has
           trimmed it, which is why `maxStore` is the storage protocol: a field that one protocol cannot express is
           still preserved for the next one.
        2. **onebotv11 / milky** — each connection gets the event encoded for *its own* protocol. Encoding is shared
           per protocol, so N clients of the same protocol cannot see different JSON.

        `maxStore` has no connection and therefore no entry in the fan-out loops: it is a sink. That is why it can be
        a protocol without being selectable as a chat protocol.

        ``message`` 是这条事件对应的内部消息。给了它，缓存就拿得到裁剪之前的元素（第 1 条说的
        正是这件事，只是以前实现拿到的是已经裁剪过的段）。
        """
        # Same notice can arrive from the gray-tip and push channels. Enrich
        # the sequence-only cases before dedupe, so the first copy already has
        # the fields the consumer needs.
        await self._enrich_notice_seq(event)
        # 同一件通知可能从两条通道各来一次（灰条 + 包推送），在这里挡掉第二次。
        # 放在最前面：重复的事件不该进缓存、不该触发 `#QS` 应答、更不该发给两个协议的客户端。
        key = self._notice_dedupe_key(event)
        if key is not None and self.notice_deduper.is_duplicate(key):
            self.events_duplicate += 1
            log.debug("duplicate notice skipped", notice_type=event.get("notice_type"),
                      key=key)
            return
        log.debug("event push",
                  post_type=str(event.get("post_type") or ""),
                  message_type=str(event.get("message_type") or ""),
                  notice_type=str(event.get("notice_type") or ""),
                  self_id=event.get("self_id") or self.self_id,
                  message_id=event.get("message_id") or "",
                  target_id=event.get("target_id") or event.get("group_id") or "",
                  instance=str(event.get("instance") or ""))
        await self._cache_pipeline(event, message)
        # The `#QS` responder runs as its own task, after the cache copy and before the fan-out only
        # in ordering terms -- it does not hold either up. A reply that fails, or a send that blocks
        # on a slow account, must not delay the clients waiting for this event; and a client must
        # not be able to see the command without the cache having recorded it first.
        if str(event.get("post_type") or "") == "message":
            self._tasks.append(asyncio.create_task(
                self.answer_status_command(event), name="qsick-status-command"))
        await self.hub.broadcast(event)
        await self.reverse.broadcast(event)

    async def _cache_pipeline(self, event: dict[str, Any],
                             message: "Any | None" = None) -> None:
        """The `maxStore` pipeline: keep a copy of this message in the cache.

        Event-only by construction — there is no action side, because nothing calls a storage protocol. It never
        raises and never blocks the fan-out below it: a cache that is down is a missing copy, not a lost event.

        ``message`` 是**内部消息**。给了它就用它，不给才从事件回填。

        这不是优化，是正确性：事件里的 ``message`` 是 ``to_onebot`` 裁剪之后的段，只带协议能表达
        的字段。用它回填，缓存里就没有 ``file_id`` / ``file_10m_md5`` / ``path`` 这些段上不存在的
        东西——实测同一条私聊文件，实例库里元素有 7 个键（含 ``file_id``、``file_10m_md5``），
        全局缓存只剩 6 个且两者都没有，于是任何"从缓存重建元素再取文件地址"的路径都缺参数。
        """
        if not self.config.message_cache.enabled:
            return
        kind = str(event.get("post_type") or "")
        if kind not in ("message", "message_sent"):
            return
        try:
            from .protocol.message import Message

            if message is not None and getattr(message, "elements", None):
                copy = message
            else:
                chat_id = (event.get("group_id") if event.get("message_type") == "group"
                           else event.get("target_id"))
                copy = Message.from_payload({
                    "message_id": event.get("message_id"),
                    "seq": event.get("message_seq", 0),
                    "time": event.get("time", 0),
                    "chat": {"type": event.get("message_type"), "id": chat_id},
                    # 回填路径：段里有多少就是多少，缺的字段这里补不出来。
                    "elements": event.get("message"),
                    "sender": event.get("sender") or {"uin": event.get("user_id", 0)},
                    "account": event.get("self_id"),
                })
            if not copy.message_id:
                return
            # A message event with no elements is not a message we can cache. This happened on
            # login/history edges: an event carried only message_id/seq/chat, and the fallback
            # below built an empty Message, which then showed up in the cache as "未知 / 1970".
            if not getattr(copy, "elements", None):
                log.debug("message cache copy skipped: no elements", message_id=copy.message_id)
                return
            # Written straight into the cache's own store. It used to be POSTed to the port, which made the
            # record depend on a listener: no listener, no record. The port remains as an ingress for producers
            # outside this process; QSICK's own events do not need to go through it.
            await asyncio.to_thread(self.cache_store.put, copy)
        except Exception as exc:  # noqa: BLE001 - the copy is best effort by definition
            log.debug("message cache copy failed", error=str(exc))

    async def _heartbeat(self) -> None:
        try:
            while not self._stopping.is_set():
                await asyncio.sleep(15)
                # One heartbeat per logged-in account, not one for the runtime.
                #
                # `broadcast` routes by `self_id`, so a single heartbeat carrying the primary account
                # would reach only the listeners bound to that account -- a client configured for any
                # other account would see no heartbeat at all and conclude the bot was dead. Emitting
                # one per account gives each connection the `self_id` it was configured for.
                accounts = self._active_accounts()
                if not accounts:
                    accounts = [str(self.self_id)]
                for account in accounts:
                    # Logged-in state is per account: one session may be offline while another serves.
                    state = next((item for item in self._logins.values()
                                  if str(item.uin) == account), None)
                    online = bool(state is not None and state.logged_in)
                    log.debug("heartbeat packet", account=account, self_id=self.self_id,
                              online=online, interval=15000)
                    await self._publish(
                        {
                            "post_type": "meta_event",
                            "meta_event_type": "heartbeat",
                            "time": self.now(),
                            "self_id": int(account) if str(account).isdigit() else self.self_id,
                            "status": {"online": online, "good": online},
                            "interval": 15000,
                        }
                    )
        except asyncio.CancelledError:
            raise

    async def _watch_plugins(self) -> None:
        try:
            while not self._stopping.is_set():
                await asyncio.sleep(2)
                await self.plugins.watch_once()
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------------ actions

    async def invoke(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = params or {}
        # account 指定动作作用在哪个号上。多实例下合法取值是"任一已登录实例"，
        # 而不是只有主实例——只认同主账号会把 C1 的动作挡在 409 上。
        requested = str(payload.get("account") or "").strip()
        if self.transport.name == "headless" and requested:
            known = {str(state.uin) for state in self._logins.values() if state.uin and state.uin != "0"}
            if known and requested not in known:
                from .onebot.models import fail, CONFLICT
                return fail("selected account does not match any active session", CONFLICT)
        # A kernel-level outbound restriction is checked here, at the one place every send passes through, rather
        # than in each caller: a plugin, a OneBot client and the WebUI all reach a send action through `invoke`, so
        # a check anywhere else would leave a way around it.
        if action in SEND_ACTIONS:
            sender = requested or self.primary_account
            if sender and self.account_restricted(sender, "out"):
                from .onebot.models import fail, FORBIDDEN
                log.warn("send refused: account restricted at the kernel level", action=action, account=sender)
                return fail(f"account {sender} may not send: blocked by a core plugin", FORBIDDEN)
        lock = self._send_lock(action, payload)
        started = time.perf_counter()
        # Read-only lookups: answer repeats from cache.
        #
        # This replaces an outbound throttle that spaced the same actions at a 10 s minimum by making the caller
        # sleep, which turned every consumer command into tens of seconds. Caching keeps the outbound rate down
        # *and* makes a repeat instant instead of merely later.
        cache_key = self._action_cache_key(action, payload)
        if cache_key is not None:
            cached = self.cache.get(cache_key)
            if cached is not None:
                self._record_action(action, started, ok=True)
                return cached
        try:
            if lock is None:
                result = await self.registry.dispatch(action, payload, self.context(requested))
            else:
                async with lock:
                    result = await self.registry.dispatch(action, payload, self.context(requested))
        except BaseException:
            self._record_action(action, started, ok=False)
            raise
        ok = not (isinstance(result, dict) and result.get("status") == "failed")
        # Only successes are cached: a failure is usually "not ready yet" or a transient transport error, and
        # serving that back for the whole TTL would turn one blip into a minute of breakage.
        if ok and cache_key is not None:
            self.cache.set(cache_key, result, _ACTION_CACHE_TTL[action])
        # A successful mutation makes the lookups it touched stale; drop them rather than wait out the TTL.
        if ok:
            for prefix in _CACHE_INVALIDATIONS.get(action, ()):
                self.cache.invalidate(prefix)
        self._record_action(action, started, ok=ok)
        return result

    def _action_cache_key(self, action: str, params: dict[str, Any]) -> str | None:
        """Cache key for a read-only lookup, or None when the action must not be cached.

        `no_cache` is honoured by passing it through to the client *and* by skipping the cache here --
        a caller asking for fresh data must not be handed a stale answer from our own layer.
        """
        ttl = _ACTION_CACHE_TTL.get(action)
        if not ttl:
            return None
        if params.get("no_cache") or params.get("force"):
            return None
        material = {k: v for k, v in params.items() if k not in ("echo", "no_cache", "force")}
        try:
            suffix = json.dumps(material, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            return None
        return f"action:{action}:{suffix}"

    def _send_lock(self, action: str, params: dict[str, Any]) -> asyncio.Lock | None:
        if not self.config.onebot.serialize_sends or action not in SEND_ACTIONS:
            return None
        if params.get("group_id"):
            key = ("group", str(params["group_id"]))
        elif params.get("user_id"):
            key = ("user", str(params["user_id"]))
        else:
            return None
        return self._send_locks.setdefault(key, asyncio.Lock())

    def _record_action(self, action: str, started: float, *, ok: bool) -> None:
        elapsed = (time.perf_counter() - started) * 1000.0
        log.debug("action executed", action=action, ok=bool(ok), elapsed_ms=round(elapsed, 2))
        stat = self._action_stats.setdefault(action, {"calls": 0.0, "errors": 0.0, "total_ms": 0.0, "last_ms": 0.0})
        stat["calls"] += 1
        stat["total_ms"] += elapsed
        stat["last_ms"] = elapsed
        if not ok:
            stat["errors"] += 1

    def action_stats(self) -> dict[str, dict[str, float]]:
        return {name: dict(values) for name, values in self._action_stats.items()}

    async def invoke_for(self, instance: str, action: str,
                         params: dict[str, Any] | None = None) -> dict[str, Any]:
        """由某个实例的处理器执行一个动作。

        这是"网络配置收到动作后交给消息处理器执行"的入口。与 :meth:`invoke`
        的区别只在身份：这里明确指定实例，动作作用在它的账号上，不依赖
        "当前主实例"这种全局状态——多实例并行时那正是最容易串号的地方。
        """
        context = self.instances.instance(str(instance or "C0"))
        payload = dict(params or {})
        account = context.account or (self._logins.get(context.name).uin if context.name in self._logins else "")
        # 这个参数必须留着，而且必须是本实例的账号。
        #
        # 它有两个用途：传输层靠它挑 RPC 目标（headless.py 的 _rpc_target 会读
        # body["account"]），动作上下文也用它判断身份。以前这里 pop 掉它，
        # 结果是 C1 的动作被发到 C0 的宿主上——"看起来执行了，其实作用在另一个号"。
        if account:
            payload["account"] = str(account)
        previous_self_id = self.mapper.self_id
        try:
            if account:
                try:
                    self.mapper.self_id = int(account)
                except (TypeError, ValueError):
                    pass
            result = await self.invoke(action, payload)
        finally:
            self.mapper.self_id = previous_self_id
        return result

    async def send(self, op: str, params: dict[str, Any] | None = None) -> SendResult:
        return await self.transport.send(op, params)

    # --------------------------------------------------------------------- info

    # ------------------------------------------------------------------ metrics

    #: How often the dashboard's CPU/memory history is sampled. Thirty minutes at this spacing is 360 points --
    #: enough to show a spike, few enough that the task costs nothing.
    METRICS_INTERVAL = 5.0

    def _qq_uins(self) -> dict[str, str]:
        """Map a QQ process (or the session that owns it) to the account logged into it.

        Two keys per account on purpose: a pipe session is identified by its tmp_id (`session_of` reads that out of
        the command line), a headless instance by its pid. `metrics.sample` looks up both, so the pie can label a
        slice with the uin without this function having to know which kind it found.
        """
        found: dict[str, str] = {}
        try:
            for row in self.session_rows():
                uin = str((row.get("account") or {}).get("uin") or "").strip()
                session = str(row.get("tmp_id") or "")
                if uin and session:
                    found[session] = uin
        except Exception:  # noqa: BLE001 - a chart is not worth an exception
            pass
        try:
            for item in self.instances_online():
                uin = str(item.get("uin") or "").strip()
                if uin and uin != "0":
                    found[uin] = uin
        except Exception:  # noqa: BLE001
            pass
        return found

    def sample_metrics(self) -> None:
        """Take one sample. Safe to call directly -- the dashboard's poll does so to stay fresh after a restart."""
        try:
            self.metrics.record(self._qq_uins())
        except Exception as exc:  # noqa: BLE001 - a broken syscall must not stop the runtime
            log.warn("metrics sample failed", error=f"{type(exc).__name__}: {exc}")
        # 新采样落地，图表缓存立刻作废：下一次读到的必须是刚采的这一点。
        self._chart_cache = None

    def ensure_fresh_metrics(self) -> None:
        """采样——但只在现有样本已经过期时。

        `/api/charts` 以前每收到一次请求都无条件采一个样，于是每 5 秒一次的前端轮询会把这个
        5 秒周期的缓存反复作废，等于每次都重算整份图表（真实库上 130–700 ms，且跑在事件循环上）。
        采样循环本来就在按 `METRICS_INTERVAL` 采样，这里只需要保证"重启后第一眼不是空的"。
        """
        latest = self.metrics.latest()
        if latest is None or time.time() - latest.ts >= self.METRICS_INTERVAL:
            self.sample_metrics()

    async def _metrics_loop(self) -> None:
        while not self._stopping.is_set():
            self.sample_metrics()
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self.METRICS_INTERVAL)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                continue

    #: How often the loop-lag sampler runs. Small enough that a stall shows up within a second,
    #: large enough that the sampler itself is invisible in a profile.
    LOOP_LAG_INTERVAL = 0.25
    #: Pipe event poll interval: fast while events keep arriving, idle when the stream is quiet.
    PIPE_POLL_FAST = 0.15
    PIPE_POLL_IDLE = 0.4
    #: How many samples the p95 is computed over. Four minutes at the interval above.
    LOOP_LAG_SAMPLES = 960

    async def _loop_lag_loop(self) -> None:
        """Measure how late a scheduled wakeup actually fires.

        `await asyncio.sleep(interval)` asks to be resumed `interval` seconds later. If the loop is
        busy -- a synchronous decode, a file read, a `json.dumps` of a large message -- the wakeup
        arrives late, and the lateness is exactly how long nothing else could run.
        """
        interval = self.LOOP_LAG_INTERVAL
        samples: list[float] = []
        while not self._stopping.is_set():
            started = asyncio.get_running_loop().time()
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=interval)
                return                      # stopping: no more samples
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            lag = max(0.0, (asyncio.get_running_loop().time() - started - interval) * 1000.0)
            samples.append(lag)
            if len(samples) > self.LOOP_LAG_SAMPLES:
                del samples[: len(samples) - self.LOOP_LAG_SAMPLES]
            ordered = sorted(samples)
            # p95 rather than the mean: the question is "how bad does it get", and one 2 s stall
            # among a thousand good samples is invisible in an average.
            index = min(len(ordered) - 1, int(len(ordered) * 0.95))
            self.loop_lag = {
                "now": round(lag, 1),
                "p95": round(ordered[index], 1),
                "max": round(ordered[-1], 1),
                "samples": len(ordered),
            }

    def chart_data(self) -> dict[str, Any]:
        """Everything the overview's three charts need, precomputed.

        The fit is done here rather than in the browser: the same least-squares result is then reusable by anything
        else that reads `/api/status`, and the page stays a renderer.

        结果按采样周期记忆化。它是 `info()` 的一部分，而 `info()` 是每个页面渲染都要拿的东西；慢的部分是
        `message_history()`（七天内每 12 小时分桶 + `json_extract` 取账号），实测 3.6 万条的消息库上
        约 130 ms，整份 `info()` 在真实实例上要 700 ms。输入却几乎不变：CPU 序列每 `METRICS_INTERVAL`
        （5 秒）才多一个点，消息分桶按 12 小时算。于是每次页面点击都重算一遍这件事，是"点导航固定要等
        一下"的直接原因——命中缓存时页面 13 ms，冷的时候 700 ms。

        `sample_metrics()` 会作废这份缓存，所以新采样落地后下一次读取仍是新的。
        """
        cached = self._chart_cache
        now = time.monotonic()
        if cached is not None and now - cached[0] < self.METRICS_INTERVAL:
            return cached[1]
        latest = self.metrics.latest()
        points = self.metrics.cpu_points()
        values = [point[1] for point in points]
        memory = latest.memory_breakdown() if latest else {}
        payload = {
            "available": metricsmod.available() and bool(latest),
            "interval": self.METRICS_INTERVAL,
            "cpu": {
                "points": points,
                "fit": metricsmod.fit_curve(points),
                "average": round(sum(values) / len(values), 2) if values else 0.0,
                "peak": round(max(values), 2) if values else 0.0,
                "current": round(values[-1], 2) if values else 0.0,
            },
            "memory": memory,
            "messages": self.message_history(),
        }
        self._chart_cache = (now, payload)
        return payload

    # How far back the message-count chart looks, and how wide each bar is: seven days in half-day buckets.
    MESSAGE_WINDOW_SECONDS = 7 * 24 * 3600
    MESSAGE_BUCKET_SECONDS = 12 * 3600

    def message_history(self) -> dict[str, Any]:
        """Messages stored per 12-hour bucket over the last seven days, split by the account they arrived on."""
        now = int(time.time())
        bucket = self.MESSAGE_BUCKET_SECONDS
        # The window start is snapped back to a bucket boundary *before* the query, not after: the store aligns
        # its slots to whatever `start` it is given, so aligning only the display left every key off by the
        # remainder and the chart read zero while the database held hundreds of messages.
        start = (now - self.MESSAGE_WINDOW_SECONDS)
        start -= start % bucket
        split: dict[int, dict[str, int]] = {}
        try:
            split = self.cache_store.counts_by_bucket_and_account(start, now, bucket)
        except Exception as exc:  # noqa: BLE001
            log.warn("message history query failed", error=f"{type(exc).__name__}: {exc}")

        # Accounts are ordered by volume, largest first, so the legend and the stacking order agree and the
        # busiest account gets the first colour rather than whichever number sorts first.
        totals: dict[str, int] = {}
        for accounts in split.values():
            for account, count in accounts.items():
                totals[account] = totals.get(account, 0) + count
        accounts = [name for name, _ in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))]

        buckets: list[dict[str, Any]] = []
        index = start
        while index < now:
            parts = split.get(index, {})
            buckets.append({
                "start": index,
                "end": min(index + bucket, now),
                "count": sum(parts.values()),
                # `parts` is what lets the renderer colour each segment by source account.
                "accounts": {name: int(parts.get(name, 0)) for name in accounts},
            })
            index += bucket
        values = [item["count"] for item in buckets]
        return {
            "buckets": buckets,
            "accounts": [{"account": name, "count": totals.get(name, 0)} for name in accounts],
            "total": sum(values),
            "peak": max(values) if values else 0,
            "average": round(sum(values) / len(values), 1) if values else 0.0,
            "bucket_seconds": bucket,
        }

    def info(self) -> dict[str, Any]:
        """Everything the WebUI's chrome needs, in one dict.

        同步版本给 CLI / 插件 / 测试使用；WebUI 走 :meth:`info_async`，把最贵的
        ``chart_data()``（消息分桶 SQL）放进线程，避免阻塞事件循环。
        """
        chart_started = time.monotonic()
        charts = self.chart_data()
        chart_ms = (time.monotonic() - chart_started) * 1000
        return self._assemble_info(charts, chart_ms, chart_offloaded=False)

    async def info_async(self) -> dict[str, Any]:
        """同 :meth:`info`，但把 ``chart_data()`` 放到线程执行。

        ``message_history()`` 在几万条消息的库上约 100–130 ms；它以前直接跑在事件循环里，
        每个页面/状态轮询都会让动作与事件推送排队。线程化后循环不再被这段 SQL 挡住，
        ``info()`` 的返回值与同步版本完全一致。
        """
        chart_started = time.monotonic()
        charts = await asyncio.to_thread(self.chart_data)
        chart_ms = (time.monotonic() - chart_started) * 1000
        return self._assemble_info(charts, chart_ms, chart_offloaded=True)

    def _assemble_info(self, charts: dict[str, Any], chart_ms: float = 0.0,
                       *, chart_offloaded: bool = False) -> dict[str, Any]:
        started = time.monotonic()
        timeline: list[tuple[str, float]] = []

        def mark(name: str) -> float:
            now = time.monotonic()
            timeline.append((name, (now - started) * 1000))
            return now

        login = self.login
        # 被踢不能只看成"未登录"：顶栏以前只显示"未登录"，用户看不到自己是被
        # QQ 踢下来的、更看不到原因。这里把状态一路透到模板。
        kicked = bool(getattr(login, "kicked", False))
        # 这两段是有 IO 的，先算并计时；charts 已在调用方算好（同步或线程）。
        cards = self.network_cards()
        mark("network_cards")
        stored = len(self.cache_store)
        storage = store_info(self.cache_store)
        mark("cache_store")
        payload = {
            "version": __version__,
            "transport": self.transport.name,
            "transport_info": self.transport.info() if hasattr(self.transport, "info") else {},
            "transport_mode": self.config.transport.mode,
            "uin": login.uin,
            "nickname": login.nickname,
            # Every account this runtime is serving, not just the primary one.
            #
            # `uin` above is a single value by design ("主实例"), which is fine for a top bar but was
            # also the only account field in this payload -- so a two-account runtime reported one of
            # them and looked like it was serving the other. A reader that needs to know the truth
            # uses this list; `uin` stays for the existing single-account consumers.
            "accounts": self._active_accounts(),
            "primary_account": self.primary_account,
            "logged_in": login.logged_in,
            "online": login.online and login.logged_in,
            "kicked": kicked,
            "kick_reason": str(getattr(login, "kick_reason", "") or "") if kicked else "",
            "security_kicked": bool(getattr(login, "security_kicked", False)),
            "uptime": int(time.time() - self._started_at),
            "uptime_human": _human_uptime(int(time.time() - self._started_at)),
            "events_seen": self.events_seen,
            "events_dropped": self.events_dropped,
            "events_duplicate": self.events_duplicate,
            # 单独统计通知去重：`events_duplicate` 里混着消息重复（重连后重投），
            # 想确认"两条通道的重复通知真的被挡住了"只需要看这一个数。
            "notice_duplicates": self.notice_deduper.duplicates,
            "last_event_at": self.last_event_at,
            # How long the event loop was unavailable, sampled continuously. A consumer that stops
            # answering pings (or an action that "did not answer in time") is usually this number, not
            # that subsystem: nothing on the loop can reply while the loop is stalled.
            "loop_lag_ms": dict(self.loop_lag),
            "last_error": self._last_error(),
            "network_cards": cards,
            # The message cache's own store, not the primary instance's database. The overview used to report
            # `self.store` while the 消息缓存 page reads `cache_store`, so the two screens disagreed about how many
            # messages the cache holds -- and the overview was the wrong one.
            "messages_stored": stored,
            "storage": storage,
            "actions": len(self.registry._actions),
            "action_categories": self.registry.categories(),
            "plugins": len(self.plugins._loaded),
            "onebot": {
                "host": self.config.onebot.host,
                "port": self.config.onebot.port,
                "ws_path": self.config.onebot.ws_path,
                "http_path": self.config.onebot.http_path,
                "sse_path": self.config.onebot.sse_path,
            },
            "webui": {"host": self.config.webui.host, "port": self.config.webui.port},
            "webui_auth": bool(self.config.webui.access_token),
            "chat_enabled": bool(self.config.webui.chat_enabled),
            "reverse_ws": self.reverse.status(),
            # 分流状态：哪些协议被加载过、默认是哪个、哪个协议最近编码失败过。
            "pipelines": self.pipelines.status(),
            "charts": charts,
            # Counted since startup, not read off the log ring: the buffer trims, and "how many errors this run"
            # has to include the ones that have already scrolled out of view.
            "error_counts": logmod.counts(),
            "quote": {"text": self.quote[0], "source": self.quote[1]} if self.quote else None,
        }
        loop_ms = (time.monotonic() - started) * 1000
        # charts 在线程里跑时，它不再占用事件循环；WARN 只看循环上的时间。
        total = loop_ms if chart_offloaded else loop_ms + chart_ms
        if total > 100:
            # 只在真的慢的时候说话，避免把正常状态刷成噪音。分段耗时按顺序列出来，一看就知道该修哪段。
            sections = ", ".join(
                [f"{name}={value:.0f}" for name, value in timeline]
                + [f"charts={chart_ms:.0f}"]
            )
            log.warn("info() slow", total_ms=round(total, 1), sections=sections)
        return payload
