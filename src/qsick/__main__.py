"""``qsick`` entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import RuntimeConfig, load_config
from .runtime import Runtime


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qsick",
        description="QSICK: injectable OneBot v11 runtime for QQ NT",
    )
    parser.add_argument("--config", default="", help="path to qsick.json")
    parser.add_argument("--mock", action="store_true", help="run the synthetic QQ runtime")
    parser.add_argument("--pipe", action="store_true", help="attach to the native payload")
    parser.add_argument("--log-level", default="", help="TRACE/DEBUG/INFO/WARN/ERROR")
    parser.add_argument("--data-dir", default="", help="override the data directory")
    parser.add_argument("--no-serve", action="store_true", help="run without HTTP/WebUI (tests)")
    parser.add_argument("--version", action="version", version=f"qsick {__version__}")
    return parser


def apply_args(config: RuntimeConfig, args: argparse.Namespace) -> RuntimeConfig:
    if args.mock and args.pipe:
        raise SystemExit("choose one of --mock / --pipe")
    if args.mock:
        config.transport.mode = "mock"
    if args.pipe:
        config.transport.mode = "pipe"
    if args.log_level:
        config.log.level = args.log_level.upper()
    if args.data_dir:
        config.data_dir = str(Path(args.data_dir).expanduser())
    return config


async def run(config: RuntimeConfig, *, serve: bool = True) -> None:
    runtime = Runtime(config)
    try:
        await runtime.start(serve=serve)
    except Exception as exc:  # noqa: BLE001 - startup errors must be readable
        print(f"qsick: failed to start: {type(exc).__name__}: {exc}", file=sys.stderr)
        with contextlib.suppress(Exception):
            await runtime.stop()
        raise SystemExit(1) from exc

    info = runtime.info()
    print(f"QSICK {info['version']} · transport={info['transport']} · uin={info['uin']}")
    if serve:
        print(f"  OneBot   http://{info['onebot']['host']}:{info['onebot']['port']}{info['onebot']['http_path']}")
        print(f"  OneBot   ws://{info['onebot']['host']}:{info['onebot']['port']}{info['onebot']['ws_path']}")
        print(f"  WebUI    http://{info['webui']['host']}:{info['webui']['port']}/")
    try:
        await runtime.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await runtime.stop()
    if runtime.restart_requested:
        _relaunch()


def _relaunch(*, hidden: bool = False) -> None:
    """WebUI 的「重启」：等本进程停干净，再用同样的命令行拉起一份新的。

    必须放在 `stop()` 之后：`stop()` 关掉 uvicorn 与实例端口，新进程才能绑定同一批端口。
    用分离的子进程而不是 `os.execv`，是因为 Windows 上 execv 并不会真正替换进程映像，
    而且这样父进程可以先退出、让子进程独占控制台。
    """
    executable = sys.executable
    # 隐藏窗口：用 pythonw.exe（没有控制台子系统），窗口不会闪一下再消失。
    if hidden and os.name == "nt":
        candidate = os.path.join(os.path.dirname(executable), "pythonw.exe")
        if os.path.exists(candidate):
            executable = candidate
    argv = [executable, "-m", "qsick", *sys.argv[1:]]
    print("qsick: restarting" + (" (hidden)" if hidden else " ") + " ".join(argv[1:]))
    flags = 0
    if os.name == "nt":
        if hidden:
            flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                     | getattr(subprocess, "DETACHED_PROCESS", 0))
        else:
            # 普通重启：给一个新控制台，日志能看见，关掉父进程也不影响它。
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen(argv, creationflags=flags, close_fds=True)
    except OSError as exc:  # 拉不起来就如实报告，不要静默停在"以为重启了"的状态
        print(f"qsick: restart failed: {type(exc).__name__}: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = apply_args(load_config(args.config or None), args)
    try:
        asyncio.run(run(config, serve=not args.no_serve))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
