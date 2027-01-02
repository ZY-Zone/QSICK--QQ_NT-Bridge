"""Signing policy, SsoHeartbeat opt-in and whitelist fidelity tests."""

from __future__ import annotations

import hashlib

import pytest

from qsick.signature.protocol import AppProfile, QqSsoClient, SignResult
from qsick.signature.sign_policy import (
    HEARTBEAT_ALIVE_COMMAND,
    SSO_HEARTBEAT_COMMAND,
    TYPE2_SIGNING_WHITELIST,
    should_sign_command,
)


class _RecordingSigner:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def sign(
        self, command: str, sequence: int, payload: bytes, **kwargs: object
    ) -> SignResult:
        self.commands.append(command)
        return SignResult(sign=b"signed")


def test_effective_type2_whitelist_matches_captured_linux_client() -> None:
    commands = sorted(TYPE2_SIGNING_WHITELIST)
    assert len(commands) == 179
    assert (
        hashlib.sha256("\0".join(commands).encode("utf-8")).hexdigest()
        == "5386229c628b2aed56c97d4febc2256db2d41c79d5eb965735366b4c91b86fbe"
    )
    assert "wtlogin.login" in commands
    assert "MessageSvc.PbSendMsg" in commands
    assert "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey" in commands
    assert SSO_HEARTBEAT_COMMAND not in commands
    assert HEARTBEAT_ALIVE_COMMAND not in commands
    assert "Faceroam.OpReq" not in commands


def test_policy_selection_excludes_heartbeat_alive_and_gates_sso_heartbeat() -> None:
    assert should_sign_command("wtlogin.login", "whitelist") is True
    assert should_sign_command("Faceroam.OpReq", "whitelist") is False
    assert should_sign_command("Faceroam.OpReq", "maximum") is True
    assert should_sign_command("wtlogin.login", "whitelist", sign_requested=False) is False
    assert should_sign_command("Faceroam.OpReq", "maximum", sign_requested=False) is True
    for policy in ("whitelist", "maximum"):
        assert should_sign_command(SSO_HEARTBEAT_COMMAND, policy) is False
        assert (
            should_sign_command(
                SSO_HEARTBEAT_COMMAND, policy, sign_ssoheartbeat=True
            )
            is True
        )
        assert (
            should_sign_command(
                HEARTBEAT_ALIVE_COMMAND, policy, sign_ssoheartbeat=True
            )
            is False
        )
    with pytest.raises(ValueError, match="sign policy"):
        should_sign_command("wtlogin.login", "everything")


async def test_client_whitelist_policy_and_sso_heartbeat_toggle() -> None:
    profile = AppProfile.for_platform("linux")
    signer = _RecordingSigner()
    client = QqSsoClient(profile, signer=signer)
    assert (
        await client._get_sec_info("wtlogin.login", 1, b"")
    ) is not None
    assert await client._get_sec_info("Faceroam.OpReq", 2, b"") is None
    assert await client._get_sec_info(SSO_HEARTBEAT_COMMAND, 3, b"") is None
    assert await client._get_sec_info(HEARTBEAT_ALIVE_COMMAND, 4, b"") is None
    assert signer.commands == ["wtlogin.login"]

    enabled_signer = _RecordingSigner()
    enabled = QqSsoClient(
        profile, signer=enabled_signer, sign_ssoheartbeat=True
    )
    assert (
        await enabled._get_sec_info(SSO_HEARTBEAT_COMMAND, 5, b"")
    ) is not None
    assert await enabled._get_sec_info(HEARTBEAT_ALIVE_COMMAND, 6, b"") is None
    assert enabled_signer.commands == [SSO_HEARTBEAT_COMMAND]


async def test_client_maximum_policy_overrides_platform_hints() -> None:
    profile = AppProfile.for_platform("linux")
    signer = _RecordingSigner()
    client = QqSsoClient(profile, signer=signer, sign_policy="maximum")
    assert (
        await client._get_sec_info(
            "Faceroam.OpReq", 1, b"", sign_requested=False
        )
    ) is not None
    assert await client._get_sec_info(SSO_HEARTBEAT_COMMAND, 2, b"") is None
    assert await client._get_sec_info(HEARTBEAT_ALIVE_COMMAND, 3, b"") is None
    assert signer.commands == ["Faceroam.OpReq"]

    required = QqSsoClient(
        profile,
        signer=signer,
        sign_mode="required",
        sign_policy="whitelist",
    )
    assert await required._get_sec_info("Faceroam.OpReq", 4, b"") is not None
    assert await required._get_sec_info(SSO_HEARTBEAT_COMMAND, 5, b"") is None

    disabled = QqSsoClient(
        profile,
        signer=signer,
        sign_mode="off",
        sign_policy="maximum",
    )
    assert await disabled._get_sec_info("Faceroam.OpReq", 6, b"") is None
    assert signer.commands == ["Faceroam.OpReq", "Faceroam.OpReq"]
