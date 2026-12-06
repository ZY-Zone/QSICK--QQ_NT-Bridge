"""The platform is one synchronous global fact, including the QQNT branch."""
from __future__ import annotations

import json

import pytest

import qsick
from qsick import runtime_env, runtime_fetch


def test_package_platform_matches_host():
    assert qsick.PLATFORM == runtime_env.detect()
    assert runtime_env.PLATFORM == runtime_env.detect()


def test_linux_client_root_requires_qq_and_wrapper(tmp_path, monkeypatch):
    monkeypatch.setenv(runtime_fetch.LINUX_CLIENT_ENV, str(tmp_path))
    assert runtime_fetch.linux_client_root() is None
    (tmp_path / "qq").write_text("", encoding="utf-8")
    app = tmp_path / "resources" / "app"
    app.mkdir(parents=True)
    (app / "wrapper.node").write_text("", encoding="utf-8")
    assert runtime_fetch.linux_client_root() == tmp_path


def test_linux_download_is_the_pinned_deb_through_v4():
    assert runtime_fetch.LINUX_DEB_NAME == "linuxqq_3.2.34-53644_amd64_repacked.deb"
    assert runtime_fetch.LINUX_DEB_URL.endswith(runtime_fetch.LINUX_DEB_NAME)
    assert runtime_fetch.LINUX_DEB_URL.startswith(
        "https://github.com/SICKCC754/LinuxQQnt/releases/download/M1/")
    assert runtime_fetch.LINUX_PROXY == "v4"
    assert len(runtime_fetch.LINUX_DEB_SHA256) == 64


def test_linux_ensure_runtime_never_uses_windows_downloader(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_fetch, "IS_LINUX", True)
    monkeypatch.setattr(runtime_fetch, "linux_client_root", lambda runtime=None: None)
    monkeypatch.setattr(runtime_fetch, "_enabled", lambda config=None: True)
    monkeypatch.setattr(runtime_fetch, "_fetch_from_github",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("windows github path")))
    monkeypatch.setattr(runtime_fetch, "_fetch_from_server",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("windows server path")))
    monkeypatch.setattr(runtime_fetch, "_download_linux_runtime",
                        lambda runtime: (_ for _ in ()).throw(runtime_fetch.RuntimeDownloadError("offline")))
    with pytest.raises(runtime_fetch.RuntimeDownloadError) as caught:
        runtime_fetch.ensure_runtime(tmp_path / "runtime")
    message = str(caught.value)
    assert "Linux QQNT" in message
    assert "offline" in message


def test_linux_runtime_ready_delegates_to_prepared_root(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_fetch, "IS_LINUX", True)
    monkeypatch.setattr(runtime_fetch, "linux_client_root", lambda runtime=None: tmp_path)
    assert runtime_fetch.runtime_ready(tmp_path / "runtime") is True
