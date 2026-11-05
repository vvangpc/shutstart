"""The settings window: general options, close/start lists and Windows startup items."""
from __future__ import annotations

import copy
import logging
import os
import subprocess
from pathlib import Path

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QWidget,
)

from .. import autostart, autostart_task, config, launcher, startup_inventory, winutil
from . import theme, widgets as w
from .process_picker import ProcessPicker, norm_name

log = logging.getLogger(__name__)

_VERSION_TEXT = "ShutStart"


def apply_autostart(want_auto: bool, want_admin: bool) -> tuple[bool, bool, str | None]:
    """Make the system match the toggles; return what is really in place.

    Returns ``(autostart_on, admin_on, warning)``. Switching to or from the
    admin task can be refused at the UAC prompt, so the result can differ from
    the request and must be what gets saved.
    """
    warning = None
    try:
        task_on = autostart_task.is_enabled()
        if want_auto and want_admin:
            if task_on or autostart_task.create(autostart.launch_argv()):
                autostart.disable()
                return True, True, None
            warning = "没有开启管理员模式自启，UAC 确认可能被拒绝。已改用普通权限自启。"
            autostart.enable()
            return True, False, warning
        if task_on and not autostart_task.delete():
            return True, True, "没有移除管理员模式自启，UAC 确认可能被拒绝。它仍然有效。"
        if want_auto:
            autostart.enable()
            return True, False, None
        autostart.disable()
        return False, False, None
    except OSError as e:
        log.exception("Changing autostart failed")
        warning = f"修改开机自启时出错：{e}"
    return autostart.is_enabled() or autostart_task.is_enabled(), autostart_task.is_enabled(), warning


def _stem(path: str) -> str:
    return Path(path.replace("\\", "/")).stem


class _Line(QWidget):
    """A settings row: title, description, and a control on the right."""

    def __init__(self, title: str, description: str = "", control: QWidget | None = None,
                 indent: bool = False, last: bool = False):
        super().__init__()
        w.styled(self, None if last else "line")
        lay = w.hbox(self, (18 if indent else 0, 11, 0, 11), 16)
        self.text_box = w.vbox()
        self.text_box.addWidget(w.label(title))
        self.description = w.label(description, "muted", wrap=True)
        self.description.setVisible(bool(description))
        self.text_box.addWidget(self.description)
        lay.addLayout(self.text_box, 1)
        if control is not None:
            lay.addWidget(control)


class GeneralPane(QWidget):
    def __init__(self, cfg: dict, auto_on: bool, admin_on: bool):
        super().__init__()
        self._cfg = cfg
        outer = w.vbox(self)
        body = QWidget()
        lay = w.vbox(body, (24, 18, 24, 18))
        outer.addWidget(w.scroll_area(body))

        lay.addWidget(w.label("开机", "group"))
        self.auto = w.Switch("登录后自动弹出 ShutStart")
        self.auto.setChecked(auto_on)
        lay.addWidget(_Line("登录后自动弹出 ShutStart", "写入当前用户的开机启动项", self.auto))
        self.admin = w.Switch("以管理员身份启动")
        self.admin.setChecked(admin_on)
        self.admin.setEnabled(auto_on)
        lay.addWidget(_Line(
            "以管理员身份启动",
            "可以关闭 SYSTEM 服务进程，比如 ToDesk_Service。由任务计划程序静默运行，"
            "开启和关闭时各确认一次 UAC。",
            self.admin, indent=True,
        ))
        self.auto.toggled.connect(self._auto_toggled)

        lay.addSpacing(18)
        lay.addWidget(w.label("倒计时", "group"))
        self.countdown = w.Switch("弹窗打开后开始倒计时")
        self.countdown.setChecked(bool(cfg.get("countdown_enabled", True)))
        lay.addWidget(_Line("弹窗打开后开始倒计时", "改动任何勾选都会重新计时", self.countdown))

        slider_box = QWidget()
        slider_lay = w.hbox(slider_box, spacing=12)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(config.COUNTDOWN_MIN, config.COUNTDOWN_MAX)
        self.slider.setSingleStep(10)
        self.slider.setPageStep(30)
        self.slider.setFixedWidth(190)
        self.slider.setAccessibleName("倒计时时长")
        self.seconds = config.clamp_countdown(cfg.get("countdown_seconds"))
        self.slider.setValue(self.seconds)
        self.slider.valueChanged.connect(self._slider_changed)
        self.secs_label = w.label(self._secs_text(self.seconds))
        self.secs_label.setMinimumWidth(68)
        self.secs_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        slider_lay.addWidget(self.slider)
        slider_lay.addWidget(self.secs_label)
        self.duration_line = _Line("时长", "30 秒到 10 分钟", slider_box, indent=True)
        lay.addWidget(self.duration_line)

        action = cfg.get("countdown_action", config.COUNTDOWN_CANCEL)
        self.action = w.Segmented(
            [(config.COUNTDOWN_CANCEL, "自动取消"), (config.COUNTDOWN_EXECUTE, "自动执行")], action
        )
        self.action_line = _Line("归零时", self._action_text(action), self.action, indent=True)
        self.action.changed.connect(
            lambda v: self.action_line.description.setText(self._action_text(v))
        )
        lay.addWidget(self.action_line)
        self.countdown.toggled.connect(self._countdown_toggled)
        self._countdown_toggled(self.countdown.isChecked())

        lay.addSpacing(18)
        lay.addWidget(w.label("文件", "group"))
        open_btn = w.button("打开文件夹")
        open_btn.clicked.connect(self._open_folder)
        files = _Line("配置和日志", "", open_btn, last=True)
        files.text_box.addWidget(w.ElidedLabel(str(config.appdata_dir()), "mono"))
        lay.addWidget(files)
        lay.addStretch(1)

    @staticmethod
    def _secs_text(s: int) -> str:
        if s < 60:
            return f"{s} 秒"
        return f"{s // 60} 分 {s % 60} 秒" if s % 60 else f"{s // 60} 分钟"

    @staticmethod
    def _action_text(action: str) -> str:
        if action == config.COUNTDOWN_EXECUTE:
            return "按当前勾选直接执行，等同于点确认"
        return "关闭窗口，什么都不做"

    def _auto_toggled(self, on: bool) -> None:
        self.admin.setEnabled(on)
        if not on:
            self.admin.setChecked(False)

    def _countdown_toggled(self, on: bool) -> None:
        self.duration_line.setVisible(on)
        self.action_line.setVisible(on)

    def _slider_changed(self, value: int) -> None:
        # Snap only moved values, so a hand-edited 45 survives until it's changed.
        self.seconds = max(config.COUNTDOWN_MIN, min(config.COUNTDOWN_MAX, round(value / 10) * 10))
        self.secs_label.setText(self._secs_text(self.seconds))

    def _open_folder(self) -> None:
        try:
            os.startfile(str(config.appdata_dir()))
        except OSError as e:
            QMessageBox.warning(self, "打不开文件夹", str(e))

    def values(self) -> dict:
        return {
            "countdown_enabled": self.countdown.isChecked(),
            "countdown_seconds": self.seconds,
            "countdown_action": self.action.value(),
        }


class _ItemsPane(QWidget):
    """List on the left, editor on the right. Works on the settings' own copy."""

    count_changed = pyqtSignal()
    kind = ""
    empty_title = ""
    empty_text = ""

    def __init__(self, items: list[dict]):
        super().__init__()
        self.items = items
        self._loading = False
        outer = w.vbox(self)
        self._stack = QStackedWidget()
        outer.addWidget(self._stack)
        self._stack.addWidget(self._build_empty())
        self._stack.addWidget(self._build_split())
        self._rebuild_list(self.items[0]["id"] if self.items else None)

    # -- layout ----------------------------------------------------------

    def _build_empty(self) -> QWidget:
        page = QWidget()
        lay = w.vbox(page, (24, 24, 24, 24), 10)
        lay.addStretch(1)
        icon_row = w.hbox()
        icon_row.addStretch(1)
        icon_row.addWidget(w.glyph(self.kind))
        icon_row.addStretch(1)
        lay.addLayout(icon_row)
        title = w.label(self.empty_title, "h2")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        text = w.label(self.empty_text, "body2", wrap=True)
        text.setAlignment(Qt.AlignCenter)
        lay.addWidget(text)
        btn_row = w.hbox()
        btn_row.addStretch(1)
        self.first_add = w.button("添加第一项", icon_name="plus")
        self.first_add.clicked.connect(self.add_item)
        btn_row.addWidget(self.first_add)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        lay.addStretch(1)
        return page

    def _build_split(self) -> QWidget:
        page = QWidget()
        split = w.hbox(page)
        master = QWidget()
        master.setFixedWidth(232)
        m = w.vbox(master)
        head = w.hbox(margins=(12, 8, 8, 8), spacing=2)
        self.add_btn = w.button("添加", icon_name="plus")
        self.add_btn.clicked.connect(self.add_item)
        head.addWidget(self.add_btn)
        head.addStretch(1)
        self.up_btn = w.icon_button("up", "上移")
        self.up_btn.clicked.connect(lambda: self.move(-1))
        head.addWidget(self.up_btn)
        self.down_btn = w.icon_button("down", "下移")
        self.down_btn.clicked.connect(lambda: self.move(1))
        head.addWidget(self.down_btn)
        m.addLayout(head)
        m.addWidget(w.hline())
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._row_changed)
        m.addWidget(self.list, 1)
        split.addWidget(master)
        split.addWidget(w.vline())

        form = QWidget()
        self._form = w.vbox(form, (24, 18, 24, 18), 14)
        self._build_form(self._form)
        self._form.addStretch(1)
        delete = w.button("删除这一项", "danger")
        delete.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        delete.clicked.connect(self.delete_current)
        self._form.addWidget(delete)
        split.addWidget(w.scroll_area(form), 1)
        return page

    @staticmethod
    def _field(title: str, field: QWidget, help_text: str = "") -> w.QVBoxLayout:
        box = w.vbox(spacing=5)
        box.addWidget(w.label(title, "name"))
        box.addWidget(field)
        if help_text:
            box.addWidget(w.label(help_text, "muted", wrap=True))
        return box

    @staticmethod
    def _toggle(title: str, switch: w.Switch, description: str = "") -> w.QHBoxLayout:
        box = w.hbox(spacing=12)
        text = w.vbox()
        text.addWidget(w.label(title, "name"))
        if description:
            text.addWidget(w.label(description, "muted", wrap=True))
        box.addLayout(text, 1)
        box.addWidget(switch)
        return box

    # -- subclass hooks --------------------------------------------------

    def _build_form(self, form: w.QVBoxLayout) -> None:
        raise NotImplementedError

    def _load_form(self, item: dict) -> None:
        raise NotImplementedError

    def _row_detail(self, item: dict) -> str:
        raise NotImplementedError

    def _new_item(self) -> dict:
        raise NotImplementedError

    # -- list behaviour --------------------------------------------------

    def _rebuild_list(self, select_id: str | None) -> None:
        self._loading = True
        self.list.clear()
        for item in self.items:
            entry = QListWidgetItem()
            entry.setSizeHint(QSize(0, 48))
            self.list.addItem(entry)
            self.list.setItemWidget(entry, self._make_row(item))
        self._stack.setCurrentIndex(1 if self.items else 0)
        row = next((i for i, it in enumerate(self.items) if it["id"] == select_id), 0)
        self._loading = False
        if self.items:
            self.list.setCurrentRow(row)
            self._row_changed(row)
        self.count_changed.emit()

    def _make_row(self, item: dict) -> QWidget:
        row = QWidget()
        row.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay = w.vbox(row, (10, 5, 10, 5))
        lay.addWidget(w.ElidedLabel(item.get("display_name") or "未命名", "name"))
        lay.addWidget(w.ElidedLabel(self._row_detail(item), "mono"))
        return row

    def _update_current_row(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self.items):
            self.list.setItemWidget(self.list.item(row), self._make_row(self.items[row]))

    def current(self) -> dict | None:
        row = self.list.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def select(self, item_id: str) -> None:
        for i, it in enumerate(self.items):
            if it["id"] == item_id:
                self.list.setCurrentRow(i)

    def _row_changed(self, row: int) -> None:
        if self._loading or not 0 <= row < len(self.items):
            return
        self.up_btn.setEnabled(row > 0)
        self.down_btn.setEnabled(row < len(self.items) - 1)
        self._loading = True
        self._load_form(self.items[row])
        self._loading = False

    def add_item(self) -> None:
        item = self._new_item()
        self.items.append(item)
        self._rebuild_list(item["id"])
        self.name_edit.setFocus()

    def move(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if 0 <= row < len(self.items) and 0 <= target < len(self.items):
            self.items[row], self.items[target] = self.items[target], self.items[row]
            self._rebuild_list(self.items[target]["id"])

    def delete_current(self) -> None:
        row = self.list.currentRow()
        if not 0 <= row < len(self.items):
            return
        self.items.pop(row)
        following = self.items[min(row, len(self.items) - 1)]["id"] if self.items else None
        self._rebuild_list(following)

    def _name_edited(self, text: str) -> None:
        item = self.current()
        if item is not None and not self._loading:
            item["display_name"] = text
            self._update_current_row()

    def _default_toggled(self, on: bool) -> None:
        item = self.current()
        if item is not None and not self._loading:
            item["default_checked"] = on


class _ChipBox(QWidget):
    """Bordered box of wrapping process-name chips; as tall as its lines need."""

    def __init__(self):
        super().__init__()
        self.setObjectName("chips")
        w.styled(self)
        self.flow = w.FlowLayout(self)

    def refit(self) -> None:
        self.setFixedHeight(self.flow.heightForWidth(max(self.width(), 1)))
        self.flow.invalidate()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.refit()


class ClosePane(_ItemsPane):
    kind = "close"
    empty_title = "还没有要关闭的软件"
    empty_text = "比如开机自启的远控软件。填上进程名，弹窗里就能一键关闭。"

    def _new_item(self) -> dict:
        return {"id": config.new_item_id("a"), "display_name": "", "process_names": [],
                "default_checked": True}

    def _row_detail(self, item: dict) -> str:
        return ", ".join(item.get("process_names", [])) or "未填进程名"

    def _build_form(self, form) -> None:
        self.name_edit = QLineEdit()
        self.name_edit.setAccessibleName("显示名")
        self.name_edit.textEdited.connect(self._name_edited)
        form.addLayout(self._field("显示名", self.name_edit))

        self._chips = _ChipBox()
        self._flow = self._chips.flow
        self.proc_edit = QLineEdit()
        self.proc_edit.setProperty("role", "bare")
        self.proc_edit.setPlaceholderText("输入进程名后按回车")
        self.proc_edit.setAccessibleName("添加进程名")
        self.proc_edit.setMinimumWidth(170)
        self.proc_edit.returnPressed.connect(self._add_typed)
        self.proc_edit.installEventFilter(self)
        self._flow.addWidget(self.proc_edit)

        box = self._field(
            "进程名", self._chips,
            "不区分大小写，.exe 可省略。主程序和守护进程都要填，否则会被重新拉起。",
        )
        self.pick_btn = w.button("从运行中的进程选择…", "link")
        self.pick_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.pick_btn.clicked.connect(self._open_picker)
        box.addWidget(self.pick_btn)
        form.addLayout(box)

        self.default_switch = w.Switch("默认勾选")
        self.default_switch.toggled.connect(self._default_toggled)
        form.addLayout(self._toggle("默认勾选", self.default_switch, "检测到它在运行时，自动勾上"))

    def eventFilter(self, obj, event) -> bool:
        if obj is self.proc_edit and event.type() in (event.FocusIn, event.FocusOut):
            w.set_prop(self._chips, "focus", event.type() == event.FocusIn)
        return super().eventFilter(obj, event)

    def _load_form(self, item: dict) -> None:
        self.name_edit.setText(item.get("display_name", ""))
        self.default_switch.setChecked(bool(item.get("default_checked", True)))
        self.proc_edit.clear()
        self._render_chips(item)

    def _render_chips(self, item: dict) -> None:
        while self._flow.count() > 1:
            w.discard(self._flow.takeAt(0).widget())
        self._flow.takeAt(0)
        for index, name in enumerate(item.get("process_names", [])):
            self._flow.addWidget(self._chip(name, index))
        self._flow.addWidget(self.proc_edit)
        self._chips.refit()
        # New chips report their real size only once the stylesheet has polished them.
        QTimer.singleShot(0, self._chips.refit)

    def _chip(self, name: str, index: int) -> QWidget:
        chip = QWidget()
        w.styled(chip, "chip")
        chip.setFixedHeight(24)
        lay = w.hbox(chip, (8, 0, 4, 0), 4)
        lay.addWidget(w.label(name, "mono"))
        remove = w.button(role="chipx", icon_name="x")
        remove.setIconSize(QSize(10, 10))
        remove.setAccessibleName(f"移除 {name}")
        remove.clicked.connect(lambda _=False, i=index: self._remove_proc(i))
        lay.addWidget(remove)
        return chip

    def _remove_proc(self, index: int) -> None:
        item = self.current()
        if item is not None:
            item["process_names"].pop(index)
            self._render_chips(item)
            self._update_current_row()

    def _add_typed(self) -> None:
        item, name = self.current(), self.proc_edit.text().strip()
        if item is None or not name:
            return
        self.proc_edit.clear()
        existing = {norm_name(n) for n in item["process_names"]}
        if norm_name(name) not in existing:
            item["process_names"].append(name)
            self._render_chips(item)
            self._update_current_row()
        self.proc_edit.setFocus()

    def _picker(self, current: list[str]) -> ProcessPicker:
        return ProcessPicker(current, self)

    def _open_picker(self) -> None:
        item = self.current()
        if item is None:
            return
        picker = self._picker(item["process_names"])
        if picker.exec_() != QDialog.Accepted:
            return
        item["process_names"] = picker.names()
        if not item.get("display_name") and item["process_names"]:
            item["display_name"] = _stem(item["process_names"][0])
            self.name_edit.setText(item["display_name"])
        self._render_chips(item)
        self._update_current_row()


class StartPane(_ItemsPane):
    kind = "start"
    empty_title = "还没有要启动的软件"
    empty_text = "比如没有设自启的代理工具。选好程序，弹窗里就能一键启动。"

    def _new_item(self) -> dict:
        return {"id": config.new_item_id("b"), "display_name": "", "exe_path": "", "args": "",
                "working_dir": "", "default_checked": True, "default_admin": False}

    def _row_detail(self, item: dict) -> str:
        return os.path.basename(item.get("exe_path", "").replace("/", "\\").split("\\")[-1]) or "未选择程序"

    def _build_form(self, form) -> None:
        self.name_edit = QLineEdit()
        self.name_edit.setAccessibleName("显示名")
        self.name_edit.textEdited.connect(self._name_edited)
        form.addLayout(self._field("显示名", self.name_edit))

        path_box = w.vbox(spacing=5)
        path_box.addWidget(w.label("程序路径", "name"))
        row = w.hbox(spacing=6)
        self.path_edit = QLineEdit()
        self.path_edit.setProperty("role", "mono")
        self.path_edit.setAccessibleName("程序路径")
        self.path_edit.textEdited.connect(self._path_edited)
        row.addWidget(self.path_edit, 1)
        browse = w.button("浏览…")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        path_box.addLayout(row)
        self.path_note = w.label("", "muted", wrap=True)
        path_box.addWidget(self.path_note)
        form.addLayout(path_box)

        self.args_edit = QLineEdit()
        self.args_edit.setProperty("role", "mono")
        self.args_edit.setPlaceholderText("可选")
        self.args_edit.setAccessibleName("启动参数")
        self.args_edit.textEdited.connect(lambda t: self._set_text("args", t))
        form.addLayout(self._field("启动参数", self.args_edit, "按原样传递，带空格的路径用双引号括起"))

        self.wd_edit = QLineEdit()
        self.wd_edit.setProperty("role", "mono")
        self.wd_edit.setPlaceholderText("默认为程序所在目录")
        self.wd_edit.setAccessibleName("工作目录")
        self.wd_edit.textEdited.connect(lambda t: self._set_text("working_dir", t))
        form.addLayout(self._field("工作目录", self.wd_edit))

        self.default_switch = w.Switch("默认勾选")
        self.default_switch.toggled.connect(self._default_toggled)
        form.addLayout(self._toggle("默认勾选", self.default_switch))
        self.admin_switch = w.Switch("默认以管理员身份启动")
        self.admin_switch.toggled.connect(self._admin_toggled)
        form.addLayout(self._toggle(
            "默认以管理员身份启动", self.admin_switch, "每次启动会单独确认一次 UAC"
        ))

    def _load_form(self, item: dict) -> None:
        self.name_edit.setText(item.get("display_name", ""))
        self.path_edit.setText(item.get("exe_path", ""))
        self.args_edit.setText(item.get("args", ""))
        self.wd_edit.setText(item.get("working_dir", ""))
        self.default_switch.setChecked(bool(item.get("default_checked", True)))
        self.admin_switch.setChecked(bool(item.get("default_admin", False)))
        self._update_path_note(item)

    def _update_path_note(self, item: dict) -> None:
        if item.get("exe_path") and not launcher.target_exists(item):
            self.path_note.setText("找不到这个文件，开机时会跳过它")
            w.set_prop(self.path_note, "role", "err")
        else:
            self.path_note.setText("支持 %LOCALAPPDATA% 等环境变量，也可以选 .lnk 或 .bat")
            w.set_prop(self.path_note, "role", "muted")

    def _set_text(self, key: str, text: str) -> None:
        item = self.current()
        if item is not None and not self._loading:
            item[key] = text

    def _path_edited(self, text: str) -> None:
        item = self.current()
        if item is not None and not self._loading:
            item["exe_path"] = text
            self._update_path_note(item)
            self._update_current_row()

    def _admin_toggled(self, on: bool) -> None:
        item = self.current()
        if item is not None and not self._loading:
            item["default_admin"] = on

    def _browse(self) -> None:
        item = self.current()
        if item is None:
            return
        # DontResolveSymlinks keeps a chosen .lnk instead of swapping in its target.
        path, _ = QFileDialog.getOpenFileName(
            self, "选择程序", "", "程序和脚本 (*.exe *.lnk *.bat *.cmd *.com);;所有文件 (*)",
            options=QFileDialog.DontResolveSymlinks,
        )
        if not path:
            return
        path = os.path.normpath(path)
        item["exe_path"] = path
        self.path_edit.setText(path)
        if not item.get("display_name"):
            item["display_name"] = _stem(path)
            self.name_edit.setText(item["display_name"])
        self._update_path_note(item)
        self._update_current_row()


class _EntryRow(QWidget):
    def __init__(self, entry: dict, pane: "StartupPane"):
        super().__init__()
        self.entry = entry
        self._pane = pane
        w.styled(self, "ent", hover=True)
        lay = w.hbox(self, (24, 8, 14, 8), 12)
        text = w.vbox()
        top = w.hbox(spacing=6)
        is_service = bool(entry.get("is_service_like"))
        top.addWidget(w.label(entry.get("name", ""), "body2" if is_service else "name"))
        if is_service:
            top.addWidget(w.label("服务类", "tagWarn"))
        if not entry.get("approved_subkey"):
            top.addWidget(w.label("仅一次", "tagWarn"))
        top.addStretch(1)
        text.addLayout(top)
        text.addWidget(w.ElidedLabel(entry.get("command", ""), "monoOff" if is_service else "mono"))
        lay.addLayout(text, 1)
        source = w.label(entry.get("source", ""), "source")
        source.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(source)

        if entry.get("is_writable") and entry.get("approved_subkey"):
            self.switch: w.Switch | None = w.Switch(f"启用 {entry.get('name', '')}")
            self.switch.setChecked(bool(entry.get("enabled")))
            self.switch.clicked.connect(self._toggled)
            lay.addWidget(self.switch)
        else:
            self.switch = None
            lock = w.label()
            lock.setPixmap(w.pixmap("lock", theme.INK3, 14))
            lock.setFixedWidth(34)
            lock.setAlignment(Qt.AlignCenter)
            lock.setToolTip(entry.get("readonly_reason") or "这一项不能修改")
            lay.addWidget(lock)

        more = w.icon_button("more", "更多操作")
        more.clicked.connect(lambda: self._pane.show_menu(entry, more.mapToGlobal(more.rect().bottomLeft())))
        lay.addWidget(more)

    def _toggled(self, on: bool) -> None:
        self._pane.set_enabled(self.entry, on, self.switch)

    def contextMenuEvent(self, event) -> None:
        self._pane.show_menu(self.entry, event.globalPos())


class StartupPane(QWidget):
    """Windows' own startup items. Changes apply at once, like Task Manager."""

    show_services_changed = pyqtSignal(bool)

    def __init__(self, show_services: bool):
        super().__init__()
        self._elevated = winutil.is_elevated()
        self._rows: list[_EntryRow] = []
        try:
            self.entries = startup_inventory.enumerate_entries(self._elevated)
            load_error = None
        except OSError as e:
            log.exception("Reading startup items failed")
            self.entries = []
            load_error = str(e)

        outer = w.vbox(self)
        if not self._elevated:
            banner = QWidget()
            banner.setObjectName("warnBanner")
            w.styled(banner)
            lay = w.hbox(banner, (24, 9, 24, 9), 8)
            lock = w.label()
            lock.setPixmap(w.pixmap("lock", theme.WARN_TEXT, 14))
            lay.addWidget(lock)
            lay.addWidget(w.label("当前是普通权限，HKLM 和公共启动文件夹的条目只能查看。"), 1)
            outer.addWidget(banner)

        tools = w.hbox(margins=(24, 10, 24, 10), spacing=14)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称、命令或来源")
        self.search.setAccessibleName("搜索启动项")
        self.search.addAction(w.icon("search", theme.INK3), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        tools.addWidget(self.search, 1)
        self.show_services = w.Check("显示服务类")
        self.show_services.setChecked(show_services)
        self.show_services.toggled.connect(self._services_toggled)
        tools.addWidget(self.show_services)
        outer.addLayout(tools)
        outer.addWidget(w.hline())

        body = QWidget()
        rows = w.vbox(body)
        for entry in self.entries:
            row = _EntryRow(entry, self)
            self._rows.append(row)
            rows.addWidget(row)
        self.empty = w.label(load_error and f"读取启动项失败：{load_error}" or "没有匹配的启动项", "body2")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setContentsMargins(0, 32, 0, 32)
        rows.addWidget(self.empty)
        rows.addStretch(1)
        outer.addWidget(w.scroll_area(body), 1)
        self._filter()

    def visible_count(self) -> int:
        return sum(1 for e in self.entries if not e.get("is_service_like"))

    def _services_toggled(self, on: bool) -> None:
        self._filter()
        self.show_services_changed.emit(on)

    def _filter(self, *_) -> None:
        query = self.search.text().strip().lower()
        show_services = self.show_services.isChecked()
        shown = 0
        for row in self._rows:
            e = row.entry
            text = f"{e.get('name', '')} {e.get('command', '')} {e.get('source', '')}".lower()
            visible = (show_services or not e.get("is_service_like")) and (not query or query in text)
            row.setVisible(visible)
            shown += visible
        self.empty.setVisible(shown == 0)

    def set_enabled(self, entry: dict, on: bool, switch: w.Switch | None) -> None:
        try:
            startup_inventory.set_enabled(entry, on)
        except OSError as e:
            log.exception("Toggling startup item failed")
            if switch is not None:
                switch.setChecked(not on)
            QMessageBox.warning(self, "没有改成", f"{entry.get('name', '')}：{e}")

    def show_menu(self, entry: dict, pos) -> None:
        menu = QMenu(self)
        menu.addAction("打开文件所在位置", lambda: self.open_location(entry))
        menu.addAction("复制命令", lambda: QApplication.clipboard().setText(entry.get("command", "")))
        menu.exec_(pos)

    def open_location(self, entry: dict) -> None:
        path = os.path.expandvars(entry.get("location") or entry.get("target_exe") or "")
        if not path or not os.path.exists(path):
            QMessageBox.information(self, "找不到文件", f"这一项指向的文件不存在：\n{path or '（空）'}")
            return
        subprocess.Popen(f'explorer /select,"{path}"')


class _NavButton(QPushButton):
    def __init__(self, title: str):
        super().__init__()
        self.setProperty("role", "nav")
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(title)
        lay = w.hbox(self, (10, 0, 10, 0), 8)
        self._title = w.label(title)
        self._count = w.label("", "faint")
        for child in (self._title, self._count):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self._title)
        lay.addStretch(1)
        lay.addWidget(self._count)
        self.toggled.connect(self._restyle)
        self._restyle(False)

    def _restyle(self, on: bool) -> None:
        w.set_prop(self._title, "role", "name" if on else "body2")

    def set_count(self, n: int | None) -> None:
        self._count.setText("" if n is None else str(n))


class SettingsDialog(QDialog):
    """Edits a private copy of the config; only 保存 writes it back."""

    PAGES = ("general", "close", "start", "startup")

    def __init__(self, banner: str | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ShutStart 设置")
        self.setWindowFlags(
            Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint
            | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint
        )
        self.setMinimumSize(760, 520)
        self._first_run = banner is not None

        self._cfg = config.load()
        a_items = copy.deepcopy(self._cfg.get("a_list", []))
        b_items = copy.deepcopy(self._cfg.get("b_list", []))

        task_on = autostart_task.is_enabled()
        self._initial_admin = task_on
        self._initial_auto = task_on or autostart.is_enabled()
        if self._first_run:
            self._initial_auto = self._initial_auto or bool(self._cfg.get("autostart_enabled", True))

        root = w.vbox(self)
        if banner:
            bar = QWidget()
            bar.setObjectName("banner")
            w.styled(bar)
            lay = w.hbox(bar, (24, 10, 24, 10))
            lay.addWidget(w.label(banner, wrap=True))
            root.addWidget(bar)

        body = w.hbox()
        nav = QWidget()
        nav.setObjectName("nav")
        w.styled(nav)
        nav.setFixedWidth(172)
        nav_lay = w.vbox(nav, (8, 12, 8, 10), 2)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav: dict[str, _NavButton] = {}
        for key, title in zip(self.PAGES, ("常规", "关闭项", "启动项", "本机启动项")):
            btn = _NavButton(title)
            btn.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self._nav_group.addButton(btn)
            self._nav[key] = btn
            nav_lay.addWidget(btn)
        nav_lay.addStretch(1)
        from .. import __version__

        version = w.label(f"{_VERSION_TEXT} {__version__}", "faint")
        version.setContentsMargins(10, 0, 0, 0)
        nav_lay.addWidget(version)
        body.addWidget(nav)

        self._pages = QStackedWidget()
        self.general = GeneralPane(self._cfg, self._initial_auto, self._initial_admin)
        self.close_pane = ClosePane(a_items)
        self.start_pane = StartPane(b_items)
        self.startup_pane = StartupPane(bool(self._cfg.get("show_service_startups", False)))
        self.startup_pane.show_services_changed.connect(self._save_show_services)
        for page in (self.general, self.close_pane, self.start_pane, self.startup_pane):
            self._pages.addWidget(page)
        body.addWidget(self._pages, 1)
        root.addLayout(body, 1)
        root.addWidget(w.hline())

        foot = w.hbox(margins=(24, 12, 16, 12), spacing=8)
        self.message = w.label("", "muted", wrap=True)
        foot.addWidget(self.message, 1)
        self.cancel_btn = w.button("取消")
        self.cancel_btn.clicked.connect(self.reject)
        foot.addWidget(self.cancel_btn)
        self.save_btn = w.button("保存", "primary")
        self.save_btn.clicked.connect(self.save)
        foot.addWidget(self.save_btn)
        root.addLayout(foot)

        self.close_pane.count_changed.connect(self._refresh_counts)
        self.start_pane.count_changed.connect(self._refresh_counts)
        self._refresh_counts()
        self.show_page("close" if self._first_run else "general")
        size = config.get_window_size(self._cfg, "settings_dialog")
        self.resize(*(size or (880, 640)))

    def show_page(self, key: str) -> None:
        self._nav[key].setChecked(True)
        self._pages.setCurrentIndex(self.PAGES.index(key))
        self._set_message(
            "开关立即生效，和任务管理器的启动应用相同，可以随时改回" if key == "startup" else ""
        )

    def current_page(self) -> str:
        return self.PAGES[self._pages.currentIndex()]

    def _set_message(self, text: str, error: bool = False) -> None:
        self.message.setText(text)
        w.set_prop(self.message, "role", "err" if error else "muted")

    def _refresh_counts(self) -> None:
        self._nav["close"].set_count(len(self.close_pane.items))
        self._nav["start"].set_count(len(self.start_pane.items))
        self._nav["startup"].set_count(self.startup_pane.visible_count())

    def _save_show_services(self, on: bool) -> None:
        try:
            config.update({"show_service_startups": on})
        except OSError:
            log.exception("Saving the startup filter failed")

    def _clean_lists(self) -> tuple[list[dict], list[dict]] | None:
        """Tidy both lists for saving. On a problem, show it and return None."""
        close_items = []
        for item in self.close_pane.items:
            name = item.get("display_name", "").strip()
            procs = [p.strip() for p in item.get("process_names", []) if p.strip()]
            if not name and not procs:
                continue
            if not procs:
                self._point_at("close", self.close_pane, item, f"{name} 还没有填进程名")
                return None
            close_items.append({**item, "display_name": name or _stem(procs[0]), "process_names": procs})
        start_items = []
        for item in self.start_pane.items:
            name = item.get("display_name", "").strip()
            path = item.get("exe_path", "").strip()
            if not name and not path:
                continue
            if not path:
                self._point_at("start", self.start_pane, item, f"{name} 还没有选择程序")
                return None
            start_items.append({
                **item,
                "display_name": name or _stem(path),
                "exe_path": path,
                "args": item.get("args", "").strip(),
                "working_dir": item.get("working_dir", "").strip(),
            })
        return close_items, start_items

    def _point_at(self, page: str, pane: _ItemsPane, item: dict, message: str) -> None:
        self.show_page(page)
        pane.select(item["id"])
        self._set_message(message, error=True)

    def save(self) -> None:
        cleaned = self._clean_lists()
        if cleaned is None:
            return
        close_items, start_items = cleaned
        want_auto = self.general.auto.isChecked()
        want_admin = want_auto and self.general.admin.isChecked()
        auto_on, admin_on, warning = want_auto, want_admin, None
        changed = want_auto != self._initial_auto or want_admin != self._initial_admin
        if changed or self._first_run:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                auto_on, admin_on, warning = apply_autostart(want_auto, want_admin)
            finally:
                QApplication.restoreOverrideCursor()
        changes = {
            **self.general.values(),
            "autostart_enabled": auto_on,
            "autostart_admin": admin_on,
            "a_list": close_items,
            "b_list": start_items,
        }
        try:
            config.update(changes)
        except OSError as e:
            QMessageBox.critical(self, "保存失败", f"无法写入配置文件，改动没有保存：\n{e}")
            return
        if warning:
            QMessageBox.warning(self, "开机自启没有改成", warning)
        self.accept()

    def done(self, result: int) -> None:
        try:
            config.set_window_size("settings_dialog", self.width(), self.height())
        except OSError:
            log.exception("Could not save the window size")
        super().done(result)
