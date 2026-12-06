"""The native offset table is a runtime asset, not a build-time constant."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "native" / "qsick-payload" / "offsets.json"


def test_one_table_contains_payload_pipe_and_inithook_offsets():
    table = json.loads(TABLE.read_text(encoding="utf-8"))
    entries = table.get("entries") or []
    assert entries, "offsets.json must have at least one build entry"
    entry = entries[0]
    assert entry["version"]
    assert entry["send"] and entry["recv"]
    pipe = entry["pipe"]
    assert pipe["recv_rva"]
    assert len(pipe["prologue"].split()) >= 5
    assert len(pipe["sha256"]) == 64
    assert pipe["command"]
    inithook = entry["inithook"]
    assert inithook["send"] and inithook["recv"]
    assert inithook["pattern"]
    assert inithook["call_offset"]

    linux = next(item for item in entries if item.get("platform") == "linux")
    assert linux["version"] == "3.2.32-52194"
    assert linux["linux"]["send"] == "6C45D20"
    assert linux["linux"]["recv"] == "393DE00"
    assert linux["inithook"]["send"] == "6C45D20"
    assert linux["inithook"]["recv"] == "393DE00"

    current = next(item for item in entries if item.get("version") == "3.2.34-53644")
    assert current["linux"]["send"] == "6E5AB20"
    assert current["linux"]["recv"] == "3A12CD0"
    assert current["inithook"]["send"] == "6E5AB20"
    assert current["inithook"]["recv"] == "3A12CD0"


def test_session_offsets_are_copied_next_to_pipe_dll():
    from qsick import headless

    assert headless.OFFSETS_FILE == "offsets.json"
    assert headless.native_offsets() == TABLE
