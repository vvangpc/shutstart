import struct

import pytest

from shutstart import startup_inventory as si


@pytest.mark.parametrize(
    "blob, enabled",
    [
        (b"", True),
        (bytes([0x02]) + b"\0" * 11, True),
        (bytes([0x06]) + b"\0" * 11, True),
        (bytes([0x03]) + b"\0" * 11, False),
        (bytes([0x07]) + b"\0" * 11, False),
        (bytes([0x01]) + b"\0" * 11, False),
    ],
)
def test_is_enabled_byte(blob, enabled):
    assert si.is_enabled_byte(blob) is enabled


def test_approved_payload_matches_task_manager_layout():
    on = si.approved_payload(True)
    assert on == bytes([2, 0, 0, 0]) + b"\0" * 8

    off = si.approved_payload(False, now=0.0)
    flag, filetime = struct.unpack("<IQ", off)
    assert len(off) == 12 and flag == 3
    assert filetime == 11_644_473_600 * 10_000_000  # Unix epoch as FILETIME


def test_approved_key_mapping():
    by_label = {label: (hive, approved) for label, hive, _run, approved in si._REG_SOURCES}
    assert by_label["HKCU\\Run"] == (si._HKCU, si._APPROVED_RUN_RELPATH)
    assert by_label["HKLM\\Run"] == (si._HKLM, si._APPROVED_RUN_RELPATH)
    assert by_label["HKLM\\Wow6432Node\\Run"] == (si._HKLM, si._APPROVED_RUN32_RELPATH)
    for label in ("HKCU\\RunOnce", "HKLM\\RunOnce", "HKLM\\Wow6432Node\\RunOnce"):
        assert by_label[label][1] is None


def test_writability():
    assert si._writability(si._HKCU, si._APPROVED_RUN_RELPATH, elevated=False) == (True, "")
    ok, reason = si._writability(si._HKLM, si._APPROVED_RUN_RELPATH, elevated=False)
    assert not ok and "管理员" in reason
    assert si._writability(si._HKLM, si._APPROVED_RUN_RELPATH, elevated=True)[0]
    ok, reason = si._writability(si._HKCU, None, elevated=True)
    assert not ok and "RunOnce" in reason


def test_set_enabled_refuses_runonce():
    entry = {"is_writable": False, "approved_subkey": None, "readonly_reason": "RunOnce x"}
    with pytest.raises(PermissionError, match="RunOnce"):
        si.set_enabled(entry, False)


@pytest.mark.parametrize(
    "cmd, exe, args",
    [
        ('"C:\\Program Files\\App\\app.exe" --min', "C:\\Program Files\\App\\app.exe", "--min"),
        ("C:\\Tools\\x.exe /s", "C:\\Tools\\x.exe", "/s"),
        ("", "", ""),
    ],
)
def test_parse_command(cmd, exe, args):
    assert si.parse_command(cmd) == (exe, args)


def test_parse_command_expands_env(monkeypatch):
    monkeypatch.setenv("SS_TEST_DIR", "D:\\Apps")
    exe, args = si.parse_command('"%SS_TEST_DIR%\\a.exe" -x')
    assert exe == "D:\\Apps\\a.exe" and args == "-x"


def test_is_service_like():
    assert si.is_service_like({"name": "FooService", "target_exe": ""})
    assert si.is_service_like({"name": "x", "target_exe": "C:\\Windows\\System32\\x.exe"})
    assert si.is_service_like({"name": "x", "target_exe": "C:\\A\\MyUpdater.exe"})
    assert not si.is_service_like({"name": "Clash", "target_exe": "C:\\A\\clash.exe"})


def test_enumerate_entries_smoke():
    entries = si.enumerate_entries(elevated=False)
    for e in entries:
        assert {"id", "source", "enabled", "is_writable", "readonly_reason"} <= e.keys()
        if e["source"].startswith("HKLM") or e["source"].endswith("(公共)"):
            assert not e["is_writable"]
