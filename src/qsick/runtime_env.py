"""The one environment fact every entry point reads before doing anything else.

Importing the package executes this module synchronously. The rest of QSICK
branches on ``PLATFORM`` / ``IS_WINDOWS`` / ``IS_LINUX`` instead of scattering
``os.name`` checks through feature code.
"""
from __future__ import annotations

import os
import sys

WINDOWS = "windows"
LINUX = "linux"
UNKNOWN = "unknown"


def detect() -> str:
    if os.name == "nt":
        return WINDOWS
    if sys.platform.startswith("linux"):
        return LINUX
    return UNKNOWN


#: Read once, at import time. This is the global the startup self-check and all
#: platform branches use.
PLATFORM = detect()
IS_WINDOWS = PLATFORM == WINDOWS
IS_LINUX = PLATFORM == LINUX
