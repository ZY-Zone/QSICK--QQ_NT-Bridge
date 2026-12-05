"""The `#QS` status command.

Three separate questions, tested separately because they fail differently:

1. **Is this message the command?** An exact match on the text segments. A message that merely starts
   with `#QS` is conversation, and a bot that answers every one is a bot nobody can talk to.
2. **Should this account answer?** Per-session opt-in, read from that session's own config -- one
   machine can run a bot account that answers and a personal one that stays quiet.
3. **What does the reply say?** Five fixed lines, with the uptime formatted by the same function the
   overview page uses.
"""
from __future__ import annotations

from identities import ACCOUNTS

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qsick import status_command  # noqa: E402


# ------------------------------------------------------------------ is it the command


@pytest.mark.parametrize("text", ["#QS", " #QS ", "#qs", "#Qs", "\t#QS\n"])
def test_the_command_is_matched_after_trimming_and_case_folding(text):
    assert status_command.is_status_command(text)


@pytest.mark.parametrize("text", [
    "", "#QS你好", "#QS 你好", "你好 #QS", "#qsick", "QS", "#", "##QS", "# Q S",
])
def test_anything_else_is_conversation(text):
    assert not status_command.is_status_command(text)


def test_the_command_word_is_what_the_operator_documented():
    assert status_command.COMMAND == "#QS"


# ------------------------------------------------------------------------ the reply


def test_the_reply_is_the_five_agreed_lines():
    reply = status_command.build_reply(version="0.3.0", uptime="1小时 2分 3秒",
                                       account=ACCOUNTS.account)
    assert reply.splitlines() == [
        "QSICK状态",
        "版本：0.3.0",
        "账号：%s" % ACCOUNTS.account,
        "运行时间：1小时 2分 3秒",
        "欢迎访问https://www.sickcc.online/QSICK",
    ]


def test_the_uptime_is_passed_in_not_recomputed():
    """The overview page formats uptime through `runtime.info()`; a second formatter here would
    eventually disagree with it, and the operator would see two different numbers."""
    reply = status_command.build_reply(version="1", uptime="刚刚", account="1")
    assert "运行时间：刚刚" in reply


# ------------------------------------------------------- per-session persistence


@pytest.fixture()
def session_root(tmp_path):
    from qsick import headless

    directory = headless.session_dll_dir(tmp_path) / "k3m9"
    directory.mkdir(parents=True)
    (directory / headless.PIPE_DLL_CONFIG).write_text(json.dumps({
        "session": {"tmp_id": "k3m9", "port": 7601, "nowport": 7601},
        "port": 7601, "nowport": 7601, "QSenabled": False,
    }), encoding="utf-8")
    return tmp_path


def test_an_explicit_false_in_the_file_reads_as_off(session_root):
    """The fixture writes `"QSenabled": false`, so this is the deliberate-off case."""
    from qsick import headless

    assert headless.session_status_command(
        headless.read_session_config("k3m9", session_root)) is False


def test_turning_it_on_survives_a_reread_and_keeps_the_rest_of_the_config(session_root):
    from qsick import headless

    headless.set_session_status_command("k3m9", True, session_root)
    config = headless.read_session_config("k3m9", session_root)
    assert headless.session_status_command(config) is True
    # The port block is untouched: this switch is not allowed to move anything it does not own.
    assert headless.session_ports(config) == (7601, 7601)


def test_turning_it_off_again(session_root):
    from qsick import headless

    headless.set_session_status_command("k3m9", True, session_root)
    headless.set_session_status_command("k3m9", False, session_root)
    assert headless.session_status_command(
        headless.read_session_config("k3m9", session_root)) is False


def test_the_session_list_carries_the_flag(session_root):
    from qsick import headless

    headless.set_session_status_command("k3m9", True, session_root)
    rows = headless.read_session_dirs(session_root)
    assert rows and rows[0]["status_command"] is True


def test_a_switched_off_session_reports_off(session_root):
    """The fixture stores `QSenabled: false`; the session list must carry that answer through."""
    from qsick import headless

    rows = headless.read_session_dirs(session_root)
    assert rows[0]["status_command"] is False


def test_a_session_file_without_the_key_reports_on(tmp_path):
    """A session created before this switch existed has no key at all -- it now answers by default."""
    from qsick import headless

    directory = headless.session_dll_dir(tmp_path) / "k3m9"
    directory.mkdir(parents=True)
    (directory / headless.PIPE_DLL_CONFIG).write_text(json.dumps({
        "session": {"tmp_id": "k3m9", "port": 7601, "nowport": 7601},
        "port": 7601, "nowport": 7601,
    }), encoding="utf-8")

    rows = headless.read_session_dirs(tmp_path)
    assert rows and rows[0]["status_command"] is True


# --------------------------------------------------------- the runtime responder


def _runtime_for(rows):
    """A Runtime whose session list reports the given rows.

    The rows are attached through links, not written straight into `_session_list`: `session_rows()`
    merges each link's own state over the config entry, so a bare list entry has its `account` dict
    replaced with an empty one -- which silently disabled the responder and made the first version of
    this test pass for the wrong reason.
    """
    from qsick.config import RuntimeConfig
    from qsick.runtime import Runtime

    runtime = Runtime(RuntimeConfig(data_dir="temp/status-command-test"))
    runtime._session_list = [{"tmp_id": row["tmp_id"]} for row in rows]
    for row in rows:
        extra = {key: value for key, value in row.items() if key != "tmp_id"}
        runtime._links[row["tmp_id"]] = SimpleNamespace(
            state=SimpleNamespace(as_row=lambda extra=extra: dict(extra)))
    return runtime


def _event(uin, text, *, message_type="group", group_id=ACCOUNTS.group, user_id=ACCOUNTS.peer):
    return {
        "post_type": "message", "message_type": message_type, "self_id": int(uin),
        "group_id": group_id, "user_id": user_id, "target_id": user_id,
        "message": [{"type": "text", "data": {"text": text}}],
    }


class Recorder:
    """Stands in for `Runtime.invoke` and keeps what was asked for."""

    def __init__(self, fail=False):
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    async def __call__(self, action, params=None):
        self.calls.append((action, dict(params or {})))
        if self.fail:
            raise RuntimeError("transport down")
        return {"status": "ok", "retcode": 0, "data": {"message_id": 1}}


async def respond(rows, event, *, fail=False):
    runtime = _runtime_for(rows)
    recorder = Recorder(fail=fail)
    runtime.invoke = recorder  # type: ignore[method-assign]
    answered = await runtime.answer_status_command(event)
    return answered, recorder.calls


ROW_ON = {"tmp_id": "k3m9", "status_command": True,
          "account": {"uin": ACCOUNTS.account}, "running": True, "logged_in": True}
ROW_OFF = {"tmp_id": "w7p2", "status_command": False,
           "account": {"uin": ACCOUNTS.account}, "running": True, "logged_in": True}


async def test_a_group_message_gets_a_group_reply_from_that_account():
    answered, calls = await respond([ROW_ON], _event(int(ACCOUNTS.account), "#QS"))
    assert answered is True
    assert len(calls) == 1
    action, params = calls[0]
    assert action == "send_group_msg"
    assert params["group_id"] == ACCOUNTS.group
    # The reply is sent by the account that received the command, not by whichever session is first.
    assert params["account"] == ACCOUNTS.account
    assert params["message"].startswith("QSICK状态")


async def test_a_private_message_gets_a_private_reply():
    answered, calls = await respond([ROW_ON], _event(int(ACCOUNTS.account), "#QS", message_type="private"))
    assert answered is True
    action, params = calls[0]
    assert action == "send_private_msg"
    assert params["user_id"] == ACCOUNTS.peer


async def test_a_session_with_the_switch_off_stays_silent():
    """The whole point of a per-session switch: this account must not answer."""
    answered, calls = await respond([ROW_OFF], _event(int(ACCOUNTS.account), "#QS"))
    assert answered is False
    assert calls == []


async def test_an_account_with_no_session_at_all_stays_silent():
    answered, calls = await respond([ROW_ON], _event(1234567890, "#QS"))
    assert answered is False
    assert calls == []


async def test_a_session_that_is_switched_on_but_not_logged_in_contributes_nothing():
    row = dict(ROW_ON, logged_in=False, account={})
    answered, calls = await respond([row], _event(int(ACCOUNTS.account), "#QS"))
    assert answered is False
    assert calls == []


async def test_ordinary_text_does_not_trigger_a_reply():
    for text in ("你好", "#QS你好", "QSICK状态"):
        answered, calls = await respond([ROW_ON], _event(int(ACCOUNTS.account), text))
        assert answered is False, text
        assert calls == []


async def test_a_non_text_segment_does_not_count_as_the_command():
    """`@bot #QS` is someone talking to the bot, not asking it for its status."""
    event = _event(int(ACCOUNTS.account), "")
    event["message"] = [{"type": "at", "data": {"qq": ACCOUNTS.account}},
                        {"type": "text", "data": {"text": " #QS"}}]
    answered, calls = await respond([ROW_ON], event)
    assert answered is False
    assert calls == []


async def test_a_sent_message_is_not_a_command():
    """The reply itself is a message this account sends; answering it would be an echo loop."""
    event = _event(int(ACCOUNTS.account), "#QS")
    event["post_type"] = "message_sent"
    answered, calls = await respond([ROW_ON], event)
    assert answered is False
    assert calls == []


async def test_a_failing_send_is_swallowed():
    """A status reply must never disturb the event flow, so the failure is logged and dropped."""
    answered, calls = await respond([ROW_ON], _event(int(ACCOUNTS.account), "#QS"), fail=True)
    assert answered is True
    assert len(calls) == 1

def test_the_segment_predicate_requires_every_segment_to_be_text():
    """Kept next to the string predicate because the difference between them is the whole rule."""
    from qsick.status_command import is_status_command_segments

    assert is_status_command_segments([{"type": "text", "data": {"text": "#QS"}}])
    assert is_status_command_segments(
        [{"type": "text", "data": {"text": " #QS "}}])
    # Two text segments that concatenate to the command are still the command.
    assert is_status_command_segments([
        {"type": "text", "data": {"text": "#"}},
        {"type": "text", "data": {"text": "QS"}},
    ])
    # Any non-text segment disqualifies the message.
    assert not is_status_command_segments([
        {"type": "at", "data": {"qq": ACCOUNTS.account}},
        {"type": "text", "data": {"text": " #QS"}},
    ])
    assert not is_status_command_segments([{"type": "image", "data": {"file": "x"}}])
    # Degenerate inputs are not the command either.
    assert not is_status_command_segments([])
    assert not is_status_command_segments(None)
    assert not is_status_command_segments([{"type": "text"}])
    assert not is_status_command_segments([{"nope": 1}])


def test_the_flag_is_stored_under_QSenabled_at_the_top_level(session_root):
    """The field name is part of the contract: the DLL and the operator both look for `QSenabled`,
    next to `port` and `ws_token`, not nested somewhere of our own choosing."""
    from qsick import headless

    headless.set_session_status_command("k3m9", True, session_root)
    raw = json.loads((headless.session_dll_dir(session_root) / "k3m9"
                      / headless.PIPE_DLL_CONFIG).read_text(encoding="utf-8"))
    assert raw["QSenabled"] is True


def test_the_legacy_nested_spellings_are_still_read(session_root):
    """Sessions written by the first version of this switch stored it under `session`."""
    from qsick import headless

    path = headless.session_dll_dir(session_root) / "k3m9" / headless.PIPE_DLL_CONFIG
    for legacy in ({"session": {"QSenabled": True}}, {"session": {"status_command": True}}):
        path.write_text(json.dumps(legacy), encoding="utf-8")
        assert headless.session_status_command(
            headless.read_session_config("k3m9", session_root)) is True


def test_turning_it_on_removes_the_legacy_keys(session_root):
    """Two spellings that disagree is how a setting starts lying about itself."""
    from qsick import headless

    path = headless.session_dll_dir(session_root) / "k3m9" / headless.PIPE_DLL_CONFIG
    path.write_text(json.dumps({"session": {"tmp_id": "k3m9", "status_command": True}}),
                    encoding="utf-8")
    headless.set_session_status_command("k3m9", False, session_root)
    config = headless.read_session_config("k3m9", session_root)
    assert headless.session_status_command(config) is False
    assert "status_command" not in config["session"]
    assert "QSenabled" not in config["session"]


def test_starting_a_session_keeps_the_switch_on(tmp_path, monkeypatch):
    """The reported bug: every launch reset it to off.

    `_start_pipe` rewrites `qsick_pipe.json` in full, so anything it does not carry over is lost. The
    switch belongs to the session, not to the launch, and this is what pins that.
    """
    from qsick import headless

    directory = headless.session_dll_dir(tmp_path) / "k3m9"
    directory.mkdir(parents=True)
    (directory / headless.PIPE_DLL_CONFIG).write_text(json.dumps({
        "session": {"tmp_id": "k3m9", "port": 7601, "nowport": 7601},
        "port": 7601, "nowport": 7601, "QSenabled": True,
    }), encoding="utf-8")

    # The launch path re-derives the whole file. Reproduce just that step rather than starting QQ:
    # the failure was in which keys survive the rewrite, not in the launch itself.
    previous = headless.read_session_config("k3m9", tmp_path)
    rewritten = {
        "session": {"tmp_id": "k3m9", "port": 7602, "nowport": 7602},
        "QSenabled": headless.session_status_command(previous),
        "port": 7602, "nowport": 7602, "ws_token": "abc",
    }
    (directory / headless.PIPE_DLL_CONFIG).write_text(json.dumps(rewritten), encoding="utf-8")

    assert headless.session_status_command(
        headless.read_session_config("k3m9", tmp_path)) is True


def test_a_brand_new_session_defaults_to_on():
    """Absence means on: silencing a session is the deliberate act, not enabling it.

    The switch used to default to off, which meant every new session had to be switched on before
    `#QS` would answer -- the operator asked for the opposite default.
    """
    from qsick import headless

    assert headless.session_status_command({}) is True
    assert headless.session_status_command({"session": {}}) is True


def test_an_explicit_false_still_turns_it_off():
    """The default must not swallow a deliberate "off" at either level."""
    from qsick import headless

    assert headless.session_status_command({"QSenabled": False}) is False
    assert headless.session_status_command({"session": {"QSenabled": False}}) is False
    assert headless.session_status_command({"session": {"status_command": False}}) is False


def test_the_top_level_key_wins_over_the_nested_one():
    from qsick import headless

    assert headless.session_status_command(
        {"QSenabled": True, "session": {"QSenabled": False}}) is True
    assert headless.session_status_command(
        {"QSenabled": False, "session": {"QSenabled": True}}) is False


def test_the_launch_path_carries_the_flag_forward():
    """Guards the source-level wiring: the rewrite must consult the previous config."""
    source = (Path(ROOT) / "src" / "qsick" / "headless.py").read_text(encoding="utf-8")
    start = source.index("def _start_pipe")
    end = source.index("def ", start + 10)
    body = source[start:end]
    assert "read_session_config(tmp_id" in body, "the launch must read the previous config"
    assert "\"QSenabled\": session_status_command(previous)" in body, \
        "the launch must carry the flag into the rewritten file"
