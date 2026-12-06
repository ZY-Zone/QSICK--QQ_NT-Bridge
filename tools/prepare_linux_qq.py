#!/usr/bin/env python3
"""Prepare an extracted Linux QQ AppImage for QSICK's no-UI host.

The AppImage itself is never modified. This script copies it to a separate
directory, replaces only the Electron entry point (`package.json.main`) and
places the QSICK host modules beside it. The prepared tree is what
``QSICK_LINUX_QQ_ROOT`` / ``headlessClient/LinuxQQ`` points at.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "src" / "qsick"
FILES = (
    "headless_host.js",
    "headless_codec.cjs",
    "headless_actions.cjs",
    "headless_sender.cjs",
    "headless_login.cjs",
    "headless_media.cjs",
    "headless_notices.cjs",
    "headless_oidb.cjs",
    "headless_groupfile.cjs",
    "headless_privatefile.cjs",
    "pipe_notice_bridge.cjs",
    "inithook.node",
    "packet_observer.node",
)
OFFSETS = ROOT / "native" / "qsick-payload" / "offsets.json"


def extract(appimage: Path, work: Path) -> Path:
    binary = appimage.resolve()
    if not binary.is_file():
        raise SystemExit(f"AppImage not found: {binary}")
    binary.chmod(binary.stat().st_mode | 0o111)
    result = subprocess.run([str(binary), "--appimage-extract"], cwd=str(work),
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode != 0:
        raise SystemExit(f"AppImage extraction failed:\n{result.stdout[-4000:]}")
    extracted = work / "squashfs-root"
    if not (extracted / "qq").is_file():
        raise SystemExit(f"extraction did not produce qq/: {extracted}")
    return extracted


def prepare(source: Path, destination: Path, force: bool) -> None:
    source = source.resolve()
    destination = destination.resolve()
    if destination.exists():
        if not force:
            raise SystemExit(f"destination exists: {destination} (use --force)")
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, symlinks=True)

    app = destination / "resources" / "app"
    package_path = app / "package.json"
    if not package_path.is_file():
        raise SystemExit(f"missing resources/app/package.json in {destination}")
    package = json.loads(package_path.read_text(encoding="utf-8"))
    package["main"] = "./headless_host.js"
    package_path.write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8")

    for name in FILES:
        candidate = HOST / name
        if candidate.is_file():
            shutil.copy2(candidate, app / name)
    if OFFSETS.is_file():
        shutil.copy2(OFFSETS, app / "offsets.json")
        shutil.copy2(OFFSETS, destination / "offsets.json")

    (destination / "linux-client.json").write_text(json.dumps({
        "version": package.get("version", ""),
        "appid": (package.get("appid") or {}).get("linux", ""),
        "entry": "headless_host.js",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"prepared: {destination}")
    print(f"version:  {package.get('version', '')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appimage", type=Path, help="Linux QQ .AppImage")
    parser.add_argument("--source", type=Path, help="already extracted AppImage root")
    parser.add_argument("--dest", type=Path,
                        default=ROOT / "headlessClient" / "LinuxQQ",
                        help="prepared client root (default: headlessClient/LinuxQQ)")
    parser.add_argument("--force", action="store_true", help="replace an existing destination")
    args = parser.parse_args(argv)
    if bool(args.appimage) == bool(args.source):
        parser.error("give exactly one of --appimage or --source")
    if args.appimage:
        with tempfile.TemporaryDirectory(prefix="qsick-linux-image-") as folder:
            prepare(extract(args.appimage, Path(folder)), args.dest, args.force)
    else:
        prepare(args.source, args.dest, args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
