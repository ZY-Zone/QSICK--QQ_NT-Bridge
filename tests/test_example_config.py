"""仓库自带的示例配置必须能被 `load_config` 读进来。

实测它曾经带着一个 loader 不认的 `onebot.throttle`：用户照抄 `qsick.example.json`
启动会直接 ConfigError，而打包启动器又把这件事显示成 UnboundLocalError（见
`tests/test_packaging_launcher.py` 的 broken-config 用例）。示例是用户的第一份配置，
不能是坏的。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from qsick.config import load_config

ROOT = Path(__file__).resolve().parents[1]


def test_the_shipped_example_config_loads(tmp_path):
    example = ROOT / "qsick.example.json"
    assert example.is_file(), "仓库根缺 qsick.example.json"

    data = json.loads(example.read_text(encoding="utf-8"))
    (tmp_path / "qsick.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    previous = os.getcwd()
    try:
        os.chdir(tmp_path)
        config = load_config()
    finally:
        os.chdir(previous)

    assert config.webui.port > 0
    assert config.webui.record_download_format == "mp3"
    assert config.onebot.port > 0
    # 示例给的是真实可用的默认值，不是占位符。
    assert config.transport.mode in ("headless", "pipe", "mock")


def test_the_distributed_example_stays_in_sync():
    """`dist/QSICK-1.0/qsick.example.json` 是给最终用户看的副本，键必须与根目录一致。"""
    root_example = json.loads((ROOT / "qsick.example.json").read_text(encoding="utf-8"))
    dist_example_path = ROOT / "dist" / "QSICK-1.0" / "qsick.example.json"
    if not dist_example_path.is_file():
        return
    dist_example = json.loads(dist_example_path.read_text(encoding="utf-8"))
    assert sorted(root_example) == sorted(dist_example)
    for section in ("onebot", "webui", "transport"):
        assert sorted(root_example[section]) == sorted(dist_example[section]), section
