"""Linux process-control branches that must not use Windows-only tools."""
from __future__ import annotations

from types import SimpleNamespace

from qsick import headless


def test_pids_on_port_uses_ss_on_linux(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[0] == "ss":
            return SimpleNamespace(returncode=0,
                                   stdout='LISTEN 0 128 127.0.0.1:7540 0.0.0.0:* users:(("qq",pid=123,fd=12))\n')
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(headless, "IS_WINDOWS", False)
    monkeypatch.setattr(headless.subprocess, "run", fake_run)
    assert headless.pids_on_port(7540) == [123]
    assert calls and calls[0][0] == "ss"


def test_kill_pid_kills_the_linux_process_group(monkeypatch):
    killed = []
    monkeypatch.setattr(headless, "IS_WINDOWS", False)
    monkeypatch.setattr(headless, "os", SimpleNamespace(
        getpgid=lambda pid: pid,
        killpg=lambda pgid, sig: killed.append(("group", pgid, sig)),
        kill=lambda pid, sig: killed.append(("pid", pid, sig)),
    ))
    headless.kill_pid(4242)
    assert killed == [("group", 4242, headless.signal.SIGTERM)]


def test_kill_pid_does_not_kill_an_unrelated_process_group(monkeypatch):
    killed = []
    monkeypatch.setattr(headless, "IS_WINDOWS", False)
    monkeypatch.setattr(headless, "os", SimpleNamespace(
        getpgid=lambda pid: 1,
        killpg=lambda pgid, sig: killed.append(("group", pgid, sig)),
        kill=lambda pid, sig: killed.append(("pid", pid, sig)),
    ))
    headless.kill_pid(4242)
    assert killed == [("pid", 4242, headless.signal.SIGTERM)]
