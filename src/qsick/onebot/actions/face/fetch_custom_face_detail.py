"""OneBot adapter for `fetch_custom_face_detail`.

Core side: parameter validation + retcode mapping.
Payload side: implement the `fetch_custom_face_detail` op (see docs/payload-ops.md).
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import PayloadAction, call


class FetchCustomFaceDetailAction(PayloadAction):
    op = "fetch_custom_face_detail"

    async def run(self, ctx: Any, **params: Any) -> Any:
        data = await call(ctx, self.op, params, self.name)
        if isinstance(data, dict) and isinstance(data.get("faces"), list):
            return data["faces"]
        return data
