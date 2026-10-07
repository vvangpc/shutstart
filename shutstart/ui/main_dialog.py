"""Main boot-time dialog: left = A (close), right = B (launch). One 确认 button."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import config, killer, launcher, winutil
from .settings_dialog import SettingsDialog

log = logging.getLogger(__name__)


@dataclass
class _ARow:
    item: dict
    check: QCheckBox
    status_label: QLabel
    running: bool = False
    count: int = 0


@dataclass
class _BRow:
    item: dict
    check: QCheckBox
    admin_check: QCheckBox
    exe_exists: bool


DIALOG_NAME = "main"


class _KillWorker(QThread):
    """Runs the kill sweep off the GUI thread (it can block for seconds)."""

    report_ready = pyqtSignal(object)

    def __init__(self, names: set[str], parent=None):
        super().__init__(parent)
        self._names = names

    def run(self) -> None:
        try:
            report = killer.kill_by_names(self._names)
        except Exception:  # never let a worker exception strand the UI
            log.exception("kill_by_names crashed")
            report = killer.KillReport()
        self.report_ready.emit(report)


class MainDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._elevated = winutil.is_elevated()
        self.setWindowTitle("ShutStart (管理员)" if self._elevated else "ShutStart")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)

        self._cfg = config.load()
        remembered = config.get_window_size(self._cfg, DIALOG_NAME)
        self.resize(*remembered) if remembered else self.resize(760, 440)
        self._a_rows: list[_ARow] = []
        self._b_rows: list[_BRow] = []
        self._scan = killer.ScanResult()
        self._busy = False
        self._worker: _KillWorker | None = None
        self._progress: QProgressDialog | None = None
        self._pending_launch: list[tuple[dict, bool]] = []

        self._outer = QVBoxLayout(self)

        # Top bar: title + Settings button.
        top = QHBoxLayout()
        title_text = "ShutStart — 开机启动管理"
        if self._elevated:
            title_text += "  (管理员)"
        title = QLabel(title_text)
        title.setStyleSheet("font-size: 13pt; font-weight: bold;")
        if self._elevated:
            title.setToolTip("以管理员身份运行,可关闭 SYSTEM 服务类进程")
        top.addWidget(title)
        top.addStretch(1)
        settings_btn = QPushButton("设置…")
        settings_btn.setAutoDefault(False)  # Enter always means 确认
        settings_btn.clicked.connect(self._open_settings)
        top.addWidget(settings_btn)
        self._outer.addLayout(top)

        # Side-by-side groups in a splitter (rebuilt in place after settings change).
        self._body = self._build_body()
        self._outer.addWidget(self._body, 1)

        # Bottom row: countdown (left) · 刷新 (center) · 确认/取消 (right).
        # 刷新/确认/取消 share one width so the three buttons match in size; the
        # theme's button padding/min-height already keeps them the same height.
        BTN_W = 100
        bottom = QHBoxLayout()
        self.countdown_label = QLabel("")
        self.countdown_label.setStyleSheet("background: transparent; color: #888;")
        bottom.addWidget(self.countdown_label, 0, Qt.AlignLeft | Qt.AlignVCenter)
        bottom.addStretch(1)
        refresh_btn = QPushButton("⟳ 刷新")
        refresh_btn.setAutoDefault(False)  # Enter always means 确认
        refresh_btn.setFixedWidth(BTN_W)
        refresh_btn.setToolTip("立即重新检测进程运行状态")
        refresh_btn.clicked.connect(self._refresh_a_status)
        bottom.addWidget(refresh_btn)
        bottom.addStretch(1)
        confirm_btn = QPushButton("确认")
        confirm_btn.setDefault(True)
        confirm_btn.setFixedWidth(BTN_W)
        confirm_btn.clicked.connect(lambda: self._execute(auto=False))
        cancel_btn = QPushButton("取消")
        cancel_btn.setAutoDefault(False)  # Enter always means 确认
        cancel_btn.setFixedWidth(BTN_W)
        cancel_btn.clicked.connect(self.reject)
        bottom.addWidget(confirm_btn)
        bottom.addWidget(cancel_btn)
        self._outer.addLayout(bottom)

        # Countdown auto-cancel / auto-execute timer.
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)
        self._load_countdown_settings()
        self._resume_countdown_fresh()

        # Live A-process rescan. At boot ShutStart can start *before* the
        # remote-desktop app it's meant to close, so a one-shot scan misses it
        # and the user would have to restart ShutStart. Re-scan on a timer (and
        # via the 刷新 button) so a late-appearing process shows up — and gets
        # auto-checked — without a restart.
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(2000)
        self._scan_timer.timeout.connect(self._refresh_a_status)
        self._refresh_a_status()
        self._scan_timer.start()

    # -------------------- Body --------------------
    def _build_body(self) -> QSplitter:
        self._a_rows = []
        self._b_rows = []
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_a_group())
        splitter.addWidget(self._build_b_group())
        splitter.setSizes([380, 380])
        return splitter

    def _reload_config(self) -> None:
        """Re-read config.json and rebuild both lists in place after 设置 is saved."""
        self._cfg = config.load()
        self._load_countdown_settings()
        new_body = self._build_body()
        self._outer.replaceWidget(self._body, new_body)
        self._body.deleteLater()
        self._body = new_body
        self._refresh_a_status()

    # -------------------- A group (left) --------------------
    def _build_a_group(self) -> QGroupBox:
        group = QGroupBox("关闭以下软件 (A 类)")
        v = QVBoxLayout(group)

        # Header row mirrors B group's "管理员" column header for first-row alignment.
        header = QHBoxLayout()
        header.addWidget(QLabel(""), 1)
        state_header = QLabel("状态")
        state_header.setStyleSheet("color: #888; background: transparent;")
        state_header.setFixedWidth(140)
        state_header.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(state_header, 0)
        v.addLayout(header)

        a_items = self._cfg.get("a_list", [])
        if not a_items:
            v.addWidget(self._empty_label("暂无关闭项,请打开设置添加。"))
            v.addStretch(1)
            return group

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner_layout = QVBoxLayout(inner)
        inner_layout.setContentsMargins(2, 2, 2, 2)
        inner_layout.setSpacing(4)

        for item in a_items:
            row = QHBoxLayout()
            cb = QCheckBox(item.get("display_name", "(未命名)"))
            cb.setEnabled(False)  # state filled in by _refresh_a_status
            cb.setToolTip("进程名: " + ", ".join(item.get("process_names", [])))
            cb.clicked.connect(self._on_user_interaction)
            status_label = QLabel("(检测中…)")
            status_label.setStyleSheet("color: #999; background: transparent;")
            status_label.setFixedWidth(140)
            status_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row.addWidget(cb, 1)
            row.addWidget(status_label, 0)
            inner_layout.addLayout(row)
            self._a_rows.append(
                _ARow(item=item, check=cb, status_label=status_label)
            )

        inner_layout.addStretch(1)
        scroll.setWidget(inner)
        v.addWidget(scroll)
        return group

    # -------------------- B group (right) --------------------
    def _build_b_group(self) -> QGroupBox:
        group = QGroupBox("启动以下软件 (B 类)")
        v = QVBoxLayout(group)

        # Header row for the "管理员" column. Built before items so empty B and empty A
        # panels still align with each other.
        header = QHBoxLayout()
        header.addWidget(QLabel(""), 1)
        admin_header = QLabel("管理员")
        admin_header.setStyleSheet("color: #888; background: transparent;")
        admin_header.setFixedWidth(60)
        admin_header.setAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        header.addWidget(admin_header, 0)
        v.addLayout(header)

        b_items = self._cfg.get("b_list", [])
        if not b_items:
            v.addWidget(self._empty_label("暂无启动项,请打开设置添加。"))
            v.addStretch(1)
            return group

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner_layout = QVBoxLayout(inner)
        inner_layout.setContentsMargins(2, 2, 2, 2)
        inner_layout.setSpacing(4)

        for item in b_items:
            exists = launcher.target_exists(item)
            row = QHBoxLayout()

            cb = QCheckBox(item.get("display_name", "(未命名)"))
            cb.setChecked(bool(item.get("default_checked", True)) and exists)
            cb.setEnabled(exists)
            cb.setToolTip(launcher.resolve_path(item.get("exe_path")))
            cb.clicked.connect(self._on_user_interaction)
            if not exists:
                cb.setText(cb.text() + "  (路径不存在)")
                cb.setStyleSheet("color: #b22222;")
            row.addWidget(cb, 1)

            admin_cb = QCheckBox()
            admin_cb.setChecked(bool(item.get("default_admin", False)) and exists)
            admin_cb.setEnabled(exists)
            admin_cb.setFixedWidth(60)
            admin_cb.setStyleSheet("QCheckBox{margin-left:20px;}")
            admin_cb.clicked.connect(self._on_user_interaction)
            row.addWidget(admin_cb, 0, Qt.AlignCenter)

            inner_layout.addLayout(row)
            self._b_rows.append(
                _BRow(item=item, check=cb, admin_check=admin_cb, exe_exists=exists)
            )

        inner_layout.addStretch(1)
        scroll.setWidget(inner)
        v.addWidget(scroll)
        return group

    def _empty_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("color:#999; padding:18px;")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        return lbl

    # -------------------- Live rescan --------------------
    def _refresh_a_status(self) -> None:
        """Re-scan A-list processes and reflect live state in each row.

        Checkbox enabled/checked state is only touched when a row's running
        state actually flips, so a periodic refresh never clobbers a choice the
        user made by hand. A newly-detected process is auto-checked per its
        default, so the boot-time "close it" intent still fires for an app that
        started after ShutStart did.
        """
        if not self._a_rows or self._busy:
            return
        self._scan = killer.scan([row.item for row in self._a_rows])
        for row in self._a_rows:
            count = self._scan.count(row.item["id"])
            running = count > 0
            was_running = row.running
            row.count = count
            row.running = running

            if running:
                text = f"运行中 ({count} 个实例)" if count > 1 else "运行中"
                row.status_label.setText(f"({text})")
                row.status_label.setStyleSheet(
                    "color: #2a7f3e; background: transparent;"
                )
            else:
                row.status_label.setText("(未运行)")
                row.status_label.setStyleSheet("color: #999; background: transparent;")

            if running != was_running:
                row.check.setEnabled(running)
                row.check.setChecked(
                    running and bool(row.item.get("default_checked", True))
                )

    # -------------------- Countdown --------------------
    def _load_countdown_settings(self) -> None:
        self._countdown_total = config.clamp_countdown(
            self._cfg.get("countdown_seconds", config.DEFAULT_COUNTDOWN_SECONDS)
        )
        self._countdown_enabled = bool(self._cfg.get("countdown_enabled", True))
        self._countdown_execute = (
            self._cfg.get("countdown_action") == config.COUNTDOWN_EXECUTE
        )
        self._countdown_remaining = self._countdown_total
        self.countdown_label.setVisible(self._countdown_enabled)
        if not self._countdown_enabled:
            self._countdown_timer.stop()

    def _update_countdown_label(self) -> None:
        if not self._countdown_enabled:
            return
        m, s = divmod(max(0, self._countdown_remaining), 60)
        what = "自动执行" if self._countdown_execute else "自动取消"
        self.countdown_label.setText(f"⏱ {m:02d}:{s:02d} 后{what}")
        if self._countdown_remaining <= 10:
            self.countdown_label.setStyleSheet(
                "background: transparent; color: #c0392b; font-weight: 600;"
            )
        else:
            self.countdown_label.setStyleSheet("background: transparent; color: #888;")

    def _on_countdown_tick(self) -> None:
        self._countdown_remaining -= 1
        if self._countdown_remaining <= 0:
            self._countdown_timer.stop()
            if self._countdown_execute:
                log.info("Countdown elapsed; auto-executing checked items.")
                self._execute(auto=True)
            else:
                log.info("Countdown elapsed; auto-cancelling main dialog.")
                self.reject()
            return
        self._update_countdown_label()

    def _on_user_interaction(self, *_args) -> None:
        """Someone is at the keyboard — give them the full countdown again."""
        if self._countdown_timer.isActive():
            self._countdown_remaining = self._countdown_total
            self._update_countdown_label()

    def _pause_countdown(self) -> None:
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()

    def _resume_countdown_fresh(self) -> None:
        if not self._countdown_enabled:
            return
        self._countdown_remaining = self._countdown_total
        self._update_countdown_label()
        self._countdown_timer.start()

    # -------------------- Actions --------------------
    def _open_settings(self) -> None:
        # Pause the countdown while the user is interacting with settings.
        self._pause_countdown()
        try:
            dlg = SettingsDialog(self)
            if dlg.exec_() == QDialog.Accepted:
                self._reload_config()
        finally:
            # Resume with a fresh countdown so the user has full time again.
            self._resume_countdown_fresh()

    def _selection(self) -> tuple[set[str], list[tuple[dict, bool]]]:
        names_to_kill: set[str] = set()
        for row in self._a_rows:
            if row.check.isChecked() and row.running:
                names_to_kill |= killer.item_names(row.item)

        b_to_launch: list[tuple[dict, bool]] = []
        for row in self._b_rows:
            if row.check.isChecked() and row.exe_exists:
                b_to_launch.append((row.item, row.admin_check.isChecked()))
        return names_to_kill, b_to_launch

    def _execute(self, auto: bool) -> None:
        if self._busy:
            return
        names_to_kill, b_to_launch = self._selection()

        if not names_to_kill and not b_to_launch:
            if auto:
                self.reject()
            else:
                QMessageBox.information(self, "没有可执行的操作", "你没有勾选任何项目。")
            return

        # User is committing to an action — stop the countdown and the live
        # rescan (it would race the kill sweep).
        self._busy = True
        self._pause_countdown()
        self._scan_timer.stop()

        self._progress = QProgressDialog("正在执行…", "", 0, 0, self)
        self._progress.setWindowTitle("ShutStart")
        self._progress.setCancelButton(None)
        self._progress.setWindowModality(Qt.ApplicationModal)
        self._progress.show()
        QApplication.processEvents()

        self._pending_launch = b_to_launch
        if names_to_kill:
            self._worker = _KillWorker(names_to_kill, self)
            self._worker.report_ready.connect(self._on_kill_done)
            self._worker.start()
        else:
            self._on_kill_done(None)

    def _on_kill_done(self, kill_report) -> None:
        if self._worker is not None:
            self._worker.wait()
            self._worker = None

        # Launch on the GUI thread: ShellExecute wants an STA thread, and the
        # progress window owns the UAC prompts so they come to the foreground.
        launch_report = None
        if self._pending_launch:
            owner = int(self._progress.winId()) if self._progress else int(self.winId())
            launch_report = launcher.launch_many(self._pending_launch, hwnd=owner)
        self._pending_launch = []

        if self._progress is not None:
            self._progress.close()
            self._progress = None
        self._busy = False
        self._show_summary(kill_report, launch_report)

    def reject(self) -> None:
        # Closing mid-sweep would destroy a running QThread; wait it out.
        if self._busy:
            return
        super().reject()

    def done(self, result: int) -> None:
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
        if self._scan_timer.isActive():
            self._scan_timer.stop()
        try:
            config.set_window_size(DIALOG_NAME, self.width(), self.height())
        except OSError:
            log.exception("Failed to persist main dialog size")
        super().done(result)

    def _show_summary(self, kill_report, launch_report) -> None:
        parts: list[str] = []
        if kill_report is not None:
            parts.append(f"已关闭 {kill_report.killed} 个进程")
            if kill_report.failed:
                why = "受系统保护" if self._elevated else "可能需要管理员权限"
                parts.append(f"{kill_report.failed} 个未能关闭 ({why})")
        if launch_report is not None:
            parts.append(f"已启动 {launch_report.launched} 个程序")
            if launch_report.uac_denied:
                parts.append(f"{launch_report.uac_denied} 个被用户拒绝 UAC")
            if launch_report.skipped_missing:
                parts.append(f"{launch_report.skipped_missing} 个路径无效已跳过")
            if launch_report.failed:
                parts.append(f"{launch_report.failed} 个启动失败")
        msg = " | ".join(parts) if parts else "没有执行任何操作"
        log.info("Execution summary: %s", msg)

        toast = QDialog(self)
        toast.setWindowTitle("ShutStart")
        toast.setWindowFlags(
            Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        )
        lay = QVBoxLayout(toast)
        lbl = QLabel(msg)
        lbl.setStyleSheet(
            "background:#2b2b2b; color:#fff; padding:14px 22px; border-radius:6px;"
            " font-size:11pt;"
        )
        lbl.setAlignment(Qt.AlignCenter)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(lbl)
        toast.adjustSize()
        # Center over main dialog.
        geom = self.frameGeometry()
        toast.move(
            geom.center().x() - toast.width() // 2,
            geom.center().y() - toast.height() // 2,
        )
        toast.show()

        # Failures stay up longer so they can actually be read.
        failed = bool(
            (kill_report and kill_report.failed)
            or (launch_report and (launch_report.failed or launch_report.uac_denied))
        )
        delay = 3000 if failed else 1500
        QTimer.singleShot(delay, toast.close)
        QTimer.singleShot(delay, self.accept)
