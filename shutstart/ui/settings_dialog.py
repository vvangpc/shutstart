"""Settings dialog: A/B lists, theme, countdown, and entry to startup-item manager."""
from __future__ import annotations

import copy
from typing import Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QKeyEvent
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import autostart, autostart_task, config, launcher
from . import themes
from .item_editor import AItemEditor, BItemEditor


DIALOG_NAME = "settings"


class _DeletableListWidget(QListWidget):
    """QListWidget that emits a custom signal when Delete is pressed."""

    def __init__(self, on_delete_key, parent=None):
        super().__init__(parent)
        self._on_delete_key = on_delete_key

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.currentRow() >= 0:
            self._on_delete_key()
            return
        super().keyPressEvent(event)


class SettingsDialog(QDialog):
    def __init__(self, parent=None, banner: Optional[str] = None):
        super().__init__(parent)
        self.setWindowTitle("ShutStart 设置")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)

        self._cfg = config.load()
        remembered = config.get_window_size(self._cfg, DIALOG_NAME)
        self.resize(*remembered) if remembered else self.resize(820, 520)

        self._a_items: list[dict] = copy.deepcopy(self._cfg.get("a_list", []))
        self._b_items: list[dict] = copy.deepcopy(self._cfg.get("b_list", []))
        self._current_kind: Optional[str] = None  # "A" / "B" / None

        # Track the theme that was active when the dialog opened, for revert-on-cancel.
        self._original_theme = self._cfg.get("theme", themes.DEFAULT_THEME)

        outer = QVBoxLayout(self)

        if banner:
            lbl = QLabel(banner)
            lbl.setStyleSheet(
                "background:#fff4d6; border:1px solid #e0c060; padding:6px;"
            )
            lbl.setWordWrap(True)
            outer.addWidget(lbl)

        # Autostart toggle + theme selector row.
        top_row = QHBoxLayout()
        self.autostart_cb = QCheckBox("开机自动启动 ShutStart")
        self.autostart_cb.setChecked(bool(self._cfg.get("autostart_enabled", True)))
        self.autostart_cb.setToolTip(
            "勾选后,登录时自动运行 ShutStart (HKCU\\Run 或任务计划器,取决于下方选项)"
        )
        self.autostart_cb.toggled.connect(self._on_autostart_toggled)
        top_row.addWidget(self.autostart_cb)

        self.startup_mgr_btn = QPushButton("本机启动项管理…")
        self.startup_mgr_btn.setToolTip(
            "查看并启用/禁用 Windows Run 注册表与启动文件夹中的自启动条目"
        )
        self.startup_mgr_btn.clicked.connect(self._on_open_startup_manager)
        top_row.addWidget(self.startup_mgr_btn)

        top_row.addStretch(1)

        theme_label = QLabel("外观主题:")
        theme_label.setStyleSheet("background: transparent;")
        top_row.addWidget(theme_label)
        self.theme_combo = QComboBox()
        for key, meta in themes.THEMES.items():
            self.theme_combo.addItem(meta["display_name"], userData=key)
        idx = self.theme_combo.findData(self._original_theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        top_row.addWidget(self.theme_combo)

        outer.addLayout(top_row)

        # Admin-autostart sub-option (child of autostart_cb).
        admin_row = QHBoxLayout()
        admin_row.addSpacing(22)
        self.autostart_admin_cb = QCheckBox(
            "以管理员身份启动 (任务计划器, 免 UAC, 可关 SYSTEM 进程)"
        )
        self.autostart_admin_cb.setToolTip(
            "勾选后用任务计划器替代 HKCU\\Run 自启,登录时静默以管理员身份运行 ShutStart,\n"
            "可正常 terminate AweSun / ToDesk_Service 等 SYSTEM 服务进程。\n"
            "切换该选项时会弹一次 UAC 用于创建/删除任务,之后每次开机静默。"
        )
        self.autostart_admin_cb.setChecked(bool(self._cfg.get("autostart_admin", False)))
        self.autostart_admin_cb.setEnabled(self.autostart_cb.isChecked())
        admin_row.addWidget(self.autostart_admin_cb)
        admin_row.addStretch(1)
        outer.addLayout(admin_row)

        # Countdown row.
        countdown_row = QHBoxLayout()
        self.countdown_cb = QCheckBox("关闭倒计时")
        self.countdown_cb.setChecked(bool(self._cfg.get("countdown_enabled", True)))
        self.countdown_cb.setToolTip(
            "主对话框打开后,如果未操作,倒计时归零时自动取消并关闭程序"
        )
        countdown_row.addWidget(self.countdown_cb)

        self.countdown_spin = QSpinBox()
        self.countdown_spin.setRange(config.COUNTDOWN_MIN, config.COUNTDOWN_MAX)
        self.countdown_spin.setValue(
            config.clamp_countdown(
                self._cfg.get("countdown_seconds", config.DEFAULT_COUNTDOWN_SECONDS)
            )
        )
        self.countdown_spin.setSuffix(" 秒")
        self.countdown_spin.setSingleStep(10)
        self.countdown_spin.setFixedWidth(110)
        self.countdown_spin.setEnabled(self.countdown_cb.isChecked())
        self.countdown_cb.toggled.connect(self.countdown_spin.setEnabled)
        countdown_row.addWidget(self.countdown_spin)

        action_label = QLabel("归零后:")
        action_label.setStyleSheet("background: transparent;")
        countdown_row.addWidget(action_label)
        self.countdown_action_combo = QComboBox()
        self.countdown_action_combo.addItem("自动取消 (什么都不做)", userData=config.COUNTDOWN_CANCEL)
        self.countdown_action_combo.addItem("自动执行已勾选项", userData=config.COUNTDOWN_EXECUTE)
        self.countdown_action_combo.setToolTip(
            "自动取消: 倒计时结束直接关闭,不关也不启任何软件。\n"
            "自动执行: 倒计时结束等同于点了「确认」—— 关闭 / 启动当前已勾选的项目,\n"
            "适合想让开机流程全自动、只在需要时手动干预的情况。"
        )
        idx = self.countdown_action_combo.findData(
            self._cfg.get("countdown_action", config.COUNTDOWN_CANCEL)
        )
        self.countdown_action_combo.setCurrentIndex(max(0, idx))
        self.countdown_action_combo.setEnabled(self.countdown_cb.isChecked())
        self.countdown_cb.toggled.connect(self.countdown_action_combo.setEnabled)
        countdown_row.addWidget(self.countdown_action_combo)

        countdown_hint = QLabel(
            f"(范围 {config.COUNTDOWN_MIN}–{config.COUNTDOWN_MAX} 秒;操作主窗口时重新计时)"
        )
        countdown_hint.setStyleSheet("color: #888; background: transparent;")
        countdown_row.addWidget(countdown_hint)
        countdown_row.addStretch(1)
        outer.addLayout(countdown_row)

        # Middle: two lists in a splitter + button column on the right.
        middle = QHBoxLayout()
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_list_panel("A"))
        splitter.addWidget(self._build_list_panel("B"))
        splitter.setSizes([400, 400])
        middle.addWidget(splitter, 1)
        middle.addLayout(self._build_button_column(), 0)
        outer.addLayout(middle, 1)

        # Bottom hint.
        hint = QLabel(
            "提示: A 类是开机后要关闭的进程 (例如 AnyDesk、向日葵);"
            "B 类是想按需启动的程序 (例如 Clash、v2rayN)。"
            " 双击列表项 = 编辑, Delete 键 = 删除。"
        )
        hint.setStyleSheet("color: #666;")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        # Bottom buttons.
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("确定")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

        self._refresh_a()
        self._refresh_b()
        self._update_button_states()

    # -------------------- Panel/button builders --------------------
    def _build_list_panel(self, kind: str) -> QWidget:
        panel = QWidget()
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        header = QLabel(
            "关闭列表 (A 类)" if kind == "A" else "启动列表 (B 类)"
        )
        header.setStyleSheet("font-weight: bold; padding: 2px 0;")
        v.addWidget(header)

        if kind == "A":
            self.a_list = _DeletableListWidget(self._on_delete)
            lw = self.a_list
        else:
            self.b_list = _DeletableListWidget(self._on_delete)
            lw = self.b_list

        lw.setSelectionMode(QAbstractItemView.SingleSelection)
        lw.setAlternatingRowColors(True)
        lw.setFrameShape(QFrame.StyledPanel)
        lw.itemDoubleClicked.connect(self._on_edit)
        lw.itemSelectionChanged.connect(
            lambda k=kind: self._on_selection_changed(k)
        )
        v.addWidget(lw, 1)
        return panel

    def _build_button_column(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(6)

        # 新增 with dropdown menu.
        self.add_btn = QToolButton()
        self.add_btn.setText("新增")
        self.add_btn.setPopupMode(QToolButton.InstantPopup)
        self.add_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.add_btn.setMinimumWidth(96)
        menu = QMenu(self.add_btn)
        act_a = QAction("新增关闭项 (A 类)…", self)
        act_a.triggered.connect(lambda: self._on_add("A"))
        act_b = QAction("新增启动项 (B 类)…", self)
        act_b.triggered.connect(lambda: self._on_add("B"))
        menu.addAction(act_a)
        menu.addAction(act_b)
        self.add_btn.setMenu(menu)
        col.addWidget(self.add_btn)

        self.edit_btn = QPushButton("编辑…")
        self.edit_btn.setMinimumWidth(96)
        self.edit_btn.clicked.connect(self._on_edit)
        col.addWidget(self.edit_btn)

        self.del_btn = QPushButton("删除")
        self.del_btn.setMinimumWidth(96)
        self.del_btn.clicked.connect(self._on_delete)
        col.addWidget(self.del_btn)

        col.addSpacing(12)

        # Order matters: it's the row order in the boot dialog and the order
        # B-items are launched in (e.g. start a proxy before what needs it).
        self.up_btn = QPushButton("上移")
        self.up_btn.setMinimumWidth(96)
        self.up_btn.clicked.connect(lambda: self._on_move(-1))
        col.addWidget(self.up_btn)

        self.down_btn = QPushButton("下移")
        self.down_btn.setMinimumWidth(96)
        self.down_btn.clicked.connect(lambda: self._on_move(1))
        col.addWidget(self.down_btn)

        col.addStretch(1)
        return col

    # -------------------- Selection / state --------------------
    def _on_selection_changed(self, kind: str) -> None:
        # Mutual-exclusion: when a row in one list becomes selected,
        # clear the other list's selection so 编辑/删除 has a single target.
        other_list = self.b_list if kind == "A" else self.a_list
        if self._lw_for(kind).currentRow() >= 0:
            self._current_kind = kind
            other_list.blockSignals(True)
            other_list.clearSelection()
            other_list.setCurrentRow(-1)
            other_list.blockSignals(False)
        else:
            # Lost selection in this list — check if the other list has one.
            if other_list.currentRow() < 0:
                self._current_kind = None
        self._update_button_states()

    def _update_button_states(self) -> None:
        row = -1
        count = 0
        if self._current_kind is not None:
            lw = self._lw_for(self._current_kind)
            row = lw.currentRow()
            count = lw.count()
        has_target = row >= 0
        self.edit_btn.setEnabled(has_target)
        self.del_btn.setEnabled(has_target)
        self.up_btn.setEnabled(has_target and row > 0)
        self.down_btn.setEnabled(has_target and row < count - 1)

    def _lw_for(self, kind: str) -> QListWidget:
        return self.a_list if kind == "A" else self.b_list

    def _items_for(self, kind: str) -> list[dict]:
        return self._a_items if kind == "A" else self._b_items

    # -------------------- List rendering --------------------
    def _refresh_a(self) -> None:
        self.a_list.blockSignals(True)
        self.a_list.clear()
        for it in self._a_items:
            label = it.get("display_name", "(未命名)")
            procs = ", ".join(it.get("process_names", []))
            if procs:
                label = f"{label}  —  {procs}"
            self.a_list.addItem(QListWidgetItem(label))
        self.a_list.blockSignals(False)

    def _refresh_b(self) -> None:
        self.b_list.blockSignals(True)
        self.b_list.clear()
        for it in self._b_items:
            label = it.get("display_name", "(未命名)")
            exe = it.get("exe_path", "")
            tags = []
            if it.get("default_admin"):
                tags.append("管理员")
            if not launcher.target_exists(it):
                tags.append("路径不存在")
            suffix = f"  [{' / '.join(tags)}]" if tags else ""
            label = f"{label}  —  {exe}{suffix}"
            self.b_list.addItem(QListWidgetItem(label))
        self.b_list.blockSignals(False)

    # -------------------- CRUD actions --------------------
    def _on_add(self, kind: str) -> None:
        editor = AItemEditor(self) if kind == "A" else BItemEditor(self)
        if editor.exec_() != QDialog.Accepted:
            return
        items = self._items_for(kind)
        items.append(editor.result_item())
        if kind == "A":
            self._refresh_a()
        else:
            self._refresh_b()
        lw = self._lw_for(kind)
        lw.setCurrentRow(len(items) - 1)
        self._current_kind = kind
        self._update_button_states()

    def _on_edit(self, *_args) -> None:
        kind = self._current_kind
        if kind is None:
            return
        lw = self._lw_for(kind)
        row = lw.currentRow()
        if row < 0:
            return
        items = self._items_for(kind)
        current = items[row]
        editor = AItemEditor(self, item=current) if kind == "A" else BItemEditor(self, item=current)
        if editor.exec_() != QDialog.Accepted:
            return
        items[row] = editor.result_item()
        if kind == "A":
            self._refresh_a()
        else:
            self._refresh_b()
        lw.setCurrentRow(row)
        self._update_button_states()

    def _on_delete(self) -> None:
        kind = self._current_kind
        if kind is None:
            return
        lw = self._lw_for(kind)
        row = lw.currentRow()
        if row < 0:
            return
        items = self._items_for(kind)
        name = items[row].get("display_name", "")
        if (
            QMessageBox.question(
                self,
                "确认删除",
                f"确定要删除 '{name}' 吗?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        items.pop(row)
        if kind == "A":
            self._refresh_a()
        else:
            self._refresh_b()
        if items:
            lw.setCurrentRow(min(row, len(items) - 1))
        else:
            lw.setCurrentRow(-1)
            self._current_kind = None
        self._update_button_states()

    def _on_move(self, delta: int) -> None:
        kind = self._current_kind
        if kind is None:
            return
        lw = self._lw_for(kind)
        row = lw.currentRow()
        items = self._items_for(kind)
        target = row + delta
        if row < 0 or not (0 <= target < len(items)):
            return
        items[row], items[target] = items[target], items[row]
        if kind == "A":
            self._refresh_a()
        else:
            self._refresh_b()
        lw.setCurrentRow(target)
        self._update_button_states()

    # -------------------- Startup manager --------------------
    def _on_open_startup_manager(self) -> None:
        from .startup_manager_dialog import StartupManagerDialog
        StartupManagerDialog(self).exec_()

    # -------------------- Autostart --------------------
    def _on_autostart_toggled(self, checked: bool) -> None:
        """Disable the admin sub-option when the parent autostart is off."""
        self.autostart_admin_cb.setEnabled(checked)
        if not checked:
            self.autostart_admin_cb.setChecked(False)

    def _apply_autostart(self, enable_autostart: bool, want_admin: bool) -> tuple[bool, str | None]:
        """Sync HKCU\\Run and the schtasks logon task to match the requested state.

        Returns (final_admin, warning_msg). final_admin may differ from want_admin
        if the user denied the UAC prompt — we fall back to HKCU\\Run mode.
        """
        prev_admin = bool(self._cfg.get("autostart_admin", False)) and autostart_task.is_enabled()

        if not enable_autostart:
            # Fully off: clear both autostart sources.
            try:
                autostart.disable()
            except OSError as e:
                return (False, f"清除 HKCU\\Run 失败:\n{e}")
            if autostart_task.is_enabled():
                if not autostart_task.delete():
                    return (False, "清除任务计划失败 (可能 UAC 被拒绝)。请手动到任务计划程序删除 \\ShutStart\\ShutStart Logon。")
            return (False, None)

        if want_admin:
            # Switch to / stay on admin task mode.
            try:
                autostart.disable()
            except OSError as e:
                return (False, f"清除 HKCU\\Run 失败:\n{e}")
            if not prev_admin:
                # Need to (re)create the task — prompts UAC.
                if not autostart_task.create(autostart.launch_argv()):
                    # User denied UAC or schtasks failed. Fall back to user-mode autostart.
                    try:
                        autostart.enable()
                    except OSError:
                        pass
                    return (False, "未能创建管理员任务 (UAC 可能被拒绝)。已回退到普通用户自启 (HKCU\\Run)。")
            return (True, None)

        # User mode: HKCU\\Run.
        if autostart_task.is_enabled():
            if not autostart_task.delete():
                return (False, "未能删除任务计划 (UAC 可能被拒绝)。任务可能仍在生效,请手动到任务计划程序删除。")
        try:
            autostart.enable()
        except OSError as e:
            return (False, f"写入 HKCU\\Run 失败:\n{e}")
        return (False, None)

    # -------------------- Theme --------------------
    def _on_theme_changed(self, _idx: int) -> None:
        """Live-preview the new theme without persisting yet."""
        key = self.theme_combo.currentData()
        if not key:
            return
        app = QApplication.instance()
        if app is not None:
            themes.apply_theme(app, key)

    # -------------------- Save --------------------
    def _on_ok(self) -> None:
        changes = {
            "a_list": self._a_items,
            "b_list": self._b_items,
            "theme": self.theme_combo.currentData() or themes.DEFAULT_THEME,
            "countdown_enabled": self.countdown_cb.isChecked(),
            "countdown_seconds": config.clamp_countdown(self.countdown_spin.value()),
            "countdown_action": self.countdown_action_combo.currentData()
            or config.COUNTDOWN_CANCEL,
        }

        # Apply autostart first so a UAC denial can downgrade autostart_admin
        # before we persist.
        want_enable = self.autostart_cb.isChecked()
        want_admin = want_enable and self.autostart_admin_cb.isChecked()
        final_admin, warn = self._apply_autostart(want_enable, want_admin)
        changes["autostart_enabled"] = want_enable
        changes["autostart_admin"] = final_admin

        # Merge onto a fresh read: the startup manager (opened from here) saves
        # its own preferences, which our open-time snapshot would roll back.
        try:
            self._cfg = config.update(changes)
        except OSError as e:
            QMessageBox.critical(self, "保存失败", f"无法写入配置文件:\n{e}")
            return

        if warn:
            QMessageBox.warning(self, "自启设置", warn)

        # Theme is already applied live; OK just persists. Update _original_theme so
        # done() doesn't try to revert.
        self._original_theme = self._cfg["theme"]
        self.accept()

    # -------------------- Lifecycle hooks --------------------
    def done(self, result: int) -> None:
        # Revert theme on cancel/close-X if user changed it but didn't save.
        current_theme = self.theme_combo.currentData() if hasattr(self, "theme_combo") else None
        if result != QDialog.Accepted and current_theme and current_theme != self._original_theme:
            app = QApplication.instance()
            if app is not None:
                themes.apply_theme(app, self._original_theme)
        # Persist window size regardless of accept/reject.
        try:
            config.set_window_size(DIALOG_NAME, self.width(), self.height())
        except OSError:
            pass
        super().done(result)
