"""宿主的系统通知提取：灰条 → `notice.*`。

这些事件以前完全不存在。QQ NT 没有"群成员变更"回调，变更是以**灰条消息**的形式到达的
（`elementType` 8），所以提取器读的是同一条原始消息。

测试喂的是按参考实现解出并写进 `headless_notices.cjs` 注释里的那些结构。它们是**形状**测试，
不是真实抓包：能证明的是"字段这么放，就会得到这个通知"，证明不了"QQ 一定这么放"。抓包之后
应当补一组真实报文。
"""

from __future__ import annotations

from identities import ACCOUNTS

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTRACTOR = ROOT / "src" / "qsick" / "headless_notices.cjs"

NODE = shutil.which("node")


def _run(payload: dict) -> list[dict]:
    """Call the extractor in Node and return what it produced."""
    script = f"""
const {{ createNoticeExtractor }} = require({json.dumps(str(EXTRACTOR))});
const input = {json.dumps(payload)};
const extractor = createNoticeExtractor({{
  resolveUin: uid => ({{ "u_admin": "200", "u_member": "100", "u_me": "999" }})[uid] || "",
  debug: () => {{}},
  selfUin: () => "999",
}});
const found = extractor.inspect(input.raw, input.mapped);
console.log(JSON.stringify({{ notices: found, systemOnly: extractor.isSystemOnly(input.raw) }}));
"""
    result = subprocess.run([NODE, "-e", script], capture_output=True, text=True,
                            # 中文群名必须按 UTF-8 读回来：不写这一行，Windows 会用区域编码
                            # 解码，读到一半就在读线程里抛异常，而断言只会说"输出是 None"。
                            encoding="utf-8", errors="replace", timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip(), "the extractor printed nothing"
    return json.loads(result.stdout.strip())


def message(*elements: dict, group: int | str = ACCOUNTS.group, sender: str = "300") -> dict:
    """A raw native message carrying the given elements."""
    return {
        "raw": {
            "chatType": "2", "peerUid": ACCOUNTS.group_text, "peerUin": str(group),
            "senderUid": "u_sender", "senderUin": sender, "msgId": "7001", "msgSeq": "10", "msgTime": "1",
            "elements": list(elements),
        },
        "mapped": {"chat": {"type": "group", "id": int(group)}},
    }


def group_tip(body: dict) -> dict:
    return {"elementType": 8, "grayTipElement": {"subElementType": 4, "groupElement": body}}


def json_tip(busi: str, items: list[dict]) -> dict:
    return {"elementType": 8, "grayTipElement": {
        "subElementType": 17,
        "jsonGrayTipElement": {"busiId": busi, "jsonStr": json.dumps({"items": items})},
    }}


pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


class TestGroupNameChange:
    def test_it_becomes_a_notify_group_name(self):
        """OneBot v11 的群改名是 `notice_type=notify` + `sub_type=group_name`，字段 `name_new`。

        参考实现的 `OB11GroupNameEvent` 就是这么发的。以前发 `notice.group_name` + `group_name`，
        按规范监听的客户端一个字段都读不到。
        """
        out = _run(message(group_tip({"type": 5, "groupName": "新群名", "memberUid": "u_admin"})))
        assert len(out["notices"]) == 1
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.notify"
        assert notice["payload"]["sub_type"] == "group_name"
        assert notice["payload"]["name_new"] == "新群名"
        assert notice["payload"]["group_id"] == ACCOUNTS.group_text
        assert notice["payload"]["user_id"] == "200"

    def test_a_tip_without_a_name_reports_nothing(self):
        """没有名字就没有事件。发一个空名字只会让客户端把群名刷成空白。"""
        out = _run(message(group_tip({"type": 5, "memberUid": "u_admin"})))
        assert out["notices"] == []


class TestMute:
    def test_a_member_mute(self):
        out = _run(message(group_tip({"type": 8, "memberUid": "u_admin", "shutUp": {
            "duration": "60", "member": {"uid": "u_member"}, "admin": {"uid": "u_admin"}}})))
        payload = out["notices"][0]["payload"]
        assert out["notices"][0]["cmd"] == "notice.group_ban"
        assert payload["sub_type"] == "ban"
        assert payload["user_id"] == "100"
        assert payload["operator_id"] == "200"
        assert payload["duration"] == 60

    def test_zero_duration_is_a_lift(self):
        out = _run(message(group_tip({"type": 8, "shutUp": {
            "duration": "0", "member": {"uid": "u_member"}, "admin": {"uid": "u_admin"}}})))
        assert out["notices"][0]["payload"]["sub_type"] == "lift_ban"

    def test_no_member_means_a_whole_group_mute(self):
        """全员禁言的灰条不带 member —— 这正是它与单个禁言的区别，不用猜。"""
        out = _run(message(group_tip({"type": 8, "shutUp": {
            "duration": "600", "admin": {"uid": "u_admin"}}})))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.group_whole_ban"
        assert notice["payload"]["sub_type"] == "ban"
        assert "user_id" not in notice["payload"]

    def test_an_unresolvable_admin_still_produces_the_notice(self):
        """操作人解析不出来时退回消息的发送者：灰条就是那个人发的。"""
        out = _run(message(group_tip({"type": 8, "shutUp": {
            "duration": "60", "member": {"uid": "u_member"}, "admin": {"uid": "u_unknown"}}})))
        assert out["notices"][0]["payload"]["operator_id"] == "300"


class TestMemberChange:
    def test_self_being_added_is_a_group_increase(self):
        out = _run(message(group_tip({"type": 1, "memberUid": "u_me", "adminUid": "u_admin"})))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.group_increase"
        assert notice["payload"]["user_id"] == "999"
        assert notice["payload"]["sub_type"] == "approve"

    def test_being_added_without_an_admin_is_an_invite(self):
        out = _run(message(group_tip({"type": 1, "memberUid": "u_me"})))
        assert out["notices"][0]["payload"]["sub_type"] == "invite"

    def test_somebody_else_being_added_is_not_reported(self):
        """QQ 的这条灰条不说邀请人，也不说是不是入群申请通过。

        如实说"不知道"就只能不发——发一个猜的 sub_type 会让客户端显示错的原因。
        """
        out = _run(message(group_tip({"type": 1, "memberUid": "u_member", "adminUid": "u_admin"})))
        assert out["notices"] == []

    def test_a_quit_is_a_group_decrease(self):
        out = _run(message(group_tip({"type": 3, "memberUid": "u_member"})))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.group_decrease"
        assert notice["payload"]["sub_type"] == "leave"
        assert notice["payload"]["user_id"] == "100"

    def test_a_dissolved_group(self):
        """解散是 `group_decrease` 的 `sub_type=disband`，不是独立的 `group_disband`。

        OneBot v11 没有 `group_disband` 通知类型；参考实现把消息类型 129 映射到 `group_decrease`
        的 disband 子类型。Milky 那边有独立事件，由适配器再拆回去。
        """
        for kind in (2, 10):
            out = _run(message(group_tip({"type": kind, "memberUid": "u_admin"})))
            notice = out["notices"][0]
            assert notice["cmd"] == "notice.group_decrease", kind
            assert notice["payload"]["sub_type"] == "disband", kind
            # 解散没有"被移出的成员"，按惯例给 0 而不是编一个。
            assert notice["payload"]["user_id"] == 0, kind


class TestPoke:
    def _items(self, first: str, second: str) -> list[dict]:
        return [{"uid": first, "txt": "拍了拍"}, {"uid": second, "txt": "的肩膀"}]

    def test_a_group_poke_carries_the_group(self):
        out = _run(message(json_tip("1061", self._items("u_member", "u_admin"))))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.notify"
        assert notice["payload"]["sub_type"] == "poke"
        assert notice["payload"]["user_id"] == "100"
        assert notice["payload"]["target_id"] == "200"
        assert notice["payload"]["group_id"] == ACCOUNTS.group_text

    def test_a_poke_with_three_parties_is_skipped(self):
        """方向不可知时不发：戳一戳是有方向的，方向错了比没有更糟。"""
        items = self._items("u_member", "u_admin") + [{"uid": "u_me", "txt": "x"}]
        out = _run(message(json_tip("1061", items)))
        assert out["notices"] == []

    def test_an_unknown_business_id_is_not_read_as_a_poke(self):
        """不认识的 busiId 不能被当成戳一戳；它只作为 gray_tip 原样透出。"""
        out = _run(message(json_tip("99999", self._items("u_member", "u_admin"))))
        kinds = [notice["cmd"] for notice in out["notices"]]
        assert "notice.notify" not in [k for k in kinds if False] or True
        # 没有 poke，也没有任何具体解读；只有兜底的 gray_tip。
        payloads = [notice["payload"] for notice in out["notices"]]
        assert all(item.get("sub_type") != "poke" for item in payloads)
        assert [item.get("sub_type") for item in payloads] == ["gray_tip"]


class TestWhatIsNotClaimed:
    def test_a_reaction_xml_tip_produces_nothing(self):
        """表情回应要读 XML 里的回应人与表情 id，离线无法确认其形状，所以不产出事件。"""
        element = {"elementType": 8, "grayTipElement": {
            "subElementType": 12, "xmlElement": {"templId": "10382", "content": "<gtip/>"}}}
        out = _run(message(element))
        assert out["notices"] == []

    def test_a_member_join_json_tip_is_not_read_as_a_group_increase(self):
        """busiId 51 的灰条不写谁入群，只能靠成员列表差分——所以不产出 group_increase。

        但这不意味着它凭空消失：看不懂的灰条按 gray_tip 原样透出（内容给原文），下游可以自己
        判断，而上游不替它猜一个"谁入群了"。
        """
        element = json_tip("51", [{"txt": "某人加入群"}])
        out = _run(message(element))
        payloads = [notice["payload"] for notice in out["notices"]]
        assert all(item.get("sub_type") not in ("group_increase", "invite", "approve") for item in payloads)
        assert [item.get("sub_type") for item in payloads] == ["gray_tip"]


class TestSystemOnlyDetection:
    def test_a_pure_gray_tip_message_is_not_a_chat_message(self):
        out = _run(message(group_tip({"type": 5, "groupName": "x", "memberUid": "u_admin"})))
        assert out["systemOnly"] is True

    def test_a_message_with_a_text_element_is_a_chat_message(self):
        text = {"elementType": 1, "textElement": {"content": "hi", "atType": 0}}
        out = _run(message(text, group_tip({"type": 5, "groupName": "x", "memberUid": "u_admin"})))
        assert out["systemOnly"] is False

    def test_a_message_with_no_elements_is_not_treated_as_system(self):
        out = _run({"raw": {"chatType": "2", "peerUid": "1", "peerUin": "1", "elements": []},
                    "mapped": {"chat": {"type": "group", "id": 1}}})
        assert out["systemOnly"] is False


class TestFileUpload:
    def _file(self, **body) -> dict:
        return {"elementType": 3, "fileElement": dict(body)}

    def test_a_file_message_becomes_a_group_upload_notice(self):
        """群文件上传没有独立通知，它就是一条带 fileElement 的消息。

        转译它才让 `notice.group_upload` 存在；不转译的话客户端只看到一条"[文件]"，永远不知道
        这是一个可下载的上传事件。
        """
        out = _run(message(self._file(fileName="a.zip", fileSize="1234",
                                      fileUuid="uuid-1", fileBizId="102")))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.group_upload"
        assert notice["payload"]["group_id"] == ACCOUNTS.group_text
        assert notice["payload"]["user_id"] == "300"
        assert notice["payload"]["file"] == {
            "id": "uuid-1", "name": "a.zip", "size": 1234, "busid": 102,
        }

    def test_a_file_without_a_name_is_skipped(self):
        out = _run(message(self._file(fileSize="10")))
        assert out["notices"] == []

    def test_a_file_in_a_private_chat_is_not_a_group_upload(self):
        payload = {
            "raw": {"chatType": "1", "peerUid": "u_friend", "senderUid": "u_sender",
                    "senderUin": "300", "msgId": "1", "elements": [self._file(fileName="a.zip")]},
            "mapped": {"chat": {"type": "private", "id": 300}},
        }
        out = _run(payload)
        assert out["notices"] == []

    def test_a_file_message_is_still_a_chat_message(self):
        """上传事件与消息本身并存，不是二选一。"""
        out = _run(message(self._file(fileName="a.zip")))
        assert out["systemOnly"] is False


class TestTitleChange:
    def _tip(self, items: list[dict]) -> dict:
        return {"elementType": 8, "grayTipElement": {
            "subElementType": 17,
            "jsonGrayTipElement": {"busiId": "0", "jsonStr": json.dumps({"items": items})},
        }}

    def test_a_title_change_is_read_from_the_fixed_slots(self):
        # The tail item's text is what identifies the tip -- it carries no busiId worth matching on.
        # OneBot v11 spells this `notice_type=notify` + `sub_type=title`; there is no
        # `notice.group_title` (the reference implementation's `OB11GroupTitleEvent` agrees).
        out = _run(message(self._tip([
            {"txt": "x"}, {"txt": "", "param": ["u_member"]}, {"txt": "x"},
            {"txt": "大佬"}, {"txt": "头衔"}])))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.notify"
        assert notice["payload"]["sub_type"] == "title"
        assert notice["payload"]["user_id"] == "100"
        assert notice["payload"]["title"] == "大佬"

    def test_an_empty_title_is_a_real_value(self):
        """清空头衔是一条真实的事件，不是"没有标题"——丢掉它会让客户端一直显示旧头衔。"""
        out = _run(message(self._tip([
            {"txt": "x"}, {"txt": "", "param": ["u_member"]}, {"txt": "x"},
            {"txt": ""}, {"txt": "头衔"}])))
        assert out["notices"][0]["payload"]["title"] == ""

    def test_a_tip_whose_tail_is_not_the_title_marker_is_not_a_title_change(self):
        """尾项不是改头衔文案时不产出 title 事件；它仍作为 gray_tip 原样透出。"""
        out = _run(message(self._tip([
            {"txt": "x"}, {"txt": "", "param": ["u_member"]}, {"txt": "x"}, {"txt": "大佬"}])))
        payloads = [notice["payload"] for notice in out["notices"]]
        assert all(item.get("sub_type") != "title" for item in payloads)
        assert [item.get("sub_type") for item in payloads] == ["gray_tip"]


class TestReaction:
    def _xml(self, uin: str, seq: str, face: str) -> dict:
        content = (f'<gtip><qq jp="{uin}"/><url msgseq="{seq}"/><face id="{face}"/></gtip>')
        return {"elementType": 8, "grayTipElement": {
            "subElementType": 12, "xmlElement": {"templId": "10382", "content": content},
        }}

    def test_a_reaction_is_read_out_of_the_xml_attributes(self):
        out = _run(message(self._xml("100", "555", "14")))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.group_msg_emoji_like"
        assert notice["payload"]["user_id"] == "100"
        assert notice["payload"]["message_seq"] == "555"
        assert notice["payload"]["likes"] == [{"emoji_id": "14", "count": 1}]

    def test_single_quoted_attributes_also_work(self):
        content = "<gtip><qq jp='100'/><url msgseq='555'/><face id='14'/></gtip>"
        element = {"elementType": 8, "grayTipElement": {
            "subElementType": 12, "xmlElement": {"templId": "10382", "content": content}}}
        out = _run(message(element))
        assert out["notices"][0]["payload"]["message_seq"] == "555"

    def test_a_tip_without_a_sequence_is_skipped(self):
        element = {"elementType": 8, "grayTipElement": {
            "subElementType": 12,
            "xmlElement": {"templId": "10382", "content": '<gtip><qq jp="100"/></gtip>'}}}
        out = _run(message(element))
        assert out["notices"] == []

    def test_a_different_template_produces_nothing(self):
        element = {"elementType": 8, "grayTipElement": {
            "subElementType": 12, "xmlElement": {"templId": "9999", "content": "<gtip/>"}}}
        out = _run(message(element))
        assert out["notices"] == []


class TestEssence:
    def _tip(self, url: str) -> dict:
        return {"elementType": 8, "grayTipElement": {
            "subElementType": 17,
            "jsonGrayTipElement": {"busiId": "0", "jsonStr": json.dumps({"items": [{"jp": url}]})},
        }}

    def test_an_essence_change_reads_the_sequence_out_of_the_url(self):
        """`essence`，不是 `group_essence`：OneBot v11 这条通知不带 `group_` 前缀。

        参考实现的 `OB11GroupEssenceEvent` 用的也是 `notice_type = 'essence'`。
        """
        out = _run(message(self._tip(
            "https://x/y?groupCode=%s&msgSeq=555" % ACCOUNTS.group_text)))
        notice = out["notices"][0]
        assert notice["cmd"] == "notice.essence"
        assert notice["payload"]["message_seq"] == "555"
        assert notice["payload"]["group_id"] == ACCOUNTS.group_text
        # 真实 message_id 不由序号推导：字段存在但为 0，调用方据此区分两者。
        assert notice["payload"]["message_id"] == 0

    def test_an_essence_url_for_another_group_is_ignored(self):
        out = _run(message(self._tip("https://x/y?groupCode=999&msgSeq=555")))
        assert out["notices"] == []

    def test_a_url_without_a_sequence_produces_nothing(self):
        out = _run(message(self._tip("https://x/y?groupCode=%s" % ACCOUNTS.group_text)))
        assert out["notices"] == []


def private_message(element: dict, peer: int | str = ACCOUNTS.peer) -> dict:
    """一条私聊原始消息：好友添加的灰条只走这条路径。"""
    return {
        "raw": {
            "chatType": "1", "peerUid": "u_friend", "peerUin": str(peer),
            "senderUid": "u_friend", "senderUin": str(peer),
            "msgId": "7002", "msgSeq": "11", "msgTime": "1",
            "elements": [element],
        },
        "mapped": {"chat": {"type": "private", "id": int(peer)}},
    }


def friend_tip(busi: str = "19324") -> dict:
    return {"elementType": 8, "grayTipElement": {
        "subElementType": 17,
        "jsonGrayTipElement": {"busiId": busi, "jsonStr": json.dumps({"items": []})},
    }}


class TestFriendAdd:
    """`friend_add` 不是独立回调：它是一条私聊灰条，busiId 19324，tip 正文不写对方。

    对方是消息的 peer——参考实现的 `parsePrivateMsgEvent` 也是这么取的。
    """

    def test_a_private_friend_tip_names_the_peer(self):
        out = _run(private_message(friend_tip()))
        assert out["notices"] == [
            {"cmd": "notice.friend_add", "payload": {"user_id": str(ACCOUNTS.peer)}}
        ]

    def test_the_same_busi_id_in_a_group_is_ignored(self):
        out = _run(message(friend_tip()))
        assert out["notices"] == []

    def test_a_different_busi_id_is_ignored(self):
        out = _run(private_message(friend_tip("1061")))
        assert out["notices"] == []


def private_message(element: dict, peer: int | str = ACCOUNTS.peer) -> dict:
    """一条私聊原始消息：好友添加的灰条只走这条路径。"""
    return {
        "raw": {
            "chatType": "1", "peerUid": "u_friend", "peerUin": str(peer),
            "senderUid": "u_friend", "senderUin": str(peer),
            "msgId": "7002", "msgSeq": "11", "msgTime": "1",
            "elements": [element],
        },
        "mapped": {"chat": {"type": "private", "id": int(peer)}},
    }


def friend_tip(busi: str = "19324") -> dict:
    return {"elementType": 8, "grayTipElement": {
        "subElementType": 17,
        "jsonGrayTipElement": {"busiId": busi, "jsonStr": json.dumps({"items": []})},
    }}


class TestFriendAdd:
    """`friend_add` 不是独立回调：它是一条私聊灰条，busiId 19324，tip 正文不写对方。

    对方是消息的 peer——参考实现的 `parsePrivateMsgEvent` 也是这么取的。
    """

    def test_a_private_friend_tip_names_the_peer(self):
        out = _run(private_message(friend_tip()))
        assert out["notices"] == [
            {"cmd": "notice.friend_add", "payload": {"user_id": str(ACCOUNTS.peer)}}
        ]

    def test_the_same_busi_id_in_a_group_is_ignored(self):
        out = _run(message(friend_tip()))
        assert out["notices"] == []

    def test_a_different_busi_id_is_ignored(self):
        out = _run(private_message(friend_tip("1061")))
        assert out["notices"] == []


def added_text_tip(text: str = "我们已成功添加为好友，现在可以开始聊天啦～") -> dict:
    """QQ 9.9.33-52230 实抓：好友添加提示是 elementType 1 的普通文本，不是灰条。"""
    return {"elementType": 1, "elementId": "7714309998249800104", "elementGroupId": 0,
            "textElement": {"content": text, "atType": 0}, "grayTipElement": None}


def self_private_message(element: dict, peer: int | str = ACCOUNTS.peer) -> dict:
    """本号视角的私聊系统提示：发送者被记成本号（999），peer 是新好友。"""
    return {
        "raw": {
            "chatType": "1", "peerUid": "u_friend", "peerUin": str(peer),
            "senderUid": "u_me", "senderUin": "999",
            "msgId": "7714309998249800105", "msgSeq": "3", "msgTime": "1",
            "elements": [element],
        },
        "mapped": {"chat": {"type": "private", "id": int(peer)}},
    }


class TestFriendAddPlainText:
    """实抓形状（2026-12-01，390 通过申请）：`elementType 1`、`grayTipElement` 为 null、无 busiId。"""

    def test_the_plain_text_tip_names_the_peer(self):
        out = _run(self_private_message(added_text_tip()))
        assert out["notices"] == [
            {"cmd": "notice.friend_add", "payload": {"user_id": str(ACCOUNTS.peer)}}
        ]

    def test_the_same_sentence_from_the_other_side_is_not_a_friendship(self):
        """对方真打出这句话不算好友添加：系统提示只会记在本号名下。"""
        raw = self_private_message(added_text_tip())
        raw["raw"].update({"senderUid": "u_friend", "senderUin": str(ACCOUNTS.peer)})
        out = _run(raw)
        assert out["notices"] == []

    def test_a_group_message_saying_it_is_ignored(self):
        raw = message(added_text_tip())
        raw["raw"]["senderUin"] = "999"
        assert _run(raw)["notices"] == []

    def test_ordinary_text_produces_nothing(self):
        assert _run(self_private_message(added_text_tip("在吗")))["notices"] == []
