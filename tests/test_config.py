import json
from pathlib import Path

import pytest

from shutstart import config


def _write(appdata, data):
    d = appdata / "ShutStart"
    d.mkdir(exist_ok=True)
    (d / "config.json").write_text(
        data if isinstance(data, str) else json.dumps(data), encoding="utf-8"
    )


def test_fresh_load_writes_defaults(appdata):
    cfg = config.load()
    assert cfg["version"] == config.CONFIG_VERSION
    assert cfg["countdown_action"] == config.COUNTDOWN_CANCEL
    assert (appdata / "ShutStart" / "config.json").exists()


def test_corrupt_config_is_backed_up_not_lost(appdata):
    _write(appdata, '{"a_list": [ broken')
    cfg = config.load()
    assert cfg["a_list"] == []
    backups = list((appdata / "ShutStart").glob("config.corrupt-*.json"))
    assert len(backups) == 1
    assert "broken" in backups[0].read_text(encoding="utf-8")


def test_non_dict_config_is_backed_up(appdata):
    _write(appdata, "[1, 2, 3]")
    cfg = config.load()
    assert isinstance(cfg, dict)
    assert list((appdata / "ShutStart").glob("config.corrupt-*.json"))


def test_migrate_tolerates_malformed_lists(appdata):
    _write(appdata, {"a_list": None, "b_list": ["junk", {"display_name": "x"}]})
    cfg = config.load()
    assert cfg["a_list"] == []
    assert len(cfg["b_list"]) == 1
    assert cfg["b_list"][0]["id"]


def test_migrate_makes_duplicate_ids_unique(appdata):
    # Older builds slugified the display name, so these collided.
    _write(
        appdata,
        {
            "a_list": [
                {"id": "uu", "display_name": "UU 远程", "process_names": ["uu.exe"]},
                {"id": "uu", "display_name": "UU远程", "process_names": ["uuservice"]},
            ],
            "b_list": [{"id": "uu", "display_name": "UU", "exe_path": "x"}],
        },
    )
    cfg = config.load()
    ids = [it["id"] for it in cfg["a_list"] + cfg["b_list"]]
    assert len(set(ids)) == 3
    assert ids[0] == "uu"  # first owner keeps its id


def test_migrate_normalizes_process_names(appdata):
    _write(appdata, {"a_list": [{"id": "a", "process_names": "AnyDesk.exe"}]})
    cfg = config.load()
    assert cfg["a_list"][0]["process_names"] == ["AnyDesk.exe"]


def test_invalid_countdown_action_falls_back(appdata):
    _write(appdata, {"countdown_action": "explode", "countdown_seconds": 5})
    cfg = config.load()
    assert cfg["countdown_action"] == config.COUNTDOWN_CANCEL
    assert cfg["countdown_seconds"] == config.COUNTDOWN_MIN


def test_update_merges_onto_fresh_read(appdata):
    stale = config.load()
    # Something else (e.g. the startup manager) saves meanwhile.
    config.update({"show_service_startups": True})
    config.set_window_size("startup_manager", 900, 500)
    # The settings dialog then saves only its own fields.
    config.update({"theme": "mac", "a_list": stale["a_list"]})
    cfg = config.load()
    assert cfg["theme"] == "mac"
    assert cfg["show_service_startups"] is True
    assert cfg["window_state"]["startup_manager"] == [900, 500]


def test_new_item_ids_are_unique():
    assert len({config.new_item_id("a") for _ in range(200)}) == 200


@pytest.mark.parametrize("operation", [
    lambda: config.update({"theme": "mac"}),
    lambda: config.set_window_size("main", 800, 600),
])
def test_read_failure_cannot_overwrite_config(appdata, monkeypatch, operation):
    _write(appdata, {"a_list": [{"display_name": "keep me"}]})
    path = config.config_path()
    original = path.read_bytes()
    real_open = Path.open

    def locked(p, *args, **kwargs):
        if p == path:
            raise PermissionError("temporarily locked")
        return real_open(p, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", locked)
        with pytest.raises(PermissionError):
            operation()
    assert path.read_bytes() == original


def test_failed_backup_does_not_replace_corrupt_file(appdata, monkeypatch):
    _write(appdata, "{recoverable fragment")
    path = config.config_path()
    original = path.read_bytes()
    real_replace = config.os.replace

    def fail_backup(src, dst):
        if Path(src) == path:
            raise PermissionError("backup denied")
        return real_replace(src, dst)

    monkeypatch.setattr(config.os, "replace", fail_backup)
    with pytest.raises(PermissionError):
        config.load()
    assert path.read_bytes() == original


def test_multiple_corrupt_files_keep_distinct_backups(appdata, monkeypatch):
    monkeypatch.setattr(config.time, "strftime", lambda _: "same-second")
    for fragment in ("{first", "{second"):
        _write(appdata, fragment)
        config.load()
    backups = (appdata / "ShutStart").glob("config.corrupt-*.json")
    assert {p.read_text() for p in backups} == {"{first", "{second"}


def test_malformed_fields_are_safe_for_ui(appdata):
    _write(appdata, {
        "theme": [], "countdown_action": {}, "countdown_seconds": float("inf"),
        "autostart_admin": "false", "countdown_enabled": "true",
        "a_list": [{"display_name": 12, "default_checked": "false"}],
        "b_list": [{"exe_path": [], "args": 42, "working_dir": {}, "default_admin": "false"}],
    })
    cfg = config.load()
    assert cfg["theme"] == config.DEFAULT_THEME
    assert cfg["countdown_action"] == config.COUNTDOWN_CANCEL
    assert cfg["countdown_seconds"] == config.DEFAULT_COUNTDOWN_SECONDS
    assert cfg["autostart_admin"] is False
    assert cfg["countdown_enabled"] is False
    assert cfg["a_list"][0]["default_checked"] is False
    assert cfg["a_list"][0]["display_name"] == "(未命名)"
    b = cfg["b_list"][0]
    assert b["exe_path"] == b["args"] == b["working_dir"] == ""
    assert b["default_admin"] is False
    assert config.get_window_size({"window_state": {"main": [float("inf"), 400]}}, "main") is None


def test_atomic_save_failure_keeps_original_and_cleans_temp(appdata, monkeypatch):
    config.load()
    path = config.config_path()
    original = path.read_bytes()

    def fail_replace(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(config.os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        config.update({"theme": "mac"})
    assert path.read_bytes() == original
    assert not list(path.parent.glob("*.tmp"))
