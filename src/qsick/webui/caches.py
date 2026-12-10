"""What QSICK keeps on disk and in memory, how much room it takes, and how to throw it away.

## What counts as a cache

Something the app can rebuild or refetch, whose loss costs time rather than data you cannot get back. Message
history written by this run qualifies; the config, the installed plugins and the login password do not, and they are
not listed here at all -- a "clean everything" button that can delete the password is a trap.

## Accounting

Sizes are measured on the filesystem, not estimated from row counts: SQLite's `-wal` sidecar is frequently larger
than the database it belongs to (measured 13 MB against 106 MB here after a busy run), and a "cache: 106 MB" line
that ignores the 13 MB beside it is simply wrong.

Freed space is reported as *before minus after*, measured around the clear, rather than as a number the clearing
code promises. A DELETE without VACUUM leaves the pages allocated, so the promise and the disk can disagree; the
difference cannot.

## Deleting

Through the owning object where one exists (`store.clear()`, the log buffer, the auth store) rather than by
unlinking files behind the app's back. A SQLite file removed while a connection is open leaves the process writing
into a deleted inode -- the space does not come back until restart, which looks exactly like the button doing
nothing.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(slots=True)
class CacheItem:
    """One clearable thing."""

    id: str
    label: str
    detail: str
    #: "disk" or "memory" -- shown in the table, because it decides whether the number survives a restart.
    where: str
    paths: tuple[Path, ...] = ()
    #: Called to empty it. May return anything; the freed figure comes from measuring, not from this.
    clear: Callable[[], Any] | None = None
    #: Optional per-account rows. Each row has `key`, `label`, `detail` and `bytes`.
    children: Callable[[], list[dict[str, Any]]] | None = None
    #: Clear one child returned by `children`, identified by its `key`.
    clear_child: Callable[[str], Any] | None = None


def tree_bytes(path: Path) -> int:
    """Total size of a file or of everything under a directory; 0 when it is not there."""
    try:
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
    except OSError:
        return 0
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            # A file can vanish between rglob() and stat(); that is a zero, not an error worth surfacing.
            continue
    return total


def sqlite_family(db: Path) -> tuple[Path, ...]:
    """A SQLite database plus the sidecars holding its not-yet-checkpointed pages."""
    return (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm"))


def _remove(paths: tuple[Path, ...]) -> None:
    for path in paths:
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()
        except OSError:
            continue


def _account_usage(store: Any) -> list[dict[str, Any]]:
    """Approximate bytes per account in the message-cache store.

    The store is one SQLite file, so there is no per-account file size to read.
    ``LENGTH(raw) + LENGTH(elements)`` is the on-disk payload share; it is an
    estimate for the child row, while the parent row still uses the real file size.
    """
    rows: list[dict[str, Any]] = []
    db = getattr(store, "_db", None)
    if db is not None:
        try:
            for account, count, raw_bytes, element_bytes in db.execute(
                    "SELECT account, COUNT(*), COALESCE(SUM(LENGTH(raw)), 0), "
                    "COALESCE(SUM(LENGTH(elements)), 0) FROM messages GROUP BY account"):
                account = str(account or "")
                rows.append({
                    "key": account or "unknown",
                    "label": account or "未知账号",
                    "detail": f"{int(count)} 条消息（按内容估算）",
                    "bytes": int(raw_bytes or 0) + int(element_bytes or 0),
                })
        except Exception:  # noqa: BLE001 - a busy/old database should not break the panel
            return []
        return rows

    messages = getattr(store, "_messages", None)
    if isinstance(messages, dict):
        grouped: dict[str, list[Any]] = {}
        for message in messages.values():
            account = str(getattr(message, "account", "") or "")
            grouped.setdefault(account, []).append(message)
        for account, items in grouped.items():
            size = 0
            for message in items:
                try:
                    size += len(json.dumps(message.to_dict(), ensure_ascii=False).encode("utf-8"))
                except Exception:  # noqa: BLE001
                    continue
            rows.append({
                "key": account or "unknown",
                "label": account or "未知账号",
                "detail": f"{len(items)} 条消息（按内容估算）",
                "bytes": size,
            })
    return rows


def _instance_databases(config: Any) -> list[Path]:
    try:
        return sorted(config.path("instances").glob("*/messages.db"))
    except OSError:
        return []


def _instance_children(config: Any) -> list[dict[str, Any]]:
    children = []
    for db in _instance_databases(config):
        children.append({
            "key": db.parent.name,
            "label": db.parent.name,
            "detail": "原始消息库",
            "bytes": sum(tree_bytes(path) for path in sqlite_family(db)),
        })
    return children


def _clear_instance_child(runtime: Any, key: str) -> None:
    db = Path(runtime.config.path("instances")) / key / "messages.db"
    for name in runtime.instances.names():
        try:
            context = runtime.instances.get(name)
            store = getattr(context, "store", None)
            path = getattr(store, "path", None)
        except Exception:  # noqa: BLE001
            continue
        if path is not None and Path(path) == db:
            try:
                store.clear()
            except Exception:  # noqa: BLE001
                continue
            return
    # No live context owns it: an old account directory. It is not open, so the
    # delete can remove the database and its sidecars directly.
    _remove(sqlite_family(db))


def _clear_messages_child(runtime: Any, key: str) -> None:
    store = getattr(runtime, "cache_store", None)
    if store is None:
        return
    clear_account = getattr(store, "clear_account", None)
    if clear_account is None:
        raise RuntimeError("this message store does not support per-account clearing")
    clear_account("" if key == "unknown" else key)


def collect(runtime: Any) -> list[CacheItem]:
    """Every cache this runtime owns."""
    from .. import log as logmod

    config = runtime.config
    items: list[CacheItem] = []

    # ---- message stores ---------------------------------------------------------------------------------------
    # `runtime.store` is the main instance's raw store, not the message cache shown here.
    # The 消息缓存 page and `cache_server` both read `runtime.cache_store`; clearing the
    # former leaves this database untouched and reports 0 B.
    cache_store = getattr(runtime, "cache_store", None)
    cache_path = getattr(cache_store, "path", None)
    if cache_path is not None:
        cache_paths = sqlite_family(Path(cache_path))
    elif cache_store is None:
        cache_paths = sqlite_family(config.path("messages.db"))
    else:
        cache_paths = ()

    def clear_messages() -> None:
        store = getattr(runtime, "cache_store", None)
        if store is None:
            store = getattr(runtime, "store", None)
        if store is None:
            return
        try:
            store.clear()
        except Exception:  # noqa: BLE001 - a store that cannot clear shows up as an unchanged size
            pass

    items.append(CacheItem(
        id="messages",
        label="消息缓存库",
        detail="消息缓存入口写入的副本，消息页读的就是它；整库含全文索引与 WAL，展开项按内容估算",
        where="disk" if cache_path is not None else "memory",
        paths=cache_paths,
        clear=clear_messages,
        children=(lambda: _account_usage(cache_store)) if cache_store is not None else None,
        clear_child=(lambda key: _clear_messages_child(runtime, key)) if cache_store is not None else None,
    ))

    instances_root = config.path("instances")
    try:
        instance_dbs = sorted(instances_root.glob("*/messages.db"))
    except OSError:
        instance_dbs = []
    if instance_dbs:
        def clear_instances() -> None:
            for child in _instance_children(config):
                _clear_instance_child(runtime, child["key"])

        items.append(CacheItem(
            id="instances",
            label="各账号原始消息库",
            detail=f"{len(instance_dbs)} 个账号的原始消息，各库独立",
            where="disk",
            paths=tuple(path for db in instance_dbs for path in sqlite_family(db)),
            clear=clear_instances,
            children=lambda: _instance_children(config),
            clear_child=lambda key: _clear_instance_child(runtime, key),
        ))

    # ---- media ------------------------------------------------------------------------------------------------
    # The download proxy writes to `<repo>/downloads` (see `downloads.export_dir`),
    # not to `data/media-cache`. Measuring the latter is why this row showed 0 B.
    from .. import downloads
    from ..headless import REPO_ROOT

    media_root = downloads.export_dir(REPO_ROOT)

    def media_children() -> list[dict[str, Any]]:
        try:
            files = [path for path in media_root.rglob("*") if path.is_file()]
        except OSError:
            return []
        return [
            {
                "key": path.relative_to(media_root).as_posix(),
                "label": path.name,
                "detail": str(path.relative_to(media_root).parent).replace("\\", "/") or "downloads",
                "bytes": tree_bytes(path),
            }
            for path in files
        ]

    def clear_media_child(key: str) -> None:
        target = (media_root / key).resolve()
        try:
            target.relative_to(media_root.resolve())
        except ValueError:
            return
        _remove((target,))

    items.append(CacheItem(
        id="media",
        label="媒体文件缓存",
        detail="下载到本地的图片、语音与文件",
        where="disk",
        paths=(media_root,),
        children=media_children,
        clear_child=clear_media_child,
    ))

    # ---- memory -----------------------------------------------------------------------------------------------
    items.append(CacheItem(
        id="logs",
        label="日志缓冲区",
        detail="内存里保留的最近日志，不影响日志文件",
        where="memory",
        clear=logmod.clear_buffer,
    ))

    # ---- webui auth history -----------------------------------------------------------------------------------
    auth_path = config.path("webui", "auth.json")

    def clear_logins() -> None:
        store = getattr(runtime, "auth_store", None)
        if store is None:
            return
        store.logins.clear()
        store.save()

    if auth_path.exists():
        items.append(CacheItem(
            id="logins",
            label="WebUI 登录记录",
            detail="时间与来源 IP 的历史，不动密码本身",
            where="disk",
            paths=(auth_path,),
            clear=clear_logins,
        ))

    return items


def size_of(item: CacheItem) -> int:
    """Bytes this item occupies right now."""
    if item.id == "logs":
        from .. import log as logmod

        return logmod.buffer_bytes()
    if item.id == "logins":
        # The file also holds the password hash, which is not cache; count the records' share only.
        return 0 if not item.paths else _logins_bytes(item.paths[0])
    if not item.paths and item.children is not None:
        # Memory-backed stores have no file to measure; their account rows are the only size available.
        try:
            return sum(int(child.get("bytes") or 0) for child in item.children())
        except Exception:  # noqa: BLE001
            return 0
    return sum(tree_bytes(path) for path in item.paths)


def _logins_bytes(auth_path: Path) -> int:
    try:
        import json

        data = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    logins = data.get("logins") or []
    try:
        # Measure the encoded history on its own, without the password record next to it.
        return len(json.dumps(logins, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return 0


def measure(items: list[CacheItem]) -> list[dict[str, Any]]:
    """Rows for the page, largest first, with optional per-account/file children."""
    rows = []
    for item in items:
        parent_bytes = size_of(item)
        children: list[dict[str, Any]] = []
        if item.children is not None:
            try:
                children = list(item.children())
            except Exception:  # noqa: BLE001 - a child listing must not hide the parent row
                children = []
            for child in children:
                child.setdefault("id", f"{item.id}:{child.get('key', '')}")
                child.setdefault("clearable", True)
                child["human"] = human_size(int(child.get("bytes") or 0))
            # Child sizes are payload estimates, not SQLite file shares. Show the
            # difference explicitly instead of pretending the account rows add up
            # to the parent file: FTS shadow tables and WAL can dominate it.
            if item.id == "messages" and item.paths:
                accounted = sum(int(child.get("bytes") or 0) for child in children)
                overhead = max(0, parent_bytes - accounted)
                if overhead:
                    children.append({
                        "key": "__overhead__",
                        "id": f"{item.id}:__overhead__",
                        "label": "索引与空闲页",
                        "detail": "全文索引、页开销与 WAL，不属于单个账号",
                        "bytes": overhead,
                        "clearable": False,
                        "human": human_size(overhead),
                    })
            children.sort(key=lambda child: (int(child.get("bytes") or 0), child.get("label", "")),
                          reverse=True)
        row = {
            "id": item.id,
            "label": item.label,
            "detail": item.detail,
            "where": item.where,
            "where_label": "磁盘" if item.where == "disk" else "内存",
            "bytes": parent_bytes,
            "children": children,
        }
        row["human"] = human_size(row["bytes"])
        rows.append(row)
    rows.sort(key=lambda row: (row["bytes"], row["id"]), reverse=True)
    return rows


def _child_bytes(item: CacheItem, key: str) -> int:
    if item.children is None:
        return 0
    try:
        for child in item.children():
            if str(child.get("key")) == key:
                return int(child.get("bytes") or 0)
    except Exception:  # noqa: BLE001
        return 0
    return 0


def clear(items: list[CacheItem], item_id: str) -> dict[str, Any]:
    """Clear one cache, one of its children, or all of them.

    Freed space is always measured around the operation: a child is measured by the
    same row it displayed, the parent by the filesystem. This keeps the reported
    number honest even when a store cannot vacuum.
    """
    if ":" in item_id:
        parent_id, key = item_id.split(":", 1)
        parent = next((item for item in items if item.id == parent_id), None)
        if parent is None or parent.clear_child is None or key.startswith("__"):
            return {"ok": False, "error": f"没有名为 {item_id} 的缓存项"}
        before = _child_bytes(parent, key)
        try:
            parent.clear_child(key)
        except Exception as exc:  # noqa: BLE001 - report a per-child failure instead of "freed 0"
            return {"ok": False, "error": f"清理失败：{exc}"}
        after = _child_bytes(parent, key)
        freed = max(0, before - after)
        return {
            "ok": True,
            "freed": freed,
            "freed_human": human_size(freed),
            "cleared": [item_id],
        }

    targets = items if item_id == "all" else [item for item in items if item.id == item_id]
    if not targets:
        return {"ok": False, "error": f"没有名为 {item_id} 的缓存项"}

    before = {item.id: size_of(item) for item in targets}
    for item in targets:
        try:
            if item.clear is not None:
                item.clear()
            elif item.paths:
                _remove(item.paths)
        except Exception:  # noqa: BLE001 - one item failing must not abort the rest of "clear all"
            continue
    after = {item.id: size_of(item) for item in targets}

    freed = sum(max(0, before[key] - after[key]) for key in before)
    return {
        "ok": True,
        "freed": freed,
        "freed_human": human_size(freed),
        "cleared": [item.id for item in targets],
    }


def human_size(size: int) -> str:
    """1024-based, two significant units. Digits after the point are noise at KB scale."""
    value = float(max(0, int(size)))
    if value < 1024:
        return f"{value:.0f} B"
    for unit in ("KB", "MB", "GB"):
        value /= 1024.0
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "KB" else f"{value:.1f} {unit}"
    return f"{value:.1f} GB"
