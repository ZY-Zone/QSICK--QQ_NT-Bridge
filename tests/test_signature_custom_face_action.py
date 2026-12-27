"""Action adapter shape for custom-face detail."""

from __future__ import annotations

from types import SimpleNamespace

from qsick.onebot.actions.face import fetch_custom_face_detail as module


async def test_face_detail_action_unwraps_faces_list(monkeypatch) -> None:
    faces = [{
        "emoji_id": "face-1",
        "resId": "face-1",
        "url": "https://example.invalid/face",
        "md5": "0" * 32,
        "desc": "detail",
    }]
    calls: list[dict] = []

    async def fake_call(context, op, params, label):
        calls.append(dict(params))
        return {"count": 1, "faces": faces}

    monkeypatch.setattr(module, "call", fake_call)
    result = await module.FetchCustomFaceDetailAction().run(
        SimpleNamespace(), count=1,
    )
    assert result == faces
    assert calls == [{"count": 1}]
