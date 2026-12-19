"""The Linux host's copied JS modules must follow the repository source."""
from __future__ import annotations

from pathlib import Path

from qsick import runtime_fetch


def test_refresh_linux_host_copies_shared_js_and_offsets(tmp_path: Path):
    root = tmp_path / "LinuxQQ"
    app = root / "resources" / "app"
    app.mkdir(parents=True)
    (app / "headless_actions.cjs").write_text("stale action layer", encoding="utf-8")
    (app / "inithook.node").write_bytes(b"stale native")
    (root / "offsets.json").write_text("{}", encoding="utf-8")

    changed = runtime_fetch.refresh_linux_host(root)

    source_dir = Path(runtime_fetch.__file__).parent
    actions = (source_dir / "headless_actions.cjs").read_bytes()
    assert (app / "headless_actions.cjs").read_bytes() == actions
    assert "headless_actions.cjs" in changed

    offsets_source = (
        source_dir.parents[1] / "native" / "qsick-payload" / runtime_fetch.OFFSETS_NAME
    )
    assert (app / "offsets.json").read_bytes() == offsets_source.read_bytes()
    assert (root / "offsets.json").read_bytes() == offsets_source.read_bytes()

    native_source = source_dir / "inithook.node"
    if native_source.read_bytes()[:4] == b"\x7fELF":
        assert (app / "inithook.node").read_bytes() == native_source.read_bytes()
    else:
        assert (app / "inithook.node").read_bytes() == b"stale native"
