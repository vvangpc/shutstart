"""Small ctypes wrappers around the Win32 calls ShutStart needs.

Kept in one place so every caller gets correct argtypes/restypes (HANDLE/HWND
are pointer-sized; the ctypes default ``int`` restype truncates them on x64).
"""
from __future__ import annotations

import ctypes
import logging
import os
import struct
from ctypes import wintypes as wt

log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_secur32 = ctypes.WinDLL("secur32", use_last_error=True)

SW_HIDE = 0
SW_SHOWNORMAL = 1
SE_ERR_ACCESSDENIED = 5  # ShellExecuteW: user refused the UAC prompt

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_ASSIGN_PRIMARY = 0x0001
_TOKEN_DUPLICATE = 0x0002
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_ADJUST_SESSIONID = 0x0100
_SECURITY_IMPERSONATION = 2
_TOKEN_PRIMARY = 1
_STARTF_USESHOWWINDOW = 0x00000001
_ASFW_ANY = 0xFFFFFFFF
_NAME_SAM_COMPATIBLE = 2
_PE_SUBSYSTEM_CONSOLE = 3


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("lpReserved", wt.LPWSTR),
        ("lpDesktop", wt.LPWSTR),
        ("lpTitle", wt.LPWSTR),
        ("dwX", wt.DWORD),
        ("dwY", wt.DWORD),
        ("dwXSize", wt.DWORD),
        ("dwYSize", wt.DWORD),
        ("dwXCountChars", wt.DWORD),
        ("dwYCountChars", wt.DWORD),
        ("dwFillAttribute", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("wShowWindow", wt.WORD),
        ("cbReserved2", wt.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wt.HANDLE),
        ("hStdOutput", wt.HANDLE),
        ("hStdError", wt.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wt.HANDLE),
        ("hThread", wt.HANDLE),
        ("dwProcessId", wt.DWORD),
        ("dwThreadId", wt.DWORD),
    ]


_shell32.ShellExecuteW.argtypes = [
    wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int
]
_shell32.ShellExecuteW.restype = ctypes.c_void_p
_shell32.IsUserAnAdmin.restype = wt.BOOL
_user32.GetShellWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
_user32.AllowSetForegroundWindow.restype = wt.BOOL
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL
_kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
_kernel32.WaitForSingleObject.restype = wt.DWORD
_kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
_kernel32.GetExitCodeProcess.restype = wt.BOOL
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
_kernel32.CreateMutexW.restype = wt.HANDLE
_kernel32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
_kernel32.ProcessIdToSessionId.restype = wt.BOOL
_advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
_advapi32.OpenProcessToken.restype = wt.BOOL
_advapi32.DuplicateTokenEx.argtypes = [
    wt.HANDLE, wt.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ctypes.POINTER(wt.HANDLE),
]
_advapi32.DuplicateTokenEx.restype = wt.BOOL
_advapi32.CreateProcessWithTokenW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, ctypes.c_void_p,
    wt.LPCWSTR, ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION),
]
_advapi32.CreateProcessWithTokenW.restype = wt.BOOL
_secur32.GetUserNameExW.argtypes = [ctypes.c_int, wt.LPWSTR, ctypes.POINTER(wt.ULONG)]
_secur32.GetUserNameExW.restype = wt.BOOLEAN


def is_elevated() -> bool:
    """True when this process runs with an elevated (administrator) token."""
    try:
        return bool(_shell32.IsUserAnAdmin())
    except OSError:
        return False


def shell_execute(
    verb: str,
    file: str,
    params: str | None = None,
    cwd: str | None = None,
    show: int = SW_SHOWNORMAL,
    hwnd: int | None = None,
) -> int:
    """ShellExecuteW; returns its HINSTANCE as an int (> 32 means success)."""
    rv = _shell32.ShellExecuteW(hwnd or None, verb, file, params or None, cwd or None, show)
    return int(rv or 0)


def allow_any_foreground() -> None:
    """Let whichever process we signal next take the foreground (single-instance)."""
    try:
        _user32.AllowSetForegroundWindow(_ASFW_ANY)
    except OSError:
        pass


def session_id() -> int:
    sid = wt.DWORD(0)
    try:
        _kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
    except OSError:
        pass
    return int(sid.value)


def current_user_sam() -> str:
    """``DOMAIN\\user`` of the (non-elevated) caller, for Task Scheduler XML."""
    size = wt.ULONG(0)
    _secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, None, ctypes.byref(size))
    if size.value:
        buf = ctypes.create_unicode_buffer(size.value + 1)
        if _secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, buf, ctypes.byref(size)):
            return buf.value
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


class NamedMutex:
    """Session-local named mutex; ``already_existed`` tells a second instance apart.

    A mutex created by an elevated instance can't be opened by a non-elevated
    one (ERROR_ACCESS_DENIED) — that still means "someone already holds it".
    """

    _ERROR_ALREADY_EXISTS = 183
    _ERROR_ACCESS_DENIED = 5

    def __init__(self, name: str):
        self._handle = _kernel32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        self.already_existed = err in (self._ERROR_ALREADY_EXISTS, self._ERROR_ACCESS_DENIED)

    def close(self) -> None:
        if self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None


def is_console_exe(path: str) -> bool:
    """True if the PE header says the image is a console-subsystem program."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x40)
            if len(head) < 0x40 or head[:2] != b"MZ":
                return False
            (pe_off,) = struct.unpack_from("<I", head, 0x3C)
            # PE signature (4) + COFF header (20) + Subsystem offset in the
            # optional header (68, identical for PE32 and PE32+).
            f.seek(pe_off)
            sig = f.read(4)
            if sig != b"PE\0\0":
                return False
            f.seek(pe_off + 4 + 20 + 68)
            raw = f.read(2)
            if len(raw) < 2:
                return False
            (subsystem,) = struct.unpack("<H", raw)
            return subsystem == _PE_SUBSYSTEM_CONSOLE
    except OSError:
        return False


def spawn_as_desktop_user(
    application: str, cmdline: str, cwd: str | None, *, wait_timeout_ms: int | None = None
) -> bool:
    """Start a program with the *shell's* (non-elevated) token.

    Used when ShutStart itself runs elevated (admin-mode autostart): a plain
    CreateProcess would hand every B-item our admin token, ignoring the item's
    "管理员" checkbox. Borrowing Explorer's token is the documented way to
    de-elevate (Aaron Margosis' RunAsDesktopUser). Returns False on any
    failure; callers must not fall back to launching with the elevated token.
    If requested, wait for a short-lived helper and require exit code zero.
    """
    hwnd = _user32.GetShellWindow()
    if not hwnd:
        return False
    pid = wt.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False

    h_proc = h_tok = h_primary = None
    try:
        h_proc = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h_proc:
            return False
        h_tok = wt.HANDLE()
        if not _advapi32.OpenProcessToken(h_proc, _TOKEN_DUPLICATE, ctypes.byref(h_tok)):
            return False
        h_primary = wt.HANDLE()
        rights = (
            _TOKEN_QUERY | _TOKEN_ASSIGN_PRIMARY | _TOKEN_DUPLICATE
            | _TOKEN_ADJUST_DEFAULT | _TOKEN_ADJUST_SESSIONID
        )
        if not _advapi32.DuplicateTokenEx(
            h_tok, rights, None, _SECURITY_IMPERSONATION, _TOKEN_PRIMARY,
            ctypes.byref(h_primary),
        ):
            return False

        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        # CreateProcessWithTokenW always gives console programs a new console;
        # hide it to match the non-elevated path's CREATE_NO_WINDOW. GUI
        # programs keep their normal first-show behaviour.
        if is_console_exe(application):
            si.dwFlags = _STARTF_USESHOWWINDOW
            si.wShowWindow = SW_HIDE
        pi = _PROCESS_INFORMATION()
        cmd_buf = ctypes.create_unicode_buffer(cmdline)
        ok = _advapi32.CreateProcessWithTokenW(
            h_primary, 0, application, cmd_buf, 0, None, cwd or None,
            ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            log.info("CreateProcessWithTokenW failed: %s", ctypes.get_last_error())
            return False
        try:
            if wait_timeout_ms is None:
                return True
            if _kernel32.WaitForSingleObject(pi.hProcess, wait_timeout_ms) != 0:
                log.warning("Desktop launch helper did not finish within %s ms", wait_timeout_ms)
                return False
            code = wt.DWORD()
            return bool(
                _kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code)) and code.value == 0
            )
        finally:
            _kernel32.CloseHandle(pi.hThread)
            _kernel32.CloseHandle(pi.hProcess)
    except OSError:
        log.exception("spawn_as_desktop_user failed")
        return False
    finally:
        for h in (h_primary, h_tok):
            if h is not None and h.value:
                _kernel32.CloseHandle(h)
        if h_proc:
            _kernel32.CloseHandle(h_proc)
