"""Small reusable controls: vector icons, checkbox, switch, segments, flow layout."""
from __future__ import annotations

from functools import lru_cache

from PyQt5.QtCore import (
    QByteArray,
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme

_ICONS = {
    "stop": '<rect x="2" y="2" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
    "play": '<path d="M4 2.2v11.6a.6.6 0 0 0 .92.5l9.2-5.8a.6.6 0 0 0 0-1l-9.2-5.8A.6.6 0 0 0 4 2.2z" fill="currentColor" stroke="none"/>',
    "gear": '<circle cx="8" cy="8" r="2.2"/><path d="M8 1.6v1.6M8 12.8v1.6M1.6 8h1.6M12.8 8h1.6M3.5 3.5l1.1 1.1M11.4 11.4l1.1 1.1M3.5 12.5l1.1-1.1M11.4 4.6l1.1-1.1"/>',
    "refresh": '<path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/><path d="M13.5 1.8v3h-3"/>',
    "shield": '<path d="M8 1.8l5 1.8v4c0 3.2-2.1 5.4-5 6.6-2.9-1.2-5-3.4-5-6.6v-4z"/>',
    "check": '<path d="M3 8.5l3.2 3.2L13 4.8"/>',
    "x": '<path d="M4 4l8 8M12 4l-8 8"/>',
    "up": '<path d="M8 13V3M3.5 7.5L8 3l4.5 4.5"/>',
    "down": '<path d="M8 3v10M3.5 8.5L8 13l4.5-4.5"/>',
    "plus": '<path d="M8 3v10M3 8h10"/>',
    "search": '<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14"/>',
    "lock": '<rect x="3.5" y="7" width="9" height="6.5" rx="1.2"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/>',
    "more": '<g fill="currentColor" stroke="none"><circle cx="3.5" cy="8" r="1.3"/><circle cx="8" cy="8" r="1.3"/><circle cx="12.5" cy="8" r="1.3"/></g>',
    "warn": '<path d="M8 2.4l6 10.6H2z"/><path d="M8 6.6v3M8 11.3v.1"/>',
    "skip": '<circle cx="8" cy="8" r="5.5"/><path d="M5 8h6"/>',
}


@lru_cache(maxsize=128)
def pixmap(name: str, color: str = theme.INK2, size: int = 16) -> QPixmap:
    body = _ICONS[name].replace("currentColor", color)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        f'stroke="{color}" stroke-width="1.6" stroke-linecap="round" '
        f'stroke-linejoin="round">{body}</svg>'
    )
    app = QApplication.instance()
    ratio = app.devicePixelRatio() if app else 1.0
    px = QPixmap(round(size * ratio), round(size * ratio))
    px.fill(Qt.transparent)
    painter = QPainter(px)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
    painter.end()
    px.setDevicePixelRatio(ratio)
    return px


def icon(name: str, color: str = theme.INK2, size: int = 16) -> QIcon:
    return QIcon(pixmap(name, color, size))


def set_prop(widget: QWidget, name: str, value) -> None:
    """Change a dynamic property and re-evaluate the stylesheet for it."""
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def styled(widget: QWidget, role: str | None = None, hover: bool = False) -> QWidget:
    """Make a plain QWidget honour stylesheet backgrounds and borders."""
    widget.setAttribute(Qt.WA_StyledBackground, True)
    if hover:
        widget.setAttribute(Qt.WA_Hover, True)
    if role:
        widget.setProperty("role", role)
    return widget


def label(text: str = "", role: str | None = None, wrap: bool = False) -> QLabel:
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    if role:
        w.setProperty("role", role)
    if wrap:
        w.setWordWrap(True)
    return w


def button(text: str = "", role: str | None = None, icon_name: str | None = None,
           icon_color: str = theme.INK2) -> QPushButton:
    b = QPushButton(text)
    b.setAutoDefault(False)
    b.setDefault(False)
    b.setCursor(Qt.PointingHandCursor)
    if role:
        b.setProperty("role", role)
    if icon_name:
        b.setIcon(icon(icon_name, icon_color))
    return b


def icon_button(name: str, tip: str) -> QPushButton:
    b = button(role="ico", icon_name=name)
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setIconSize(QSize(16, 16))
    return b


def hline() -> QFrame:
    f = QFrame()
    f.setProperty("role", "hline")
    f.setFixedHeight(1)
    return f


def vline(role: str = "vline", height: int | None = None) -> QFrame:
    f = QFrame()
    f.setProperty("role", role)
    f.setFixedWidth(1)
    if height:
        f.setFixedHeight(height)
    return f


def glyph(kind: str) -> QLabel:
    """Tinted square marking the close (stop) or start (play) column."""
    is_close = kind == "close"
    w = QLabel()
    w.setProperty("role", "glyphClose" if is_close else "glyphStart")
    w.setFixedSize(24, 24)
    w.setAlignment(Qt.AlignCenter)
    w.setPixmap(pixmap("stop" if is_close else "play", theme.CLOSE if is_close else theme.START, 12))
    return w


def scroll_area(body: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body.setObjectName("plain")
    styled(body)
    area.setWidget(body)
    return area


def vbox(parent=None, margins=(0, 0, 0, 0), spacing: int = 0) -> QVBoxLayout:
    lay = QVBoxLayout(parent) if parent is not None else QVBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def hbox(parent=None, margins=(0, 0, 0, 0), spacing: int = 0) -> QHBoxLayout:
    lay = QHBoxLayout(parent) if parent is not None else QHBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def discard(widget: QWidget | None) -> None:
    """Remove a widget from view now; Qt frees it on the next event-loop turn."""
    if widget is not None:
        widget.hide()
        widget.setParent(None)
        widget.deleteLater()


class ElidedLabel(QLabel):
    """Single-line label that shortens with an ellipsis and shows the rest as a tooltip."""

    def __init__(self, text: str = "", role: str | None = None):
        super().__init__()
        self._full = ""
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(1)
        if role:
            self.setProperty("role", role)
        self.set_full(text)

    def set_full(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.ensurePolished()
        self.setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(self.width(), 1)))


class Check(QAbstractButton):
    """Checkbox painted to match the theme; ``tone`` picks its checked colour."""

    _BOX = 16
    _TONES = {"ink": theme.INK, "close": theme.CLOSE, "start": theme.START}

    def __init__(self, text: str = "", tone: str = "ink", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self._color = QColor(self._TONES[tone])
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        if text:
            self.setAccessibleName(text)

    def sizeHint(self) -> QSize:
        width = self._BOX
        if self.text():
            width += 7 + self.fontMetrics().horizontalAdvance(self.text())
        return QSize(width + 2, max(self._BOX + 2, self.fontMetrics().height()))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        top = (self.height() - self._BOX) / 2
        box = QRectF(1, top, self._BOX - 1, self._BOX - 1)
        on = self.isChecked() and self.isEnabled()
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(self._color)
        else:
            p.setPen(QPen(QColor(theme.LINE2), 1.5))
            p.setBrush(QColor(theme.WIN if self.isEnabled() else theme.SIDE))
        p.drawRoundedRect(box, 4, 4)
        if on:
            p.setPen(QPen(QColor("#FFFFFF"), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(box.left() + 3.6, box.top() + 7.8))
            path.lineTo(box.left() + 6.4, box.top() + 10.6)
            path.lineTo(box.left() + 11.4, box.top() + 4.8)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.INK), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(-0.5, -0.5, 0.5, 0.5), 4, 4)
        if self.text():
            p.setPen(QColor(theme.INK if self.isEnabled() else theme.INK3))
            rect = QRect(self._BOX + 8, 0, self.width() - self._BOX - 8, self.height())
            p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, self.text())


class Switch(QAbstractButton):
    """On/off switch with a short sliding thumb."""

    def __init__(self, accessible_name: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(34, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName(accessible_name)
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(130)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)

    def _on_anim(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _animate(self, checked: bool) -> None:
        if not self.isVisible():
            self._pos = 1.0 if checked else 0.0
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        off, on = QColor(theme.LINE2), QColor(theme.INK)
        t = self._pos
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(
            round(off.red() + (on.red() - off.red()) * t),
            round(off.green() + (on.green() - off.green()) * t),
            round(off.blue() + (on.blue() - off.blue()) * t),
        ))
        p.drawRoundedRect(QRectF(0, 0, 34, 20), 10, 10)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(2 + 14 * t, 2, 16, 16))
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.INK3), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(0.5, 0.5, 33, 19), 9.5, 9.5)


class Segmented(QWidget):
    """Mutually exclusive text options in a pill-shaped track."""

    changed = pyqtSignal(str)

    def __init__(self, options: list[tuple[str, str]], value: str, parent=None):
        super().__init__(parent)
        self.setObjectName("segment")
        styled(self)
        lay = hbox(self, (2, 2, 2, 2), 0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for val, text in options:
            b = button(text, "seg")
            b.setCheckable(True)
            b.setChecked(val == value)
            b.clicked.connect(lambda _=False, v=val: self.changed.emit(v))
            self._group.addButton(b)
            self._buttons[val] = b
            lay.addWidget(b)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def value(self) -> str:
        return next(v for v, b in self._buttons.items() if b.isChecked())

    def button_for(self, value: str) -> QPushButton:
        return self._buttons[value]


class CountdownBar(QWidget):
    """Thin line along the window's footer that shrinks as the countdown runs."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(3)
        self._value = 1.0
        self._low = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(1000)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, value) -> None:
        self._value = float(value)
        self.update()

    def set_fraction(self, fraction: float, low: bool = False, animate: bool = True) -> None:
        self._low = low
        self._anim.stop()
        if animate and self.isVisible():
            self._anim.setStartValue(self._value)
            self._anim.setEndValue(float(fraction))
            self._anim.start()
        else:
            self._value = float(fraction)
            self.update()

    def fraction(self) -> float:
        return self._value

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.LINE))
        width = round(self.width() * self._value)
        if width > 0:
            p.fillRect(0, 0, width, self.height(), QColor(theme.CLOSE if self._low else theme.INK2))


class SpinButton(QPushButton):
    """Icon button that turns once when asked, used for the rescan control."""

    def __init__(self, name: str, tip: str, parent=None):
        super().__init__(parent)
        self.setProperty("role", "ico")
        self.setAutoDefault(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setIconSize(QSize(16, 16))
        self._px = pixmap(name)
        self.setIcon(QIcon(self._px))
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(360.0)
        self._anim.setDuration(600)
        self._anim.valueChanged.connect(self._rotate)

    def spin(self) -> None:
        self._anim.stop()
        self._anim.start()

    def _rotate(self, angle) -> None:
        canvas = QPixmap(self._px.size())
        canvas.setDevicePixelRatio(self._px.devicePixelRatio())
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.translate(8, 8)
        p.rotate(float(angle))
        p.translate(-8, -8)
        p.drawPixmap(0, 0, self._px)
        p.end()
        self.setIcon(QIcon(canvas))


class FlowLayout(QLayout):
    """Left-to-right layout that wraps its items onto new lines."""

    def __init__(self, parent=None, margin: int = 4, spacing: int = 5):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _arrange(self, rect: QRect, apply: bool) -> int:
        m = self.contentsMargins()
        left, right = rect.x() + m.left(), rect.right() - m.right()
        x, y, line_height = left, rect.y() + m.top(), 0
        gap = self.spacing()
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > right + 1 and line_height > 0:
                x, y, line_height = left, y + line_height + gap, 0
            width = min(hint.width(), right - left + 1)
            if apply:
                item.setGeometry(QRect(QPoint(x, y), QSize(width, hint.height())))
            x += width + gap
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()
