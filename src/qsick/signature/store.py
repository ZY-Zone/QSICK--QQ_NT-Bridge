"""Persistence for the single signature instance.

The store is intentionally a tiny JSON document with an atomic replace.  A
signature instance is a singleton, so there is no directory of instances to
enumerate and no migration from the old pipe-session layout.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..config import ConfigError, RuntimeConfig
from .config import SignatureConfig

_INSTANCE_FILE = "instance.json"
_SESSION_FILE = "session.json"
_KNOWN_UINS_FILE = "known_uins.json"


class SignatureStore:
    def __init__(self, config: RuntimeConfig) -> None:
        self._config = config

    def root(self) -> Path:
        root = self._config.path("signature")
        root.mkdir(parents=True, exist_ok=True)
        return root

    @property
    def instance_path(self) -> Path:
        return self.root() / _INSTANCE_FILE

    @property
    def session_path(self) -> Path:
        return self.root() / _SESSION_FILE

    @property
    def known_uins_path(self) -> Path:
        """Accounts that already completed an online registration."""

        return self.root() / _KNOWN_UINS_FILE

    def load(self) -> SignatureConfig | None:
        path = self.instance_path
        try:
            with path.open("r", encoding="utf-8") as handle:
                raw: Any = json.load(handle)
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"read signature instance {path}: {exc}") from exc
        return SignatureConfig.from_dict(raw)

    def save(self, config: SignatureConfig) -> SignatureConfig:
        normalized = config.normalized()
        path = self.instance_path
        payload = json.dumps(normalized.to_dict(), ensure_ascii=False, indent=2) + "\n"
        self._atomic_write(path, payload)
        return normalized

    def delete(self) -> bool:
        removed = False
        for path in (
            self.instance_path,
            self.session_path,
            self.known_uins_path,
        ):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
        return removed

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
