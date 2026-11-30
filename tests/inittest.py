"""生成 `tests/testaccount.json`：测试与探针共用的真实身份。

这些号码不是断言数据，而是"这台机器连的是哪个号、在哪个群"这类事实。集中在一份生成的
JSON 里，测试只引用键名，换账号时改一个文件即可，不必在每个用例里替换字面量。

探针（`tools/`）不读这份文件：它们必须显式拿到 `--account`，免得一次无参运行就打到你
正在登录的号上。

    python tests/inittest.py                    # 逐项询问，回车保留旧值
    python tests/inittest.py --account 123 --other 456 --group 789 \
        --member-group 790 --peer 791
    QSICK_TEST_ACCOUNT=... python tests/inittest.py --from-env

字段：account（登录号）、other（第二个号）、group（自己拥有的群）、
member_group（只是成员的群）、peer（好友）。

已有文件时保留旧值作为默认值；不覆盖需要 `--force`。号码只显示后四位。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

FILE = Path(__file__).with_name("testaccount.json")
FIELDS = ("account", "other", "group", "member_group", "peer")
ENV = {
    "account": "QSICK_TEST_ACCOUNT",
    "other": "QSICK_TEST_OTHER",
    "group": "QSICK_TEST_GROUP",
    "member_group": "QSICK_TEST_MEMBER_GROUP",
    "peer": "QSICK_TEST_PEER",
}


def mask(value: str) -> str:
    """只留后四位，避免截图或终端记录里出现完整号码。"""
    text = str(value)
    return text if len(text) <= 4 else "*" * (len(text) - 4) + text[-4:]


def read_existing(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {key: str(raw.get(key)) for key in FIELDS if raw.get(key)}


def ask(key: str, current: str) -> str:
    prompt = f"{key}（{ENV[key]}）" + (f" [{current}]" if current else "")
    try:
        answer = input(f"{prompt}: ").strip()
    except EOFError:
        answer = ""
    return answer or current


def validate(values: dict[str, str]) -> None:
    missing = [key for key in FIELDS if not values.get(key)]
    if missing:
        raise SystemExit(f"缺少字段：{', '.join(missing)}")
    for key in FIELDS:
        if not values[key].isdigit():
            raise SystemExit(f"{key} 必须是纯数字：{values[key]!r}")
        if not 5 <= len(values[key]) <= 12:
            raise SystemExit(f"{key} 长度不像 QQ 号：{len(values[key])} 位")
    if values["account"] == values["other"]:
        raise SystemExit("account 与 other 不能是同一个号")
    if values["group"] == values["member_group"]:
        raise SystemExit("group 与 member_group 不能是同一个群")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for key in FIELDS:
        parser.add_argument(f"--{key.replace('_', '-')}", default="",
                            help=f"{key}（也可用环境变量 {ENV[key]}）")
    parser.add_argument("--from-env", action="store_true", help="只从环境变量读取")
    parser.add_argument("--out", default=str(FILE), help="输出路径")
    parser.add_argument("--force", action="store_true", help="覆盖已有文件")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = parser.parse_args()

    path = Path(args.out)
    existing = read_existing(path)
    if path.exists() and not args.force and not args.dry_run:
        raise SystemExit(f"{path} 已存在；确认要改请加 --force")

    values: dict[str, str] = {}
    for key in FIELDS:
        from_cli = getattr(args, key) or os.environ.get(ENV[key], "").strip()
        if from_cli:
            values[key] = from_cli.strip()
        elif args.from_env or not sys.stdin.isatty():
            values[key] = existing.get(key, "")
        else:
            values[key] = ask(key, existing.get(key, ""))
    validate(values)

    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "note": "真实测试身份，由 tests/inittest.py 生成；仅供测试套件使用。",
        **{key: int(value) if key in ("group", "member_group", "peer") else value
           for key, value in values.items()},
    }
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    print(f"已写入 {path}")
    for key in FIELDS:
        print(f"  {key:14} {mask(values[key])}")
    print("提示：tests/identities.py 会自动读取这份文件；tools/ 的探针仍要求显式传 --account。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
