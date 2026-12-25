"""Carry a signature media descriptor alongside a synthetic element handle.

The signature transport gives inbound media a ``sig:<index>`` handle but its
in-process message cache is bounded.  QSICK's own message store may outlive
that cache, so actions that call ``media.download`` pass the cached element
along when the handle is synthetic.  Native (numeric) element ids never take
this path.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DOWNLOADABLE = frozenset({"file", "image", "record", "video"})


def cached_media_descriptor(
    ctx: Any, message_id: Any, element_id: str
) -> dict[str, Any] | None:
    handle = str(element_id or "").strip()
    if not handle.startswith("sig:"):
        return None
    if message_id in (None, ""):
        return None
    try:
        cached = ctx.store.get(int(message_id))
    except (TypeError, ValueError, AttributeError):
        return None
    except Exception:  # noqa: BLE001 - cache infrastructure is optional
        return None
    if cached is None:
        return None
    for item in getattr(cached, "elements", None) or []:
        if isinstance(item, Mapping):
            element_type = str(item.get("type") or "")
            data = item.get("data")
            data = dict(data) if isinstance(data, Mapping) else {}
        else:
            element_type = str(getattr(item, "type", "") or "")
            data_value = getattr(item, "data", None)
            data = dict(data_value) if isinstance(data_value, Mapping) else {}
        if (
            str(data.get("element_id") or "") == handle
            and element_type in DOWNLOADABLE
        ):
            return {"type": element_type, "data": data}
    return None


__all__ = ["DOWNLOADABLE", "cached_media_descriptor"]
