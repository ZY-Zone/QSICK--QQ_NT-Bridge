"""`tests/testaccount.json` 的读取入口。

测试里的账号与群是"这台机器连的是哪个号"的事实，不是断言数据。它们集中放在一份由
`tests/inittest.py` 生成的 JSON 里，测试只引用键名：

    from identities import ACCOUNTS

    ACCOUNT = ACCOUNTS.account      # str，用于请求里的 account 字段
    GROUP = ACCOUNTS.group          # int，用于 group_id
    GROUP_TEXT = ACCOUNTS.group_text  # str，用于需要字符串的协议

文件缺失时 `AVAILABLE` 为 False、各字段为空，用例应在模块级跳过（见 `SKIP_REASON`）；
文件存在但内容坏掉则照旧抛 `MissingTestAccount`——那是配置错误，不是"还没生成"。静默回退
到占位值更糟：测试会带着一个不存在的号跑，失败信息指向断言而不是配置。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

FILE = Path(__file__).with_name("testaccount.json")


class MissingTestAccount(RuntimeError):
    """`tests/testaccount.json` 不存在、不是 JSON，或缺字段。"""


@dataclass(frozen=True)
class Accounts:
    account: str
    other: str
    group: int
    member_group: int
    peer: int

    @property
    def group_text(self) -> str:
        return str(self.group)

    @property
    def peer_text(self) -> str:
        return str(self.peer)

    @property
    def member_group_text(self) -> str:
        return str(self.member_group)


def load(path: Path = FILE) -> Accounts:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise MissingTestAccount(
            f"{path} 不存在：先运行 `python tests/inittest.py` 生成") from exc
    except json.JSONDecodeError as exc:
        raise MissingTestAccount(f"{path} 不是合法 JSON：{exc}") from exc

    missing = [key for key in ("account", "other", "group", "member_group", "peer")
               if not raw.get(key)]
    if missing:
        raise MissingTestAccount(f"{path} 缺少字段：{', '.join(missing)}")
    return Accounts(
        account=str(raw["account"]),
        other=str(raw["other"]),
        group=int(raw["group"]),
        member_group=int(raw["member_group"]),
        peer=int(raw["peer"]),
    )


#: 文件缺失时测试跳过，而不是让 13 个文件在收集阶段一起报错：新克隆还没跑过
#: `tests/inittest.py` 是正常状态，不是缺陷。
SKIP_REASON = "tests/testaccount.json 缺失：先运行 `python tests/inittest.py`"

if FILE.exists():
    ACCOUNTS = load()
    AVAILABLE = True
else:
    ACCOUNTS = Accounts("", "", 0, 0, 0)
    AVAILABLE = False

