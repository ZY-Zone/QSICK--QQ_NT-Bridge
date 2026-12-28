"""Capability survey for the signature transport.

There are no QQNT service objects behind the pure-protocol transport, so
``service.methods`` must not impersonate native services.  It instead exposes
one explicit synthetic service, ``Signature``, listing the transport ops that
this implementation actually dispatches.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .errors import MessageSendError

SIGNATURE_SERVICE_NAME = "Signature"

# Keep this list exhaustive for the ops dispatched by engine.py/directory.py.
SIGNATURE_METHODS = (
    "_del_group_notice",
    "_upload_group_notice_image",
    "delete_group_file",
    "delete_group_file_folder",
    "delete_group_folder",
    "delete_essence_msg",
    "flash.file_url",
    "flash.list",
    "flash.delete",
    "flash.rename",
    "fetch_custom_face",
    "fetch_custom_face_detail",
    "fetch_ptt_text",
    "forward.get",
    "forward.get.by_resid",
    "friend.approve",
    "friend.approve.doubt",
    "friend.categories",
    "friend.delete",
    "friend.delete.oidb",
    "friend.info",
    "friend.like",
    "friend.list",
    "friend.unidirectional",
    "get_profile_like",
    "friend.remark",
    "friend.requests",
    "friend.requests.doubt",
    "friend.relations",
    "friend.share_ark",
    "friend.statuses",
    "get_group_file_count",
    "get_group_files",
    "get_group_file_system_info",
    "get_group_admin_settings",
    "get_group_share_link",
    "group.admin",
    "group.admins",
    "group.at_all_remain",
    "group.card",
    "group.essence.remove",
    "group.essence.set",
    "group.file.count",
    "group.file.delete.oidb",
    "group.file.download",
    "group.file.list",
    "group.file.move.oidb",
    "group.file.rename.oidb",
    "group.file.trans",
    "group.folder.create",
    "group.folder.delete",
    "group.folder.rename",
    "group.files.create_folder",
    "group.files.folder",
    "group.files.root",
    "group.info",
    "group.kick",
    "group.leave",
    "group.list",
    "group.member",
    "group.member_count",
    "group.members",
    "group.mute",
    "group.name",
    "group.notices",
    "group.remark",
    "group.request.operate",
    "group.share_ark",
    "group.share_link",
    "group.shut_list",
    "group.special_title",
    "group.whole_ban",
    "history.group",
    "history.private",
    "input.status",
    "login.info",
    "media.download",
    "media.url",
    "move_group_file",
    "message.emoji_like",
    "message.get",
    "message.reactions",
    "message.read",
    "message.recall",
    "message.send",
    "modify_custom_face",
    "ocr_image",
    "oidb.call",
    "online.clients",
    "peer.pin",
    "peer.pins",
    "poke.send",
    "private.file.download_url",
    "qzone.credentials",
    "rename_group_file",
    "rename_group_file_folder",
    "rkey",
    "send_like",
    "service.methods",
    "sign.number",
    "set_essence_msg",
    "set_group_add_option",
    "set_group_member_invite_policy",
    "set_group_member_permissions",
    "set_group_new_member_history_visibility",
    "set_group_kick_members",
    "set_group_robot_add_option",
    "set_group_search",
    "set_group_sign",
    "set_qq_avatar",
    "set_qq_profile",
    "set_self_longnick",
    "forward.send",
    "forward_friend_single_msg",
    "forward_group_single_msg",
    "forward.upload",
    "send_group_forward_msg",
    "send_private_forward_msg",
    "send_forward_msg",
    "trans_group_file",
    "transfer_group_file",
    "upload_forward_msg",
    "upload_group_file",
    "upload_private_file",
    "user.status",
    "nc_get_user_status",
)


def service_methods(params: Mapping[str, Any]) -> dict[str, Any]:
    service = str(params.get("service") or "").strip()
    if not service:
        raise MessageSendError('service.methods requires service="Signature" or "*"')
    contains = str(params.get("contains") or "").strip()
    needle = contains.lower()
    methods = [
        method for method in SIGNATURE_METHODS
        if not needle or needle in method.lower()
    ]
    if service == "*":
        return {
            "service": "*",
            "filtered": bool(needle),
            "total": len(SIGNATURE_METHODS),
            "services": {
                SIGNATURE_SERVICE_NAME: {
                    "total": len(SIGNATURE_METHODS),
                    "methods": methods,
                },
            },
            "matched": len(methods),
        }
    if service.lower() != SIGNATURE_SERVICE_NAME.lower():
        raise MessageSendError(
            f"signature transport has no native service {service!r}; "
            'use "*" or "Signature" for signature transport capabilities'
        )
    return {
        "service": SIGNATURE_SERVICE_NAME,
        "filtered": bool(needle),
        "total": len(SIGNATURE_METHODS),
        "methods": methods,
        "matched": len(methods),
    }


__all__ = ["SIGNATURE_METHODS", "SIGNATURE_SERVICE_NAME", "service_methods"]
