"""``qsick`` entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import subprocess
import sys
import tempfile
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
    parser.add_argument("--signature", action="store_true",
                        help="run the pure-protocol signature transport")
    parser.add_argument("--log-level", default="", help="TRACE/DEBUG/INFO/WARN/ERROR")
    parser.add_argument("--data-dir", default="", help="override the data directory")
    parser.add_argument("--no-serve", action="store_true", help="run without HTTP/WebUI (tests)")
    parser.add_argument("--version", action="version", version=f"qsick {__version__}")
    return parser


def apply_args(config: RuntimeConfig, args: argparse.Namespace) -> RuntimeConfig:
    selected = [name for name, enabled in
                (("--mock", args.mock), ("--pipe", args.pipe), ("--signature", args.signature))
                if enabled]
    if len(selected) > 1:
        raise SystemExit(f"choose one of {', '.join(selected)}")
    if args.mock:
        config.transport.mode = "mock"
    if args.pipe:
        config.transport.mode = "pipe"
    if args.signature:
        config.transport.mode = "signature"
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
        _relaunch(hidden=runtime.restart_hidden)


#: 重启前的等待秒数：留出时间让旧进程释放端口、浏览器页面自己关掉。
DELAY_SECONDS = 5


def _project_root() -> Path:
    """仓库根（`start.bat` 所在处）。单独成函数是为了让重启测试能换掉它。"""
    return Path(__file__).resolve().parents[2]


def _is_gui_exe(path: Path) -> bool:
    """PE 子系统 == 2（WINDOWS_GUI）。控制台程序的子系统是 3。"""
    try:
        with path.open("rb") as fh:
            data = fh.read(0x400)
            offset = int.from_bytes(data[0x3C:0x40], "little")
            fh.seek(offset + 0x18 + 0x44)
            return int.from_bytes(fh.read(2), "little") == 2
    except OSError:
        return False


def _gui_interpreter() -> Path | None:
    """找一个真正的 GUI 解释器。

    `.venv\\Scripts\\pythonw.exe` 名字像 GUI，PE 子系统却是 3——uv 把 python.exe 复制了一份。
    真正 GUI 的是 uv 基础解释器目录下的 pythonw.exe，但它看不到 venv 的依赖，所以调用方要把
    venv 的 site-packages 通过 PYTHONPATH 传过去。
    """
    for candidate in (Path(sys.executable).with_name("pythonw.exe"),
                      Path(sys.base_prefix) / "pythonw.exe",
                      Path(sys.base_prefix) / "python.exe"):
        if candidate.exists() and _is_gui_exe(candidate):
            return candidate
    return None


def _relaunch(*, hidden: bool = False) -> None:
    """WebUI 的「重启」：等本进程停干净，再由一个独立的子进程把内核重新跑起来。

    必须放在 `stop()` 之后：`stop()` 关掉 uvicorn 与实例端口，新进程才能绑定同一批端口。

    这里**不再调用** `start.bat` / `隐藏窗口启动.bat`：两个脚本都会开浏览器、带 `pause`、
    还依赖 `timeout`（stdin 被重定向就直接退出），在"由进程发起重启"这个场景里全是副作用。
    需要的部分自己实现：延时（等端口释放）、`[QSICK]` 横幅、按参数启动内核。
    """
    root = _project_root()
    delay = DELAY_SECONDS
    env = None
    if hidden:
        gui = _gui_interpreter()
        if gui is not None:
            exe = str(gui)
            # 基础解释器看不到 venv 的依赖，靠 PYTHONPATH 补上。
            env = dict(os.environ)
            env["PYTHONPATH"] = os.pathsep.join(
                [p for p in sys.path if p and ("site-packages" in p or p.endswith(os.sep + "src"))])
        else:
            exe = sys.executable
            print("qsick: no GUI interpreter found; hidden restart will show a console", file=sys.stderr)
    else:
        exe = sys.executable
    args = [exe, "-m", "qsick", *sys.argv[1:]]
    # 子进程做的就是 start.bat 里除"开浏览器"以外的部分：等一会儿、打横幅、跑内核。
    mode = "hidden" if hidden else "normal"
    mode = "hidden" if hidden else "normal"
    script = (
        "import os,sys,time\n"
        f"MODE = {mode!r}\n"
        f"MODE = {mode!r}\n"
        f"time.sleep({delay})\n"
        f"os.chdir({str(root)!r})\n"
        # 先把"到底用了哪个解释器、有没有控制台"写进日志：隐藏窗口是否生效靠这一行判断，
        # 比看窗口标题可靠。GetConsoleWindow() 为 0 才是真的没有控制台。
        "try:\n"
        "    import ctypes\n"
        "    _h = ctypes.windll.kernel32.GetConsoleWindow()\n"
        "except Exception:\n"
        "    _h = 'n/a'\n"
        "print('[QSICK] restart: mode=%s interpreter=%s console=%s' % (MODE, sys.executable, _h), flush=True)\n"
        "print('[QSICK] starting...', flush=True)\n"
        "print('[QSICK] WebUI:  http://127.0.0.1:%s/' % os.environ.get('QSICK_WEBUI_PORT', '5754'), flush=True)\n"
        "print('[QSICK] OneBot: http://127.0.0.1:%s/' % os.environ.get('QSICK_ONEBOT_PORT', '3000'), flush=True)\n"
        "print('[QSICK] press Ctrl+C to stop.', flush=True)\n"
        f"os.execv({exe!r}, {args!r})\n"
    )
    argv = [exe, "-c", script]
    if hidden:
        # 只用 DETACHED_PROCESS：这样进程**没有**控制台。
        #
        # 之前同时加了 CREATE_NO_WINDOW，语义变成"分配一个控制台但别显示窗口"——控制台依然存在
        # （GetConsoleWindow() 非 0），Windows Terminal 就会把它的标签页显示出来。
        # 另外 `.venv\Scripts\pythonw.exe` 看着像 GUI 程序，其实 PE 子系统是 3（控制台），
        # 是 uv 从 python.exe 复制来的，所以换 pythonw 并不能解决问题。
        flags = getattr(subprocess, "DETACHED_PROCESS", 0)
        sink = root / "logs" / "hidden-restart.log"
        sink.parent.mkdir(parents=True, exist_ok=True)
        handle = sink.open("ab")
        print(f"qsick: restarting in {delay}s (hidden)")
    else:
        # 新控制台：子进程的横幅和运行日志都落在这个窗口里。
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        handle = None
        print(f"qsick: restarting in {delay}s")
    try:
        extra = {"stdout": handle, "stderr": handle} if handle is not None else {}
        if env is not None:
            extra["env"] = env
        subprocess.Popen(argv, cwd=str(root), creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, **extra)
    except OSError as exc:  # 拉不起来就如实报告，不要静默停在"以为重启了"的状态
        print(f"qsick: restart failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    finally:
        if handle is not None:
            handle.close()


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
