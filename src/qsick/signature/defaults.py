"""Shared defaults and migrations for signature-transport settings."""

from __future__ import annotations

from typing import Any

#: Beacon appkey recovered from QQ 3.2.36-55723 traffic.
DEFAULT_BEACON_APPKEY = "0WEB04SGH543EALS"
#: Previous placeholder accepted by older QSICK builds.
LEGACY_BEACON_APPKEY = "0WEB0C0CG154MK0F"
#: Captured Beacon heartbeat-event cadence.
DEFAULT_BEACON_INTERVAL = 600.0
#: Previous placeholder cadence accepted by older QSICK builds.
LEGACY_BEACON_INTERVAL = 300.0
#: Captured SsoHeartbeat steady-state cadence.
DEFAULT_SSOHEARTBEAT_INTERVAL = 360.0


def normalize_beacon_appkey(value: Any) -> str:
    """Replace the old placeholder (or an empty value) with the live appkey."""

    text = str(value or "").strip()
    if not text or text == LEGACY_BEACON_APPKEY:
        return DEFAULT_BEACON_APPKEY
    return text


__all__ = [
    "DEFAULT_BEACON_APPKEY",
    "DEFAULT_BEACON_INTERVAL",
    "DEFAULT_SSOHEARTBEAT_INTERVAL",
    "LEGACY_BEACON_APPKEY",
    "LEGACY_BEACON_INTERVAL",
    "normalize_beacon_appkey",
]
