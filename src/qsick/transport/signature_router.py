"""Route one normal-mode runtime between its injected instances and the signature instance.

Signature mode runs :class:`~qsick.signature.transport.SignatureTransport` as the
whole runtime transport.  Normal mode keeps its injected transport (headless
sessions and pipe sessions) but may also run the single signature instance.  The
runtime gives actions, media/rkey lookups and plugins this router so a request
for the signature account reaches :class:`~qsick.signature.manager.SignatureManager`
while every other request keeps going to the injected transport.

The router only owns request routing.  Signature login/message events are
consumed by the runtime separately, and the runtime starts/stops the signature
manager itself, so an inactive signature instance adds no background work here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

from .base import LoginState, PacketEvent, SendResult, Transport


class SignatureRouter(Transport):
    """A transparent transport wrapper that routes signature-account calls."""

    def __init__(
        self,
        primary: Transport,
        signature: Any,
        *,
        primary_account: Callable[[], str] | None = None,
    ) -> None:
        self.primary = primary
        self.signature = signature
        self._resolve_primary_account = primary_account

    # -------------------------------------------------------------- delegation

    @property
    def name(self) -> str:
        # Keep the underlying transport's name.  Runtime and WebUI code use it
        # for capabilities and account validation that are still provided by
        # the injected transport.
        return self.primary.name

    def __getattr__(self, name: str) -> Any:
        # Everything not explicitly implemented here (push, logins, login_for,
        # set_account_sessions, info, payload-specific hooks) belongs to the
        # primary transport.
        if name == "primary":
            raise AttributeError(name)
        return getattr(self.primary, name)

    @property
    def login(self) -> LoginState:
        return self.primary.login

    async def start(self) -> None:
        await self.primary.start()

    async def stop(self) -> None:
        await self.primary.stop()

    async def events(self) -> AsyncIterator[PacketEvent]:
        async for event in self.primary.events():
            yield event

    async def ping(self) -> float:
        return await self.primary.ping()

    # ----------------------------------------------------------------- routing

    def _signature_account(self) -> str:
        login = getattr(self.signature, "login", None)
        if login is None or not bool(getattr(login, "logged_in", False)):
            return ""
        uin = str(getattr(login, "uin", "") or "").strip()
        return uin if uin and uin != "0" else ""

    def _primary_has_login(self) -> bool:
        logins = getattr(self.primary, "logins", None)
        if callable(logins):
            try:
                return any(bool(getattr(state, "logged_in", False))
                           for state in logins().values())
            except Exception:  # noqa: BLE001 - a routing probe must not break sends
                pass
        try:
            return bool(getattr(self.primary.login, "logged_in", False))
        except Exception:  # noqa: BLE001
            return False

    def _targets_signature(self, account: str) -> bool:
        signature_account = self._signature_account()
        if not signature_account:
            return False
        if account:
            return account == signature_account
        # With no explicit account, follow the runtime's primary-account choice
        # when it has one.  Otherwise only take the signature account when the
        # injected side has none: with both sides live, guessing would send an
        # injected account's request to the signature instance.
        resolved = ""
        if self._resolve_primary_account is not None:
            try:
                resolved = str(self._resolve_primary_account() or "").strip()
            except Exception:  # noqa: BLE001
                resolved = ""
        if resolved:
            return resolved == signature_account
        return not self._primary_has_login()

    async def send(
        self,
        op: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> SendResult:
        payload = params if isinstance(params, dict) else {}
        account = str(payload.get("account") or "").strip()
        if self._targets_signature(account):
            if not isinstance(params, dict):
                return SendResult.failure("invalid signature action request", status=1400)
            return await self.signature.send(op, dict(params))
        return await self.primary.send(op, params, timeout=timeout)
