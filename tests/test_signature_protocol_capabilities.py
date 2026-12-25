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


async def test_engine_exposes_service_methods_without_a_client(tmp_path: Path) -> None:
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    result = await engine.send("service.methods", {"service": "*"})
    assert SIGNATURE_SERVICE_NAME in result["services"]
    assert "service.methods" in result["services"][SIGNATURE_SERVICE_NAME]["methods"]
