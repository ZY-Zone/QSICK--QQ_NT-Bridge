"""Pure-protocol QQNT login (QR + session) for QSICK's signature mode.

This package talks to QQ's SSO endpoint itself.  It does not inject into a QQ
client, does not read a QQ process, and does not use external QQ client
binaries.  The signing server only signs SSO packets.

Primary integration API::

    from qsick.signature.protocol import QrLoginEngine

    engine = QrLoginEngine(signature_config, session_path, on_state, on_event)
    engine.start()                # non-blocking, returns immediately
    snapshot = engine.snapshot()  # running/phase/qr_url/uin/nickname/error ...
    engine.stop()                 # cancel + close cleanly

The same package includes a minimal message layer (``MessageLayer`` and
``QrLoginEngine.send``) so signature-mode accounts can use QSICK's message
cache.  See ``README.md`` in this directory for the wire/protocol layers.
"""

from .engine import EngineConfig, QrLoginEngine
from .clock import ProtocolClock
from .errors import (
    A1RefreshError,
    LoginCancelled,
    LoginRejected,
    MessageSendError,
    OnlineRejected,
    ProtocolError,
    SessionError,
    SignatureError,
    SignerError,
    SignerUnavailable,
    TransportError,
    UnusualDeviceRequired,
    WtLoginError,
)
from .messaging import (
    MSG_PUSH_COMMAND,
    SEND_MESSAGE_COMMAND,
    CachedMessage,
    MessageLayer,
)
from .session import (
    SESSION_SCHEMA_VERSION,
    SessionCredentials,
    SessionData,
    SessionStore,
)
from .signer import (
    DEFAULT_QQ_VERSION,
    DEFAULT_QUA,
    DEFAULT_SIGN_SERVER,
    SignRequest,
    SignResult,
    SecTokenChallenge,
    SignerClient,
    normalize_platform,
    normalize_protocol,
)
from .sso import AppProfile, SsoRequestInfo, SsoResponse
from .transport import QqSsoClient, QqTransport, TransportClosed
from .token import (
    MAX_SEC_TOKEN_BYTES,
    SecTokenInfo,
    parse_sec_token,
    parse_sec_token_message,
    parse_sec_token_response,
)
from .wtlogin import (
    SERVER_PUBLIC_KEY,
    LoginCredentials,
    QrCodeInfo,
    QrStateInfo,
    WtLoginCodec,
)

__all__ = [
    "A1RefreshError",
    "AppProfile",
    "DEFAULT_QQ_VERSION",
    "DEFAULT_QUA",
    "DEFAULT_SIGN_SERVER",
    "EngineConfig",
    "LoginCancelled",
    "LoginCredentials",
    "LoginRejected",
    "MSG_PUSH_COMMAND",
    "MessageLayer",
    "MessageSendError",
    "MAX_SEC_TOKEN_BYTES",
    "OnlineRejected",
    "ProtocolError",
    "ProtocolClock",
    "QqSsoClient",
    "QqTransport",
    "QrCodeInfo",
    "QrLoginEngine",
    "QrStateInfo",
    "SESSION_SCHEMA_VERSION",
    "SERVER_PUBLIC_KEY",
    "SessionCredentials",
    "SessionData",
    "SessionError",
    "SessionStore",
    "SEND_MESSAGE_COMMAND",
    "SignatureError",
    "SignRequest",
    "SignResult",
    "SignerClient",
    "SignerError",
    "SignerUnavailable",
    "SsoRequestInfo",
    "SsoResponse",
    "SecTokenInfo",
    "SecTokenChallenge",
    "TransportClosed",
    "TransportError",
    "UnusualDeviceRequired",
    "WtLoginCodec",
    "WtLoginError",
    "CachedMessage",
    "normalize_platform",
    "normalize_protocol",
    "parse_sec_token",
    "parse_sec_token_message",
    "parse_sec_token_response",
]
