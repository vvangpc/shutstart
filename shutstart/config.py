"""Read/write %APPDATA%\\ShutStart\\config.json with atomic save."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CONFIG_VERSION = 5
DEFAULT_THEME = "claude"
VALID_THEMES = {"claude", "mac"}

# Countdown range — UI auto-cancel timer for the main boot dialog.
COUNTDOWN_MIN = 30
COUNTDOWN_MAX = 600
DEFAULT_COUNTDOWN_SECONDS = 60

# What happens when the countdown reaches zero.
COUNTDOWN_CANCEL = "cancel"    # close without doing anything
COUNTDOWN_EXECUTE = "execute"  # run the checked items, as if 确认 was clicked
VALID_COUNTDOWN_ACTIONS = {COUNTDOWN_CANCEL, COUNTDOWN_EXECUTE}


def appdata_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    d = Path(base) / "ShutStart"
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return appdata_dir() / "config.json"


def log_path() -> Path:
    return appdata_dir() / "shutstart.log"


def default_config() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "autostart_enabled": True,
        "autostart_admin": False,
        "theme": DEFAULT_THEME,
        "window_state": {},
        "countdown_enabled": True,
        "countdown_seconds": DEFAULT_COUNTDOWN_SECONDS,
        "countdown_action": COUNTDOWN_CANCEL,
        "a_list": [],
        "b_list": [],
        "show_service_startups": False,
    }


def clamp_countdown(value: Any) -> int:
    """Coerce an arbitrary value into the valid countdown range."""
    try:
        v = int(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_COUNTDOWN_SECONDS
    return max(COUNTDOWN_MIN, min(COUNTDOWN_MAX, v))


def new_item_id(prefix: str) -> str:
    """A fresh, collision-free item id (ids are internal; names may repeat)."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _quarantine(p: Path) -> None:
    """Move an unreadable config aside so the user's lists can be recovered by hand."""
    backup = p.with_name(
        f"config.corrupt-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.json"
    )
    try:
        os.replace(p, backup)
        log.warning("config.json was corrupt; moved to %s and reset to defaults", backup)
    except OSError:
        log.exception("Failed to back up corrupt config %s", p)
        raise


def load() -> dict[str, Any]:
    p = config_path()
    try:
        with p.open("r", encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = default_config()
        save(cfg)
        return cfg
    except OSError:
        # Transient read failure (locked by AV, etc.): don't overwrite the file.
        log.exception("Failed to read %s; preserving the original config", p)
        raise
    except (json.JSONDecodeError, UnicodeDecodeError):
        _quarantine(p)
        cfg = default_config()
        save(cfg)
        return cfg
    if not isinstance(cfg, dict):
        _quarantine(p)
        cfg = default_config()
        save(cfg)
        return cfg
    return _migrate(cfg)


def save(cfg: dict[str, Any]) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="config.", suffix=".json.tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _clean_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [it for it in raw if isinstance(it, dict)]


def _ensure_unique_ids(items: list[dict[str, Any]], prefix: str, seen: set[str]) -> None:
    """Give every item a non-empty id not used by any other A/B item.

    Older builds derived ids from the display name, so "ToDesk" added twice
    (or "UU 远程" next to "UU远程") collided and one row's processes were
    silently ignored by the live scan.
    """
    for item in items:
        iid = item.get("id")
        if not isinstance(iid, str) or not iid or iid in seen:
            iid = new_item_id(prefix)
            while iid in seen:
                iid = new_item_id(prefix)
            item["id"] = iid
        seen.add(iid)


def _migrate(cfg: dict[str, Any]) -> dict[str, Any]:
    cfg.setdefault("version", CONFIG_VERSION)
    cfg.setdefault("autostart_enabled", True)
    cfg.setdefault("autostart_admin", False)
    cfg["a_list"] = _clean_items(cfg.get("a_list"))
    cfg["b_list"] = _clean_items(cfg.get("b_list"))

    # v1 → v2: add theme + window_state with safe defaults.
    theme = cfg.get("theme")
    if not isinstance(theme, str) or theme not in VALID_THEMES:
        cfg["theme"] = DEFAULT_THEME
    if not isinstance(cfg.get("window_state"), dict):
        cfg["window_state"] = {}

    # v2 → v3: add countdown auto-cancel.
    cfg.setdefault("countdown_enabled", True)
    cfg["countdown_seconds"] = clamp_countdown(
        cfg.get("countdown_seconds", DEFAULT_COUNTDOWN_SECONDS)
    )

    # v3 → v4: add startup-manager filter preference.
    if not isinstance(cfg.get("show_service_startups"), bool):
        cfg["show_service_startups"] = False

    # v4 → v5: countdown can auto-execute instead of auto-cancel; unique ids.
    action = cfg.get("countdown_action")
    if not isinstance(action, str) or action not in VALID_COUNTDOWN_ACTIONS:
        cfg["countdown_action"] = COUNTDOWN_CANCEL

    for key in ("autostart_enabled", "autostart_admin", "countdown_enabled"):
        if not isinstance(cfg.get(key), bool):
            cfg[key] = False

    for item in cfg["a_list"] + cfg["b_list"]:
        if not isinstance(item.get("display_name"), str):
            item["display_name"] = "(未命名)"
        if not isinstance(item.get("default_checked", True), bool):
            item["default_checked"] = False

    for item in cfg["a_list"]:
        item.setdefault("default_checked", True)
        names = item.get("process_names")
        if isinstance(names, str):
            names = [names]
        elif not isinstance(names, list):
            names = []
        item["process_names"] = [n for n in names if isinstance(n, str)]
    for item in cfg["b_list"]:
        item.setdefault("default_checked", True)
        item.setdefault("default_admin", False)
        if not isinstance(item["default_admin"], bool):
            item["default_admin"] = False
        for key in ("exe_path", "args", "working_dir"):
            if not isinstance(item.get(key), str):
                item[key] = ""

    seen: set[str] = set()
    _ensure_unique_ids(cfg["a_list"], "a", seen)
    _ensure_unique_ids(cfg["b_list"], "b", seen)

    cfg["version"] = CONFIG_VERSION
    return cfg


def get_window_size(cfg: dict[str, Any], dialog_name: str) -> tuple[int, int] | None:
    """Return (width, height) for the named dialog if remembered, else None."""
    ws = cfg.get("window_state")
    if not isinstance(ws, dict):
        return None
    size = ws.get(dialog_name)
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        return None
    try:
        w, h = int(size[0]), int(size[1])
    except (TypeError, ValueError, OverflowError):
        return None
    if w < 200 or h < 150 or w > 8000 or h > 6000:
        return None
    return w, h


def update(changes: dict[str, Any]) -> dict[str, Any]:
    """Re-read config.json, apply ``changes`` on top and save.

    Dialogs hold a snapshot from when they opened; saving that snapshot whole
    would roll back anything written meanwhile (e.g. the startup manager's
    filter checkbox or window sizes). Always merge onto a fresh read instead.
    """
    cfg = load()
    cfg.update(changes)
    save(cfg)
    return cfg


def set_window_size(dialog_name: str, width: int, height: int) -> None:
    """Persist a dialog size to config.json (re-reads to avoid clobbering)."""
    cfg = load()
    ws = cfg.get("window_state")
    if not isinstance(ws, dict):
        ws = {}
        cfg["window_state"] = ws
    ws[dialog_name] = [int(width), int(height)]
    save(cfg)
