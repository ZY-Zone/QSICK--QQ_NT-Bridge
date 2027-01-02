"""Signing policy and the embedded QQNT type-2 command whitelist.

The whitelist is the runtime-effective union of the manager and callback
whitelists observed on Linux QQ 3.2.36-55723.  It is kept in-tree so the
protocol client never depends on reverse-engineering artifacts at runtime.
"""

from __future__ import annotations

from typing import Any

DEFAULT_SIGN_POLICY = "whitelist"
SIGN_POLICIES = ("whitelist", "maximum")

HEARTBEAT_ALIVE_COMMAND = "Heartbeat.Alive"
SSO_HEARTBEAT_COMMAND = (
    "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat"
)

# Linux QQ 3.2.36-55723, type 2 runtime-effective manager ∪ callback set.
# Source: signing-whitelist-linux-3.2.36-55723.json (179 commands).
# SHA-256 over the sorted commands joined by NUL:
# 5386229c628b2aed56c97d4febc2256db2d41c79d5eb965735366b4c91b86fbe
TYPE2_SIGNING_WHITELIST = frozenset({
    "ConnAuthSvr.fast_qq_login",
    "ConnAuthSvr.sdk_auth_api",
    "ConnAuthSvr.sdk_auth_api_emp",
    "MessageSvc.PbSendMsg",
    "MsgProxy.SendMsg",
    "OidbSvc.0x592_1",
    "OidbSvc.0x592_10",
    "OidbSvc.0x592_11",
    "OidbSvc.0x592_12",
    "OidbSvc.0x592_13",
    "OidbSvc.0x592_15",
    "OidbSvc.0x592_16",
    "OidbSvc.0x592_17",
    "OidbSvc.0x592_18",
    "OidbSvc.0x592_19",
    "OidbSvc.0x592_2",
    "OidbSvc.0x592_3",
    "OidbSvc.0x592_4",
    "OidbSvc.0x592_5",
    "OidbSvc.0x592_6",
    "OidbSvc.0x592_7",
    "OidbSvc.0x592_8",
    "OidbSvc.0x592_9",
    "OidbSvc.0xb3c_1",
    "OidbSvc.0xb3c_2",
    "OidbSvc.0xb3c_3",
    "OidbSvc.0xb3c_4",
    "OidbSvc.0xb3c_5",
    "OidbSvc.0xb3c_6",
    "OidbSvc.0xb3c_7",
    "OidbSvc.0xb3c_8",
    "OidbSvc.0xb3c_update_5",
    "OidbSvc.0xb77_9",
    "OidbSvc.0xcd5",
    "OidbSvc.0xdc2_34",
    "OidbSvcTcp.0x102a",
    "OidbSvcTrpcTcp.0x101b_1",
    "OidbSvcTrpcTcp.0x101e_1",
    "OidbSvcTrpcTcp.0x101e_2",
    "OidbSvcTrpcTcp.0x102a_0",
    "OidbSvcTrpcTcp.0x102a_1",
    "OidbSvcTrpcTcp.0x10c8_1",
    "OidbSvcTrpcTcp.0x10c8_2",
    "OidbSvcTrpcTcp.0x10db_1",
    "OidbSvcTrpcTcp.0x1100_1",
    "OidbSvcTrpcTcp.0x1102_1",
    "OidbSvcTrpcTcp.0x1103_1",
    "OidbSvcTrpcTcp.0x1105_1",
    "OidbSvcTrpcTcp.0x1107_1",
    "OidbSvcTrpcTcp.0x112a_1",
    "OidbSvcTrpcTcp.0x112a_2",
    "OidbSvcTrpcTcp.0x112e_1",
    "OidbSvcTrpcTcp.0x11ec_1",
    "OidbSvcTrpcTcp.0x587_74",
    "OidbSvcTrpcTcp.0x6d9_4",
    "OidbSvcTrpcTcp.0x758_1",
    "OidbSvcTrpcTcp.0x7c2_5",
    "OidbSvcTrpcTcp.0x88d_0",
    "OidbSvcTrpcTcp.0x88d_14",
    "OidbSvcTrpcTcp.0x89a_0",
    "OidbSvcTrpcTcp.0x89a_15",
    "OidbSvcTrpcTcp.0x8a1_7",
    "OidbSvcTrpcTcp.0x9082_1",
    "OidbSvcTrpcTcp.0x9082_2",
    "OidbSvcTrpcTcp.0x913b_1",
    "OidbSvcTrpcTcp.0x917b_1",
    "OidbSvcTrpcTcp.0x93d7_1",
    "OidbSvcTrpcTcp.0x9409_10",
    "OidbSvcTrpcTcp.0x9409_11",
    "OidbSvcTrpcTcp.0x9409_12",
    "OidbSvcTrpcTcp.0x9409_13",
    "OidbSvcTrpcTcp.0x9409_14",
    "OidbSvcTrpcTcp.0x9409_15",
    "OidbSvcTrpcTcp.0x9409_16",
    "OidbSvcTrpcTcp.0x9409_18",
    "OidbSvcTrpcTcp.0x9409_7",
    "OidbSvcTrpcTcp.0x962a_1",
    "OidbSvcTrpcTcp.0x9689_1",
    "OidbSvcTrpcTcp.0x96a6_1",
    "OidbSvcTrpcTcp.0x96a6_2",
    "OidbSvcTrpcTcp.0x975e_1",
    "OidbSvcTrpcTcp.0x9760_1",
    "OidbSvcTrpcTcp.0x9777_1",
    "OidbSvcTrpcTcp.0x985b_0",
    "OidbSvcTrpcTcp.0x992d_1",
    "OidbSvcTrpcTcp.0x995b_1",
    "OidbSvcTrpcTcp.0x995d_1",
    "OidbSvcTrpcTcp.0x9960_1",
    "OidbSvcTrpcTcp.0x9962_1",
    "OidbSvcTrpcTcp.0x99c1_0",
    "OidbSvcTrpcTcp.0x99de_1",
    "OidbSvcTrpcTcp.0x99df_1",
    "OidbSvcTrpcTcp.0x99ef_1",
    "OidbSvcTrpcTcp.0x99f1_1",
    "OidbSvcTrpcTcp.0x99f3_1",
    "OidbSvcTrpcTcp.0x9a04_1",
    "OidbSvcTrpcTcp.0x9a4a_0",
    "OidbSvcTrpcTcp.0x9a5b_1",
    "OidbSvcTrpcTcp.0x9ab2_1",
    "OidbSvcTrpcTcp.0x9ab3_1",
    "OidbSvcTrpcTcp.0x9ab4_1",
    "OidbSvcTrpcTcp.0x9ac5_0",
    "OidbSvcTrpcTcp.0x9ac8_0",
    "OidbSvcTrpcTcp.0x9ae9_0",
    "OidbSvcTrpcTcp.0x9b42_0",
    "OidbSvcTrpcTcp.0x9b63_1",
    "OidbSvcTrpcTcp.0x9b78_1",
    "OidbSvcTrpcTcp.0x9b7d_1",
    "OidbSvcTrpcTcp.0x9b7e_1",
    "OidbSvcTrpcTcp.0x9b80_1",
    "OidbSvcTrpcTcp.0x9bd0_0",
    "OidbSvcTrpcTcp.0x9bd1_0",
    "OidbSvcTrpcTcp.0x9bf3_1",
    "OidbSvcTrpcTcp.0x9c00_0",
    "OidbSvcTrpcTcp.0x9c01_0",
    "OidbSvcTrpcTcp.0x9c02_0",
    "OidbSvcTrpcTcp.0x9c0c_0",
    "OidbSvcTrpcTcp.0x9c17_0",
    "OidbSvcTrpcTcp.0x9c19_0",
    "OidbSvcTrpcTcp.0x9cdf_1",
    "OidbSvcTrpcTcp.0x9e06_0",
    "OidbSvcTrpcTcp.0x9eee_2",
    "OidbSvcTrpcTcp.0x9eef_2",
    "OidbSvcTrpcTcp.0x9ef2_2",
    "OidbSvcTrpcTcp.0x9ef3_2",
    "OidbSvcTrpcTcp.0xcd5",
    "OidbSvcTrpcTcp.0xcd5_0",
    "OidbSvcTrpcTcp.0xdc2_58",
    "OidbSvcTrpcTcp.0xdc2_59",
    "OidbSvcTrpcTcp.0xf55_1",
    "OidbSvcTrpcTcp.0xf57_1",
    "OidbSvcTrpcTcp.0xf57_106",
    "OidbSvcTrpcTcp.0xf57_9",
    "OidbSvcTrpcTcp.0xf65_1",
    "OidbSvcTrpcTcp.0xf65_10",
    "OidbSvcTrpcTcp.0xf67_1",
    "OidbSvcTrpcTcp.0xf67_5",
    "OidbSvcTrpcTcp.0xf6e_1",
    "OidbSvcTrpcTcp.0xf88_1",
    "OidbSvcTrpcTcp.0xf89_1",
    "OidbSvcTrpcTcp.0xfa5_1",
    "QQConnectLogin.auth",
    "QQConnectLogin.pre_auth",
    "trpc.ecom.api_gateway.ApiGateway.SsoForward",
    "trpc.group.long_msg_interface.MsgService.SsoRecvLongMsg",
    "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg",
    "trpc.group_pro.msgproxy.sendmsg",
    "trpc.login.ecdh.EcdhService.SsoKeyExchange",
    "trpc.login.ecdh.EcdhService.SsoNTLoginAuthCodeLogin",
    "trpc.login.ecdh.EcdhService.SsoNTLoginAuthLogin",
    "trpc.login.ecdh.EcdhService.SsoNTLoginEasyLogin",
    "trpc.login.ecdh.EcdhService.SsoNTLoginEasyLoginUnusualDevice",
    "trpc.login.ecdh.EcdhService.SsoNTLoginPasswordLogin",
    "trpc.login.ecdh.EcdhService.SsoNTLoginPasswordLoginNewDevice",
    "trpc.login.ecdh.EcdhService.SsoNTLoginPasswordLoginUnusualDevice",
    "trpc.login.ecdh.EcdhService.SsoNTLoginQrLogin",
    "trpc.login.ecdh.EcdhService.SsoNTLoginRefreshTicket",
    "trpc.login.ecdh.EcdhService.SsoNTLoginTGTExchangeFastLogin",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x913a",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x916a",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x916b",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x916c",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x916d",
    "trpc.login.ecdh.EcdhService.SsoOIDB0x9689",
    "trpc.login.ecdh.EcdhService.SsoQRLoginGenQr",
    "trpc.msg.msg_svc.MsgService.SsoC2CRecallMsg",
    "trpc.msg.msg_svc.MsgService.SsoReadedReport",
    "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey",
    "trpc.o3.ecdh_access.EcdhAccess.SsoSecureA2Access",
    "trpc.o3.ecdh_access.EcdhAccess.SsoSecureA2Establish",
    "trpc.o3.ecdh_access.EcdhAccess.SsoSecureAccess",
    "trpc.o3.report.Report.SsoReport",
    "trpc.passwd.manager.PasswdManager.SetPasswd",
    "trpc.passwd.manager.PasswdManager.VerifyPasswd",
    "trpc.qqhb.qqhb_proxy.Handler.sso_handle",
    "wtlogin.login",
    "wtlogin.trans_emp",
    "wtlogin_device.login",
    "wtlogin_device.tran_sim_emp",
})


def normalize_sign_policy(value: Any) -> str:
    """Return the canonical signing-policy name for a persisted value."""

    text = str(value or DEFAULT_SIGN_POLICY).strip().lower()
    aliases = {"white": "whitelist", "max": "maximum"}
    return aliases.get(text, text)


def should_sign_command(
    command: str,
    policy: str = DEFAULT_SIGN_POLICY,
    *,
    sign_ssoheartbeat: bool = False,
    sign_requested: bool = True,
) -> bool:
    """Decide whether one SSO command is signed.

    ``Heartbeat.Alive`` is never signed.  SsoHeartbeat is controlled solely
    by its independent switch in both policies.  Maximum mode otherwise
    overrides per-call platform hints; whitelist mode only signs a requested
    command that is present in the captured effective set.
    """

    normalized = normalize_sign_policy(policy)
    if normalized not in SIGN_POLICIES:
        raise ValueError(f"unsupported sign policy: {policy!r}")
    if command == HEARTBEAT_ALIVE_COMMAND:
        return False
    if command == SSO_HEARTBEAT_COMMAND:
        return bool(sign_ssoheartbeat)
    if normalized == "maximum":
        return True
    return bool(sign_requested) and command in TYPE2_SIGNING_WHITELIST


__all__ = [
    "DEFAULT_SIGN_POLICY",
    "HEARTBEAT_ALIVE_COMMAND",
    "SIGN_POLICIES",
    "SSO_HEARTBEAT_COMMAND",
    "TYPE2_SIGNING_WHITELIST",
    "normalize_sign_policy",
    "should_sign_command",
]
