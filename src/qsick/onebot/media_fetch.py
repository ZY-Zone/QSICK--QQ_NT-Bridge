"""把媒体 URL 落成本地文件，并读成 base64。

OneBot 的 ``get_record`` / ``get_image`` 按标准应该给调用方**本地文件路径**；NapCat 的实现
是先把元素下载到磁盘（``FileApi.downloadMedia``），再按配置决定是否顺带填 ``base64``。
QSICK 过去只有「元素下载」那一条路能给路径，调用方只给 ``file``/``file_id`` 时只能回一个
URL —— 而下游（例如 MaiBot 的 snowluma-adapter）只认 ``base64`` 或本地路径，拿不到字节就
把整条语音降级成 ``[voice]`` 占位文本。

这里补上缺的那一步：把 URL 取到项目的 ``temp/downloads/`` 下，再把字节转成 base64。
"""

from __future__ import annotations

import base64
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .. import tempdir

#: 语音是几十 KB 量级，图片大一些；这个上限只用来挡住异常响应。
MAX_BYTES = 32 * 1024 * 1024
#: 单次下载的总时限（秒）。
TIMEOUT = 20.0
_CHUNK = 64 * 1024
_UA = "QSICK"


class MediaFetchError(RuntimeError):
    """下载失败。动作层据此降级为"只给 URL"，而不是编一个路径出来。"""


def ensure_http(url: str) -> str:
    """只接受显式 http(s) URL，拒绝别名协议与带凭据的地址。"""
    text = str(url or "").strip()
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise MediaFetchError(f"not an http(s) URL: {text[:80]!r}")
    if parts.username is not None or parts.password is not None:
        raise MediaFetchError("media URL credentials are not supported")
    return text


def download_target(prefix: str, suffix: str = "", *, category: str = "downloads") -> str:
    """给宿主一个"请下载到这里"的路径。

    只生成路径，**不创建文件**：`media.download` 的 `file_path` 必须是非空字符串（注入端
    用 `text(..., false)` 校验，空串会被拒），但先建一个空文件会让下载器以为目标已存在。
    """
    directory = tempdir.subdir(category)
    return str(directory / f"{prefix}{uuid.uuid4().hex}{suffix}")


def download_to_temp(url: str, *, prefix: str = "media-", suffix: str = "",
                     category: str = "downloads", max_bytes: int = MAX_BYTES,
                     timeout: float = TIMEOUT, opener: object | None = None) -> Path:
    """同步下载到 ``temp/<category>/``，返回路径。调用方负责放进线程池。"""
    target = ensure_http(url)
    handle = tempdir.make_file(prefix=prefix, suffix=suffix, category=category)
    deadline = time.monotonic() + timeout
    size = 0
    try:
        request = urllib.request.Request(target, headers={"Accept": "*/*", "User-Agent": _UA})
        open_func = opener.open if opener is not None else urllib.request.urlopen
        with open_func(request, timeout=timeout) as response:
            ensure_http(response.geturl())
            declared = int(response.headers.get("Content-Length") or 0)
            if declared < 0 or declared > max_bytes:
                raise MediaFetchError("media response is larger than the limit")
            while True:
                if time.monotonic() >= deadline:
                    raise MediaFetchError("media download timed out")
                chunk = response.read(min(_CHUNK, max_bytes - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise MediaFetchError("media response is larger than the limit")
                handle.write(chunk)
        if not size:
            raise MediaFetchError("media download is empty")
        if declared and size != declared:
            raise MediaFetchError("media download is incomplete")
        handle.close()
        return Path(handle.name)
    except MediaFetchError:
        handle.close()
        _discard(handle.name)
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        handle.close()
        _discard(handle.name)
        raise MediaFetchError(f"{type(exc).__name__}: {exc}") from exc


def _discard(name: str) -> None:
    try:
        Path(name).unlink()
    except OSError:
        pass


def read_base64(path: str | Path, *, max_bytes: int = MAX_BYTES) -> str:
    """把一个本地文件读成 base64。文件不存在或过大时抛 ``MediaFetchError``。"""
    target = Path(str(path or ""))
    if not target.is_file():
        raise MediaFetchError(f"not a local file: {str(path)[:80]!r}")
    size = target.stat().st_size
    if size <= 0:
        raise MediaFetchError("local media file is empty")
    if size > max_bytes:
        raise MediaFetchError("local media file is larger than the limit")
    return base64.b64encode(target.read_bytes()).decode("ascii")
