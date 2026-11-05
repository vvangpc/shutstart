"""Behaviour of the boot dialog and settings window, with every system call replaced."""
from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from shutstart import (  # noqa: E402
    autostart,
    autostart_task,
    config,
    killer,
    launcher,
    startup_inventory,
    winutil,
)
from shutstart.gui import main_dialog, process_picker  # noqa: E402
from shutstart.gui.main_dialog import MainDialog  # noqa: E402
from shutstart.gui.settings_dialog import SettingsDialog, apply_autostart  # noqa: E402


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def close_item(item_id, name="Anydesk", procs=("AnyDesk.exe",), default=True):
    return {"id": item_id, "display_name": name, "process_names": list(procs), "default_checked": default}


def start_item(item_id, path, name="Tool", default=True, admin=False):
    return {"id": item_id, "display_name": name, "exe_path": str(path), "args": "", "working_dir": "",
            "default_checked": default, "default_admin": admin}


class FakeSystem:
    """Replaces everything the interface touches outside the process."""

    def __init__(self):
        self.counts = {}
        self.killed = []
        self.kill_report = {}
        self.launched = []
        self.launch_outcome = {}


@pytest.fixture
def system(app, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    fake = FakeSystem()

    def scan(items):
        items = list(items)
        return killer.ScanResult(by_id={i["id"]: [object()] * fake.counts.get(i["id"], 0) for i in items})

    def kill(names):
        fake.killed.append(set(names))
        for key, report in fake.kill_report.items():
            if key in names:
                if isinstance(report, Exception):
                    raise report
                return report
        return killer.KillReport(killed=2)

    def launch(item, as_admin, hwnd=None):
        fake.launched.append((item["id"], as_admin))
        return fake.launch_outcome.get(item["id"], "launched")

    monkeypatch.setattr(killer, "scan", scan)
    monkeypatch.setattr(killer, "kill_by_names", kill)
    monkeypatch.setattr(launcher, "launch_one", launch)
    monkeypatch.setattr(winutil, "is_elevated", lambda: False)
    monkeypatch.setattr(autostart_task, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "enable", lambda: None)
    monkeypatch.setattr(autostart, "disable", lambda: None)
    monkeypatch.setattr(startup_inventory, "enumerate_entries", lambda elevated=None: [])
    return fake


def write_config(**changes):
    cfg = config.default_config()
    cfg.update(changes)
    config.save(cfg)


def wait_until(condition, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        QApplication.processEvents()
        QTest.qWait(10)


def finish(dialog):
    dialog._exit_timer.stop()
    dialog._state = main_dialog._DONE
    dialog.done(QDialog.Rejected)


def test_button_says_what_will_happen(system, tmp_path):
    exe = tmp_path / "tool.exe"
    exe.write_text("")
    system.counts = {"a1": 2, "a2": 1}
    write_config(
        a_list=[close_item("a1"), close_item("a2", "UU", ("UU.exe",), default=False), close_item("a3", "Off", ("off.exe",))],
        b_list=[start_item("b1", exe)],
    )
    dlg = MainDialog()
    assert dlg._run_btn.text() == "关闭 1 项，启动 1 项"
    assert dlg._close_rows["a3"].check.isEnabled() is False
    dlg._close_rows["a2"].check.click()
    assert dlg._run_btn.text() == "关闭 2 项，启动 1 项"
    dlg._close_rows["a1"].check.click()
    dlg._close_rows["a2"].check.click()
    dlg._start_rows[0].check.click()
    assert dlg._run_btn.text() == "未选择项目"
    assert not dlg._run_btn.isEnabled()
    finish(dlg)


def test_late_process_is_checked_and_flagged(system):
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    assert dlg.picked_close() == []
    dlg._apply_scan({"a1": 2})
    assert [i["id"] for i in dlg.picked_close()] == ["a1"]
    assert dlg._close_rows["a1"].property("fresh") is True
    finish(dlg)


def test_manual_choice_survives_process_restart(system):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    dlg._close_rows["a1"].check.click()
    assert dlg.picked_close() == []
    dlg._apply_scan({"a1": 0})
    dlg._apply_scan({"a1": 3})
    assert dlg.picked_close() == []
    assert dlg._close_rows["a1"].check.isChecked() is False
    finish(dlg)


def test_untouched_unchecked_default_stays_unchecked_when_detected(system):
    write_config(a_list=[close_item("a1", default=False)])
    dlg = MainDialog()
    dlg._apply_scan({"a1": 1})
    assert dlg.picked_close() == []
    assert dlg._close_rows["a1"].property("fresh") is not True
    finish(dlg)


def test_missing_program_cannot_be_selected(system, tmp_path):
    write_config(b_list=[start_item("b1", tmp_path / "gone.exe")])
    dlg = MainDialog()
    row = dlg._start_rows[0]
    assert row.missing and not row.check.isEnabled()
    assert dlg.picked_start() == []
    finish(dlg)


def test_changing_a_selection_restarts_the_countdown(system):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")], countdown_seconds=60)
    dlg = MainDialog()
    dlg._seconds_left = 12
    dlg._close_rows["a1"].check.click()
    assert dlg._seconds_left == 60
    finish(dlg)


def test_countdown_cancel_closes_without_doing_anything(system):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")], countdown_action="cancel")
    dlg = MainDialog()
    dlg._seconds_left = 1
    dlg._tick()
    assert dlg.result() == QDialog.Rejected
    assert system.killed == []


def test_countdown_execute_runs_once(system):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")], countdown_action="execute")
    dlg = MainDialog()
    dlg._seconds_left = 1
    dlg._tick()
    dlg._run()
    dlg._tick()
    wait_until(lambda: dlg._state == main_dialog._DONE)
    assert system.killed == [{"anydesk"}]
    finish(dlg)


def test_countdown_execute_with_nothing_selected_cancels(system):
    write_config(a_list=[close_item("a1")], countdown_action="execute")
    dlg = MainDialog()
    dlg._seconds_left = 1
    dlg._tick()
    assert dlg.result() == QDialog.Rejected
    assert system.killed == []


def test_countdown_waits_while_settings_are_open(system):
    write_config(a_list=[close_item("a1")], countdown_seconds=60)
    dlg = MainDialog()
    dlg._countdown_paused = True
    dlg._tick()
    assert dlg._seconds_left == 60
    dlg._countdown_paused = False
    finish(dlg)


def test_run_reports_each_item(system, tmp_path):
    exes = [tmp_path / f"{n}.exe" for n in "abc"]
    for exe in exes:
        exe.write_text("")
    system.counts = {"a1": 2, "a2": 3}
    system.kill_report = {"sunlogin": killer.KillReport(killed=2, failed=1)}
    system.launch_outcome = {"b2": "uac_denied", "b3": "failed"}
    write_config(
        a_list=[close_item("a1"), close_item("a2", "向日葵", ("Sunlogin.exe",))],
        b_list=[
            start_item("b1", exes[0]),
            start_item("b2", exes[1], "Clash", admin=True),
            start_item("b3", exes[2], "Broken"),
        ],
    )
    dlg = MainDialog()
    dlg._run()
    wait_until(lambda: dlg._state == main_dialog._DONE)
    assert system.launched == [("b1", False), ("b2", True), ("b3", False)]
    assert [(r.status, r.message) for r in dlg._results_close] == [
        ("ok", "已关闭 2 个进程"),
        ("bad", "已关闭 2 个进程，1 个仍在运行"),
    ]
    assert [r.status for r in dlg._results_start] == ["ok", "skip", "bad"]
    assert dlg._exit_left == main_dialog.EXIT_SECONDS_ISSUES
    assert dlg._hint_button.text() == "去开启"
    finish(dlg)


def test_all_good_exits_quickly(system):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    dlg._run()
    wait_until(lambda: dlg._state == main_dialog._DONE)
    assert dlg._exit_left == main_dialog.EXIT_SECONDS_OK
    assert not hasattr(dlg, "_hint_button")
    for _ in range(main_dialog.EXIT_SECONDS_OK):
        dlg._exit_tick()
    assert dlg.result() == QDialog.Accepted


def test_kill_error_is_reported_not_swallowed(system):
    system.counts = {"a1": 1}
    system.kill_report = {"anydesk": RuntimeError("boom")}
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    dlg._run()
    wait_until(lambda: dlg._state == main_dialog._DONE)
    assert dlg._results_close[0].status == "bad"
    finish(dlg)


def test_window_cannot_close_while_running(system, monkeypatch):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    dlg._state = main_dialog._RUNNING
    dlg.reject()
    assert dlg.result() == 0 and dlg._state == main_dialog._RUNNING
    assert dlg.close() is False
    finish(dlg)


def test_scan_failure_keeps_the_dialog_usable(system, monkeypatch):
    def broken(items):
        raise RuntimeError("psutil")

    monkeypatch.setattr(killer, "scan", broken)
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()
    assert dlg.picked_close() == []
    finish(dlg)


# ---- settings ------------------------------------------------------------


def test_cancel_writes_nothing(system):
    write_config(a_list=[close_item("a1")])
    before = config.config_path().read_text(encoding="utf-8")
    dlg = SettingsDialog()
    dlg.close_pane.current()["display_name"] = "changed"
    dlg.close_pane.delete_current()
    dlg.general.countdown.setChecked(False)
    dlg.size()
    original = json.loads(before)
    dlg.reject()
    after = json.loads(config.config_path().read_text(encoding="utf-8"))
    after.pop("window_state"), original.pop("window_state")
    assert after == original


def test_save_keeps_fields_and_merges_onto_fresh_config(system):
    write_config(a_list=[{**close_item("a1"), "extra": 1}], theme="mac")
    dlg = SettingsDialog()
    config.update({"show_service_startups": True})
    dlg.general.action.button_for("execute").click()
    dlg.general.slider.setValue(124)
    dlg.save()
    saved = config.load()
    assert dlg.result() == QDialog.Accepted
    assert saved["countdown_action"] == "execute"
    assert saved["countdown_seconds"] == 120
    assert saved["show_service_startups"] is True
    assert saved["theme"] == "mac"
    assert saved["a_list"][0]["extra"] == 1


def test_untouched_seconds_value_is_kept(system):
    write_config(countdown_seconds=45)
    dlg = SettingsDialog()
    dlg.save()
    assert config.load()["countdown_seconds"] == 45


def test_add_edit_reorder_and_delete_items(system):
    write_config(a_list=[close_item("a1", "First"), close_item("a2", "Second")])
    dlg = SettingsDialog()
    pane = dlg.close_pane
    pane.move(1)
    assert [i["id"] for i in pane.items] == ["a2", "a1"]
    assert pane.current()["id"] == "a1"
    pane.add_item()
    pane.name_edit.setText("Third")
    pane.name_edit.textEdited.emit("Third")
    pane.proc_edit.setText("third.exe")
    pane._add_typed()
    pane.proc_edit.setText("THIRD")
    pane._add_typed()
    assert pane.current()["process_names"] == ["third.exe"]
    new_id = pane.current()["id"]
    pane.list.setCurrentRow(0)
    pane.delete_current()
    dlg.save()
    assert [i["id"] for i in config.load()["a_list"]] == ["a1", new_id]


def test_process_input_stays_inside_box_when_chips_wrap(system):
    long_names = ["SunloginClient.exe", "SunloginRemoteDesk.exe", "awesun_guard_process.exe"]
    write_config(a_list=[close_item("a1"), close_item("a2", "Long", long_names)])
    dlg = SettingsDialog()
    dlg.show()
    dlg.show_page("close")
    pane = dlg.close_pane
    pane.list.setCurrentRow(1)
    for _ in range(5):
        QApplication.processEvents()
    assert pane.proc_edit.isVisible()
    assert pane.proc_edit.geometry().bottom() < pane._chips.height()
    assert pane.proc_edit.geometry().y() > 10  # Wrapped below the chips.
    dlg.reject()


def test_item_without_process_name_blocks_save(system):
    write_config()
    dlg = SettingsDialog()
    dlg.show_page("close")
    dlg.close_pane.add_item()
    dlg.close_pane.current()["display_name"] = "NoProc"
    dlg.show_page("general")
    dlg.save()
    assert dlg.result() == 0
    assert dlg.current_page() == "close"
    assert "NoProc" in dlg.message.text()
    assert config.load()["a_list"] == []
    dlg.reject()


def test_blank_rows_are_dropped_and_names_filled_in(system):
    write_config()
    dlg = SettingsDialog()
    dlg.close_pane.add_item()
    dlg.close_pane.add_item()
    dlg.close_pane.current()["process_names"] = ["ToDesk.exe"]
    dlg.start_pane.add_item()
    dlg.start_pane.current()["exe_path"] = r"C:\Apps\My Tool.exe"
    dlg.save()
    saved = config.load()
    assert [i["display_name"] for i in saved["a_list"]] == ["ToDesk"]
    assert [i["display_name"] for i in saved["b_list"]] == ["My Tool"]


def test_first_run_starts_on_close_list_and_registers_autostart(system, monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, "enable", lambda: calls.append("enable"))
    write_config()
    dlg = SettingsDialog(banner="欢迎")
    assert dlg.current_page() == "close"
    assert dlg.general.auto.isChecked() is True
    dlg.save()
    assert calls == ["enable"]


def test_unchanged_toggles_do_not_touch_autostart(system, monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, "enable", lambda: calls.append("enable"))
    monkeypatch.setattr(autostart, "disable", lambda: calls.append("disable"))
    write_config()
    dlg = SettingsDialog()
    dlg.save()
    assert calls == []


@pytest.mark.parametrize(
    "task_on, create_ok, delete_ok, want, expected, warned",
    [
        (False, True, True, (True, True), (True, True), False),
        (False, False, True, (True, True), (True, False), True),
        (True, True, True, (True, True), (True, True), False),
        (True, True, True, (True, False), (True, False), False),
        (True, True, False, (True, False), (True, True), True),
        (True, True, True, (False, False), (False, False), False),
        (True, True, False, (False, False), (True, True), True),
        (False, True, True, (False, False), (False, False), False),
    ],
)
def test_apply_autostart_reports_what_is_really_in_place(
    system, monkeypatch, task_on, create_ok, delete_ok, want, expected, warned
):
    monkeypatch.setattr(autostart_task, "is_enabled", lambda: task_on)
    monkeypatch.setattr(autostart_task, "create", lambda argv: create_ok)
    monkeypatch.setattr(autostart_task, "delete", lambda: delete_ok)
    auto, admin, warning = apply_autostart(*want)
    assert (auto, admin) == expected
    assert bool(warning) is warned


def test_registry_error_is_reported(system, monkeypatch):
    def denied():
        raise PermissionError("denied")

    monkeypatch.setattr(autostart, "enable", denied)
    auto, admin, warning = apply_autostart(True, False)
    assert (auto, admin) == (False, False)
    assert "denied" in warning


def test_refused_admin_is_saved_as_actual_state(system, monkeypatch):
    monkeypatch.setattr(autostart_task, "create", lambda argv: False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    write_config()
    dlg = SettingsDialog()
    dlg.general.auto.setChecked(True)
    dlg.general.admin.setChecked(True)
    dlg.save()
    saved = config.load()
    assert saved["autostart_enabled"] is True
    assert saved["autostart_admin"] is False


def entry(name, writable=True, service=False, approved="k", enabled=True):
    return {"id": name, "name": name, "source": r"HKCU\Run", "command": f"{name}.exe", "location": f"{name}.exe",
            "target_exe": f"{name}.exe", "enabled": enabled, "is_writable": writable,
            "readonly_reason": "需要管理员权限", "approved_subkey": approved, "is_service_like": service}


def test_startup_list_filters_and_locks(system, monkeypatch):
    entries = [entry("Steam"), entry("Svc", service=True), entry("Locked", writable=False), entry("Once", approved=None)]
    monkeypatch.setattr(startup_inventory, "enumerate_entries", lambda elevated=None: entries)
    write_config()
    dlg = SettingsDialog()
    dlg.show()
    pane = dlg.startup_pane
    dlg.show_page("startup")
    QApplication.processEvents()
    shown = lambda: [r.entry["name"] for r in pane._rows if r.isVisibleTo(pane)]
    assert shown() == ["Steam", "Locked", "Once"]
    assert [r.switch is not None for r in pane._rows] == [True, True, False, False]
    pane.show_services.setChecked(True)
    assert "Svc" in shown()
    assert config.load()["show_service_startups"] is True
    pane.search.setText("stea")
    assert shown() == ["Steam"]
    dlg.reject()


def test_startup_toggle_failure_reverts_switch(system, monkeypatch):
    entries = [entry("Steam")]
    monkeypatch.setattr(startup_inventory, "enumerate_entries", lambda elevated=None: entries)

    def denied(e, on):
        raise PermissionError("denied")

    monkeypatch.setattr(startup_inventory, "set_enabled", denied)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    write_config()
    dlg = SettingsDialog()
    switch = dlg.startup_pane._rows[0].switch
    switch.click()
    assert switch.isChecked() is True
    dlg.reject()


def test_startup_toggle_applies_immediately(system, monkeypatch):
    entries = [entry("Steam")]
    calls = []
    monkeypatch.setattr(startup_inventory, "enumerate_entries", lambda elevated=None: entries)
    monkeypatch.setattr(startup_inventory, "set_enabled", lambda e, on: calls.append((e["name"], on)))
    write_config()
    dlg = SettingsDialog()
    dlg.startup_pane._rows[0].switch.click()
    assert calls == [("Steam", False)]
    dlg.reject()


def test_process_picker_merges_and_keeps_existing_spelling(system, monkeypatch):
    procs = [process_picker.ProcessInfo("ToDesk.exe", 1, False), process_picker.ProcessInfo("svchost.exe", 9, True)]
    monkeypatch.setattr(process_picker, "list_processes", lambda: procs)
    picker = process_picker.ProcessPicker(["todesk", "NotRunning.exe"])
    wait_until(lambda: picker._processes)
    assert [p.name for p in picker.visible_processes()] == ["ToDesk.exe", "svchost.exe"]
    picker._show_system.setChecked(False)
    assert [p.name for p in picker.visible_processes()] == ["ToDesk.exe"]
    picker._toggle(procs[1], True)
    assert picker.names() == ["todesk", "NotRunning.exe", "svchost.exe"]
    picker.reject()


def test_list_processes_groups_by_name(monkeypatch):
    class P:
        def __init__(self, name, user):
            self.info = {"name": name, "username": user}

    rows = [P("App.exe", r"PC\me"), P("app.EXE", r"NT AUTHORITY\SYSTEM"), P("svc.exe", r"NT AUTHORITY\SYSTEM"), P("x.exe", None), P("", "a")]
    monkeypatch.setattr(process_picker.psutil, "process_iter", lambda attrs: rows)
    result = {p.name: (p.count, p.system) for p in process_picker.list_processes()}
    assert result == {"App.exe": (2, False), "svc.exe": (1, True), "x.exe": (1, True)}


def test_settings_save_refreshes_boot_dialog(system, monkeypatch):
    system.counts = {"a1": 1}
    write_config(a_list=[close_item("a1")])
    dlg = MainDialog()

    class FakeSettings:
        def exec_(self):
            config.update({"a_list": [close_item("a1", "Renamed"), close_item("a2", "New", ("n.exe",))], "countdown_seconds": 90})
            return QDialog.Accepted

    monkeypatch.setattr(dlg, "_settings_dialog", lambda: FakeSettings())
    dlg._open_settings()
    assert set(dlg._close_rows) == {"a1", "a2"}
    assert dlg._close_rows["a1"].name.text() == "Renamed"
    assert dlg._seconds_left == 90
    assert dlg._countdown_paused is False
    finish(dlg)


def test_unreadable_config_is_shown_even_if_log_is_locked(system, monkeypatch):
    from shutstart import __main__ as entry, app as app_module, single_instance

    class FakeInstance:
        is_primary = True

        def listen(self):
            pass

        def close(self):
            pass

    def locked():
        raise OSError("log locked")

    def unreadable():
        raise OSError("config locked")

    shown = []
    monkeypatch.setattr(entry, "_setup_logging", locked)
    monkeypatch.setattr(config, "load", unreadable)
    monkeypatch.setattr(app_module, "create_app", lambda argv: QApplication.instance())
    monkeypatch.setattr(single_instance, "SingleInstance", FakeInstance)
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, text: shown.append(text))
    assert entry.main([]) == 1
    assert "config locked" in shown[0]


def test_rendering_every_page_does_not_crash(system, tmp_path, monkeypatch):
    system.counts = {"a1": 2}
    monkeypatch.setattr(startup_inventory, "enumerate_entries", lambda elevated=None: [entry("Steam")])
    write_config(a_list=[close_item("a1")], b_list=[start_item("b1", tmp_path / "gone.exe")])
    dlg = MainDialog()
    assert not dlg.grab().isNull()
    settings = SettingsDialog(parent=dlg)
    for page in SettingsDialog.PAGES:
        settings.show_page(page)
        assert not settings.grab().isNull()
    settings.reject()
    finish(dlg)
