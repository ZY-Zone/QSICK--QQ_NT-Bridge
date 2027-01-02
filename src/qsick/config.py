"""Configuration: one JSON file, environment overrides, sane defaults."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any


#: The port the WebUI listens on unless configured otherwise.
#:
#: Defined once and imported everywhere else. It used to be a literal in seven places, including two call sites
#: that start a headless instance -- so an instance could be told to report events to 5754 while the WebUI was
#: listening on some other port, and every event it produced was lost.
DEFAULT_WEBUI_PORT = 5754


class ConfigError(RuntimeError):
    pass


@dataclass(slots=True)
class OneBotConfig:
    host: str = "127.0.0.1"
    port: int = 3000
    access_token: str = ""
    # Paths are fixed; two transports cannot share one path.
    http_path: str = "/"
    ws_path: str = "/ws"
    ws_reverse_path: str = "/ws/reverse"
    sse_path: str = "/sse"
    # Protocol is a property of the listener/profile, not of a URL prefix. HTTP and WS may differ
    # on one port: their paths still separate them, while each connection is encoded by its own kind.
    http_protocol: str = "onebotv11"
    ws_protocol: str = "onebotv11"
    enable_http: bool = True
    enable_ws: bool = True
    enable_sse: bool = True
    # OneBot reverse WebSocket: QSICK dials these URLs and acts as a client.
    reverse_ws_urls: list[str] = field(default_factory=list)
    reverse_reconnect_seconds: float = 5.0
    #: Which account this listener answers for.
    #:
    #: Filled in from the network profile that produced the listener. Without it a request that
    #: does not name an account cannot be routed: with two sessions logged in the runtime refuses to
    #: guess, and every action but the purely local ones failed with "does not say which account
    #: should execute it". The Milky endpoint never had this problem because its bridge resolves the
    #: owner from the profile; this is the same fact made available to the v11 endpoint.
    #:
    #: Empty means "not bound" -- a legacy config with a single session keeps working through the
    #: runtime's own single-account fallback.
    account: str = ""
    #: 这条监听器要不要把本账号发出的消息作为 `message_sent` 下发。
    #:
    #: 默认关闭：把机器人自己的输出再喂回去，正是回路的起点。
    #:
    #: 这个开关原来只对反向 WS 生效，而界面里它对每种配置都显示、也都保存——正向的 HTTP/SSE/WS
    #: 上它静默不生效，配置的人以为自己关掉了。现在四处注册点都把它放到连接上，由
    #: `routing.delivers_event` 统一判断，两条路不再各说各话。
    report_self_message: bool = False
    # Drop duplicate message events (QQ re-delivery / receive+sent echo).
    dedupe_seconds: float = 120.0
    dedupe_max: int = 4096
    # Serialise send actions per chat so ordering is preserved.
    serialize_sends: bool = True
    # TTL for read-only caches (group list, friend list); 0 disables.
    cache_seconds: float = 30.0
    # 出站节流：给敏感动作（群/成员列表）与消息发送设最小间隔并加抖动。
    # 关掉它不会让功能变强，只会让请求密度变回"脚本式"——那正是风控最敏感的
    # 特征。测试里关掉是为了不必真的等 30 秒。


@dataclass(slots=True)
class WebUIConfig:
    host: str = "127.0.0.1"
    port: int = DEFAULT_WEBUI_PORT
    #: Full URL this WebUI is reachable at, when that differs from `host`/`port` -- behind a reverse proxy, or when
    #: the browser must use a different name than the socket binds. Empty means "derive it from host and port".
    public_url: str = ""

    @property
    def listen_url(self) -> str:
        """The address of this WebUI, in one place.

        It was assembled ad hoc wherever it was needed, which is how two views of the same server end up naming it
        differently. Everything that needs to name this server asks here.
        """
        if self.public_url:
            return self.public_url.rstrip("/")
        host = str(self.host or "127.0.0.1")
        if host in ("0.0.0.0", "::"):
            # A wildcard bind is not an address a browser can open.
            host = "127.0.0.1"
        return f"http://{host}:{int(self.port)}"
    access_token: str = ""
    log_buffer: int = 2000
    # Gates the retained `/api/chat/send` endpoint (the chat page itself is gone). Off by default because it
    # lets any caller that can reach the port make the logged-in account speak.
    chat_enabled: bool = False
    #: Message-page voice downloads are transcoded to this format. Unknown or
    #: non-encodable values fall back to mp3.
    record_download_format: str = "mp3"


@dataclass(slots=True)
class TransportConfig:
    """``mock`` runs a synthetic QQ; ``pipe`` attaches to the native payload; ``headless``
    attaches to the headless client instances under ``headless_root``; ``signature`` runs
    the pure-protocol, qskey-signed transport managed by the signature instance."""

    # Default is `headless`, not `mock`.
    #
    # This is what `start.bat` gets when it runs `uv run qsick` with no flag: the script leaves
    # `MODE` empty for a plain double-click, and `load_config` falls back to this field when there is
    # no `qsick.json`. With `mock` here, a fresh checkout silently ran the synthetic runtime and
    # every message went to a fake QQ that nobody was watching -- which looks exactly like "the bot
    # works but nothing arrives". `mock` is still reachable with `--mock` / `start.bat mock`.
    mode: str = "headless"
    # Named-pipe prefix. The payload creates ``<prefix>.<pid>.ctl`` / ``.evt``.
    pipe_prefix: str = r"\\.\pipe\qsick"
    payload_path: str = ""
    connect_timeout: float = 5.0
    reply_timeout: float = 30.0
    ack_timeout: float = 5.0
    # Attach to an already-hooked process before trying to inject.
    attach_only: bool = False
    # Pipe authentication: "random" (per-session token, default), "fixed", or "none".
    pipe_auth: str = "random"
    pipe_token: str = ""
    session_dir: str = ""
    # Loopback port of the C0 headless host (see headless_host.js).
    headless_port: int = 9100


@dataclass(slots=True)
class MessageCacheConfig:
    """Ingress for the message cache.

    A listener of its own rather than a route on the WebUI: this is a data feed, and a producer should not need the
    operator's session token or the chat feature that shares that app. Loopback only, like every other port here.
    """

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 7531


@dataclass(slots=True)
class PluginConfig:
    dirs: list[str] = field(default_factory=lambda: ["plugins"])
    enabled: bool = True
    # Plugins declaring a tier above this are refused at load time.
    max_tier: str = "core"
    watch: bool = True
    # Plugin market: metadata lives on the server, archives on GitHub/Gitee.
    market_url: str = "https://sickcc.online/QSICK/plugins-market"
    market_timeout: float = 8.0
    # Installing runs third-party code; requires the WebUI to be authenticated.
    allow_remote_install: bool = True


@dataclass(slots=True)
class LogConfig:
    level: str = "INFO"
    file: str = ""
    json: bool = False
    # Even at INFO, these categories are shown.
    always_show: list[str] = field(default_factory=lambda: ["Core", "OneBot"])


@dataclass(slots=True)
class StorageConfig:
    """``sqlite`` persists message history; ``memory`` is for tests only."""

    backend: str = "sqlite"
    path: str = ""


@dataclass(slots=True)
class RotationConfig:
    """Message store retention; 0 disables the limit."""

    # 0 means keep forever.
    max_messages: int = 0
    max_days: int = 0


@dataclass(slots=True)
class RuntimeConfig:
    data_dir: str = "data"
    onebot: OneBotConfig = field(default_factory=OneBotConfig)
    webui: WebUIConfig = field(default_factory=WebUIConfig)
    transport: TransportConfig = field(default_factory=TransportConfig)
    plugins: PluginConfig = field(default_factory=PluginConfig)
    log: LogConfig = field(default_factory=LogConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    # Root directory holding C0, C1 ... headless client instances.
    headless_root: str = "headlessClient"
    # Whether QSICK manages instances at all: it will honour each instance's own
    # "随 QSICK 启动" switch, and create the first pipe instance on a device that has none.
    #
    # Note what this is NOT: it does not mean "start every instance". Turning it on starts
    # only the instances whose auto_start is set; with none set, nothing is launched. The
    # old name meant "start C0 automatically", which is why the default flips here -- the
    # new behaviour is safe by default, so shipping it enabled is right.
    headless_auto_start: bool = True
    # pipe 的自启动：开关 + 要拉起的那个 session 的 tmp_id。
    #
    # 和 ``headless_auto_start`` 分开，是因为它们的对象不同。那个管的是"随启动拉起哪些无头实例"，
    # 这个是"随启动拉起哪一个 pipe session"——用户需要显式指定是哪一个，所以还要存 id。
    #
    # 默认关闭：拉起一个完整 QQ 客户端要 1 GB 左右内存，没被要求就不该发生。
    pipe_auto_start: bool = False
    # 空串表示"还没选过"，此时开关即使打开也不会拉起任何东西——比猜一个 session 安全。
    pipe_auto_start_session: str = ""
    # 账号登录后等这么久再激活它的网络配置（秒）。
    #
    # 会话上报"已登录"时客户端还答不了事情：登录帧先到，监听随后挂上，消息服务最后才起来。
    # 在这个窗口里绑监听，等于给消费者一条每个动作都失败或超时的连接。默认 15 秒——
    # 慢一点总比给出一条用不了的连接好，而消费者重连一次要几十秒。
    network_activation_delay: float = 15.0
    message_cache: MessageCacheConfig = field(default_factory=MessageCacheConfig)
    # 取 rkey 的 HTTP 来源。留空则走 OIDB 请求——本客户端上那条路会被服务端以 errorCode=253 拒绝。
    rkey_url: str = "http://ss.xingzhige.com/music_card/rkey"
    rotation: RotationConfig = field(default_factory=RotationConfig)
    # Forward "noise" events (typing, input status) to OneBot clients.
    forward_noise: bool = False
    # 合并转发检索（get_forward_msg / forward.get）是否在每个节点段上保留 QQ 原始对象快照 `raw`。
    # QQ 的原始对象会重复正文、引用和媒体元数据，较大的转发返回会被明显放大；默认不返回。
    forward_raw_snapshot: bool = False
    # Attach to the newest QQ process when several are running.
    account_hint: str = ""
    # 这份配置是从哪个文件读来的。WebUI 保存设置时必须写回**同一个文件**：
    # 曾经因为只认 ``QSICK_CONFIG``/``qsick.json``，用 ``--config other.json``
    # 启动后一旦保存设置，端口就被写进了另一份配置，把正在用的那份改坏。
    source_path: str = ""

    def path(self, *parts: str) -> Path:
        root = Path(self.data_dir).expanduser()
        if not root.is_absolute():
            root = Path.cwd() / root
        p = root.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


_NESTED: dict[str, type] = {
    "onebot": OneBotConfig,
    "webui": WebUIConfig,
    "transport": TransportConfig,
    "plugins": PluginConfig,
    "log": LogConfig,
    "rotation": RotationConfig,
    "storage": StorageConfig,
    "message_cache": MessageCacheConfig,
}


def _coerce(cls: type, raw: Any) -> Any:
    """Recursively build a dataclass from a plain dict, rejecting unknown keys."""
    if not is_dataclass(cls):
        return raw
    if raw is None:
        return cls()
    if not isinstance(raw, dict):
        raise ConfigError(f"{cls.__name__} must be an object, got {type(raw).__name__}")
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"unknown keys in {cls.__name__}: {', '.join(sorted(unknown))}")
    kwargs: dict[str, Any] = {}
    for name, value in raw.items():
        nested = _NESTED.get(name)
        if nested is not None and cls is RuntimeConfig:
            kwargs[name] = _coerce(nested, value)
        elif name == "dirs" and isinstance(value, list):
            kwargs[name] = [str(item) for item in value]
        else:
            kwargs[name] = value
    return cls(**kwargs)


def load_config(path: str | os.PathLike[str] | None = None) -> RuntimeConfig:
    """Load ``qsick.json`` (or ``QSICK_CONFIG``), then layer env overrides."""
    raw: dict[str, Any] = {}
    candidate = Path(path or os.environ.get("QSICK_CONFIG", "qsick.json"))
    if candidate.exists():
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{candidate}: invalid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{candidate}: top level must be an object")

    cfg = _coerce(RuntimeConfig, raw)
    # 记住来源，保存时才写得回原文件。
    cfg.source_path = str(candidate)

    # A handful of environment overrides for container/CI use.
    env_map = {
        "QSICK_DATA_DIR": ("data_dir", str),
        "QSICK_ONEBOT_HOST": ("onebot.host", str),
        "QSICK_ONEBOT_PORT": ("onebot.port", int),
        "QSICK_ONEBOT_TOKEN": ("onebot.access_token", str),
        "QSICK_WEBUI_HOST": ("webui.host", str),
        "QSICK_WEBUI_PORT": ("webui.port", int),
        "QSICK_TRANSPORT": ("transport.mode", str),
        "QSICK_PAYLOAD": ("transport.payload_path", str),
        "QSICK_LOG_LEVEL": ("log.level", str),
    }
    for env_name, (dotted, cast) in env_map.items():
        value = os.environ.get(env_name)
        if value in (None, ""):
            continue
        section, _, leaf = dotted.partition(".")
        if leaf:
            target = getattr(cfg, section)
        else:
            target, leaf = cfg, section
        try:
            setattr(target, leaf, cast(value))
        except ValueError as exc:
            raise ConfigError(f"{env_name}={value!r}: {exc}") from exc

    cfg.onebot.port = int(cfg.onebot.port)
    cfg.webui.port = int(cfg.webui.port)
    return cfg
