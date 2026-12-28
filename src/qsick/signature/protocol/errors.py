"""Exceptions raised by the pure-protocol signature transport.

The names are intentionally transport-neutral: the manager can catch
``SignatureError`` for everything, or the narrower classes to decide whether a
session should be discarded, whether the signing server is unavailable, etc.
"""

from __future__ import annotations


class SignatureError(Exception):
    """Base class for every error in this package."""


class ProtocolError(SignatureError):
    """A QQ packet or an internal protocol structure could not be parsed."""


class TransportError(SignatureError):
    """The TCP connection to QQ failed or was closed while waiting for a reply."""


class SignerError(SignatureError):
    """The signing server rejected a request or returned an invalid answer."""

    def __init__(self, message: str, *, status: int | None = None, retcode: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retcode = retcode


class SignerUnavailable(SignerError):
    """The signing server, or the selected platform behind it, is offline.

    QSICK-sign deliberately answers HTTP 503 for Windows while no Windows
    signing agent is connected.  Callers may continue a login without a
    signature when this is raised, or surface a friendlier message.
    """


class WtLoginError(SignatureError):
    """A WTLogin packet reported a failure (state byte or TLV 0x146)."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        title: str = "",
        stage: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.title = title
        self.stage = stage


class SessionError(SignatureError):
    """Persisted session data is unreadable or has an unsupported schema."""


class LoginRejected(SignatureError):
    """QQ rejected the stored credentials; the caller should clear them."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class LoginCancelled(SignatureError):
    """The login was stopped by the caller while a stage was in progress."""


class OnlineRejected(LoginRejected):
    """Online registration was refused (retcode or a non-success register reply)."""


class A1RefreshError(SignatureError):
    """A1 refresh failed transiently; the stored A1 must be preserved."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        title: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.title = title


class UnusualDeviceRequired(WtLoginError):
    """A1 renewal needs QR/device confirmation before tickets can be issued.

    The server supplies an opaque ``unusual_sig`` (and, on the same NTLogin
    response, an optional cookie).  The signal is sent back in a QR-code fetch
    (TLV 0x11); after confirmation the dedicated
    ``SsoNTLoginEasyLoginUnusualDevice`` command completes renewal.
    """

    def __init__(
        self,
        message: str,
        *,
        code: int = 140022011,
        title: str = "",
        unusual_sig: bytes = b"",
        qr_sig: str = "",
        cookie: str = "",
    ) -> None:
        super().__init__(message, code=code, title=title, stage="easy_login")
        self.unusual_sig = bytes(unusual_sig)
        self.qr_sig = qr_sig
        self.cookie = cookie


class MessageSendError(SignatureError):
    """QQ refused an outgoing message or the canonical elements are unsupported."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


__all__ = [
    "A1RefreshError",
    "LoginCancelled",
    "LoginRejected",
    "MessageSendError",
    "OnlineRejected",
    "ProtocolError",
    "SessionError",
    "SignatureError",
    "SignerError",
    "SignerUnavailable",
    "TransportError",
    "UnusualDeviceRequired",
    "WtLoginError",
]
