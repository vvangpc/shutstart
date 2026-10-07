import sys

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
