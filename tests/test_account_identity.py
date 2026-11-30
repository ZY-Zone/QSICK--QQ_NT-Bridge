"""Identity must follow the request's account, not the runtime's primary one.

Found by live testing: with two accounts logged in (220***8865 and 390***8034), every Milky
`get_login_info` reported 220***8865 -- even when the request body pinned 390***8034 and the
network profile was owned by 390***8034. `ActionContext.login` is a runtime-wide view
("at least one instance is logged in"), so `self_id` was the primary account no matter which
account the request named.
"""
from __future__ import annotations

from identities import ACCOUNTS

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qsick.transport.base import LoginState  # noqa: E402


def context(account: str, logins: dict, primary: str):
    """A real ActionContext over a runtime that has two accounts logged in."""
    from qsick.onebot.context import ActionContext

    runtime = SimpleNamespace(_logins=logins, self_id=int(primary) if primary.isdigit() else 0)
    return ActionContext(
        runtime=runtime,
        transport=SimpleNamespace(),
        config=SimpleNamespace(),
        store=SimpleNamespace(),
        rkey=None,
        media=None,
        login=SimpleNamespace(logged_in=True, online=True, uin=primary, nickname="primary",
                              kicked=False, security_kicked=False, kick_reason=""),
        account=account,
    )


def two_accounts():
    return {
        ACCOUNTS.other: LoginState(logged_in=True, uin=ACCOUNTS.other, nickname="owner", online=True),
        ACCOUNTS.account: LoginState(logged_in=True, uin=ACCOUNTS.account, nickname="member", online=True),
    }


def test_self_id_follows_the_requested_account():
    logins = two_accounts()
    assert context(ACCOUNTS.account, logins, ACCOUNTS.other).self_id == int(ACCOUNTS.account)
    assert context(ACCOUNTS.other, logins, ACCOUNTS.other).self_id == int(ACCOUNTS.other)


def test_self_id_falls_back_when_no_account_is_pinned():
    """An instance name is not a uin; the runtime view is still the right answer there."""
    logins = two_accounts()
    assert context("", logins, ACCOUNTS.account).self_id == int(ACCOUNTS.account)
    assert context("C0", logins, ACCOUNTS.account).self_id == int(ACCOUNTS.account)


def test_login_state_is_matched_by_uin_not_by_key():
    """Headless instances key the map by instance id; pipe sessions key it by uin."""
    logins = {"C0": LoginState(logged_in=True, uin="111111", nickname="headless", online=True)}
    state = context("111111", logins, "111111").login_state_for()
    assert state is not None and state.nickname == "headless"
    assert context("999999", logins, "111111").login_state_for() is None


def test_get_login_info_answers_for_the_requested_account():
    from qsick.onebot.actions.system.get_login_info import _handle

    logins = two_accounts()
    owner = asyncio.run(_handle(context(ACCOUNTS.other, logins, ACCOUNTS.other)))
    member = asyncio.run(_handle(context(ACCOUNTS.account, logins, ACCOUNTS.other)))
    assert owner == {"user_id": int(ACCOUNTS.other), "nickname": "owner"}
    assert member == {"user_id": int(ACCOUNTS.account), "nickname": "member"}


def test_get_status_reports_the_requested_account():
    from qsick.onebot.actions.system.get_status import _handle

    logins = two_accounts()
    result = asyncio.run(_handle(context(ACCOUNTS.account, logins, ACCOUNTS.other)))
    assert result["user_id"] == int(ACCOUNTS.account)
