"""OIDB 0xE07_0 server-side image OCR for the signature transport.

The request carries an image URL and lets QQ's OCR service fetch the image.
Field numbers follow the captured OCR schema.  The command is a normal OIDB
command, so the QSICK-sign pure OIDB profile covers it without a
command-specific profile.
"""

from __future__ import annotations

from typing import Any

from . import oidb
from .errors import MessageSendError
from .proto import pb_fields, pb_message, pb_string, pb_varint

OCR_COMMAND = (0xE07, 0)


async def image_ocr(client: Any, image_url: str) -> dict[str, Any]:
    """Ask QQ's server-side OCR service to read one image URL."""

    url = str(image_url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise MessageSendError("image ocr requires an http(s) image url")
    ocr_request = (
        pb_string(1, url)
        + pb_string(10, "")
        + pb_string(11, "")
        + pb_string(12, "")
        + pb_string(13, "")
        + pb_string(14, "")
        + pb_varint(15, 0)
    )
    body = (
        pb_varint(1, 1)
        + pb_varint(2, 0)
        + pb_varint(3, 1)
        + pb_message(10, ocr_request)
    )
    response = await oidb.call(
        client,
        *OCR_COMMAND,
        body,
        reserved=0,
    )
    root = pb_fields(response)
    ret_code = oidb.field_int(root, 1)
    if ret_code != 0:
        detail = (
            oidb.field_text(root, 2)
            or oidb.field_text(root, 3)
            or str(ret_code)
        )
        raise MessageSendError(
            f"image ocr rejected: {detail}",
            code=ret_code,
        )
    ocr_body = pb_fields(oidb.field_bytes(root, 10))
    texts: list[dict[str, Any]] = []
    for detection in oidb.all_messages(ocr_body, 1):
        polygon = pb_fields(oidb.field_bytes(detection, 3))
        coordinates = [
            {
                "x": oidb.field_int(coordinate, 1),
                "y": oidb.field_int(coordinate, 2),
            }
            for coordinate in oidb.all_messages(polygon, 1)
        ]
        texts.append(
            {
                "text": oidb.field_text(detection, 1),
                "confidence": oidb.field_int(detection, 2),
                "coordinates": coordinates,
            }
        )
    return {
        "texts": texts,
        "language": oidb.field_text(ocr_body, 2),
    }


__all__ = ["OCR_COMMAND", "image_ocr"]
