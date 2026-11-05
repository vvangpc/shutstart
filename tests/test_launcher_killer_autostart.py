import sys

import pytest

from shutstart import autostart, autostart_task, killer, launcher, winutil


# -------------------- launcher --------------------
def test_build_cmdline_keeps_user_quoting():
    cmd = launcher.build_cmdline("C:\\A B\\app.exe", '--config "C:\\x y\\c.yaml"')
    assert cmd == '"C:\\A B\\app.exe" --config "C:\\x y\\c.yaml"'
    assert launcher.build_cmdline("C:\\a.exe", "  ") == '"C:\\a.exe"'


def test_resolve_path_expands_env_and_strips_quotes(monkeypatch):
    monkeypatch.setenv("SS_APPS", "D:\\Apps")
    assert launcher.resolve_path('"%SS_APPS%\\a.exe"') == "D:\\Apps\\a.exe"
    assert launcher.resolve_path(None) == ""


def test_working_dir_falls_back_to_exe_dir(tmp_path):
    exe = tmp_path / "a.exe"
    item = {"working_dir": str(tmp_path / "missing")}
    assert launcher._working_dir(item, str(exe)) == str(tmp_path)
    item = {"working_dir": str(tmp_path)}
    assert launcher._working_dir(item, "C:\\elsewhere\\a.exe") == str(tmp_path)


def test_launch_missing_target():
    assert launcher.launch_one({"exe_path": "C:\\nope\\nope.exe"}, False) == "missing"
    report = launcher.launch_many([({"exe_path": ""}, False)])
    assert report.skipped_missing == 1


def test_launch_real_console_program_with_quoted_args(tmp_path):
    out = tmp_path / "out file.txt"
    item = {
        "exe_path": "%SystemRoot%\\System32\\cmd.exe",
        "args": f'/c echo ok> "{out}"',
    }
    assert launcher.launch_one(item, False) == "launched"
    import time

    for _ in range(50):
        if out.exists():
            break
        time.sleep(0.1)
    assert out.read_text().strip() == "ok"


# -------------------- killer --------------------
def test_item_names_normalizes():
    item = {"process_names": ["AnyDesk.EXE", "uu", " ", "UU.exe"]}
    assert killer.item_names(item) == {"anydesk", "uu"}


def test_scan_finds_own_process():
    name = sys.executable.rsplit("\\", 1)[-1]
    result = killer.scan([{"id": "me", "process_names": [name]}, {"id": "none", "process_names": []}])
    assert result.is_running("me")
    assert not result.is_running("none")


def test_kill_never_targets_self():
    name = sys.executable.rsplit("\\", 1)[-1]
    exclude = killer._self_pids()
    tree = killer._collect({killer._norm(name)}, exclude)
    assert not set(tree) & exclude


# -------------------- autostart --------------------
def test_launch_argv_source_mode_uses_shim():
    argv = autostart.launch_argv()
    assert argv[-1].endswith("run_shutstart.py")
    assert argv[0].lower().endswith(("pythonw.exe", "python.exe"))
    assert autostart.launch_command() == " ".join(f'"{p}"' for p in argv)


def test_sync_if_moved_is_noop_from_source(monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, "is_enabled", lambda: True)
    monkeypatch.setattr(autostart, "get_registered_path", lambda: '"C:\\Installed\\ShutStart.exe"')
    monkeypatch.setattr(autostart, "enable", lambda: calls.append(1))
    autostart.sync_if_moved()
    assert calls == []


def test_sync_if_moved_rewrites_when_frozen(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "C:\\New\\ShutStart.exe")
    monkeypatch.setattr(autostart, "is_enabled", lambda: True)
    monkeypatch.setattr(autostart, "get_registered_path", lambda: '"C:\\Old\\ShutStart.exe"')
    monkeypatch.setattr(autostart, "enable", lambda: calls.append(1))
    autostart.sync_if_moved()
    assert calls == [1]


def test_task_xml():
    xml = autostart_task.task_xml(["C:\\P & Q\\pythonw.exe", "D:\\r\\run.py"], "PC\\me")
    assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in xml
    assert "<RunLevel>HighestAvailable</RunLevel>" in xml
    assert "<Priority>4</Priority>" in xml
    assert xml.count("<UserId>PC\\me</UserId>") == 2
    assert "<Command>C:\\P &amp; Q\\pythonw.exe</Command>" in xml
    assert '<Arguments>"D:\\r\\run.py"</Arguments>' in xml
    assert "<Arguments>" not in autostart_task.task_xml(["C:\\a.exe"], "u")


# -------------------- winutil --------------------
def test_is_console_exe():
    assert winutil.is_console_exe(sys.executable.replace("pythonw.exe", "python.exe"))
    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    assert not winutil.is_console_exe(pythonw)
    assert not winutil.is_console_exe(__file__)


def test_current_user_sam():
    assert "\\" in winutil.current_user_sam()


@pytest.mark.parametrize("suffix", [".exe", ".lnk", ".bat", ".cmd"])
@pytest.mark.parametrize("success", [False, True])
def test_elevated_launch_respects_unchecked_admin(tmp_path, monkeypatch, suffix, success):
    target = tmp_path / ("A B" + suffix)
    target.touch()
    calls = []
    monkeypatch.setattr(winutil, "is_elevated", lambda: True)

    def desktop(*args, **kwargs):
        calls.append((args, kwargs))
        return success

    def forbidden(*args, **kwargs):
        pytest.fail("unchecked admin must never launch with the current elevated token")

    monkeypatch.setattr(winutil, "spawn_as_desktop_user", desktop)
    monkeypatch.setattr(winutil, "shell_execute", forbidden)
    monkeypatch.setattr(launcher.subprocess, "Popen", forbidden)
    args = '--config "C:\\x y\\z.yaml"'
    outcome = launcher.launch_one({"exe_path": str(target), "args": args}, False)
    assert outcome == ("launched" if success else "failed")
    assert len(calls) == 1
    if suffix == ".exe":
        assert calls[0][0][0] == str(target)
        assert calls[0][0][1] == launcher.build_cmdline(str(target), args)
    else:
        helper = autostart.launch_argv() + [
            "--shell-launch", str(target), f"--shell-args={args}", f"--shell-cwd={tmp_path}"
        ]
        assert calls[0][0][1] == launcher.subprocess.list2cmdline(helper)
        assert calls[0][1] == {"wait_timeout_ms": 30000}


@pytest.mark.parametrize("result, exitcode", [(33, 0), (5, 1), (2, 1)])
def test_shell_helper_returns_shell_result_without_gui(monkeypatch, result, exitcode):
    from shutstart import __main__ as entry

    def forbidden():
        pytest.fail("helper must bypass configuration, logging and single-instance UI")

    monkeypatch.setattr(entry, "_setup_logging", forbidden)
    monkeypatch.setattr(winutil, "is_elevated", lambda: False)
    calls = []
    monkeypatch.setattr(winutil, "shell_execute", lambda *args: calls.append(args) or result)
    assert entry.main([
        "--shell-launch", r"C:\A B\x.lnk", '--shell-args=--name "a b"',
        "--shell-cwd=C:\\A B",
    ]) == exitcode
    assert calls == [("open", r"C:\A B\x.lnk", '--name "a b"', r"C:\A B")]


def test_shell_helper_refuses_elevated_token(monkeypatch):
    from shutstart import __main__ as entry

    monkeypatch.setattr(winutil, "is_elevated", lambda: True)
    monkeypatch.setattr(winutil, "shell_execute", lambda *args: pytest.fail("must not launch"))
    assert entry.main(["--shell-launch", "x.lnk"]) == 1


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_autostart_disable_ignores_only_missing_values(monkeypatch, error):
    def fail(*args):
        raise error("test")

    monkeypatch.setattr(autostart.winreg, "OpenKey", fail)
    if error is PermissionError:
        with pytest.raises(error):
            autostart.disable()
    else:
        autostart.disable()


def test_autostart_enable_creates_missing_run_key(monkeypatch):
    from unittest.mock import MagicMock

    key = MagicMock()
    monkeypatch.setattr(autostart.winreg, "CreateKeyEx", key)
    write = MagicMock()
    monkeypatch.setattr(autostart.winreg, "SetValueEx", write)
    autostart.enable()
    assert key.call_args.args[1] == autostart.RUN_KEY
    assert write.call_args.args[-1] == autostart.launch_command()
