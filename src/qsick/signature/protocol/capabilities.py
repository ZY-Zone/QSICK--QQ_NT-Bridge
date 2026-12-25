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
    "flash.file_url",
    "flash.list",
    "forward.get",
    "forward.get.by_resid",
    "friend.approve",
    "friend.approve.doubt",
    "friend.categories",
    "friend.delete",
    "friend.delete.oidb",
    "friend.info",
    "friend.list",
    "friend.remark",
    "friend.requests",
    "friend.requests.doubt",
    "friend.relations",
    "friend.statuses",
    "get_group_share_link",
    "group.admin",
    "group.admins",
    "group.at_all_remain",
    "group.card",
    "group.file.download",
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
    "group.special_title",
    "group.whole_ban",
    "history.group",
    "history.private",
    "media.download",
    "media.url",
    "message.emoji_like",
    "message.recall",
    "message.send",
    "oidb.call",
    "online.clients",
    "peer.pins",
    "poke.send",
    "private.file.download_url",
    "qzone.credentials",
    "rkey",
    "service.methods",
    "forward.send",
    "forward.upload",
    "send_group_forward_msg",
    "send_private_forward_msg",
    "send_forward_msg",
    "upload_forward_msg",
    "upload_group_file",
    "upload_private_file",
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
