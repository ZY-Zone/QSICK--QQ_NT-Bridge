"""Pure-protocol signature transport and its single managed instance.

The transport is intentionally independent of QSICK's QQNT hook transports:
it logs in and talks to QQ over the network using a qskey-protected signing
server.  This package owns the persisted instance configuration, lifecycle,
QR/login state, and the bridge into QSICK's normal event/account pipeline.
"""

from .config import (
    DEFAULT_SIGN_SERVER,
    DEFAULT_QQ_VERSION,
    DEFAULT_QUA,
    PLATFORMS,
    PROTOCOLS,
    SignatureAdvanced,
    SignatureConfig,
    default_advanced,
    default_qua,
    default_qq_version,
    normalize_platform,
    normalize_protocol,
)

__all__ = [
    "DEFAULT_SIGN_SERVER",
    "DEFAULT_QQ_VERSION",
    "DEFAULT_QUA",
    "PLATFORMS",
    "PROTOCOLS",
    "SignatureAdvanced",
    "SignatureConfig",
    "default_advanced",
    "default_qua",
    "default_qq_version",
    "normalize_platform",
    "normalize_protocol",
]
