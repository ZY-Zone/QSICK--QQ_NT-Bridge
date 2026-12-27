"""Offline tests for the signature service.methods capability survey."""

from __future__ import annotations

from pathlib import Path

import pytest

from qsick.signature.protocol.capabilities import (
    SIGNATURE_METHODS,
    SIGNATURE_SERVICE_NAME,
    service_methods,
)
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.errors import MessageSendError


def test_survey_lists_signature_methods_and_filters() -> None:
    result = service_methods({"service": "*", "contains": "group"})
    assert result["service"] == "*"
    assert result["filtered"] is True
    assert result["total"] == len(SIGNATURE_METHODS)
    services = result["services"]
    assert services[SIGNATURE_SERVICE_NAME]["total"] == len(SIGNATURE_METHODS)
    methods = services[SIGNATURE_SERVICE_NAME]["methods"]
    assert methods == [method for method in SIGNATURE_METHODS if "group" in method]
    assert result["matched"] == len(methods)


def test_named_signature_service_lists_methods() -> None:
    result = service_methods({"service": SIGNATURE_SERVICE_NAME})
    assert result["service"] == SIGNATURE_SERVICE_NAME
    assert result["methods"] == list(SIGNATURE_METHODS)
    assert result["matched"] == len(SIGNATURE_METHODS)


def test_unknown_native_service_is_not_impersonated() -> None:
    with pytest.raises(MessageSendError, match="no native service"):
        service_methods({"service": "Msg"})


def test_group_file_action_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    for op in (
        "delete_group_file",
        "delete_group_file_folder",
        "delete_group_folder",
        "friend.like",
        "get_group_file_count",
        "get_group_files",
        "get_group_file_system_info",
        "get_group_admin_settings",
        "group.file.list",
        "group.file.delete.oidb",
        "group.file.count",
        "group.file.move.oidb",
        "group.file.rename.oidb",
        "group.file.trans",
        "group.files.root",
        "group.files.folder",
        "group.folder.create",
        "group.folder.delete",
        "group.folder.rename",
        "group.files.create_folder",
        "group.shut_list",
        "move_group_file",
        "rename_group_file",
        "rename_group_file_folder",
        "send_like",
        "input.status",
        "set_group_add_option",
        "set_group_member_invite_policy",
        "set_group_member_permissions",
        "set_group_new_member_history_visibility",
        "set_group_kick_members",
        "set_group_robot_add_option",
        "set_group_search",
        "set_qq_profile",
        "set_self_longnick",
        "trans_group_file",
        "transfer_group_file",
    ):
        assert op in methods


def test_group_essence_action_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    for op in (
        "set_essence_msg",
        "delete_essence_msg",
        "group.essence.set",
        "group.essence.remove",
    ):
        assert op in methods


def test_group_sign_and_unidirectional_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    for op in ("set_group_sign", "friend.unidirectional", "get_profile_like"):
        assert op in methods


def test_reaction_status_and_friend_ark_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    for op in (
        "message.reactions",
        "user.status",
        "nc_get_user_status",
        "friend.share_ark",
    ):
        assert op in methods


def test_flash_delete_and_rename_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    for op in ("flash.delete", "flash.rename"):
        assert op in methods


def test_forward_single_message_op_is_advertised() -> None:
    assert "forward_group_single_msg" in set(SIGNATURE_METHODS)
    assert "forward_friend_single_msg" in set(SIGNATURE_METHODS)


def test_ocr_image_op_is_advertised() -> None:
    assert "ocr_image" in set(SIGNATURE_METHODS)


def test_custom_face_modify_op_is_advertised() -> None:
    assert "modify_custom_face" in set(SIGNATURE_METHODS)


def test_group_notice_web_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    assert "_upload_group_notice_image" in methods
    assert "_del_group_notice" in methods


def test_peer_pin_ops_are_advertised() -> None:
    methods = set(SIGNATURE_METHODS)
    assert "peer.pin" in methods
    assert "peer.pins" in methods


def test_custom_face_fetch_op_is_advertised() -> None:
    assert "fetch_custom_face" in set(SIGNATURE_METHODS)
    assert "fetch_custom_face_detail" in set(SIGNATURE_METHODS)


def test_ptt_text_op_is_advertised() -> None:
    assert "fetch_ptt_text" in set(SIGNATURE_METHODS)


async def test_engine_exposes_service_methods_without_a_client(tmp_path: Path) -> None:
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    result = await engine.send("service.methods", {"service": "*"})
    assert SIGNATURE_SERVICE_NAME in result["services"]
    assert "service.methods" in result["services"][SIGNATURE_SERVICE_NAME]["methods"]
