"""OIDB 信封里 `isReserved` 的两种编码差异。

背景：0x8FC_2（设置群头衔）在实机上一直"被接受但无效果"。两轮排查后确定的第一个真实缺陷是
`reserved` 参数根本没到线路上；第二个是即便到了，写 0 的方式也和 NapCat 不同。

NapCat 的信封是真 protobuf（protobuf-ts）。`isReserved: ProtoField(12, UINT32)` 不是 optional，
所以值为 0 时 **整个字段被省略**，而不是写成 `60 00`。我们原来显式写零，字节上和对方不一样。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "qsick" / "headless_oidb.cjs"


def _encode(cases: list) -> list:
    """Run the real encoder in node; the point is the bytes, so the bytes are what is read.

    `None` means "call without the argument" rather than "pass null": the function's contract is
    `reserved === undefined`, and `null` is a different value that the caller never sends.
    """
    lines = []
    for index, value in enumerate(cases):
        call = ("m.encodeOidb(0x8FC, 2, Buffer.from('aabb', 'hex'))" if value is None
                else f"m.encodeOidb(0x8FC, 2, Buffer.from('aabb', 'hex'), {value})")
        lines.append(f"  out.push({call}.toString('hex'));")
    script = (
        "const m = require(" + json.dumps(str(MODULE)) + ");"
        "const out = [];\n" + "\n".join(lines) + "\n"
        "console.log(JSON.stringify(out));"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_zero_is_written_explicitly():
    """字段 12 必须总是写出，包括 0。

    省略它（proto3 对默认值标量的做法）实测过：`OidbSvcTrpcTcp.0x8FC_2` 回 `result=69`，服务器
    拒绝这个包而不是给字段取默认值。所以它在这里是必填的，`60 00` 才是"no uid semantics"的正确
    编码——尽管标准 protobuf 编码器会把它省掉。
    """
    none_, zero, one = _encode([None, 0, 1])
    assert none_ == "08fc1110022202aabb6001", "缺省按 1（历史行为）"
    assert zero == "08fc1110022202aabb6000", "0 也必须写出字段 12，只是值为 0"
    assert one == "08fc1110022202aabb6001"


def test_the_flag_actually_differs_between_the_two_values():
    """这正是排障时唯一可信的证据：两个取值必须编码出不同的字节。"""
    _, zero, one = _encode([None, 0, 1])
    assert zero != one
    assert zero.startswith("08fc11"), "command/subCommand 不受影响"


def test_the_binary_path_forwards_reserved():
    """`sendOidbRaw` 曾经把 isReserved 写死为 1。

    那条路上 `oidb.call` 的 `reserved` 参数被忽略，而结果里却原样回显请求值——所以 `reserved: 0`
    和 `1` 看起来毫无区别，实际从未真正试过 0。
    """
    groupfile = (ROOT / "src" / "qsick" / "headless_groupfile.cjs").read_text(encoding="utf-8")
    assert "options.reserved" in groupfile, "sendOidbRaw 必须读取调用方给的 reserved"
    assert "function encodeOidbPacket(cmd, subCmd, body, reserved = 1)" in groupfile
    assert ".varint(12, reserved)" in groupfile

    actions = (ROOT / "src" / "qsick" / "headless_actions.cjs").read_text(encoding="utf-8")
    start = actions.index("binary.sendOidbRaw(")
    end = actions.index("});", start)
    assert "reserved," in actions[start:end], "oidb.call 必须把 reserved 传下去"


def test_the_result_reports_the_bytes_that_went_out():
    """两轮排查都建立在"结果里的 reserved 就是发出去的值"这个错误前提上。

    现在结果直接带 `request_hex`——是编码出来的信封，不是从参数回显的。
    """
    actions = (ROOT / "src" / "qsick" / "headless_actions.cjs").read_text(encoding="utf-8")
    assert "request_hex: sentHex" in actions
    assert "oidb.encodeOidb(command, subCommand, body, reserved).toString('hex')" in actions
