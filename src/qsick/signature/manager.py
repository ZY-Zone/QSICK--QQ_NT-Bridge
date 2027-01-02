"""Lifecycle and state for QSICK's single signature-protocol instance.

The manager is deliberately independent from the pipe-session machinery.  It
owns one persisted configuration, one engine, and the small amount of state
the WebUI and the runtime account registry need.  QSICK's normal message store
and event mapper are reached by publishing :class:`PacketEvent` objects through
the same event fan-out used by every other transport.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
from io import BytesIO
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from ..config import ConfigError, RuntimeConfig
from ..log import get_logger
from ..transport.base import EventFanout, LoginState, PacketEvent, SendResult
from .config import DEFAULT_SIGN_SERVER, SignatureConfig
from .store import SignatureStore

log = get_logger("Transport.Signature")


class SignatureManager:
    """One signature instance, never more.

    Construction is safe when no instance has been configured: configuration and
    status are still readable, and no network or process activity starts until
    :meth:`start` is called.
    """

    INSTANCE_ID = "signature"

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        engine_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._runtime_config = config
        self._store = SignatureStore(config)
        self._engine_factory = engine_factory
        self._fanout = EventFanout()
        self._fanout_bound = False
        self._lock = asyncio.Lock()
        self._load_error = ""
        try:
            self._config: SignatureConfig | None = self._store.load()
        except Exception as exc:  # noqa: BLE001 - a bad file is surfaced, not fatal
            self._config = None
            self._load_error = str(exc)
            log.warn("signature instance configuration could not be loaded",
                     error=f"{type(exc).__name__}: {exc}")
        self._engine: Any = None
        self._running = False
        self._starting = False
        self._phase = "stopped"
        self._detail = ""
        self._error = self._load_error
        self._last_engine_error = ""
        self._qr_url = ""
        self._qr_image = ""
        self._kicked = False
        self._kick_reason = ""
        self._security_kicked = False
        self._observability: dict[str, Any] = {}
        self._login = LoginState()
        self._login_identity = ""
        self._report_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ basic

    @property
    def configured(self) -> bool:
        return self._config is not None

    @property
    def config(self) -> SignatureConfig | None:
        return self._config

    @property
    def signature_mode(self) -> bool:
        return str(self._runtime_config.transport.mode).lower() == "signature"

    @property
    def login(self) -> LoginState:
        return self._login

    def events(self):
        """Async iterator of runtime events emitted by this transport."""
        if not self._fanout_bound:
            self._fanout.bind_loop(asyncio.get_running_loop())
            self._fanout_bound = True
        return self._fanout.stream()

    def _publish(self, event: PacketEvent) -> None:
        if not self._fanout_bound:
            try:
                self._fanout.bind_loop(asyncio.get_running_loop())
                self._fanout_bound = True
            except RuntimeError:
                pass
        self._fanout.publish(event)

    # --------------------------------------------------------------- snapshots

    def status(self) -> dict[str, Any]:
        cfg = self._config
        uin = str(self._login.uin or "").strip()
        if uin == "0":
            uin = ""
        return {
            "configured": cfg is not None,
            "mode": "signature" if self.signature_mode else "normal",
            "running": self._running,
            "starting": self._starting,
            "logged_in": bool(self._login.logged_in),
            "online": bool(self._login.logged_in and self._login.online),
            "account": {"uin": uin, "nickname": str(self._login.nickname or "")},
            "phase": self._phase,
            "detail": self._detail,
            "error": self._error,
            "qr": self._qr_image,
            "qr_url": self._qr_url,
            "kicked": self._kicked,
            "kick_reason": self._kick_reason,
            "security_kicked": self._security_kicked,
            "config": cfg.public_dict() if cfg is not None else None,
            "auto_login": bool(cfg.auto_login) if cfg is not None else False,
            "status_command": bool(cfg.status_command) if cfg is not None else False,
            "observability": self._observability,
        }

    def qrcode(self) -> dict[str, Any]:
        uin = str(self._login.uin or "").strip()
        if uin == "0":
            uin = ""
        return {
            "qr": self._qr_image,
            "qr_url": self._qr_url,
            "stage": self._phase,
            "uin": uin,
            "logged_in": bool(self._login.logged_in),
            "online": bool(self._login.logged_in and self._login.online),
            "error": self._error,
        }

    def online_row(self) -> dict[str, Any] | None:
        uin = str(self._login.uin or "").strip()
        if not self._login.logged_in or not uin or uin == "0":
            return None
        name = (self._config.advanced.display_name if self._config else "").strip()
        return {
            "id": uin,
            "qq": uin,
            "label": f"{uin} · 签名{(' ' + name) if name else ''}",
            "kind": "signature",
            "session": self.INSTANCE_ID,
            "logged_in": True,
            "running": self._running,
            "nickname": str(self._login.nickname or ""),
            "phase": self._phase,
        }

    def status_command_uins(self) -> set[str]:
        if not self._config or not self._config.status_command:
            return set()
        uin = str(self._login.uin or "").strip()
        if not self._login.logged_in or not uin or uin == "0":
            return set()
        return {uin}

    # ------------------------------------------------------------ configuration

    async def save_config(self, raw: dict[str, Any]) -> SignatureConfig:
        async with self._lock:
            if self._running or self._starting:
                raise ConfigError("请先关闭签名实例，再更改配置")
            fallback = self._config.authorizekey if self._config else ""
            candidate = SignatureConfig.from_dict(raw, fallback_key=fallback)
            previous = self._config
            saved = self._store.save(candidate)
            self._config = saved
            self._load_error = ""
            self._error = ""
            self._phase = "stopped"
            self._detail = ""
            self._qr_url = ""
            self._qr_image = ""
            # A changed signing identity invalidates any cached ticket.  Keeping
            # display-name/proxy changes does not necessarily invalidate the
            # session, but clearing on any signing-affecting change is safer.
            if previous is not None and any(
                getattr(previous, field) != getattr(saved, field)
                for field in ("platform", "protocol", "authorizekey")
            ):
                self._clear_session()
            return saved

    def set_status_command(self, enabled: bool) -> SignatureConfig:
        if self._config is None:
            raise ConfigError("signature instance not configured")
        self._config = self._store.save(SignatureConfig(
            platform=self._config.platform,
            protocol=self._config.protocol,
            authorizekey=self._config.authorizekey,
            server_url=self._config.server_url,
            auto_login=self._config.auto_login,
            status_command=bool(enabled),
            advanced=self._config.advanced,
        ))
        return self._config

    def set_auto_login(self, enabled: bool) -> SignatureConfig:
        if self._config is None:
            raise ConfigError("signature instance not configured")
        self._config = self._store.save(SignatureConfig(
            platform=self._config.platform,
            protocol=self._config.protocol,
            authorizekey=self._config.authorizekey,
            server_url=self._config.server_url,
            auto_login=bool(enabled),
            status_command=self._config.status_command,
            advanced=self._config.advanced,
        ))
        return self._config

    def _clear_session(self) -> None:
        try:
            self._store.session_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warn("could not clear signature session", error=str(exc))

    # --------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        if self._config is None:
            raise ConfigError("请先创建签名实例")
        async with self._lock:
            if self._running or self._starting:
                return
            self._starting = True
            self._error = ""
            self._detail = ""
            self._phase = "starting"
            self._login = LoginState()
            try:
                self._engine = self._make_engine()
                starter = getattr(self._engine, "start", None)
                if starter is None:
                    raise RuntimeError("signature protocol engine has no start()")
                # QrLoginEngine.start() is deliberately synchronous and
                # non-blocking.  auto_login is part of EngineConfig, derived
                # from the persisted SignatureConfig.
                result = starter()
                if asyncio.iscoroutine(result):
                    await result
                self._running = True
                if self._phase == "starting":
                    self._phase = "waiting_qr"
            except Exception as exc:  # noqa: BLE001 - surface startup errors to the UI
                self._running = False
                self._phase = "error"
                self._error = f"{type(exc).__name__}: {exc}"
                self._engine = None
                log.warn("signature instance start failed", error=self._error)
                raise ConfigError(self._error) from exc
            finally:
                self._starting = False

    async def stop(self) -> None:
        async with self._lock:
            engine = self._engine
            self._engine = None
            was_running = self._running
            self._running = False
            self._phase = "stopped"
            self._detail = ""
            self._qr_url = ""
            self._qr_image = ""
            if engine is not None:
                stopper = getattr(engine, "stop", None)
                if stopper is not None:
                    try:
                        result = stopper()
                        if asyncio.iscoroutine(result):
                            await result
                        waiter = getattr(engine, "wait_done", None)
                        if waiter is not None:
                            waited = waiter(5.0)
                            if asyncio.iscoroutine(waited):
                                await waited
                    except Exception as exc:  # noqa: BLE001 - stopping must be best effort
                        log.warn("signature engine stop failed", error=f"{type(exc).__name__}: {exc}")
            self._phase = "stopped"
            if was_running or self._login.logged_in or str(self._login.uin or "") not in ("", "0"):
                self._set_login(LoginState(), emit=True)

    async def delete(self) -> bool:
        await self.stop()
        async with self._lock:
            removed = self._store.delete()
            self._config = None
            self._error = ""
            self._load_error = ""
            self._phase = "stopped"
            self._login = LoginState()
            self._login_identity = ""
            return removed

    async def refresh_qr(self) -> None:
        if not self._running or self._engine is None:
            raise ConfigError("签名实例未运行")
        engine = self._engine
        refresher = getattr(engine, "refresh_qr", None)
        if refresher is not None:
            result = refresher()
            if asyncio.iscoroutine(result):
                result = await result
            if result is False:
                raise ConfigError("当前不在等待二维码阶段")
            return
        # The login engine has no dedicated refresh verb, so restart its
        # non-blocking login task.  This is equivalent to closing/reopening the
        # QR code and keeps the manager API stable.
        stopper = getattr(engine, "stop", None)
        if stopper is None:
            raise ConfigError("当前签名协议实现不支持刷新二维码")
        result = stopper()
        if asyncio.iscoroutine(result):
            await result
        waiter = getattr(engine, "wait_done", None)
        if waiter is not None:
            waited = waiter(5.0)
            if asyncio.iscoroutine(waited):
                await waited
        self._qr_url = ""
        self._qr_image = ""
        starter = getattr(engine, "start", None)
        if starter is None:
            raise ConfigError("当前签名协议实现不支持刷新二维码")
        result = starter()
        if asyncio.iscoroutine(result):
            await result

    async def send(self, op: str, params: dict[str, Any] | None = None) -> SendResult:
        if not self._running or self._engine is None:
            return SendResult.failure("签名实例未运行")
        sender = getattr(self._engine, "send", None)
        if sender is None:
            return SendResult.failure(f"signature transport does not implement {op}")
        try:
            result = sender(op, params or {})
            if asyncio.iscoroutine(result):
                result = await result
            if isinstance(result, SendResult):
                return result
            if isinstance(result, dict):
                return SendResult(ok=True, data=result)
            return SendResult.failure(f"signature transport returned {type(result).__name__}")
        except Exception as exc:  # noqa: BLE001
            return SendResult.failure(f"{type(exc).__name__}: {exc}")

    # --------------------------------------------------------------- engine glue

    def _make_engine(self):
        if self._engine_factory is not None:
            return self._engine_factory(self._on_engine_state, self._on_engine_event)
        from .protocol import QrLoginEngine  # imported lazily so normal mode works without it

        return QrLoginEngine(
            self._config,
            session_path=self._store.session_path,
            known_uins_path=self._store.known_uins_path,
            on_state=self._on_engine_state,
            on_event=self._on_engine_event,
        )

    def _on_engine_state(self, state: dict[str, Any] | str) -> None:
        """Receive login/QR state from the protocol engine.

        Engines use a small vocabulary of names; normalising here keeps the
        WebUI/runtime contract stable while the protocol layer evolves.
        """
        if isinstance(state, str):
            state = {"phase": state}
        if not isinstance(state, dict):
            return
        phase = str(state.get("phase") or state.get("stage") or state.get("state") or "").strip()
        if phase:
            self._phase = phase
        uin = str(state.get("uin") or state.get("user_id") or self._login.uin or "").strip()
        nickname = str(state.get("nickname") or self._login.nickname or "")
        logged_in = bool(state.get("logged_in", self._login.logged_in))
        online = bool(state.get("online", logged_in))
        error_code = str(state.get("error_code") or "")
        stage = str(state.get("stage") or "")
        kicked = bool(state.get("kicked", False)) or error_code == "kicked" or stage == "kicked"
        kick_reason = str(state.get("kick_reason") or state.get("reason") or state.get("error") or "")
        security = bool(state.get("security_kicked", False))
        error = str(state.get("error") or state.get("message") or "")
        if any(key in state for key in ("qr", "qr_image", "qr_data", "qr_image_png_b64", "qr_url")):
            png_b64 = state.get("qr_image_png_b64")
            data_image = state.get("qr_image") or state.get("qr")
            qr_data = state.get("qr_data")
            qr_url = state.get("qr_url")
            if png_b64:
                self._qr_image = f"data:image/png;base64,{png_b64}"
            elif isinstance(data_image, str) and data_image:
                self._qr_image = data_image
            elif isinstance(qr_data, str) and qr_data.startswith("data:"):
                self._qr_image = qr_data
            else:
                self._qr_image = self._render_qr(str(qr_url or qr_data or ""))
            self._qr_url = str(qr_url or "")
            if not self._qr_image and self._qr_url:
                self._qr_image = self._render_qr(self._qr_url)
        if "detail" in state:
            self._detail = str(state.get("detail") or "")
        elif stage:
            self._detail = stage
        if "error" in state:
            self._error = error
        elif error:
            self._error = error
        elif logged_in:
            self._error = ""
        if error and error != self._last_engine_error:
            self._last_engine_error = error
            log.warn(
                "signature instance error",
                phase=phase,
                stage=stage,
                code=error_code,
                error=error,
            )
        elif not error:
            self._last_engine_error = ""
        if "running" in state:
            self._running = bool(state.get("running"))
        else:
            if not self._running and phase not in ("stopped", "error", "offline", "idle"):
                self._running = True
            if phase in ("online", "ready"):
                self._running = True
            if phase in ("stopped", "offline", "error", "idle"):
                self._running = False
        if isinstance(state.get("observability"), dict):
            self._observability = state["observability"]
        self._kicked = kicked
        self._kick_reason = kick_reason if kicked else ""
        self._security_kicked = security if kicked else False
        identity = f"{uin}|{nickname}|{int(logged_in)}|{int(online)}|{int(kicked)}|{int(security)}"
        if identity != self._login_identity:
            state_obj = LoginState(
                logged_in=logged_in and not kicked,
                uin=uin or "0",
                nickname=nickname,
                online=online and logged_in and not kicked,
                kicked=kicked,
                kick_reason=self._kick_reason,
                security_kicked=self._security_kicked,
            )
            # An initial "no account yet" state is not a login transition; it
            # would otherwise publish a spurious offline event before the QR
            # stage even starts.  Emit once an account is involved or a prior
            # login is being torn down/kicked.
            emit = bool(logged_in or kicked or self._login.logged_in or self._login.kicked)
            self._set_login(state_obj, emit=emit)

    def _on_engine_event(self, event: Any) -> None:
        """Forward message/notice events emitted by the protocol engine.

        Accepted shapes are deliberately loose: a ``PacketEvent`` is forwarded,
        a mapping with ``cmd``/``body`` becomes one, and a mapping carrying a
        QSICK event payload is wrapped under a synthetic ``signature.event``
        command for a later mapper.  The concrete protocol layer will settle on
        the first shape; supporting the variants costs nothing here.
        """
        if isinstance(event, PacketEvent):
            event.instance = event.instance or self.INSTANCE_ID
            event.account = event.account or str(self._login.uin or "")
            self._publish(event)
            return
        if not isinstance(event, dict):
            return
        # Engine meta events (signature_login / signature_push) are lifecycle and
        # observability events, not chat/notice events for the mapper.  They still
        # belong on the runtime event bus so plugins and OneBot clients can see
        # them.  Strip the QR credential: callers that need it go through the
        # permission-gated signature_qrcode() API instead of every events.read
        # plugin receiving it as a side effect.
        if str(event.get("post_type") or "") == "meta_event":
            payload = copy.deepcopy(event)
            login = payload.get("login")
            for key in ("qr", "qr_image", "qr_image_png_b64", "qr_url", "qr_data",
                        "qr_token", "qr_string"):
                payload.pop(key, None)
                if isinstance(login, dict):
                    login.pop(key, None)
            account = str(event.get("self_id") or "").strip()
            if not account or account == "0":
                account = str(self._login.uin or "")
            self._publish(PacketEvent(
                cmd="signature.meta",
                body=json.dumps(payload, ensure_ascii=False).encode(),
                kind="meta",
                instance=self.INSTANCE_ID,
                account=account,
            ))
            return
        if "qsick_cmd" in event or "cmd" in event:
            cmd = str(event.get("qsick_cmd") or event.get("cmd") or "")
            payload = event.get("payload", event.get("body", {}))
            if isinstance(payload, (bytes, bytearray)):
                body = bytes(payload)
            else:
                body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode()
            self._publish(PacketEvent(
                cmd=cmd,
                body=body,
                value=int(event.get("value") or 0),
                kind=str(event.get("kind") or ("message" if cmd.startswith("message.") else "packet")),
                instance=str(event.get("instance") or self.INSTANCE_ID),
                account=str(event.get("account") or self._login.uin or ""),
            ))
            return
        # A bare payload: keep it, but identify it explicitly as a signature
        # event so that later code can route it without guessing.
        self._publish(PacketEvent(
            cmd="signature.event",
            body=json.dumps(event, ensure_ascii=False).encode(),
            kind="message",
            instance=self.INSTANCE_ID,
            account=str(event.get("self_id") or self._login.uin or ""),
        ))

    def _set_login(self, state: LoginState, *, emit: bool) -> None:
        previous = self._login
        became_logged_in = (
            bool(state.logged_in)
            and (not previous.logged_in or str(previous.uin or "") != str(state.uin or ""))
        )
        self._login = state
        self._login_identity = (
            f"{state.uin}|{state.nickname}|{int(state.logged_in)}|{int(state.online)}|"
            f"{int(state.kicked)}|{int(state.security_kicked)}"
        )
        if not emit:
            return
        payload: dict[str, Any] = {
            "logged_in": state.logged_in,
            "uin": state.uin,
            "nickname": state.nickname,
            "online": state.online,
            "kicked": state.kicked,
            "reason": state.kick_reason,
            "security_kicked": state.security_kicked,
        }
        self._publish(PacketEvent(
            cmd="login",
            body=json.dumps(payload, ensure_ascii=False).encode(),
            kind="login",
            instance=self.INSTANCE_ID,
            account=state.uin if state.uin not in ("", "0") else "",
        ))
        if became_logged_in and str(state.uin or "").strip() not in ("", "0"):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                self._report_task = loop.create_task(self._report_login(str(state.uin)))

    # ------------------------------------------------------------- sign-server glue

    @staticmethod
    def _login_report_url(cfg: SignatureConfig) -> str:
        """POST target for the qskey login report.

        The configurable server address may already include the /milky or
        /onebot signing root because that is how the signing API is commonly
        documented.  Normalize it away before appending the report path.
        """
        base = (cfg.server_url or "").strip() or DEFAULT_SIGN_SERVER
        base = base.rstrip("/")
        parts = urlsplit(base)
        path = parts.path.rstrip("/")
        for suffix in ("/milky", "/onebot"):
            if path.endswith(suffix):
                path = path[: -len(suffix)]
                break
        root = "/onebot" if cfg.protocol == "onebot" else "/milky"
        return urlunsplit((parts.scheme, parts.netloc, f"{path}{root}/api/sign/login-report", "", ""))

    async def _report_login(self, uin: str) -> None:
        """Best-effort QSICK-sign login telemetry.

        The signing server already records login-command signatures when they
        carry a uin; this explicit report makes the result authoritative for
        all three signing flavors and is what the qskey page displays.
        """
        cfg = self._config
        if cfg is None:
            return
        try:
            import httpx

            url = self._login_report_url(cfg)
            payload = {
                "uin": uin,
                "platform": "Windows" if cfg.platform == "windows" else "Linux",
                "protocol": cfg.protocol,
            }
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(
                    url, json=payload,
                    headers={"Authorization": f"Bearer {cfg.authorizekey}"},
                )
            if response.status_code >= 400:
                log.warn("qskey login report failed", status=response.status_code, url=url)
        except Exception as exc:  # noqa: BLE001 - telemetry must not break login
            log.warn("qskey login report failed", error=f"{type(exc).__name__}: {exc}")

    # ----------------------------------------------------------------- QR image

    @staticmethod
    def _render_qr(text: str) -> str:
        """Render a QR URL as an SVG data URI, if a QR encoder is available.

        The protocol engine may already provide an image; this fallback keeps
        the WebUI usable when it only hands back the QQ URL.
        """
        if not text:
            return ""
        try:
            import qrcode
            import qrcode.image.svg
        except Exception:  # noqa: BLE001 - the UI can still show the raw QR URL
            return ""
        try:
            image = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage)
            buffer = BytesIO()
            image.save(buffer)
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
            return f"data:image/svg+xml;base64,{encoded}"
        except Exception:  # noqa: BLE001
            return ""
