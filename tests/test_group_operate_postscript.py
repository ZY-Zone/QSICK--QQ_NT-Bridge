"""`group.request.operate` must survive being called without a reason.

Measured: approving a pending join request failed with
`postscript must be a non-empty string without NUL` and the request stayed pending. The payload
defaulted `postscript` to an empty string and then required it to be non-empty, so **every approval
without a reason failed before reaching the client**.

Same rule the reference implementation uses (`apis/group.ts:551`): `postscript: reason ?? ' '`.
"""

from __future__ import annotations

from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "src" / "qsick" / "headless_actions.cjs"


def _operate_body() -> str:
    source = MODULE.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.request.operate')")
    end = source.index("if (op === 'group.file.download')")
    return source[start:end]


def test_an_empty_reason_becomes_a_space():
    body = _operate_body()
    assert "rawPostscript.trim() ? rawPostscript : ' '" in body, \
        "空理由必须替换成单个空格，否则客户端拒绝这次操作"


def test_the_check_allows_the_space_it_just_substituted():
    """The trap the first fix fell into.

    `text(v, name, allowEmpty = false)` rejects `v` when `v.trim()` is empty -- and `' '.trim()` is
    `''`. So substituting a space while still demanding a non-empty value throws the identical error,
    which is exactly what happened: the patch looked right and the failure did not move.
    """
    body = _operate_body()
    assert "'postscript', true)" in body, \
        "空格本身 trim 后为空，校验必须允许空值（类型与 NUL 仍由 text 把关）"
    assert "'postscript', false)" not in body


def test_the_default_is_not_an_empty_string():
    body = _operate_body()
    assert "p.postscript === undefined ? '' : String(p.postscript)" not in body, \
        "这正是回归前的写法：默认空串，然后要求非空"


def test_a_real_reason_is_passed_through_unchanged():
    body = _operate_body()
    assert "String(p.postscript)" in body
