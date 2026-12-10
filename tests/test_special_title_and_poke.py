"""群头衔与戳一戳：两个 OIDB-only 能力，以及它们在两个协议上的入口。

这两项长期列在 payload 的 UNRESOLVED / 完全缺失里。实测确认可用后，这里把关键的字节契约与
协议映射固定下来——不是"调用没报错"，而是"发出去的字节是对的"。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ROOT / "src" / "qsick" / "headless_actions.cjs"
OIDB = ROOT / "src" / "qsick" / "headless_oidb.cjs"


# ------------------------------------------------------------------ payload 侧

def test_both_ops_are_registered():
    source = ACTIONS.read_text(encoding="utf-8")
    assert "'group.special_title': [" in source
    assert "'poke.send': [" in source


def test_special_title_is_no_longer_declared_unresolved():
    """它曾在 UNRESOLVED 里，理由是"没有可验证的头衔服务签名"。

    那句话对了一半：确实没有 kernel 方法。但能力存在，走 OIDB 0x8FC_2。
    """
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("const UNRESOLVED = Object.freeze({")
    end = source.index("});", start)
    assert "'group.special_title':" not in source[start:end]


def test_poke_is_exempt_from_the_group_id_requirement():
    """私聊戳一戳没有 group_id；先要求它会在分支被走到之前就失败。"""
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("const NO_GROUP_ID_OPS = new Set([")
    end = source.index("]);", start)
    assert "'poke.send'" in source[start:end]


def test_special_title_uses_reserved_zero_and_poke_uses_one():
    """这是两者唯一的、也是全部的信封差异。

    the reference implementation：`build(0x8FC, 2, body, false, false)` -> isReserved=0；
            `build(0xED3, 1, data)`             -> isReserved=1（默认）。
    值现在作为 `sendOidbThrough` 的最后一个实参传递。
    """
    source = ACTIONS.read_text(encoding="utf-8")

    title = source[source.index("if (op === 'group.special_title')"):]
    title = title[:title.index("if (op === 'poke.send')")]
    assert "sendOidbThrough(s, 0x8FC, 2, body," in title
    assert title.rstrip().rstrip("};").rstrip().endswith("0);") or "        0);" in title, \
        "0x8FC_2 必须带 isReserved=0"

    poke = source[source.index("if (op === 'poke.send')"):]
    poke = poke[:poke.index("// Field spellings")]
    assert "sendOidbThrough(s, 0xED3, 1, writer.toBuffer()," in poke
    assert "variant.reserved" in poke, "0xED3_1 must pass the reserve flag from the variant"


def test_special_title_addresses_the_target_by_uid():
    """按 uin 发是错的，而且错得没有症状。

    实测：假群号被拒，假 uid 却被接受并静默忽略——所以"成功回显"完全不能证明目标对了。
    """
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.special_title')")
    body = source[start:source.index("if (op === 'poke.send')")]
    assert "await resolveUid(userId)" in body
    assert ".bytes(1, Buffer.from(targetUid, 'utf8'))" in body


def test_poke_picks_the_field_by_scene():
    """群聊走 groupUin(2)，私聊走 friendUin(5)。"""
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("if (op === 'poke.send')")
    body = source[start:start + 4000]
    assert ".varint(2, groupRaw)" in body
    assert ".varint(5, targetId)" in body


def test_a_negative_duration_is_passed_straight_through():
    """`-1`（不过期）必须原样交给 writer，不能先做 `2 ** 64 + duration`。

    那次算术在 float64 里进行：`2**64 - 1` 得到 …552000，再被 BigInt 读成 …551616（正好 2^64），
    这不是合法的 uint64，整个包因此无法解析——服务器完全不回应，调用在截止时间上超时。
    """
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.special_title')")
    body = source[start:source.index("if (op === 'poke.send')")]
    # 只看可执行行：注释里正解释着为什么不能用 `2 ** 64`，那是说明而不是用法。
    code = "\n".join(line for line in body.splitlines()
                     if not line.strip().startswith("//"))
    assert ".varint(6, duration)" in code, "直接传 duration"
    assert "2 ** 64" not in code, "不能做浮点加法的符号扩展"


def test_the_writer_sign_extends_negatives():
    """真正做符号扩展的是 `ProtoWriter._varint` 里的 `BigInt.asUintN(64, v)`。"""
    script = (
        "const m = require(" + json.dumps(str(OIDB)) + ");"
        "console.log(new m.ProtoWriter().varint(6, -1).toBuffer().toString('hex'));"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "30ffffffffffffffffff01", "tag 0x30 + 10 字节补码"


def test_both_ops_send_through_the_hook_backed_path():
    """实测：直接调 `sendOidb` 返回 `result=145 请求包解析失败`，同样的 body 走 `sendOidbRaw` 成功。

    差别是 napi2native 钩子——`sendOidbRaw` 会在发送前装它，没有它客户端会弄坏 Buffer 参数，
    服务器收到无法解析的包。所有新的 OIDB op 都必须走同一个入口。
    """
    source = ACTIONS.read_text(encoding="utf-8")
    assert "async function sendOidbThrough(" in source
    assert "binary.sendOidbRaw(" in source

    for op in ("group.special_title", "poke.send"):
        start = source.index(f"if (op === '{op}')")
        body = source[start:start + 4200]
        assert "await sendOidbThrough(" in body, f"{op} 必须走 hook 路径"


def test_poke_tries_the_napcat_ext_variant_after_a_parse_failure():
    """the reference implementation passes ext: 0; QQ rejects the ext-less packet with 145."""
    source = ACTIONS.read_text(encoding="utf-8")
    start = source.index("if (op === 'poke.send')")
    body = source[start:start + 5200]
    code = "\n".join(line for line in body.splitlines()
                       if not line.strip().startswith("//"))
    assert "const variants = [" in code
    assert "writer.varint(6, 0)" in code, "must have an ext=0 variant"
    assert "variant.ext" in code and "variant.reserved" in code

# ------------------------------------------------------------------ 协议侧

def test_milky_maps_all_three_entry_points():
    source = (ROOT / "protocols" / "milky" / "actions.py").read_text(encoding="utf-8")
    assert '"send_group_nudge": "group_poke"' in source
    assert '"send_friend_nudge": "send_poke"' in source
    assert '"set_group_member_special_title": "set_group_special_title"' in source


def test_milky_translates_the_arguments():
    """只有 API 名对上还不够：Milky 的 nudge 用 `target_id`，内部动作用 `user_id`。"""
    source = (ROOT / "protocols" / "milky" / "actions.py").read_text(encoding="utf-8")
    assert '"send_group_nudge": (("user_id", "user_id"), ("target_id", "user_id"))' in source
    assert '"set_group_member_special_title": (("special_title", "special_title"),)' in source


def test_onebot_exposes_the_standard_names():
    catalog = json.loads(
        (ROOT / "src" / "qsick" / "onebot" / "actions" / "actions.json").read_text(encoding="utf-8"))
    names = {item["name"] for item in catalog["actions"]}
    assert "set_group_special_title" in names
    assert "group_poke" in names and "friend_poke" in names and "send_poke" in names
    # 参考实现的拼写以别名存在，两种写法都要能调用。
    assert catalog["aliases"].get("send_group_poke") == "group_poke"
    assert catalog["aliases"].get("send_friend_poke") == "friend_poke"


# ------------------------------------------------------------------ 字节

def test_the_two_envelopes_really_differ_on_the_wire():
    """编码器层面复核：这是排障时唯一可信的证据。

    `isReserved` 曾经在二进制路径里写死为 1，而结果又把请求值原样回显，于是 0 和 1 看起来
    毫无区别——两轮排查都建立在这个错误前提上。
    """
    script = (
        "const m = require(" + json.dumps(str(OIDB)) + ");"
        "const b = Buffer.from('aabb', 'hex');"
        "console.log(JSON.stringify({"
        "  zero: m.encodeOidb(0x8FC, 2, b, 0).toString('hex'),"
        "  one: m.encodeOidb(0xED3, 1, b, 1).toString('hex')"
        "}));"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["zero"] == "08fc1110022202aabb6000", "0 也写出字段 12"
    # 0xED3 = 3795，varint 两字节 `d3 1d`；subCommand 1 -> `1001`。
    assert out["one"] == "08d31d10012202aabb6001", "1 时写出 6001"
    assert out["zero"] != out["one"]
