"""Downloads fetched by QSICK itself, then handed over as a local file.

Why a proxy at all: `gchat.qpic.cn` validates `Referer`, and a page served from `127.0.0.1` is rejected with
`{"retcode":-5503014,"retmsg":"invalid url"}`. Measured: the same URL returns 200 without a Referer, 200 with a
`qzone` Referer, 400 with the local page's. `rel="noreferrer"` was the first attempt and Chrome does not honour it
for a plain link navigation.

So the fetch happens here, where the headers are ours to choose, and the browser is redirected to the saved file.
That also means the button works when the page is opened from another machine -- a local path would not.

Files land in `<QSICK root>/downloads`, named after the element, so a downloaded picture keeps its name.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unicodedata
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any

EXPORT_DIR = "downloads"
#: Refuse anything larger than this. A message cache can hold arbitrarily large attachments, and a proxy that
#: writes them to disk without a limit is a way to fill the drive by accident.
MAX_BYTES = 512 * 1024 * 1024
DOWNLOAD_TIMEOUT = 120.0

#: Characters Windows refuses in a file name, plus the ones that break a URL.
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
#: Device names Windows still reserves, with or without an extension.
_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def export_dir(root: pathlib.Path | str) -> pathlib.Path:
    """`<QSICK root>/downloads`, created on demand."""
    directory = pathlib.Path(root) / EXPORT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def safe_name(name: str, *, fallback: str) -> str:
    """A file name that is legal on Windows and safe in a URL path.

    Not a security boundary on its own -- `resolve_under` is -- but a name that cannot traverse or collide with a
    device is worth having before the file exists.
    """
    cleaned = unicodedata.normalize("NFC", str(name or "")).strip()
    cleaned = _UNSAFE.sub("_", cleaned).strip(". ")
    if not cleaned:
        return fallback
    stem = cleaned.rsplit(".", 1)[0].lower()
    if stem in _RESERVED:
        cleaned = "_" + cleaned
    # Long names are rejected by some filesystems; keep the extension visible.
    if len(cleaned) > 120:
        head, dot, tail = cleaned.rpartition(".")
        cleaned = (head[:110] + "." + tail) if dot and len(tail) <= 8 else cleaned[:120]
    return cleaned


def resolve_under(directory: pathlib.Path, name: str) -> pathlib.Path | None:
    """The file at `directory/name`, or None if that would escape `directory`.

    The check is on the resolved path, not the string: `..`, a symlink or a Windows short name all have to be
    resolved before the answer is knowable.
    """
    try:
        base = directory.resolve()
        target = (base / str(name)).resolve()
    except (OSError, ValueError):
        return None
    if target == base or base not in target.parents:
        return None
    return target


def extension_for(url: str, default: str) -> str:
    """The extension the URL suggests, when it is a plausible one."""
    path = str(url).split("?", 1)[0]
    tail = path.rsplit("/", 1)[-1]
    if "." in tail:
        candidate = tail.rsplit(".", 1)[-1].lower()
        if 1 <= len(candidate) <= 5 and candidate.isalnum():
            return "." + candidate
    return default


async def save_remote(url: str, directory: pathlib.Path, name: str, *,
                      timeout: float = DOWNLOAD_TIMEOUT) -> dict[str, Any]:
    """Fetch `url` into `directory/name` and report what happened.

    Returns `{"ok": bool, "path": Path|None, "size": int, "error": str}`.

    No `Referer` is sent, deliberately -- that is the whole reason this function exists. A file that is already
    there at the same size is reused, so clicking the same button twice does not re-fetch.

    Written with `urllib` on a worker thread rather than an async client: measured against this host, `httpx` got an
    empty body for every 400 while `urllib` got the JSON `{"retcode":...,"retmsg":...}`. That body is the only thing
    separating "the token is stale" from "this file id is not yours", so it is worth a thread.
    """
    target = resolve_under(directory, name)
    if target is None:
        return {"ok": False, "path": None, "size": 0, "error": "refusing a name outside the download directory"}

    def fetch() -> dict[str, Any]:
        request = urllib.request.Request(url, headers={
            # A browser-like agent: some endpoints answer differently to a bare client. No Referer -- see above.
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) QSICK",
            "Accept": "*/*",
        })
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=timeout) as response:
                declared = int(response.headers.get("Content-Length") or 0)
                if declared > MAX_BYTES:
                    return {"ok": False, "path": None, "size": 0, "error": f"too large: {declared} bytes"}
                if declared and target.is_file() and target.stat().st_size == declared:
                    return {"ok": True, "path": target, "size": declared, "error": "", "reused": True}

                written = 0
                partial = target.with_name(target.name + ".part")
                try:
                    with partial.open("wb") as handle:
                        while True:
                            chunk = response.read(64 * 1024)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > MAX_BYTES:
                                raise ValueError("exceeded the size limit")
                            handle.write(chunk)
                    # Rename last: a half-written file must never look finished.
                    partial.replace(target)
                except BaseException:
                    # A dropped connection used to leave `name.part` behind, so the next attempt found a file that
                    # looked like an in-progress download from a run that had already given up.
                    try:
                        partial.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                return {"ok": True, "path": target, "size": written, "error": "", "reused": False}
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(400)
            except Exception:  # noqa: BLE001 - a body we cannot read must not hide the status
                body = b""
            detail = body.decode("utf-8", "replace").strip() or "(empty body)"
            return {"ok": False, "path": None, "size": 0, "error": f"HTTP {exc.code}: {detail[:240]}"}
        except Exception as exc:  # noqa: BLE001 - the caller turns this into a readable page
            return {"ok": False, "path": None, "size": 0, "error": f"{type(exc).__name__}: {exc}"}

    return await asyncio.to_thread(fetch)


def name_for(message_id: int, index: int, suggested: str, url: str) -> str:
    """The name to save under: the element's own name, else a stable one derived from the message.

    Collisions are broken by message id, so two different files that happen to share a name do not overwrite each
    other, while the same file keeps one name across clicks.
    """
    default_ext = extension_for(url, ".bin")
    stem = str(suggested or "").strip()
    if stem:
        return safe_name(stem, fallback=f"{message_id}_{index}{default_ext}")
    digest = hashlib.sha1(f"{message_id}:{index}".encode()).hexdigest()[:8]
    return safe_name(f"{message_id}_{index}_{digest}{default_ext}", fallback=f"{message_id}_{index}{default_ext}")


#: 打包用的 7-Zip。没有它时退回 zip，安装包名字也跟着换扩展名，不伪装成 7z。
def find_7z() -> str | None:
    """找一个可用的 7z 可执行文件；QSICK_7Z 可显式指定。"""
    env = os.environ.get("QSICK_7Z", "").strip()
    if env:
        candidate = pathlib.Path(env)
        if candidate.is_file():
            return str(candidate)
    for name in ("7z", "7za", "7zr"):
        found = shutil.which(name)
        if found:
            return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not base:
            continue
        candidate = pathlib.Path(base) / "7-Zip" / "7z.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _unique_path(directory: pathlib.Path, name: str) -> pathlib.Path:
    """同目录下不覆盖已有文件的名字。"""
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, dot, suffix = name.rpartition(".")
    for index in range(1, 1000):
        candidate = directory / (f"{stem}-{index}.{suffix}" if dot else f"{name}-{index}")
        if not candidate.exists():
            return candidate
    raise OSError(f"cannot find a free name for {name!r} in {directory}")


def package_directory(staging: pathlib.Path, base_name: str) -> dict[str, Any]:
    """把 staging 里的文件打成一个包，返回 ``{path, kind, fallback}``。

    优先 7-Zip（``.7z``）；机器上没有 7z 时退回 zip，并用 ``.zip`` 命名——
    扩展名必须和实际格式一致，不能让浏览器把一个 zip 当 7z 打开。
    """
    base = safe_name(base_name, fallback="message-files")
    seven = find_7z()
    if seven:
        archive = _unique_path(staging.parent, base + ".7z")
        command = [seven, "a", "-t7z", "-y", str(archive), "."]
        try:
            completed = subprocess.run(
                command, cwd=str(staging), capture_output=True, text=True, timeout=600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            completed = None
            error = f"{type(exc).__name__}: {exc}"
        else:
            error = (completed.stderr or completed.stdout or "").strip()[-300:]
        if completed is not None and completed.returncode == 0 and archive.is_file():
            return {"path": archive, "kind": "7z", "fallback": ""}
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        reason = error or "7z 退出异常"
    else:
        reason = "没有找到 7z"

    archive = _unique_path(staging.parent, base + ".zip")
    try:
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in sorted(staging.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(staging).as_posix())
    except OSError as exc:
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        raise OSError(f"打包失败：{exc}") from exc
    return {"path": archive, "kind": "zip", "fallback": reason}


def new_package_dir(directory: pathlib.Path) -> pathlib.Path:
    """在下载目录里开一个临时打包目录，打包完成后由调用方删除。"""
    directory.mkdir(parents=True, exist_ok=True)
    staging = directory / (".package-" + uuid.uuid4().hex[:12])
    staging.mkdir(parents=True, exist_ok=False)
    return staging
