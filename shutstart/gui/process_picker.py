"""Modal list of running processes, for filling in a close item's process names."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import psutil
from PyQt5.QtCore import QThread, Qt, pyqtSignal
from PyQt5.QtWidgets import QDialog, QLineEdit, QWidget

from . import theme, widgets as w

log = logging.getLogger(__name__)

_SYSTEM_USERS = {"system", "local service", "network service"}


def norm_name(name: str) -> str:
    """Compare process names the way the scanner does: no case, .exe optional."""
    n = (name or "").strip().lower()
    return n[:-4] if n.endswith(".exe") else n


@dataclass
class ProcessInfo:
    name: str
    count: int
    system: bool


def list_processes() -> list[ProcessInfo]:
    """Running processes grouped by name; unreadable owners count as system."""
    found: dict[str, ProcessInfo] = {}
    for proc in psutil.process_iter(["name", "username"]):
        try:
            name = proc.info.get("name") or ""
            user = proc.info.get("username")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if not name:
            continue
        system = not user or user.rsplit("\\", 1)[-1].lower() in _SYSTEM_USERS
        entry = found.get(norm_name(name))
        if entry is None:
            found[norm_name(name)] = ProcessInfo(name, 1, system)
        else:
            entry.count += 1
            entry.system = entry.system and system
    return sorted(found.values(), key=lambda p: p.name.lower())


class _ListThread(QThread):
    listed = pyqtSignal(object)

    def run(self) -> None:
        try:
            self.listed.emit(list_processes())
        except Exception:
            log.exception("Listing processes failed")
            self.listed.emit([])


class ProcessPicker(QDialog):
    def __init__(self, current: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("从运行中的进程选择")
        self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.resize(440, 480)
        self._selected: dict[str, str] = {norm_name(n): n for n in current}
        self._processes: list[ProcessInfo] = []

        root = w.vbox(self)
        top = w.vbox(margins=(16, 14, 16, 10), spacing=8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索进程名")
        self._search.setAccessibleName("搜索进程名")
        self._search.addAction(w.icon("search", theme.INK3), QLineEdit.LeadingPosition)
        self._search.textChanged.connect(self._render)
        top.addWidget(self._search)
        root.addLayout(top)
        root.addWidget(w.hline())

        self._body = QWidget()
        self._rows = w.vbox(self._body, (6, 4, 6, 4), 0)
        root.addWidget(w.scroll_area(self._body), 1)
        root.addWidget(w.hline())

        foot = w.hbox(margins=(16, 12, 16, 12), spacing=8)
        self._show_system = w.Check("显示系统进程")
        self._show_system.setChecked(True)
        self._show_system.toggled.connect(self._render)
        foot.addWidget(self._show_system)
        foot.addStretch(1)
        cancel = w.button("取消")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self._ok = w.button("", "primary")
        self._ok.clicked.connect(self.accept)
        foot.addWidget(self._ok)
        root.addLayout(foot)
        self._update_ok()

        self._rows.addWidget(w.label("正在读取进程列表…", "body2"))
        self._thread = _ListThread(self)
        self._thread.listed.connect(self._on_listed)
        self._thread.start()

    def _on_listed(self, processes: list[ProcessInfo]) -> None:
        self._processes = processes
        self._render()

    def visible_processes(self) -> list[ProcessInfo]:
        query = self._search.text().strip().lower()
        return [
            p for p in self._processes
            if (self._show_system.isChecked() or not p.system)
            and (not query or query in p.name.lower())
        ]

    def _render(self, *_) -> None:
        while self._rows.count():
            w.discard(self._rows.takeAt(0).widget())
        shown = self.visible_processes()
        for proc in shown:
            self._rows.addWidget(self._row(proc))
        if not shown:
            self._rows.addWidget(w.label("没有匹配的进程", "body2"))
        self._rows.addStretch(1)

    def _row(self, proc: ProcessInfo) -> QWidget:
        row = QWidget()
        w.styled(row, "row", hover=True)
        lay = w.hbox(row, (10, 6, 10, 6), 10)
        check = w.Check(tone="close")
        check.setAccessibleName(proc.name)
        check.setChecked(norm_name(proc.name) in self._selected)
        check.toggled.connect(lambda on, p=proc: self._toggle(p, on))
        lay.addWidget(check)
        lay.addWidget(w.ElidedLabel(proc.name, "mono"), 1)
        lay.addWidget(w.label(f"{'系统 · ' if proc.system else ''}{proc.count} 个", "faint"))
        row.mouseReleaseEvent = lambda e, c=check: c.click()
        return row

    def _toggle(self, proc: ProcessInfo, on: bool) -> None:
        key = norm_name(proc.name)
        if on:
            self._selected.setdefault(key, proc.name)
        else:
            self._selected.pop(key, None)
        self._update_ok()

    def _update_ok(self) -> None:
        self._ok.setText(f"使用这 {len(self._selected)} 个")
        self._ok.setEnabled(bool(self._selected))

    def names(self) -> list[str]:
        return list(self._selected.values())

    def done(self, result: int) -> None:
        if self._thread.isRunning():
            self._thread.wait(3000)
        super().done(result)
