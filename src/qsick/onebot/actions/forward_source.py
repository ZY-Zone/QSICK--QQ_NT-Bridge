"""Shared source fallback for single-message forwarding actions."""

from __future__ import annotations

from typing import Any

from qsick.onebot.media_lookup import find_message


def is_signature_account(ctx: Any) -> bool:
    """Whether this request is routed to the active signature account."""

    transport_name = getattr(getattr(ctx, "transport", None), "name", "")
    if transport_name == "signature":
        return True
    runtime = getattr(ctx, "runtime", None)
    signature = getattr(runtime, "signature", None) if runtime is not None else None
    if signature is None:
        return False
    try:
        status = signature.status()
    except Exception:  # noqa: BLE001 - a status probe must not break forwarding
        return False
    account = str((status.get("account") or {}).get("uin") or "").strip()
    wanted = str(getattr(ctx, "self_id", 0) or "").strip()
    return bool(account and account == wanted)


def signature_source_params(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Attach host-store source content when the signature cache may miss it.

    The signature engine's message cache is bounded.  When it no longer holds
    the source (for example after a process restart), reuse QSICK's persistent
    message store as a fallback.  The engine still prefers its own cache and
    keeps its original cache-miss error when neither side has the message.
    """

    if not is_signature_account(ctx):
        return params
    source_id = params.get("message_id", params.get("id"))
    try:
        stored = find_message(ctx, source_id)
    except Exception:  # noqa: BLE001 - fallback lookup must not hide the engine error
        stored = None
    if stored is None:
        return params
    try:
        elements = [
            element.to_dict() for element in getattr(stored, "elements", [])
        ]
    except Exception:  # noqa: BLE001 - malformed stored rows stay uncopied
        elements = []
    if not elements:
        return params
    return {
        **params,
        "_source_elements": elements,
        "_source_chat_type": str(getattr(stored, "chat_type", "") or ""),
    }
