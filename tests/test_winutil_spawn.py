import pytest

from shutstart import winutil


@pytest.mark.parametrize("wait_result, exit_code, query_ok, expected", [
    (0, 0, True, True),
    (0, 1, True, False),
    (0, 0, False, False),
    (258, 0, True, False),
])
def test_helper_result_and_handle_cleanup(monkeypatch, wait_result, exit_code, query_ok, expected):
    closed = []
    monkeypatch.setattr(winutil._user32, "GetShellWindow", lambda: 10)

    def shell_pid(hwnd, pid):
        pid._obj.value = 100
        return 1

    def token(proc, access, out):
        out._obj.value = 20
        return True

    def duplicate(*args):
        args[-1]._obj.value = 30
        return True

    def create(*args):
        args[-1]._obj.hProcess = 40
        args[-1]._obj.hThread = 50
        return True

    def get_exit(handle, out):
        out._obj.value = exit_code
        return query_ok

    monkeypatch.setattr(winutil._user32, "GetWindowThreadProcessId", shell_pid)
    monkeypatch.setattr(winutil._kernel32, "OpenProcess", lambda *_: 11)
    monkeypatch.setattr(winutil._kernel32, "CloseHandle", lambda h: closed.append(getattr(h, "value", h)))
    monkeypatch.setattr(winutil._advapi32, "OpenProcessToken", token)
    monkeypatch.setattr(winutil._advapi32, "DuplicateTokenEx", duplicate)
    monkeypatch.setattr(winutil._advapi32, "CreateProcessWithTokenW", create)
    monkeypatch.setattr(winutil._kernel32, "WaitForSingleObject", lambda *_: wait_result)
    monkeypatch.setattr(winutil._kernel32, "GetExitCodeProcess", get_exit)
    monkeypatch.setattr(winutil, "is_console_exe", lambda _: False)
    assert winutil.spawn_as_desktop_user("test.exe", '"test.exe"', None, wait_timeout_ms=10) is expected
    assert sorted(closed) == [11, 20, 30, 40, 50]
