"""Identity arguments for the live probes.

An identity comes from the command line or the environment. Nothing here invents a fallback and
nothing reads `tests/testaccount.json`: a probe without flags must stop, not quietly aim at
whatever account happens to be logged in. The JSON exists for the test suite (see
`tests/identities.py`), where the values are fixtures rather than live targets.

Environment names are per identity, not per script, so one shell can drive every probe:

    QSICK_TEST_ACCOUNT       the logged-in account
    QSICK_TEST_GROUP         the group it owns
    QSICK_TEST_MEMBER_GROUP  a group where it is only a member
    QSICK_TEST_PEER          a friend to read
    QSICK_TEST_OTHER         a second account, for two-sided scenarios
"""

from __future__ import annotations

import os


def text(name: str) -> str:
    """An identity string from the environment, or "" when unset."""
    return os.environ.get(name, "").strip()


def number(name: str) -> int:
    """An identity number from the environment, or 0 when unset or not a number."""
    raw = text(name)
    return int(raw) if raw.isdigit() else 0


def require(parser: object, value: object, flag: str, env: str) -> None:
    """Stop with a readable message when an identity was not supplied."""
    if value:
        return
    parser.error(f"{flag} 必填（或设置环境变量 {env}）")  # type: ignore[attr-defined]
