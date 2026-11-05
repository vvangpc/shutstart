"""Launch B-list programs, optionally elevated via ShellExecuteW runas."""
from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass

from . import autostart, winutil

log = logging.getLogger(__name__)

# Windows process creation flags (so children survive after we exit and no console flashes).
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

# Only real PE images go through CreateProcess; anything else (.lnk, .bat,
# .cmd, documents…) is handed to the shell so its file association applies.
_DIRECT_EXTS = (".exe", ".com")


@dataclass
class LaunchReport:
    launched: int = 0
    uac_denied: int = 0
    failed: int = 0
    skipped_missing: int = 0


def resolve_path(path: str | None) -> str:
    """Strip quotes and expand %VAR% so paths like %LOCALAPPDATA%\\x.exe work."""
    p = (path or "").strip().strip('"')
    return os.path.expandvars(p) if "%" in p else p


def target_exists(item: dict) -> bool:
    exe = resolve_path(item.get("exe_path"))
    return bool(exe) and os.path.isfile(exe)


def build_cmdline(exe: str, args: str) -> str:
    """Full command line: quoted program + the user's arguments verbatim.

    Arguments are kept exactly as typed (Windows command-line semantics), so
    ``--config "C:\\a b\\c.yaml"`` reaches the program with its quoting intact.
    """
    args = (args or "").strip()
    return f'"{exe}" {args}' if args else f'"{exe}"'


def _working_dir(item: dict, exe: str) -> str:
    wd = resolve_path(item.get("working_dir"))
    if wd and os.path.isdir(wd):
        return wd
    if wd:
        log.warning("B-item %r working dir missing, using exe dir: %s", item.get("display_name"), wd)
    return os.path.dirname(exe) or os.getcwd()


def launch_one(item: dict, as_admin: bool, hwnd: int | None = None) -> str:
    """Launch a single B-item. Returns one of: 'launched', 'uac_denied', 'failed', 'missing'.

    ``hwnd`` is the owner window for UAC / shell dialogs, so the consent prompt
    comes to the foreground instead of flashing in the taskbar.
    """
    exe = resolve_path(item.get("exe_path"))
    if not exe or not os.path.isfile(exe):
        log.warning("B-item %r exe path missing: %s", item.get("display_name"), exe)
        return "missing"

    args = (item.get("args") or "").strip()
    wd = _working_dir(item, exe)

    if not as_admin and winutil.is_elevated():
        if exe.lower().endswith(_DIRECT_EXTS):
            ok = winutil.spawn_as_desktop_user(exe, build_cmdline(exe, args), wd)
        else:
            # File associations require ShellExecute in an unelevated process.
            # Reuse our entry point as a small helper, before GUI/single-instance
            # setup, and propagate its ShellExecute result via its exit code.
            helper = autostart.launch_argv() + [
                "--shell-launch", exe, f"--shell-args={args}", f"--shell-cwd={wd}",
            ]
            ok = winutil.spawn_as_desktop_user(
                helper[0], subprocess.list2cmdline(helper), wd, wait_timeout_ms=30000
            )
        if ok:
            return "launched"
        log.warning("Unelevated launch failed for %s; refusing an elevated fallback", exe)
        return "failed"

    if as_admin or not exe.lower().endswith(_DIRECT_EXTS):
        verb = "runas" if as_admin else "open"
        try:
            rv = winutil.shell_execute(verb, exe, args, wd, winutil.SW_SHOWNORMAL, hwnd)
        except OSError as e:
            log.exception("ShellExecuteW(%s) failed for %s: %s", verb, exe, e)
            return "failed"
        if rv > 32:
            return "launched"
        if as_admin and rv == winutil.SE_ERR_ACCESSDENIED:
            log.info("UAC denied for %s", exe)
            return "uac_denied"
        log.warning("ShellExecuteW(%s) returned %s for %s", verb, rv, exe)
        return "failed"

    cmdline = build_cmdline(exe, args)

    try:
        subprocess.Popen(
            cmdline,
            cwd=wd,
            creationflags=_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW,
            close_fds=True,
        )
    except OSError as e:
        log.exception("Popen failed for %s: %s", exe, e)
        return "failed"
    return "launched"


def launch_many(
    items_with_admin: list[tuple[dict, bool]], hwnd: int | None = None
) -> LaunchReport:
    """Launch a list of (item, as_admin) pairs sequentially.

    Admin items are still serialized so UAC prompts queue cleanly.
    """
    report = LaunchReport()
    for item, as_admin in items_with_admin:
        outcome = launch_one(item, as_admin, hwnd)
        if outcome == "launched":
            report.launched += 1
        elif outcome == "uac_denied":
            report.uac_denied += 1
        elif outcome == "missing":
            report.skipped_missing += 1
        else:
            report.failed += 1
    return report
