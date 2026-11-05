"""The boot dialog: pick what to close and start, then show per-item results."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from PyQt5.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import QDialog, QMessageBox, QSizePolicy, QStackedWidget, QWidget

from .. import config, killer, launcher, winutil
from . import theme, widgets as w

log = logging.getLogger(__name__)

SCAN_INTERVAL_MS = 2000
FRESH_MS = 4000
LOW_SECONDS = 10
EXIT_SECONDS_OK = 3
EXIT_SECONDS_ISSUES = 8

_IDLE, _RUNNING, _DONE = "idle", "running", "done"


@dataclass
class ItemResult:
    name: str
    status: str  # "ok" | "bad" | "skip"
    message: str
    processes_left: bool = False


class _ScanThread(QThread):
    scanned = pyqtSignal(object)

    def __init__(self, items: list[dict], parent=None):
        super().__init__(parent)
        self._items = items

    def run(self) -> None:
        try:
            result = killer.scan(self._items)
            self.scanned.emit({item_id: len(p) for item_id, p in result.by_id.items()})
        except Exception:
            log.exception("Process scan failed")


def close_result(item: dict) -> ItemResult:
    """Terminate one close item and describe what happened."""
    name = item.get("display_name", "")
    try:
        report = killer.kill_by_names(killer.item_names(item))
    except Exception:
        log.exception("Closing %r failed", name)
        return ItemResult(name, "bad", "关闭时出错，详情见日志")
    if report.failed:
        return ItemResult(
            name, "bad", f"已关闭 {report.killed} 个进程，{report.failed} 个仍在运行",
            processes_left=True,
        )
    if report.error:
        return ItemResult(name, "bad", "关闭时出错，详情见日志")
    if not report.killed:
        return ItemResult(name, "ok", "进程已经退出")
    return ItemResult(name, "ok", f"已关闭 {report.killed} 个进程")


def start_result(item: dict, as_admin: bool, hwnd: int | None) -> ItemResult:
    """Launch one start item and describe what happened."""
    name = item.get("display_name", "")
    try:
        outcome = launcher.launch_one(item, as_admin, hwnd)
    except Exception:
        log.exception("Starting %r failed", name)
        outcome = "failed"
    if outcome == "launched":
        return ItemResult(name, "ok", "已以管理员身份启动" if as_admin else "已启动")
    if outcome == "uac_denied":
        return ItemResult(name, "skip", "UAC 确认被拒绝，未启动")
    if outcome == "missing":
        return ItemResult(name, "skip", "找不到程序文件，已跳过")
    return ItemResult(name, "bad", "启动失败，详情见日志")


class _KillThread(QThread):
    finished_items = pyqtSignal(object)

    def __init__(self, items: list[dict], parent=None):
        super().__init__(parent)
        self._items = items

    def run(self) -> None:
        self.finished_items.emit([close_result(item) for item in self._items])


class _ClickRow(QWidget):
    """A row whose whole left side toggles its checkbox."""

    check: w.Check

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
            self.check.click()


class CloseRow(_ClickRow):
    toggled_by_user = pyqtSignal(str, bool)

    def __init__(self, item: dict, default_checked: bool):
        super().__init__()
        w.styled(self, "row", hover=True)
        self.item_id = item["id"]
        self.setMinimumHeight(54)
        lay = w.hbox(self, (20, 8, 20, 8), 12)
        self.check = w.Check(tone="close")
        self.check.setAccessibleName(item.get("display_name", ""))
        self.check.clicked.connect(lambda on: self.toggled_by_user.emit(self.item_id, on))
        lay.addWidget(self.check)

        text = w.vbox()
        top = w.hbox(spacing=7)
        self.name = w.label(item.get("display_name", ""), "name")
        self.tag = w.label("刚检测到", "tagClose")
        self.tag.hide()
        top.addWidget(self.name)
        top.addWidget(self.tag)
        top.addStretch(1)
        text.addLayout(top)
        self.procs = w.ElidedLabel("  ".join(item.get("process_names", [])), "mono")
        text.addWidget(self.procs)
        lay.addLayout(text, 1)

        self.count_label = w.label("未运行", "countOff")
        self.count_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.dot = w.label()
        self.dot.setFixedSize(6, 6)
        lay.addWidget(self.dot)
        lay.addWidget(self.count_label)
        self.show_state(0, default_checked, False)

    def show_state(self, count: int, checked: bool, fresh: bool) -> None:
        running = count > 0
        self.check.setEnabled(running)
        self.check.setChecked(running and checked)
        self.check.setCursor(Qt.PointingHandCursor if running else Qt.ArrowCursor)
        self.tag.setVisible(fresh)
        self.count_label.setText(f"{count} 个进程" if running else "未运行")
        for widget, role in (
            (self.name, "name" if running else "nameOff"),
            (self.procs, "mono" if running else "monoOff"),
            (self.count_label, "count" if running else "countOff"),
        ):
            if widget.property("role") != role:
                w.set_prop(widget, "role", role)
        color = theme.CLOSE if running else theme.LINE2
        self.dot.setStyleSheet(f"background:{color};border-radius:3px;")
        if self.property("fresh") != fresh:
            w.set_prop(self, "fresh", fresh)


class StartRow(_ClickRow):
    changed_by_user = pyqtSignal()

    def __init__(self, item: dict):
        super().__init__()
        w.styled(self, "row", hover=True)
        self.item = item
        self.missing = not launcher.target_exists(item)
        self.setMinimumHeight(54)
        lay = w.hbox(self, (20, 8, 20, 8), 12)
        self.check = w.Check(tone="start")
        self.check.setAccessibleName(item.get("display_name", ""))
        self.check.setChecked(bool(item.get("default_checked", True)) and not self.missing)
        self.check.setEnabled(not self.missing)
        self.check.clicked.connect(lambda _: self.changed_by_user.emit())
        lay.addWidget(self.check)

        text = w.vbox()
        top = w.hbox(spacing=7)
        top.addWidget(w.label(item.get("display_name", ""), "nameOff" if self.missing else "name"))
        if self.missing:
            top.addWidget(w.label("找不到程序", "tagWarn"))
        top.addStretch(1)
        text.addLayout(top)
        text.addWidget(w.ElidedLabel(item.get("exe_path", ""), "monoOff" if self.missing else "mono"))
        lay.addLayout(text, 1)

        self.admin = w.button("管理员", "adm")
        self.admin.setCheckable(True)
        self.admin.setToolTip("以管理员身份启动")
        self.admin.setChecked(bool(item.get("default_admin", False)))
        self.admin.setIconSize(QSize(13, 13))
        self.admin.toggled.connect(self._admin_toggled)
        self.admin.clicked.connect(lambda _: self.changed_by_user.emit())
        self._admin_toggled(self.admin.isChecked())
        self.admin.setVisible(not self.missing)
        lay.addWidget(self.admin)

    def _admin_toggled(self, on: bool) -> None:
        self.admin.setIcon(w.icon("shield", theme.WARN if on else theme.INK3, 13))

    def selected(self) -> bool:
        return self.check.isChecked() and not self.missing


class MainDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ShutStart")
        self.setWindowFlags(
            Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint
            | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint
        )
        self.setMinimumSize(720, 440)

        self._state = _IDLE
        self._elevated = winutil.is_elevated()
        self._scan_thread: _ScanThread | None = None
        self._kill_thread: _KillThread | None = None
        self._results_close: list[ItemResult] = []
        self._results_start: list[ItemResult] = []
        self._pending_start: list[tuple[dict, bool]] = []
        self._a_state: dict[str, dict] = {}
        self._seconds_left = 0
        self._countdown_paused = False
        self._exit_left = 0

        self._stack = QStackedWidget(self)
        root = w.vbox(self)
        root.addWidget(self._stack)

        self._countdown = QTimer(self)
        self._countdown.setInterval(1000)
        self._countdown.timeout.connect(self._tick)
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(SCAN_INTERVAL_MS)
        self._scan_timer.timeout.connect(self._scan_async)
        self._exit_timer = QTimer(self)
        self._exit_timer.setInterval(1000)
        self._exit_timer.timeout.connect(self._exit_tick)

        self._main_page = QWidget()
        self._stack.addWidget(self._main_page)
        self._result_page: QWidget | None = None

        self.reload()
        self._restore_size()
        self._scan_timer.start()
        self._countdown.start()

    # ---- building --------------------------------------------------------

    def reload(self) -> None:
        """Re-read config and rebuild the main page, resetting all selections."""
        self._cfg = config.load()
        self._a_items = list(self._cfg.get("a_list", []))
        self._b_items = list(self._cfg.get("b_list", []))
        self._a_state = {
            it["id"]: {
                "checked": bool(it.get("default_checked", True)),
                "default": bool(it.get("default_checked", True)),
                "touched": False,
                "count": 0,
                "fresh": False,
            }
            for it in self._a_items
        }
        self._stack.removeWidget(self._main_page)
        self._main_page.deleteLater()
        self._main_page = self._build_main_page()
        self._stack.insertWidget(0, self._main_page)
        self._stack.setCurrentWidget(self._main_page)
        self._apply_scan(self._scan_now(), initial=True)
        self._reset_countdown()
        self._refresh_summary()

    def _build_main_page(self) -> QWidget:
        page = QWidget()
        root = w.vbox(page)

        self._columns = QWidget()
        cols = w.hbox(self._columns)
        cols.addWidget(self._build_close_column(), 1)
        cols.addWidget(w.vline())
        cols.addWidget(self._build_start_column(), 1)
        root.addWidget(self._columns, 1)

        self._bar = w.CountdownBar()
        root.addWidget(self._bar)

        foot = w.hbox(margins=(12, 12, 16, 12), spacing=10)
        self._settings_btn = w.button("设置", "quiet", "gear")
        self._settings_btn.clicked.connect(self._open_settings)
        foot.addWidget(self._settings_btn)
        foot.addWidget(w.vline("sep", 14))
        priv = w.hbox(spacing=4)
        if self._elevated:
            shield = w.label()
            shield.setPixmap(w.pixmap("shield", theme.WARN, 13))
            priv.addWidget(shield)
            lab = w.label("管理员权限", "err")
        else:
            lab = w.label("普通权限", "faint")
        priv.addWidget(lab)
        foot.addLayout(priv)
        foot.addStretch(1)
        self._cd_label = w.label("", "body2")
        foot.addWidget(self._cd_label)
        self._cancel_btn = w.button("取消")
        self._cancel_btn.clicked.connect(self.reject)
        foot.addWidget(self._cancel_btn)
        self._run_btn = w.button("", "primary")
        self._run_btn.clicked.connect(self._run)
        foot.addWidget(self._run_btn)
        root.addLayout(foot)
        return page

    def _column_head(self, kind: str, title: str) -> tuple[w.QHBoxLayout, w.QLabel]:
        head = w.hbox(margins=(20, 14, 12, 6), spacing=9)
        head.addWidget(w.glyph(kind))
        head.addWidget(w.label(title, "h2"))
        sub = w.label("", "muted")
        head.addWidget(sub)
        head.addStretch(1)
        return head, sub

    def _build_close_column(self) -> QWidget:
        col = QWidget()
        lay = w.vbox(col)
        head, self._close_sub = self._column_head("close", "关闭")
        head.addWidget(w.label("每 2 秒检测", "faint"))
        self._refresh_btn = w.SpinButton("refresh", "立即重新检测")
        self._refresh_btn.clicked.connect(self._manual_refresh)
        head.addWidget(self._refresh_btn)
        lay.addLayout(head)
        body = QWidget()
        rows = w.vbox(body)
        self._close_rows: dict[str, CloseRow] = {}
        for item in self._a_items:
            row = CloseRow(item, bool(item.get("default_checked", True)))
            row.toggled_by_user.connect(self._close_toggled)
            self._close_rows[item["id"]] = row
            rows.addWidget(row)
        if not self._a_items:
            rows.addWidget(self._empty_hint("还没有要关闭的软件，去设置里添加。"))
        rows.addStretch(1)
        lay.addWidget(w.scroll_area(body), 1)
        return col

    def _build_start_column(self) -> QWidget:
        col = QWidget()
        lay = w.vbox(col)
        head, sub = self._column_head("start", "启动")
        sub.setText("按顺序依次启动")
        # Same height as the close column's header, whose refresh button sets it.
        head.addSpacing(28)
        lay.addLayout(head)
        body = QWidget()
        rows = w.vbox(body)
        self._start_rows: list[StartRow] = []
        for item in self._b_items:
            row = StartRow(item)
            row.changed_by_user.connect(self._user_changed)
            self._start_rows.append(row)
            rows.addWidget(row)
        if not self._b_items:
            rows.addWidget(self._empty_hint("还没有要启动的软件，去设置里添加。"))
        rows.addStretch(1)
        lay.addWidget(w.scroll_area(body), 1)
        self._uac_note = w.label("", "faint")
        self._uac_note.setContentsMargins(20, 6, 20, 12)
        self._uac_note.hide()
        lay.addWidget(self._uac_note)
        return col

    def _empty_hint(self, text: str) -> QWidget:
        hint = w.label(text, "body2", wrap=True)
        hint.setContentsMargins(20, 10, 20, 10)
        return hint

    # ---- scanning --------------------------------------------------------

    def _scan_now(self) -> dict[str, int]:
        try:
            result = killer.scan(self._a_items)
            return {item_id: len(p) for item_id, p in result.by_id.items()}
        except Exception:
            log.exception("Process scan failed")
            return {}

    def _scan_async(self) -> None:
        if self._state != _IDLE or (self._scan_thread and self._scan_thread.isRunning()):
            return
        thread = _ScanThread(list(self._a_items), self)
        thread.scanned.connect(self._apply_scan)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda t=thread: self._forget_scan(t))
        self._scan_thread = thread
        thread.start()

    def _forget_scan(self, thread: QThread) -> None:
        if self._scan_thread is thread:
            self._scan_thread = None

    def _manual_refresh(self) -> None:
        self._refresh_btn.spin()
        self._scan_async()

    def _apply_scan(self, counts, initial: bool = False) -> None:
        if self._state != _IDLE:
            return
        for item_id, state in self._a_state.items():
            if item_id not in counts:
                continue  # Scan of an older config; ignore rows it doesn't know.
            was_running = state["count"] > 0
            state["count"] = counts[item_id]
            is_new = not initial and not was_running and state["count"] > 0
            if is_new and state["checked"] and not state["touched"]:
                state["fresh"] = True
                QTimer.singleShot(FRESH_MS, lambda s=state, i=item_id: self._clear_fresh(s, i))
            elif state["count"] == 0:
                state["fresh"] = False
            self._close_rows[item_id].show_state(state["count"], state["checked"], state["fresh"])
        self._refresh_summary()

    def _clear_fresh(self, state: dict, item_id: str) -> None:
        state["fresh"] = False
        row = self._close_rows.get(item_id)
        if row is not None and self._a_state.get(item_id) is state:
            row.show_state(state["count"], state["checked"], False)

    # ---- selection -------------------------------------------------------

    def _close_toggled(self, item_id: str, on: bool) -> None:
        state = self._a_state[item_id]
        state["checked"] = on
        state["touched"] = True
        state["fresh"] = False
        self._close_rows[item_id].show_state(state["count"], on, False)
        self._user_changed()

    def _user_changed(self) -> None:
        self._reset_countdown()
        self._refresh_summary()

    def picked_close(self) -> list[dict]:
        return [
            it for it in self._a_items
            if self._a_state[it["id"]]["count"] > 0 and self._a_state[it["id"]]["checked"]
        ]

    def picked_start(self) -> list[tuple[dict, bool]]:
        return [(r.item, r.admin.isChecked()) for r in self._start_rows if r.selected()]

    def _action_text(self) -> str:
        n, m = len(self.picked_close()), len(self.picked_start())
        if n and m:
            return f"关闭 {n} 项，启动 {m} 项"
        if n:
            return f"关闭 {n} 项"
        if m:
            return f"启动 {m} 项"
        return "未选择项目"

    def _refresh_summary(self) -> None:
        running = sum(1 for s in self._a_state.values() if s["count"] > 0)
        self._close_sub.setText(f"{running} 个在运行")
        if self._state == _IDLE:
            self._run_btn.setText(self._action_text())
            self._run_btn.setEnabled(bool(self.picked_close() or self.picked_start()))
        admins = sum(1 for _, admin in self.picked_start() if admin)
        show_uac = admins > 0 and not self._elevated
        self._uac_note.setText(f"{admins} 个管理员程序会各弹一次 UAC 确认")
        self._uac_note.setVisible(show_uac)

    # ---- countdown -------------------------------------------------------

    def _countdown_enabled(self) -> bool:
        return bool(self._cfg.get("countdown_enabled", True))

    def _countdown_total(self) -> int:
        return config.clamp_countdown(self._cfg.get("countdown_seconds"))

    def _reset_countdown(self) -> None:
        self._seconds_left = self._countdown_total()
        self._show_countdown(animate=False)

    def _show_countdown(self, animate: bool = True) -> None:
        if not self._countdown_enabled():
            self._cd_label.setText("倒计时已关闭")
            self._bar.set_fraction(0.0, animate=False)
            return
        action = "自动执行" if self._cfg.get("countdown_action") == config.COUNTDOWN_EXECUTE else "自动取消"
        self._cd_label.setText(f"{self._seconds_left} 秒后{action}")
        self._bar.set_fraction(
            self._seconds_left / self._countdown_total(),
            low=self._seconds_left <= LOW_SECONDS,
            animate=animate,
        )

    def _tick(self) -> None:
        if self._state != _IDLE or self._countdown_paused or not self._countdown_enabled():
            return
        self._seconds_left -= 1
        if self._seconds_left > 0:
            self._show_countdown()
            return
        self._seconds_left = 0
        self._show_countdown(animate=False)
        wants_run = self._cfg.get("countdown_action") == config.COUNTDOWN_EXECUTE
        if wants_run and (self.picked_close() or self.picked_start()):
            self._run()
        else:
            self.reject()

    # ---- execution -------------------------------------------------------

    def _run(self) -> None:
        if self._state != _IDLE:
            return
        close_items, start_items = self.picked_close(), self.picked_start()
        if not close_items and not start_items:
            return
        self._state = _RUNNING
        self._countdown.stop()
        self._scan_timer.stop()
        self._columns.setEnabled(False)
        self._settings_btn.setEnabled(False)
        self._cancel_btn.setEnabled(False)
        self._run_btn.setEnabled(False)
        self._cd_label.setText("")
        self._results_close, self._results_start = [], []
        self._pending_start = start_items
        if close_items:
            self._run_btn.setText("正在关闭…")
            self._kill_thread = _KillThread(close_items, self)
            self._kill_thread.finished_items.connect(self._on_killed)
            self._kill_thread.start()
        else:
            self._launch_next()

    def _on_killed(self, results: list[ItemResult]) -> None:
        self._results_close = results
        self._launch_next()

    def _launch_next(self) -> None:
        # One item per event-loop turn so the button text repaints between
        # launches; a UAC prompt blocks the GUI thread only for its own item.
        if not self._pending_start:
            self._show_results()
            return
        item, as_admin = self._pending_start[0]
        self._run_btn.setText(f"正在启动 {item.get('display_name', '')}…")
        QTimer.singleShot(30, self._launch_current)

    def _launch_current(self) -> None:
        item, as_admin = self._pending_start.pop(0)
        self._results_start.append(start_result(item, as_admin, int(self.winId())))
        self._launch_next()

    def _show_results(self) -> None:
        self._state = _DONE
        issues = [r for r in self._results_close + self._results_start if r.status != "ok"]
        self._result_page = self._build_result_page(issues)
        self._stack.addWidget(self._result_page)
        self._stack.setCurrentWidget(self._result_page)
        self._exit_left = EXIT_SECONDS_ISSUES if issues else EXIT_SECONDS_OK
        self._show_exit_left()
        self._exit_timer.start()

    def _build_result_page(self, issues: list[ItemResult]) -> QWidget:
        page = QWidget()
        root = w.vbox(page)

        head = w.hbox(margins=(20, 18, 20, 16), spacing=12)
        badge = w.label(role="badgeWarn" if issues else "badgeOk")
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignCenter)
        badge.setPixmap(
            w.pixmap("warn", theme.WARN, 20) if issues else w.pixmap("check", theme.START, 20)
        )
        head.addWidget(badge)
        text = w.vbox()
        text.addWidget(w.label(f"完成，有 {len(issues)} 项需要留意" if issues else "全部完成", "title"))
        launched = sum(1 for r in self._results_start if r.status == "ok")
        text.addWidget(w.label(
            f"处理了 {len(self._results_close)} 个关闭项，启动了 {launched} 个程序", "body2"
        ))
        head.addLayout(text, 1)
        root.addLayout(head)
        root.addWidget(w.hline())

        cols = w.hbox()
        cols.addWidget(self._result_column("close", "关闭", self._results_close, "没有要关闭的项目"), 1)
        cols.addWidget(w.vline())
        cols.addWidget(self._result_column("start", "启动", self._results_start, "没有要启动的项目"), 1)
        root.addLayout(cols, 1)

        stuck = next((r for r in self._results_close if r.processes_left), None)
        if stuck is not None and not self._elevated:
            hint = QWidget()
            hint.setObjectName("hint")
            w.styled(hint)
            lay = w.hbox(hint, (12, 8, 8, 8), 10)
            icon_label = w.label()
            icon_label.setPixmap(w.pixmap("warn", theme.WARN))
            lay.addWidget(icon_label)
            lay.addWidget(w.label(
                f"{stuck.name} 还有进程没关掉，通常是系统服务。开启管理员模式自启后就能关闭。",
                wrap=True,
            ), 1)
            go = w.button("去开启")
            go.clicked.connect(self._open_settings_from_result)
            lay.addWidget(go)
            holder = w.hbox(margins=(20, 0, 20, 14))
            holder.addWidget(hint)
            root.addLayout(holder)
            self._hint_button = go

        root.addWidget(w.hline())
        foot = w.hbox(margins=(20, 12, 16, 12), spacing=10)
        foot.addStretch(1)
        self._exit_label = w.label("", "body2")
        foot.addWidget(self._exit_label)
        self._exit_btn = w.button("退出", "primary")
        self._exit_btn.clicked.connect(self.accept)
        foot.addWidget(self._exit_btn)
        root.addLayout(foot)
        return page

    def _result_column(self, kind: str, title: str, results: list[ItemResult], empty: str) -> QWidget:
        col = QWidget()
        lay = w.vbox(col)
        head = w.hbox(margins=(20, 14, 20, 6), spacing=9)
        head.addWidget(w.glyph(kind))
        head.addWidget(w.label(title, "h2"))
        head.addStretch(1)
        lay.addLayout(head)
        body = QWidget()
        rows = w.vbox(body, (20, 2, 20, 8), 12)
        icons = {"ok": ("check", theme.START), "bad": ("x", theme.CLOSE), "skip": ("warn", theme.WARN)}
        for result in results:
            row = w.hbox(spacing=10)
            mark = w.label()
            mark.setPixmap(w.pixmap(*icons[result.status]))
            mark.setAlignment(Qt.AlignTop)
            mark.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
            row.addWidget(mark)
            text = w.vbox()
            text.addWidget(w.label(result.name, "name"))
            text.addWidget(w.label(result.message, "muted", wrap=True))
            row.addLayout(text, 1)
            rows.addLayout(row)
        if not results:
            rows.addWidget(w.label(empty, "faint"))
        rows.addStretch(1)
        lay.addWidget(w.scroll_area(body), 1)
        return col

    def _show_exit_left(self) -> None:
        self._exit_label.setText(f"{self._exit_left} 秒后退出")

    def _exit_tick(self) -> None:
        self._exit_left -= 1
        if self._exit_left <= 0:
            self.accept()
        else:
            self._show_exit_left()

    # ---- settings --------------------------------------------------------

    def _settings_dialog(self):
        from .settings_dialog import SettingsDialog

        return SettingsDialog(parent=self)

    def _open_settings(self) -> None:
        if self._state != _IDLE:
            return
        self._countdown_paused = True
        try:
            dlg = self._settings_dialog()
        except OSError as e:
            self._countdown_paused = False
            QMessageBox.critical(self, "读取失败", f"无法读取配置文件，原文件已保留：\n{e}")
            return
        saved = dlg.exec_() == QDialog.Accepted
        self._countdown_paused = False
        if saved:
            try:
                self.reload()
                return
            except OSError as e:
                QMessageBox.critical(self, "读取失败", f"无法读取配置文件，原文件已保留：\n{e}")
        self._reset_countdown()

    def _open_settings_from_result(self) -> None:
        self._exit_timer.stop()
        try:
            self._settings_dialog().exec_()
        except OSError as e:
            QMessageBox.critical(self, "读取失败", f"无法读取配置文件，原文件已保留：\n{e}")
        self._exit_left = EXIT_SECONDS_ISSUES
        self._show_exit_left()
        self._exit_timer.start()

    # ---- window ----------------------------------------------------------

    def _restore_size(self) -> None:
        size = config.get_window_size(self._cfg, "main_dialog")
        self.resize(*(size or (880, 540)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.setFocus()  # No button looks pressed-for-Enter when the window pops up.
        self.raise_()
        self.activateWindow()

    def reject(self) -> None:
        if self._state != _RUNNING:
            super().reject()

    def closeEvent(self, event) -> None:
        if self._state == _RUNNING:
            event.ignore()
        else:
            super().closeEvent(event)

    def done(self, result: int) -> None:
        self._countdown.stop()
        self._scan_timer.stop()
        self._exit_timer.stop()
        for thread in (self._scan_thread, self._kill_thread):
            if thread is not None and thread.isRunning():
                thread.wait(3000)
        try:
            config.set_window_size("main_dialog", self.width(), self.height())
        except OSError:
            log.exception("Could not save the window size")
        super().done(result)
