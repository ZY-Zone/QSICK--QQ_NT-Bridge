"""Transport facade for the signature-protocol manager."""

from __future__ import annotations

from typing import Any, AsyncIterator

from ..transport.base import LoginState, PacketEvent, SendResult, Transport, TransportError
from .manager import SignatureManager


class SignatureTransport(Transport):
    name = "signature"

    def __init__(self, manager: SignatureManager) -> None:
        self.manager = manager

    @property
    def login(self) -> LoginState:
        return self.manager.login

    def logins(self) -> dict[str, LoginState]:
        """Expose the signature account under the manager's stable instance id.

        This lets Runtime.start() adopt an account that logged in while the
        transport was still starting, before the event consumer existed.
        """
        return {self.manager.INSTANCE_ID: self.manager.login}

    async def start(self) -> None:
        # Bind the manager's event fan-out before any engine callback can fire.
        self.manager.events()
        if self.manager.signature_mode and self.manager.configured and self.manager.config.auto_login:
            try:
                await self.manager.start()
            except Exception as exc:  # noqa: BLE001 - WebUI remains usable to fix/report
                self.manager._error = f"{type(exc).__name__}: {exc}"

    async def stop(self) -> None:
        await self.manager.stop()

    async def send(
        self,
        op: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> SendResult:
        return await self.manager.send(op, params or {})

    async def events(self) -> AsyncIterator[PacketEvent]:
        async for event in self.manager.events():
            yield event

    def info(self) -> dict[str, Any]:
        return {"mode": "signature", "configured": self.manager.configured}
