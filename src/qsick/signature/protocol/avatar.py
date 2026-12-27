"""Set the account's QQ avatar through the Highway HTTP upload path.

Personal avatars use highway command id 90 with an empty ``extend``.  Group
avatars use command id 3000 with a ``GroupAvatarExtra``, which is a different
operation.  The Highway POST itself
is not an SSO packet; only the preceding
``HttpConn.0x6ff_501`` session fetch goes through the normal sign policy.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import httpx

from .errors import MessageSendError
from .rich_media import (
    RichMediaUploader,
    _highway_app_id,
    fetch_highway_session,
)

SELF_AVATAR_HIGHWAY_COMMAND = 90


class SelfAvatarUploader:
    """Upload and set a personal avatar for one signature account."""

    def __init__(
        self, *, http_transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.http_transport = http_transport

    async def upload_self_avatar(
        self,
        client: Any,
        *,
        uin: int,
        file_path: str,
        sign: bool,
    ) -> None:
        if int(uin) <= 0:
            raise MessageSendError(
                "set_qq_avatar needs the current account UIN"
            )
        raw_path = str(file_path or "").strip()
        if not raw_path:
            raise MessageSendError(
                "set_qq_avatar requires a local image path"
            )
        path = Path(raw_path).expanduser()
        try:
            if not await asyncio.to_thread(path.is_file):
                raise MessageSendError(
                    f"set_qq_avatar: {raw_path} is not a readable regular file"
                )
            content = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise MessageSendError(
                f"set_qq_avatar: cannot read {raw_path}: {exc}"
            ) from exc
        if not content:
            raise MessageSendError("set_qq_avatar: image is empty")

        session = await fetch_highway_session(client, sign=sign)
        uploader = RichMediaUploader(http_transport=self.http_transport)
        await uploader._put_highway(
            session=session,
            uin=int(uin),
            command_id=SELF_AVATAR_HIGHWAY_COMMAND,
            content=content,
            file_md5=hashlib.md5(content).digest(),
            extend=b"",
            app_id=_highway_app_id(client),
            label="avatar",
        )
