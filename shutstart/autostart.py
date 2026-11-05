"""Manage HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\ShutStart."""
from __future__ import annotations

import os
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "ShutStart"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_exe_path() -> str:
    """Path of the running ShutStart program (the .exe when frozen)."""
    if is_frozen():
        return os.path.abspath(sys.executable)
    return os.path.abspath(sys.argv[0])


def launch_argv() -> list[str]:
    """Program + arguments that start ShutStart at logon.

    Frozen: just ShutStart.exe. From a source checkout: the windowless
    interpreter running the top-level shim — pointing Run at
    ``shutstart\\__main__.py`` (what sys.argv[0] is under ``python -m``) fails
    on its relative imports.
    """
    if is_frozen():
        return [current_exe_path()]
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    interpreter = pythonw if pythonw.is_file() else exe
    shim = Path(__file__).resolve().parent.parent / "run_shutstart.py"
    return [str(interpreter), str(shim)]


def _quote(path: str) -> str:
    return f'"{path}"' if not path.startswith('"') else path


def launch_command() -> str:
    return " ".join(_quote(p) for p in launch_argv())


def is_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            value, _ = winreg.QueryValueEx(k, VALUE_NAME)
            return bool(value)
    except OSError:
        return False


def get_registered_path() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            value, _ = winreg.QueryValueEx(k, VALUE_NAME)
            return value
    except OSError:
        return None


def enable() -> None:
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, launch_command())


def disable() -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as k:
            winreg.DeleteValue(k, VALUE_NAME)
    except FileNotFoundError:
        pass


def sync_if_moved() -> None:
    """If the Run-key value doesn't point at the current exe, rewrite it.

    Only for the installed (frozen) build: a source checkout started with
    ``python -m shutstart`` must not hijack the installed copy's autostart.
    Explicitly saving settings from a source run still calls enable().
    """
    if not is_frozen() or not is_enabled():
        return
    stored = (get_registered_path() or "").strip().lower()
    if stored != launch_command().lower():
        enable()
