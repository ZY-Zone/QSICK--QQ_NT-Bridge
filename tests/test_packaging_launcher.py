"""打包启动器（`QSICK.exe`）的 `--no-browser`。

启动器会打开默认浏览器（双击启动时有用）。管理端自己内嵌 WebUI，从管理端拉起的 QSICK
不能再弹一个浏览器标签，所以启动器需要这个开关；它也必须**不能**传给
`qsick.__main__`（那边的 argparse 不认识它，会直接退出）。

这些用例只加载 `packaging/launcher.py` 的函数，不真的启动服务。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "packaging" / "launcher.py"


def load_launcher():
    """把 `packaging/launcher.py` 作为模块加载。

    它不在包里（是冻结入口脚本），所以按路径加载；加载它有副作用：只定义函数、
    以及模块级的常量，不会启动任何东西。
    """
    spec = importlib.util.spec_from_file_location("qsick_packaging_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_no_browser_flag_is_declared():
    module = load_launcher()
    assert module.NO_BROWSER_FLAG == "--no-browser"


def test_no_browser_is_stripped_before_qsick_sees_the_arguments(monkeypatch):
    """`qsick.__main__` 的 argparse 不认识 `--no-browser`；必须剥掉再转发。"""
    module = load_launcher()
    seen: list[list[str]] = []

    def fake_main(arguments):
        seen.append(list(arguments))
        return 0

    # main() 里先 chdir/重定向输出、再解析路径；这些都不影响参数处理，直接替换掉重活。
    monkeypatch.setattr(module, "app_dir", lambda: ROOT)
    monkeypatch.setattr(module, "redirect_streams", lambda root: ROOT / "logs" / "console.log")
    monkeypatch.setattr(module, "resolve_src", lambda root: ROOT / "src")
    monkeypatch.setattr(module, "qsick_is_running", lambda host, port: False)
    monkeypatch.setattr(module, "ensure_client_ready", lambda root, log: (True, ""))
    monkeypatch.setattr(module, "schedule_browser", lambda url: pytest.fail("不该安排打开浏览器"))
    import qsick.__main__ as qsick_main_module

    monkeypatch.setattr(qsick_main_module, "main", fake_main)

    code = module.main(["--no-browser", "--mock"])
    assert code == 0
    assert seen == [["--mock"]], "`--no-browser` 不能透传给 qsick"


def test_without_the_flag_the_browser_is_scheduled(monkeypatch):
    """回归：不带 flag 时行为不变，仍然安排打开浏览器。"""
    module = load_launcher()
    opened: list[str] = []

    monkeypatch.setattr(module, "app_dir", lambda: ROOT)
    monkeypatch.setattr(module, "redirect_streams", lambda root: ROOT / "logs" / "console.log")
    monkeypatch.setattr(module, "resolve_src", lambda root: ROOT / "src")
    monkeypatch.setattr(module, "qsick_is_running", lambda host, port: False)
    monkeypatch.setattr(module, "ensure_client_ready", lambda root, log: (True, ""))
    monkeypatch.setattr(module, "schedule_browser", lambda url: opened.append(url))
    import qsick.__main__ as qsick_main_module

    monkeypatch.setattr(qsick_main_module, "main", lambda arguments: 0)

    assert module.main(["--mock"]) == 0
    assert len(opened) == 1


def test_an_already_running_instance_is_not_opened_when_the_flag_is_set(monkeypatch):
    """`--no-browser` 时即使已有实例在跑，也只退出，不打开浏览器。"""
    module = load_launcher()
    opened: list[str] = []

    monkeypatch.setattr(module, "app_dir", lambda: ROOT)
    monkeypatch.setattr(module, "redirect_streams", lambda root: ROOT / "logs" / "console.log")
    monkeypatch.setattr(module, "resolve_src", lambda root: ROOT / "src")
    monkeypatch.setattr(module, "qsick_is_running", lambda host, port: True)
    monkeypatch.setattr(module, "open_browser", lambda url: opened.append(url))
    monkeypatch.setattr(module, "schedule_browser", lambda url: pytest.fail("不该安排打开浏览器"))
    import qsick.__main__ as qsick_main_module

    monkeypatch.setattr(qsick_main_module, "main", lambda arguments: pytest.fail("不该启动第二个实例"))

    assert module.main(["--no-browser"]) == 0
    assert opened == []


def test_a_broken_config_does_not_crash_the_launcher(monkeypatch):
    """配置加载失败时 `config` 也必须已绑定（否则 runtime 门禁抛 UnboundLocalError）。"""
    module = load_launcher()
    import qsick.__main__ as qsick_main_module

    called: list[list[str]] = []

    def broken_config(*_args, **_kwargs):
        raise RuntimeError("bad config")

    monkeypatch.setattr(module, "app_dir", lambda: ROOT)
    monkeypatch.setattr(module, "redirect_streams", lambda root: ROOT / "logs" / "console.log")
    monkeypatch.setattr(module, "resolve_src", lambda root: ROOT / "src")
    monkeypatch.setattr(module, "qsick_is_running", lambda host, port: False)
    monkeypatch.setattr(module, "ensure_client_ready", lambda root, log: (True, ""))
    monkeypatch.setattr(module, "schedule_browser", lambda url: None)
    monkeypatch.setattr("qsick.config.load_config", broken_config)
    monkeypatch.setattr(qsick_main_module, "main", lambda arguments: called.append(arguments) or 0)

    assert module.main(["--mock"]) == 0
    assert called == [["--mock"]]
