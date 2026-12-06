"""Linux native OLPush observer: offset table, artifact and host wiring."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "native" / "qsick-payload" / "offsets.json"
ADDON = ROOT / "src" / "qsick" / "packet_observer.node"
SOURCE = ROOT / "native" / "linux-packet" / "packet_observer.cc"


def test_packet_offsets_are_recorded_for_supported_linux_builds():
    entries = json.loads(TABLE.read_text(encoding="utf-8"))["entries"]
    expected = {"3.2.32-52194": "C7DFA20", "3.2.34-53644": "CBF60E0"}
    for version, recv in expected.items():
        entry = next(item for item in entries if item.get("version") == version)
        packet = entry["packet"]
        assert packet["recv"] == recv
        assert packet["prologue"].startswith("55 41 57 41 56")


def test_packet_observer_artifact_and_source_exist():
    assert SOURCE.is_file()
    assert ADDON.is_file()
    assert ADDON.read_bytes()[:4] == b"\x7fELF"


def test_host_starts_the_observer_before_login():
    source = (ROOT / "src" / "qsick" / "headless_host.js").read_text(encoding="utf-8")
    load = source.index("wrapper = require")
    start = source.index("startPacketObserver();", load)
    login = source.index("savedLogin = savedLoginInfo();", load)
    assert load < start < login


def test_runtime_prepare_copies_the_observer():
    from qsick import runtime_fetch

    assert "packet_observer.node" in runtime_fetch.LINUX_HOST_MODULES


def test_linux_packet_rva_halves_the_table_value(tmp_path):
    from qsick.headless import _linux_packet_rva

    app = tmp_path / "app"
    app.mkdir()
    (app / "offsets.json").write_text(TABLE.read_text(encoding="utf-8"), encoding="utf-8")
    assert _linux_packet_rva(app, "3.2.34-53644") == "65FB070"
    assert _linux_packet_rva(app, "3.2.32-52194") == "63EFD10"
