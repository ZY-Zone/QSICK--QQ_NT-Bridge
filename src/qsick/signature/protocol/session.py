"""Versioned, minimal login-session persistence.

The document intentionally contains only what is needed to reconnect without
a password or the qskey:

* device identity (guid, device name), platform/version for sanity checks;
* account identity (uin, uid, optional nickname);
* the ticket material returned by WTLogin (A2/D2/D2 key, A1, TGTGT key,
  no-pic signature).

File mode is forced to 0600 on POSIX.  No qskey, password, or signing-server
response is ever written here.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .errors import SessionError

SESSION_SCHEMA_VERSION = 1
KNOWN_UINS_SCHEMA_VERSION = 1
KNOWN_UINS_FILENAME = "known_uins.json"

_CREDENTIAL_FIELDS = (
    "a2",
    "d2",
    "d2_key",
    "a1",
    "tgtgt_key",
    "no_pic_sig",
)


@dataclasses.dataclass(slots=True)
class SessionCredentials:
    a2: bytes = b""
    d2: bytes = b""
    d2_key: bytes = b""
    a1: bytes = b""
    tgtgt_key: bytes = b""
    no_pic_sig: bytes = b""

    def to_dict(self) -> dict[str, str]:
        return {name: getattr(self, name).hex() for name in _CREDENTIAL_FIELDS}

    @classmethod
    def from_dict(cls, raw: Any) -> "SessionCredentials":
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise SessionError("session credentials must be an object")
        values: dict[str, bytes] = {}
        for name in _CREDENTIAL_FIELDS:
            text = raw.get(name, "")
            if text is None:
                text = ""
            if not isinstance(text, str):
                raise SessionError(f"session credential {name!r} must be a hex string")
            try:
                values[name] = bytes.fromhex(text)
            except ValueError as error:
                raise SessionError(f"session credential {name!r} is not valid hex") from error
        return cls(**values)

    @property
    def has_online(self) -> bool:
        """True when the SSO tickets needed for online registration exist."""

        return bool(self.a2) and bool(self.d2) and len(self.d2_key) == 16

    @property
    def has_a1(self) -> bool:
        """True when an A1 ticket is available for PC easy-login refresh."""

        return bool(self.a1)

    def has_any(self) -> bool:
        return any(getattr(self, name) for name in _CREDENTIAL_FIELDS)

    def clear(self) -> None:
        for name in _CREDENTIAL_FIELDS:
            setattr(self, name, b"")


@dataclasses.dataclass(slots=True)
class SessionData:
    version: int = SESSION_SCHEMA_VERSION
    saved_at: int = 0
    platform: str = "linux"
    qq_version: str = ""
    qua: str = ""
    uin: int = 0
    uid: str = ""
    nickname: str | None = None
    guid: bytes = b""
    device_name: str = ""
    credentials: SessionCredentials = dataclasses.field(default_factory=SessionCredentials)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": SESSION_SCHEMA_VERSION,
            "saved_at": int(self.saved_at or time.time()),
            "platform": self.platform,
            "qq_version": self.qq_version,
            "qua": self.qua,
            "uin": int(self.uin),
            "uid": self.uid,
            "nickname": self.nickname,
            "guid": self.guid.hex(),
            "device_name": self.device_name,
            "credentials": self.credentials.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "SessionData":
        if not isinstance(raw, dict):
            raise SessionError("session file must contain a JSON object")
        version = raw.get("version")
        if version != SESSION_SCHEMA_VERSION:
            raise SessionError(
                f"unsupported session schema version {version!r} "
                f"(expected {SESSION_SCHEMA_VERSION})"
            )
        try:
            uin = int(raw.get("uin") or 0)
            saved_at = int(raw.get("saved_at") or 0)
        except (TypeError, ValueError) as error:
            raise SessionError("session uin/saved_at must be integers") from error
        if uin < 0:
            raise SessionError("session uin must not be negative")
        guid_text = raw.get("guid") or ""
        if not isinstance(guid_text, str):
            raise SessionError("session guid must be a hex string")
        try:
            guid = bytes.fromhex(guid_text)
        except ValueError as error:
            raise SessionError("session guid is not valid hex") from error
        nickname = raw.get("nickname")
        if nickname is not None and not isinstance(nickname, str):
            raise SessionError("session nickname must be a string or null")
        return cls(
            version=SESSION_SCHEMA_VERSION,
            saved_at=saved_at,
            platform=str(raw.get("platform") or "linux"),
            qq_version=str(raw.get("qq_version") or ""),
            qua=str(raw.get("qua") or ""),
            uin=uin,
            uid=str(raw.get("uid") or ""),
            nickname=nickname,
            guid=guid,
            device_name=str(raw.get("device_name") or ""),
            credentials=SessionCredentials.from_dict(raw.get("credentials")),
        )


class SessionStore:
    """Read/write/clear one session JSON file."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)

    def load(self) -> SessionData | None:
        path = self.path
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise SessionError(f"cannot read session file {path}: {error}") from error
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as error:
            raise SessionError(f"session file {path} is not valid JSON: {error}") from error
        data = SessionData.from_dict(raw)
        self._tighten_permissions(path)
        return data

    def save(self, data: SessionData) -> SessionData:
        data.version = SESSION_SCHEMA_VERSION
        data.saved_at = int(time.time())
        text = json.dumps(data.to_dict(), ensure_ascii=False, indent=2) + "\n"
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        tmp_name = ""
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
            )
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, path)
            tmp_name = ""
        except OSError as error:
            raise SessionError(f"cannot write session file {path}: {error}") from error
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        self._tighten_permissions(path)
        return data

    def clear(self) -> bool:
        try:
            self.path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SessionError(f"cannot remove session file {self.path}: {error}") from error

    def exists(self) -> bool:
        return self.path.exists()

    @staticmethod
    def _tighten_permissions(path: Path) -> None:
        # Best-effort repair when a previous version or a user copy was saved
        # with looser permissions.  Windows has no POSIX mode bits.
        if os.name != "posix":
            return
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


class KnownUinStore:
    """Persist UINs that have completed online registration.

    This history is deliberately separate from :class:`SessionStore`: the
    single-account session is cleared on logout or ticket rejection, while the
    server-facing "first register proxy online" decision is account-based and
    must survive those normal lifecycle events.  The file contains only decimal
    UIN strings and no tickets, qskey, or device identifiers.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> set[int]:
        with self._lock:
            path = self.path
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return set()
            except OSError as error:
                raise SessionError(f"cannot read known UIN file {path}: {error}") from error
            try:
                raw = json.loads(text)
            except json.JSONDecodeError as error:
                raise SessionError(
                    f"known UIN file {path} is not valid JSON: {error}"
                ) from error
            if not isinstance(raw, dict):
                raise SessionError("known UIN file must contain a JSON object")
            if raw.get("version") != KNOWN_UINS_SCHEMA_VERSION:
                raise SessionError(
                    f"unsupported known UIN schema version {raw.get('version')!r} "
                    f"(expected {KNOWN_UINS_SCHEMA_VERSION})"
                )
            entries = raw.get("uins")
            if not isinstance(entries, list):
                raise SessionError("known UINs must be a list")
            uins: set[int] = set()
            for entry in entries:
                if isinstance(entry, bool) or not isinstance(entry, (int, str)):
                    raise SessionError("known UIN entries must be decimal strings")
                text_entry = str(entry).strip()
                if not text_entry.isascii() or not text_entry.isdigit():
                    raise SessionError("known UIN entries must be decimal strings")
                uin = int(text_entry)
                if uin <= 0:
                    raise SessionError("known UIN entries must be positive")
                uins.add(uin)
            return uins

    def contains(self, uin: int) -> bool:
        value = int(uin)
        if value <= 0:
            return False
        return value in self.load()

    def remember(self, uin: int) -> bool:
        """Record *uin* after a successful online registration.

        Returns ``True`` when the history changed.  Writes use an atomic
        replace so a crash cannot leave a truncated account list.
        """

        value = int(uin)
        if value <= 0:
            raise SessionError("known UIN must be positive")
        with self._lock:
            known = self.load()
            if value in known:
                return False
            known.add(value)
            payload = {
                "version": KNOWN_UINS_SCHEMA_VERSION,
                "uins": [str(item) for item in sorted(known)],
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            path = self.path
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                os.chmod(path.parent, 0o700)
            except OSError:
                pass
            tmp_name = ""
            try:
                fd, tmp_name = tempfile.mkstemp(
                    prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
                )
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.chmod(tmp_name, 0o600)
                except OSError:
                    pass
                os.replace(tmp_name, path)
                tmp_name = ""
            except OSError as error:
                raise SessionError(
                    f"cannot write known UIN file {path}: {error}"
                ) from error
            finally:
                if tmp_name:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
            return True


__all__ = [
    "KNOWN_UINS_FILENAME",
    "KNOWN_UINS_SCHEMA_VERSION",
    "SESSION_SCHEMA_VERSION",
    "KnownUinStore",
    "SessionCredentials",
    "SessionData",
    "SessionStore",
]
