"""Host-side collector for the 55 O3-only device-info entries.

This mirrors QSICK-sign's Linux pure collector.  It intentionally excludes
the protocol-provided device name and the B48-covered device fields
(``devType``/``osVer``/``vendorOs``): only the O3-only entries are collected.
On hosts other than Linux no entries are invented; callers report the host
platform and let QSICK-sign select a bound fallback profile when appropriate.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEVICE_INFO_FIELD_COUNT = 55
_FGETS_SIZE = 128
_ENTRY0_FIXED_VALUE = b"5"
_SENTINEL = b"-1"
_NETWORK_MAC_ENTRY_IDS = (2, 19, 20, 21, 22, 23)

_MOD_ALIAS_SUFFIX = b"mod_alias_20221118"
_SYSTEM_VERSION_SUFFIX = b"system_version_20221118"
_CPU_INFO_SUFFIX = b"cpu_info_20221110"
_DEVICES_SUFFIX = b"devices_20221110"
_PAGETYPEINFO_SUFFIX = b"pagetypeinfo_20221110"
_BASHRC_SUFFIX = b"bashrc_info_20240605"
_HOSTS_SUFFIX = b"hosts_info_20240605"
_PROFILE_SUFFIX = b"profile_info_20240605"
_LD_SO_CACHE_SUFFIX = b"ld.so.cache_info_20240606"
_IFCFG_SUFFIX = b"ifcfg_info_20240606"
_ENV_SINGLE_SUFFIX = b"env_single_20240606"
_ENV_ALL_SUFFIX = b"env_all_20240606"
_ASCII_TRIM = b" \t\n\r\x0b\x0c"


def _trim_ascii(value: bytes) -> bytes:
    return value.strip(_ASCII_TRIM)


def _wrapper_file_chunks(raw: bytes) -> bytes:
    output = bytearray()
    offset = 0
    max_chunk = _FGETS_SIZE - 1
    while offset < len(raw):
        end = min(offset + max_chunk, len(raw))
        newline = raw.find(b"\n", offset, end)
        if newline != -1:
            end = newline + 1
        chunk = raw[offset:end]
        nul = chunk.find(b"\x00")
        if nul != -1:
            chunk = chunk[:nul]
        output.extend(chunk)
        offset = end
    return bytes(output)


def _file_info(path: str | os.PathLike[str]) -> bytes:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return b""
    return _trim_ascii(_wrapper_file_chunks(raw))


def _file_text(path: str) -> bytes:
    value = _file_info(path)
    return value if value else _SENTINEL


def _file_text_not_none(path: str) -> bytes:
    value = _file_info(path)
    if not value or value == b"none":
        return _SENTINEL
    return value


def _md5_hex(data: bytes) -> bytes:
    return hashlib.md5(data).hexdigest().encode("ascii")


def _hash_file(path: str, suffix: bytes) -> bytes:
    return _md5_hex(_file_info(path) + suffix)


def _directory_names(path: str) -> list[bytes] | None:
    try:
        with os.scandir(path) as entries:
            return [os.fsencode(entry.name) for entry in entries]
    except OSError:
        return None


def _network_address(path: str) -> bytes:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raw = b""
    chunks = _wrapper_file_chunks(raw)
    trim_set = b"\n\r\t "
    non_trimmed = [index for index, byte in enumerate(chunks) if byte not in trim_set]
    if not non_trimmed:
        return chunks
    return chunks[non_trimmed[0] : non_trimmed[-1] + 1]


def _network_mac_addresses() -> list[bytes]:
    try:
        with os.scandir("/sys/class/net") as entries:
            raw = [_network_address(os.path.join(entry.path, "address")) for entry in entries]
    except OSError:
        return []
    accepted = [value for value in raw if b"00:00:00" not in value]
    return sorted(set(accepted))


def _root_filesystem_uuid() -> bytes | None:
    try:
        root_device = os.stat("/").st_dev
        with os.scandir("/dev/disk/by-uuid") as entries:
            for entry in entries:
                try:
                    if os.stat(entry.path).st_rdev == root_device:
                        return os.fsencode(entry.name)
                except OSError:
                    continue
    except OSError:
        return None
    return None


def _root_filesystem_total_bytes() -> bytes | None:
    try:
        stats = os.statvfs("/")
        return str(stats.f_blocks * stats.f_frsize).encode("ascii")
    except OSError:
        return None


def _memtotal() -> bytes | None:
    contents = _file_info("/proc/meminfo")
    for line in contents.split(b"\n"):
        if not line.startswith(b"MemTotal:"):
            continue
        remainder = _trim_ascii(line[len(b"MemTotal:") :])
        digits = bytearray()
        for byte in remainder:
            if 48 <= byte <= 57:
                digits.append(byte)
            else:
                break
        if not digits:
            return None
        try:
            return f"{int(digits)} k".encode("ascii")
        except ValueError:
            return None
    return None


def _boot_time_seconds() -> bytes | None:
    uptime = _file_info("/proc/uptime")
    field = next((part for part in uptime.split() if part), None)
    if field is None:
        return None
    whole = field.split(b".", 1)[0]
    if not whole.isdigit():
        return None
    return str(max(0, int(time.time()) - int(whole))).encode("ascii")


def _disk_paths(prefix: bytes, names: list[bytes] | None) -> bytes | None:
    if not names:
        return None
    return b"".join(prefix + name for name in names)


def _ifcfg_hashes() -> bytes | None:
    interfaces = _directory_names("/sys/class/net")
    if not interfaces:
        return None
    return b"".join(
        _hash_file(os.fsdecode(b"/etc/sysconfig/network-scripts/ifcfg-" + name), _IFCFG_SUFFIX)
        for name in interfaces
    )


def _login_name() -> bytes | None:
    try:
        libc = ctypes.CDLL(None)
        getlogin = libc.getlogin
        getlogin.restype = ctypes.c_char_p
        value = getlogin()
    except (AttributeError, OSError):
        return None
    if not value:
        return None
    trimmed = _trim_ascii(value)
    return trimmed if trimmed else None


def _command_text_not_none(program: str, *args: str) -> bytes | None:
    try:
        completed = subprocess.run(
            [program, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    trimmed = _trim_ascii(completed.stdout)
    if not trimmed or trimmed.lower() == b"none":
        return None
    return trimmed


def _environment_hashes() -> bytes:
    entries = [key + b"=" + value for key, value in os.environb.items()]
    path_value = next((entry[len(b"PATH=") :] for entry in entries if entry.startswith(b"PATH=")), b"")
    single = _md5_hex(path_value + _ENV_SINGLE_SUFFIX)
    combined = bytearray()
    for entry in entries:
        if entry.startswith(b"PATH="):
            combined.extend(b"PATH=" + single)
        else:
            combined.extend(entry)
    combined.extend(_ENV_ALL_SUFFIX)
    return _md5_hex(bytes(combined))


def host_platform() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return platform.system().lower() or "unknown"


def collect_o3_device_info(machine_id: bytes) -> list[bytes]:
    """Collect all 55 ordered O3 device-info values on Linux."""

    if host_platform() != "linux":
        raise OSError("O3 device-info collection is only implemented on Linux")

    info = [_SENTINEL] * DEVICE_INFO_FIELD_COUNT
    info[0] = _ENTRY0_FIXED_VALUE
    for index in (1, 17, 18):
        info[index] = _SENTINEL
    info[16] = machine_id

    mac_addresses = _network_mac_addresses()
    for index, field_id in enumerate(_NETWORK_MAC_ENTRY_IDS):
        value = mac_addresses[index] if index < len(mac_addresses) else b""
        info[field_id] = value if value else _SENTINEL

    root_uuid = _root_filesystem_uuid()
    if root_uuid is not None:
        info[3] = root_uuid
    total_bytes = _root_filesystem_total_bytes()
    if total_bytes is not None:
        info[4] = total_bytes
    memtotal = _memtotal()
    if memtotal is not None:
        info[5] = memtotal

    file_fields = {
        6: "/sys/class/dmi/id/bios_date",
        7: "/sys/class/dmi/id/bios_version",
        8: "/sys/class/dmi/id/bios_vendor",
        10: "/sys/class/dmi/id/product_name",
        11: "/sys/class/dmi/id/sys_vendor",
        24: "/proc/sys/kernel/random/uuid",
        25: "/etc/machine-id",
        26: "/proc/sys/kernel/random/boot_id",
        28: "/proc/sys/kernel/version",
        29: "/etc/machine-info",
        30: "/etc/uuid",
        41: "/proc/sys/kernel/hostname",
        42: "/sys/class/dmi/id/product_uuid",
        43: "/sys/class/dmi/id/board_name",
        44: "/sys/class/dmi/id/bios_release",
        45: "/sys/bus/usb/devices/usb1/serial",
        46: "/sys/class/graphics/fb0/modes",
        47: "/sys/class/graphics/fb0/virtual_size",
        48: "/sys/class/drm/version",
        49: "/proc/asound/cards",
        50: "/proc/sys/kernel/osrelease",
    }
    for field_id, path in file_fields.items():
        info[field_id] = _file_text(path)
    hash_fields = {
        9: ("/sys/class/dmi/id/modalias", _MOD_ALIAS_SUFFIX),
        12: ("/proc/version", _SYSTEM_VERSION_SUFFIX),
        13: ("/proc/cpuinfo", _CPU_INFO_SUFFIX),
        14: ("/proc/devices", _DEVICES_SUFFIX),
        15: ("/proc/pagetypeinfo", _PAGETYPEINFO_SUFFIX),
        31: ("/etc/bashrc", _BASHRC_SUFFIX),
        32: ("/etc/hosts", _HOSTS_SUFFIX),
        33: ("/etc/profile", _PROFILE_SUFFIX),
        36: ("/etc/ld.so.cache", _LD_SO_CACHE_SUFFIX),
    }
    for field_id, (path, suffix) in hash_fields.items():
        info[field_id] = _hash_file(path, suffix)

    boot_time = _boot_time_seconds()
    if boot_time is not None:
        info[27] = boot_time
    disk_id = _disk_paths(b"/dev/disk/by-id/", _directory_names("/dev/disk/by-id"))
    if disk_id is not None:
        info[34] = disk_id
    login_name = _login_name()
    if login_name is not None:
        info[35] = login_name
    ifcfg = _ifcfg_hashes()
    if ifcfg is not None:
        info[37] = ifcfg
    info[38] = _environment_hashes()
    info[39] = _file_text_not_none("/run/systemd/container")
    virt = _command_text_not_none("systemd-detect-virt", "--container")
    if virt is not None:
        info[40] = virt
    lsusb = _command_text_not_none("lsusb")
    if lsusb is not None:
        info[51] = lsusb
    lsblk = _command_text_not_none("lsblk", "-d", "-n", "-o", "MODEL")
    if lsblk is not None:
        info[52] = lsblk
    machine = platform.machine().encode("ascii", "strict")
    trimmed_machine = _trim_ascii(machine)
    if trimmed_machine:
        info[53] = trimmed_machine
    partuuid = _directory_names("/dev/disk/by-partuuid")
    if partuuid:
        info[54] = b"/".join(partuuid)
    return info


def report_o3_device_info(machine_id: bytes) -> dict[str, Any]:
    """Build the discovery payload sent with a SecToken request.

    No device name or B48-covered field is included.  A non-Linux host reports
    only its platform so QSICK-sign can select a stored Linux profile.
    """

    platform_name = host_platform()
    if platform_name != "linux":
        return {"platform": platform_name, "entries": []}
    entries = collect_o3_device_info(machine_id)
    return {
        "platform": platform_name,
        "entries": [
            {"id": index, "value_hex": value.hex()} for index, value in enumerate(entries)
        ],
    }
