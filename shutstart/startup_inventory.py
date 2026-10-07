"""Enumerate and toggle Windows startup items (Run / RunOnce + Startup folders).

Toggling enabled state uses the Task-Manager-compatible StartupApproved mechanism:
write a 12-byte REG_BINARY value — a 4-byte flag (0x02 enabled / 0x03 disabled)
followed by the FILETIME it was disabled. The original Run value / Startup-folder
shortcut is left untouched.

Where Windows keeps the StartupApproved value for each source (matches what
Task Manager reads and writes):

    HKCU\\...\\Run                → HKCU\\...\\StartupApproved\\Run
    HKLM\\...\\Run                → HKLM\\...\\StartupApproved\\Run
    HKLM\\Wow6432Node\\...\\Run    → HKLM\\...\\StartupApproved\\Run32
    %APPDATA%\\...\\Startup       → HKCU\\...\\StartupApproved\\StartupFolder
    %ProgramData%\\...\\Startup   → HKLM\\...\\StartupApproved\\StartupFolder

RunOnce entries have no StartupApproved switch (they run once and are deleted),
so they are listed read-only.

By design this module never reads HKLM\\SYSTEM\\CurrentControlSet\\Services —
Windows services are excluded by mechanism, not just by filter.
"""
from __future__ import annotations

import os
import re
import shlex
import struct
import time
import winreg
from typing import Iterable

from . import winutil

_HKCU = winreg.HKEY_CURRENT_USER
_HKLM = winreg.HKEY_LOCAL_MACHINE
# Always use the native 64-bit registry view, even from a 32-bit interpreter.
_VIEW = getattr(winreg, "KEY_WOW64_64KEY", 0)

_RUN_RELPATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUNONCE_RELPATH = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
_WOW_RUN_RELPATH = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run"
_WOW_RUNONCE_RELPATH = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\RunOnce"

_APPROVED_BASE = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
_APPROVED_RUN_RELPATH = _APPROVED_BASE + r"\Run"
_APPROVED_RUN32_RELPATH = _APPROVED_BASE + r"\Run32"
_APPROVED_STARTUPFOLDER_RELPATH = _APPROVED_BASE + r"\StartupFolder"

_LABEL_USER_FOLDER = "Startup (用户)"
_LABEL_COMMON_FOLDER = "Startup (公共)"

_REASON_RUNONCE = "RunOnce 条目只在下次登录时运行一次,不受启用/禁用控制"
_REASON_NEED_ADMIN = (
    "需要管理员权限 —— 启用「以管理员身份启动」后,从开机弹窗进入设置即可修改"
)

# (label, hive, run_subkey, approved_subkey or None for RunOnce)
_REG_SOURCES: list[tuple[str, int, str, str | None]] = [
    ("HKCU\\Run", _HKCU, _RUN_RELPATH, _APPROVED_RUN_RELPATH),
    ("HKCU\\RunOnce", _HKCU, _RUNONCE_RELPATH, None),
    ("HKLM\\Run", _HKLM, _RUN_RELPATH, _APPROVED_RUN_RELPATH),
    ("HKLM\\RunOnce", _HKLM, _RUNONCE_RELPATH, None),
    ("HKLM\\Wow6432Node\\Run", _HKLM, _WOW_RUN_RELPATH, _APPROVED_RUN32_RELPATH),
    ("HKLM\\Wow6432Node\\RunOnce", _HKLM, _WOW_RUNONCE_RELPATH, None),
]

_FOLDER_SUFFIX = r"Microsoft\Windows\Start Menu\Programs\Startup"
_FOLDER_EXTS = (".lnk", ".exe", ".bat", ".cmd")

_SVC_FNAME_RE = re.compile(
    r"(?i)(service|svc|daemon|agent|update|updater|helper)[a-z0-9_]*\.exe$"
)
_SVC_NAME_RE = re.compile(r"(?i)(service|svc|daemon)")

# Seconds between 1601-01-01 (FILETIME epoch) and 1970-01-01 (Unix epoch).
_FILETIME_EPOCH_DELTA = 11_644_473_600


def is_enabled_byte(blob: bytes) -> bool:
    """StartupApproved convention: an odd first byte (0x03, 0x07, 0x01) means disabled."""
    if not blob:
        return True
    return not (blob[0] & 0x01)


def approved_payload(enabled: bool, now: float | None = None) -> bytes:
    """12-byte value Task Manager writes: flag DWORD + FILETIME of the disable."""
    if enabled:
        return struct.pack("<IQ", 0x02, 0)
    ts = time.time() if now is None else now
    filetime = int((ts + _FILETIME_EPOCH_DELTA) * 10_000_000)
    return struct.pack("<IQ", 0x03, filetime)


def _expand(path: str) -> str:
    return os.path.expandvars(path) if "%" in path else path


def parse_command(cmdline: str) -> tuple[str, str]:
    """Split a Run-value command into (target_exe, args). Best-effort.

    ``%VAR%`` references in the program path are expanded (REG_EXPAND_SZ).
    """
    cmd = (cmdline or "").strip()
    if not cmd:
        return "", ""
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        if end > 0:
            return _expand(cmd[1:end]), cmd[end + 1 :].strip()
    try:
        tokens = shlex.split(cmd, posix=False)
    except ValueError:
        tokens = cmd.split()
    if tokens:
        first = _expand(tokens[0].strip('"'))
        if first and (os.path.isfile(first) or first.lower().endswith(_FOLDER_EXTS)):
            rest = cmd[len(tokens[0]) :].strip()
            return first, rest
    lower = cmd.lower()
    for ext in (".exe", ".bat", ".cmd"):
        idx = lower.find(ext)
        if idx > 0:
            cut = idx + len(ext)
            return _expand(cmd[:cut].strip('"')), cmd[cut:].strip()
    return _expand(cmd), ""


def is_service_like(entry: dict) -> bool:
    if _SVC_NAME_RE.search(entry.get("name", "") or ""):
        return True
    exe = (entry.get("target_exe") or "").lower().replace("/", "\\")
    if not exe:
        return False
    if "\\windows\\system32\\" in exe or "\\windows\\syswow64\\" in exe:
        return True
    return bool(_SVC_FNAME_RE.search(os.path.basename(exe)))


def _read_approved_byte(hive: int, subkey: str, value_name: str) -> bytes | None:
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | _VIEW) as k:
            value, _ = winreg.QueryValueEx(k, value_name)
            if isinstance(value, (bytes, bytearray)):
                return bytes(value)
    except OSError:
        return None
    return None


def _iter_reg_values(hive: int, subkey: str) -> Iterable[tuple[str, str]]:
    try:
        k = winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | _VIEW)
    except OSError:
        return
    try:
        i = 0
        while True:
            try:
                name, data, _typ = winreg.EnumValue(k, i)
            except OSError:
                break
            i += 1
            if not name:
                continue
            yield name, str(data) if data is not None else ""
    finally:
        k.Close()


def _writability(hive: int, approved_subkey: str | None, elevated: bool) -> tuple[bool, str]:
    """(is_writable, reason-if-not) for an entry's StartupApproved switch."""
    if approved_subkey is None:
        return False, _REASON_RUNONCE
    if hive == _HKLM and not elevated:
        return False, _REASON_NEED_ADMIN
    return True, ""


def _build_reg_entry(
    source: str,
    hive: int,
    name: str,
    command: str,
    approved_subkey: str | None,
    elevated: bool,
) -> dict:
    target_exe, args = parse_command(command)
    enabled = True
    if approved_subkey is not None:
        blob = _read_approved_byte(hive, approved_subkey, name)
        enabled = is_enabled_byte(blob) if blob is not None else True
    writable, reason = _writability(hive, approved_subkey, elevated)
    entry = {
        "id": f"{source}::{name}",
        "name": name,
        "source": source,
        "command": command,
        "target_exe": target_exe,
        "args": args,
        "location": target_exe,
        "enabled": enabled,
        "is_writable": writable,
        "readonly_reason": reason,
        "approved_hive": hive,
        "approved_subkey": approved_subkey,
        "approved_value": name,
        "is_service_like": False,
    }
    entry["is_service_like"] = is_service_like(entry)
    return entry


def _build_folder_entry(
    label: str, hive: int, folder: str, filename: str, elevated: bool
) -> dict:
    full = os.path.join(folder, filename)
    target_exe = full if filename.lower().endswith((".exe", ".bat", ".cmd")) else ""
    blob = _read_approved_byte(hive, _APPROVED_STARTUPFOLDER_RELPATH, filename)
    enabled = is_enabled_byte(blob) if blob is not None else True
    writable, reason = _writability(hive, _APPROVED_STARTUPFOLDER_RELPATH, elevated)
    entry = {
        "id": f"{label}::{filename}",
        "name": os.path.splitext(filename)[0],
        "source": label,
        "command": full,
        "target_exe": target_exe,
        "args": "",
        "location": full,
        "enabled": enabled,
        "is_writable": writable,
        "readonly_reason": reason,
        "approved_hive": hive,
        "approved_subkey": _APPROVED_STARTUPFOLDER_RELPATH,
        "approved_value": filename,
        "is_service_like": False,
    }
    entry["is_service_like"] = is_service_like(entry)
    return entry


def _user_startup_folder() -> str | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return os.path.join(appdata, _FOLDER_SUFFIX)


def _common_startup_folder() -> str | None:
    base = os.environ.get("ProgramData") or r"C:\ProgramData"
    return os.path.join(base, _FOLDER_SUFFIX)


def _scan_folder(folder: str | None) -> list[str]:
    if not folder or not os.path.isdir(folder):
        return []
    out: list[str] = []
    try:
        for name in os.listdir(folder):
            if name.lower().endswith(_FOLDER_EXTS):
                out.append(name)
    except OSError:
        return []
    return out


def enumerate_entries(elevated: bool | None = None) -> list[dict]:
    """All startup entries. HKLM / common ones are writable only when elevated."""
    if elevated is None:
        elevated = winutil.is_elevated()
    entries: list[dict] = []

    for label, hive, run_subkey, approved_subkey in _REG_SOURCES:
        for name, command in _iter_reg_values(hive, run_subkey):
            entries.append(
                _build_reg_entry(label, hive, name, command, approved_subkey, elevated)
            )

    user_folder = _user_startup_folder()
    for fname in _scan_folder(user_folder):
        entries.append(
            _build_folder_entry(_LABEL_USER_FOLDER, _HKCU, user_folder, fname, elevated)
        )

    common_folder = _common_startup_folder()
    for fname in _scan_folder(common_folder):
        entries.append(
            _build_folder_entry(_LABEL_COMMON_FOLDER, _HKLM, common_folder, fname, elevated)
        )

    entries.sort(key=lambda e: (e.get("is_service_like", False), e.get("name", "").lower()))
    return entries


def set_enabled(entry: dict, enabled: bool) -> None:
    """Soft-toggle via StartupApproved. Raises PermissionError for non-writable entries."""
    if not entry.get("is_writable") or not entry.get("approved_subkey"):
        raise PermissionError(entry.get("readonly_reason") or _REASON_NEED_ADMIN)
    with winreg.CreateKeyEx(
        entry["approved_hive"], entry["approved_subkey"], 0, winreg.KEY_SET_VALUE | _VIEW
    ) as k:
        winreg.SetValueEx(
            k, entry["approved_value"], 0, winreg.REG_BINARY, approved_payload(enabled)
        )
    entry["enabled"] = enabled
