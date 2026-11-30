"""Extract the printable strings around a method name in `wrapper.node`.

The four capabilities live in the client's native module, so the argument names are not in any JS --
but the conversion code that reads `arg.groupCode` usually carries the field name as a literal
nearby. This prints those neighbours, which is cheaper and far more reliable than guessing one field
at a time over the wire.

    python tools/strings_around.py setIdentityTitleInfo

The module is located automatically under `headlessClient/Pipe/versions/*/` or
`runtime/versions/*/`; pass `--wrapper` (or set `QSICK_WRAPPER`) to point at another copy.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_LEN = 4
WINDOW = 2400


def find_wrapper() -> Path | None:
    """The newest `wrapper.node` under the client copies this checkout knows about."""
    override = os.environ.get("QSICK_WRAPPER", "").strip()
    if override:
        return Path(override)
    for base in (ROOT / "headlessClient" / "Pipe", ROOT / "runtime", ROOT / "headlessClient"):
        found = sorted(base.glob("versions/*/resources/app/wrapper.node"))
        if found:
            return found[-1]
    return None


def printable(blob: bytes) -> list[str]:
    """ASCII runs of at least MIN_LEN characters, in order."""
    return [match.group().decode("ascii", "replace")
            for match in re.finditer(rb"[\x20-\x7e]{%d,}" % MIN_LEN, blob)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("needle", nargs="?", default="setIdentityTitleInfo",
                        help="method or field name to look for")
    parser.add_argument("--wrapper", default="", help="path to wrapper.node (auto-detected when omitted)")
    args = parser.parse_args()

    wrapper = Path(args.wrapper) if args.wrapper else find_wrapper()
    if wrapper is None or not wrapper.is_file():
        parser.error("找不到 wrapper.node：用 --wrapper 指定，或设置 QSICK_WRAPPER")

    data = wrapper.read_bytes()
    pattern = args.needle.encode()
    positions = [match.start() for match in re.finditer(re.escape(pattern), data)]
    print(f"{args.needle}: {len(positions)} 处，文件 {len(data) / 1024 / 1024:.1f} MB（{wrapper}）")
    for index, position in enumerate(positions[:6], 1):
        start = max(0, position - WINDOW)
        end = min(len(data), position + WINDOW)
        neighbours = printable(data[start:end])
        print(f"\n=== 第 {index} 处 @ 0x{position:x}（±{WINDOW} 字节）")
        for text in neighbours:
            # Only strings that read like field names, messages or signatures.
            if len(text) > 120:
                continue
            print(f"   {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
