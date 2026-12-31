"""Host O3 device-info collection/report contract."""

from __future__ import annotations

import sys

import pytest

from qsick.signature.protocol.device_info import (
    DEVICE_INFO_FIELD_COUNT,
    collect_o3_device_info,
    host_platform,
    report_o3_device_info,
)

TEST_MACHINE_ID = b"0123456789abcdef0123456789abcdef"


def test_report_contains_only_o3_entries_and_host_platform() -> None:
    report = report_o3_device_info(TEST_MACHINE_ID)
    assert set(report) == {"platform", "entries"}
    assert report["platform"] == host_platform()
    if sys.platform.startswith("linux"):
        assert len(report["entries"]) == DEVICE_INFO_FIELD_COUNT
        assert all(set(entry) == {"id", "value_hex"} for entry in report["entries"])
        assert "device_name" not in report
        assert "dev_type" not in report
        assert "os_ver" not in report
        assert "vendor_os" not in report
    else:
        assert report["platform"] != "linux"
        assert report["entries"] == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux host collector")
def test_linux_collector_has_55_complete_o3_entries() -> None:
    entries = collect_o3_device_info(TEST_MACHINE_ID)
    assert len(entries) == DEVICE_INFO_FIELD_COUNT
    assert entries[0] == b"5"
    assert entries[1] == b"-1"
    assert entries[17] == b"-1"
    assert entries[18] == b"-1"
    assert entries[16] == TEST_MACHINE_ID
    assert all(entries)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux host collector")
def test_linux_collector_report_uses_hex_values() -> None:
    entries = collect_o3_device_info(TEST_MACHINE_ID)
    report = report_o3_device_info(TEST_MACHINE_ID)
    assert report["platform"] == "linux"
    assert [int(entry["id"]) for entry in report["entries"]] == list(range(55))
    assert [bytes.fromhex(entry["value_hex"]) for entry in report["entries"]] == entries
