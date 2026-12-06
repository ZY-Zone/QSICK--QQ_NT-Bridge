"""Linux native hook artifact and its platform-specific offset selection."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "native" / "qsick-payload" / "offsets.json"
ADDON = ROOT / "src" / "qsick" / "inithook.node"
SOURCE = ROOT / "native" / "linux-inithook" / "inithook.cc"


def test_linux_inithook_source_and_artifact_exist():
    assert SOURCE.is_file()
    assert ADDON.is_file()
    assert ADDON.read_bytes()[:4] == b"\x7fELF"


def test_linux_entry_has_a_platform_isolated_inithook():
    entries = json.loads(TABLE.read_text(encoding="utf-8"))["entries"]
    linux = next(item for item in entries if item.get("version") == "3.2.34-53644")
    hook = linux["inithook"]
    assert hook["send"] == "6E5AB20"
    assert hook["recv"] == "3A12CD0"
    for key in ("pattern", "call_offset", "err_msg_offset", "rsp_offset"):
        assert hook[key]


def test_groupfile_selects_the_host_platform_entry():
    source = (ROOT / "src" / "qsick" / "headless_groupfile.cjs").read_text(encoding="utf-8")
    assert "wantedPlatform" in source
    assert "process.platform === 'linux' ? 'linux' : 'windows'" in source


def test_linux_prepare_copies_the_hook_module():
    from qsick import runtime_fetch

    assert "inithook.node" in runtime_fetch.LINUX_HOST_MODULES
