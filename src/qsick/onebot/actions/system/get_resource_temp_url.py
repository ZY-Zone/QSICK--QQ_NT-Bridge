"""Resolve a Milky resource id to a temporary download URL.

This follows Lagrange.Core's `GetNTV2RichMediaUrl` / acidify-Yogurt's
`getDownloadUrl`: the resource id is a base64url `FileId` whose field 4 is the
app id and field 10 is the TTL.  Each app id selects the NTV2 rich-media OIDB
request; the response carries `{domain, urlPath, rKeyParam}`.
"""

from __future__ import annotations

import base64
from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call
from qsick.onebot.actions.media_resolve import resolve_identifier
from qsick.onebot.media_lookup import candidate_stores
from qsick.protocol import pb

# app id -> (command, requestType, businessType, sceneType)
_APPS = {
    1402: (0x126D, 1, 3, 1),  # private record
    1403: (0x126E, 1, 3, 2),  # group record
    1406: (0x11C5, 2, 1, 1),  # private image
    1407: (0x11C4, 2, 1, 2),  # group image
    1413: (0x11E9, 2, 2, 1),  # private video
    1415: (0x11EA, 2, 2, 2),  # group video
}


def _file_id(resource_id: str) -> tuple[int, int, int]:
    raw = resource_id.replace("-", "+").replace("_", "/")
    raw += "=" * ((4 - len(raw) % 4) % 4)
    try:
        decoded = pb.decode(base64.b64decode(raw))
    except Exception as exc:  # noqa: BLE001
        raise ActionError("get_resource_temp_url: resource_id is not a FileId", models.BAD_REQUEST) from exc
    app = int((decoded.get(4) or [0])[0] or 0)
    store = int((decoded.get(3) or [1])[0] or 1)
    ttl = int((decoded.get(10) or [0])[0] or 0)
    return app, store, ttl


def _first_text(fields: dict[int, list[Any]], key: int) -> str:
    value = fields.get(key)
    if not value:
        return ""
    item = value[0]
    return item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)


async def _cached_url(ctx: Any, resource: str) -> str:
    """Reuse an HTTP URL already carried by the cached media element.

    Received images/records often include a usable URL even when the NTV2
    OIDB path is unavailable. This is not a fallback guess: the URL came from
    the same server response that produced the resource ID.
    """
    for store in candidate_stores(ctx):
        lookup = getattr(store, "find_media_owner", None)
        getter = getattr(store, "get", None)
        if not callable(lookup) or not callable(getter):
            continue
        try:
            owner = lookup(resource, limit=50)
        except Exception:  # noqa: BLE001 - another store may still have it
            owner = None
        if not owner:
            continue
        try:
            message = getter(int(owner.get("message_id") or 0))
        except Exception:  # noqa: BLE001
            message = None
        if message is None:
            continue
        for element in getattr(message, "elements", []) or []:
            data = getattr(element, "data", {}) or {}
            values = [str(data.get(key) or "") for key in
                      ("file_id", "file_uuid", "resource_id", "id", "file_name")]
            if resource not in values:
                continue
            for key in ("url", "temp_url", "download_url"):
                url = str(data.get(key) or "").strip()
                if url.startswith(("http://", "https://")):
                    return url
    return ""


class GetResourceTempUrlAction(Action):
    async def run(self, ctx: Any, resource_id: Any = None, file_id: Any = None,
                  **_: Any) -> Any:
        # OB11 callers name the same value file_id; keep resource_id as the
        # compatibility spelling used by the Milky adapter.
        resource = str(resource_id or file_id or "").strip()
        if not resource:
            raise ActionError("get_resource_temp_url: resource_id or file_id is required",
                              models.BAD_REQUEST)
        if resource.startswith(("http://", "https://")):
            return {"url": resource}

        cached = await _cached_url(ctx, resource)
        if cached:
            return {"url": cached, "via": "cached-media-element"}

        try:
            app, _store, _ttl = _file_id(resource)
        except ActionError:
            app = 0
        kind = {1406: "image", 1407: "image", 1402: "record",
                1403: "record", 1413: "video", 1415: "video"}.get(app)
        if kind:
            try:
                resolved = await resolve_identifier(ctx, kind, resource)
            except LookupError:
                resolved = None
            if resolved and resolved.get("url"):
                return {"url": resolved["url"], "via": "cached-media-resolver"}

        app, store, ttl = _file_id(resource)
        target = _APPS.get(app)
        if target is None:
            raise ActionError(f"get_resource_temp_url: unsupported app id {app}", models.BAD_REQUEST)
        command, request_type, business_type, scene_type = target
        group = scene_type == 2

        table = getattr(getattr(ctx, "runtime", None), "_uid_to_uin", {})
        self_uin = str(getattr(ctx, "self_id", "") or "")
        self_uid = next((str(uid) for uid, uin in table.items() if str(uin) == self_uin), "")

        scene = pb.message({
            101: pb.varint_field(101, request_type),
            102: pb.varint_field(102, business_type),
            200: pb.varint_field(200, scene_type),
        })
        if group:
            group_uin = int(self_uin) if self_uin.isdigit() else 0
            scene += pb.message_field(202, pb.message({1: pb.varint_field(1, group_uin)}))
        else:
            scene += pb.message_field(201, pb.message({
                1: pb.varint_field(1, 2),
                2: pb.string_field(2, self_uid),
            }))
        head = pb.message({
            1: pb.message({1: pb.varint_field(1, 1), 2: pb.varint_field(2, 200)}),
            2: scene,
            3: pb.message({1: pb.varint_field(1, 2)}),
        })
        node = pb.message({
            2: pb.string_field(2, resource),
            3: pb.varint_field(3, store),
            4: pb.varint_field(4, 0),
            5: pb.varint_field(5, ttl),
            6: pb.varint_field(6, 0),
        })
        body = pb.message({
            1: head,
            3: pb.message({1: pb.message_field(1, node)}),
        })
        result = await call(ctx, "oidb.call", {
            "command": command,
            "sub_command": 200,
            "body_hex": body.hex(),
            # NTV2 rich-media OIDB uses isReserved=false (Lagrange OidbService
            # and acidify both default to 0). Sending 1 makes QQ reject the
            # request body with result=145.
            "reserved": 0,
        }, "resource temp url")
        error = int(result.get("error_code") or 0)
        if error:
            raise ActionError(
                f"get_resource_temp_url failed: OIDB error_code={error} "
                f"{result.get('error_message') or ''}".strip(), models.UPSTREAM)
        answer = pb.decode(bytes.fromhex(str(result.get("body_hex") or "")))
        download = pb.decode((answer.get(3) or [b""])[0])
        rkey = _first_text(download, 1)
        info = pb.decode((download.get(3) or [b""])[0])
        domain = _first_text(info, 1)
        path = _first_text(info, 2)
        if not domain or not path:
            raise ActionError("get_resource_temp_url: response carried no download URL", models.UPSTREAM)
        return {"url": f"https://{domain}{path}{rkey}"}
