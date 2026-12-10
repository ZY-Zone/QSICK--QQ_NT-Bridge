"""Video message events must carry a URL, not just a local path.

A received video element normally has no address of its own: QQNT stores a
file UUID plus a local ``path``.  The event path therefore has to ask
``RichMediaService.getVideoPlayUrlV2(peer, msgId, elementId, ...)``; only when
that fails may ``to_onebot`` fall back to the local path, like the reference implementation does.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)


class RecordingTransport:
    def __init__(self, url: str = "https://multimedia.example/video.mp4"):
        self.url = url
        self.calls: list[tuple[str, dict]] = []

    async def send(self, op: str, params: dict):
        self.calls.append((op, dict(params)))
        return SimpleNamespace(ok=True, data={"url": self.url}, message="")


def test_video_url_is_resolved_with_message_and_element_id():
    from qsick.protocol.elements import Element
    from qsick.protocol.media import MediaResolver

    transport = RecordingTransport()
    resolver = MediaResolver(transport, rkey=SimpleNamespace())
    element = Element("video", {
        "file_id": "4c811bc15b7079732031b987eb154083",
        "file_name": "sample.mp4",
        "element_id": "7714698395781247256",
        "path": "Z:/stale/sample.mp4",
    })

    url = asyncio.run(resolver.url_for(
        element, scope="group", account="3905548034", peer=2169010946,
        message_id=7788915430976382188))

    assert url == "https://multimedia.example/video.mp4"
    assert transport.calls
    op, params = transport.calls[0]
    assert op == "media.url"
    assert params["kind"] == "video"
    assert params["message_id"] == "7788915430976382188"
    assert params["element_id"] == "7714698395781247256"
    assert params["group_id"] == 2169010946
    assert params["account"] == "3905548034"


def test_video_segment_keeps_the_resolved_url():
    from qsick.protocol.elements import Element, to_onebot

    element = Element("video", {
        "file_id": "4f",
        "file_name": "sample.mp4",
        "url": "https://multimedia.example/video.mp4",
        "element_id": "e1",
    })
    data = to_onebot(element)["data"]
    assert data["url"] == "https://multimedia.example/video.mp4"


def test_video_segment_falls_back_to_the_local_path_without_a_url():
    from qsick.protocol.elements import Element, to_onebot

    element = Element("video", {
        "file_id": "4f",
        "file_name": "sample.mp4",
        "path": "D:/qq/video/sample.mp4",
        "element_id": "e1",
    })
    data = to_onebot(element)["data"]
    assert data["url"] == "D:/qq/video/sample.mp4"


def test_payload_implements_video_url_with_getvideoplayurlv2():
    source = (ROOT / "src" / "qsick" / "headless_actions.cjs").read_text(encoding="utf-8")
    start = source.index("if (op === 'media.url')")
    end = source.index("if (op === 'emoji.favorites')", start)
    body = source[start:end]
    assert "getVideoPlayUrlV2" in body
    assert "message_id" in body and "element_id" in body
    assert "downSourceType" in body and "triggerType" in body
