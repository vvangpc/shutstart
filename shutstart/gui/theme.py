"""The single light theme: colour tokens, fonts and the application stylesheet."""
from __future__ import annotations

from pathlib import Path

WIN = "#FFFFFF"
SIDE = "#F5F6F8"
HOVER = "#F3F5F7"
SEL = "#E9ECF0"
INK = "#17202B"
INK_HOVER = "#2A3543"
INK2 = "#566170"
INK3 = "#727C8B"
LINE = "#E6E9EE"
LINE2 = "#CFD5DD"
CLOSE = "#CB3C25"
CLOSE_SOFT = "#FCEDE9"
START = "#0A7D5E"
START_SOFT = "#E3F4EE"
START_TEXT = "#075B44"
WARN = "#96600C"
WARN_SOFT = "#FBF2DF"
WARN_TEXT = "#6F4708"

_UI_FAMILIES = ["Segoe UI", "Microsoft YaHei UI", "PingFang SC"]
_MONO_FAMILIES = ["Cascadia Mono", "Consolas", "Courier New"]


def icon_path() -> Path:
    return Path(__file__).resolve().parent.parent / "resources" / "icon.ico"


def _first_available(families: list[str]) -> str:
    from PyQt5.QtGui import QFontDatabase

    available = set(QFontDatabase().families())
    return next((f for f in families if f in available), families[-1])


def stylesheet(mono_family: str) -> str:
    return f"""
QDialog, QWidget#plain {{ background: {WIN}; }}
QWidget#plain, QWidget#nav, QWidget#banner, QWidget#warnBanner, QWidget#hint {{ }}
QWidget#nav {{ background: {SIDE}; border-right: 1px solid {LINE}; }}
QWidget#banner {{ background: {START_SOFT}; }}
QWidget#banner QLabel {{ color: {START_TEXT}; }}
QWidget#warnBanner, QWidget#hint {{ background: {WARN_SOFT}; }}
QWidget#hint {{ border-radius: 6px; }}
QWidget#warnBanner QLabel, QWidget#hint QLabel {{ color: {WARN_TEXT}; }}
QLabel {{ color: {INK}; background: transparent; }}
QLabel[role="h2"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="title"] {{ font-size: 17px; font-weight: 600; }}
QLabel[role="name"] {{ font-weight: 600; }}
QLabel[role="nameOff"] {{ color: {INK3}; }}
QLabel[role="muted"] {{ color: {INK2}; font-size: 12px; }}
QLabel[role="faint"] {{ color: {INK3}; font-size: 12px; }}
QLabel[role="body2"] {{ color: {INK2}; }}
QLabel[role="group"] {{ color: {INK3}; font-size: 12px; font-weight: 600; }}
QLabel[role="mono"] {{ font-family: "{mono_family}"; font-size: 12px; color: {INK2}; }}
QLabel[role="monoOff"] {{ font-family: "{mono_family}"; font-size: 12px; color: {INK3}; }}
QLabel[role="source"] {{ font-family: "{mono_family}"; font-size: 11px; color: {INK2}; }}
QLabel[role="err"] {{ color: {WARN}; font-size: 12px; }}
QLabel[role="count"] {{ color: {INK}; font-size: 12px; }}
QLabel[role="countOff"] {{ color: {INK3}; font-size: 12px; }}
QLabel[role="tagClose"] {{ background: {CLOSE_SOFT}; color: {CLOSE}; font-size: 11px; font-weight: 600; border-radius: 4px; padding: 0 6px; }}
QLabel[role="tagWarn"] {{ background: {WARN_SOFT}; color: {WARN}; font-size: 11px; font-weight: 600; border-radius: 4px; padding: 0 6px; }}
QLabel[role="glyphClose"] {{ background: {CLOSE_SOFT}; border-radius: 6px; }}
QLabel[role="glyphStart"] {{ background: {START_SOFT}; border-radius: 6px; }}
QLabel[role="badgeOk"] {{ background: {START_SOFT}; border-radius: 18px; }}
QLabel[role="badgeWarn"] {{ background: {WARN_SOFT}; border-radius: 18px; }}
QFrame[role="vline"], QFrame[role="hline"] {{ background: {LINE}; border: 0; }}
QFrame[role="sep"] {{ background: {LINE2}; border: 0; }}

QWidget[role="row"] {{ background: transparent; }}
QWidget[role="row"]:hover {{ background: {HOVER}; }}
QWidget[role="row"][fresh="true"], QWidget[role="row"][fresh="true"]:hover {{ background: {CLOSE_SOFT}; }}
QWidget[role="ent"] {{ border-bottom: 1px solid {LINE}; background: transparent; }}
QWidget[role="ent"]:hover {{ background: {HOVER}; }}
QWidget[role="line"] {{ border-bottom: 1px solid {LINE}; }}

QPushButton {{ min-height: 30px; padding: 0 14px; border: 1px solid {LINE2}; border-radius: 6px; background: {WIN}; color: {INK}; }}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:focus {{ border-color: {INK}; }}
QPushButton:disabled {{ color: {INK3}; }}
QPushButton[role="primary"] {{ background: {INK}; border-color: {INK}; color: #FFFFFF; font-weight: 600; padding: 0 18px; }}
QPushButton[role="primary"]:hover {{ background: {INK_HOVER}; }}
QPushButton[role="primary"]:focus {{ border: 2px solid {INK3}; }}
QPushButton[role="primary"]:disabled {{ background: {SEL}; border-color: {SEL}; color: {INK3}; }}
QPushButton[role="quiet"] {{ border-color: transparent; background: transparent; color: {INK2}; padding: 0 8px; }}
QPushButton[role="quiet"]:hover {{ background: {HOVER}; color: {INK}; }}
QPushButton[role="danger"] {{ border-color: transparent; background: transparent; color: {CLOSE}; padding: 0 8px; }}
QPushButton[role="danger"]:hover {{ background: {CLOSE_SOFT}; }}
QPushButton[role="ico"] {{ border: 0; background: transparent; padding: 0; min-height: 28px; max-height: 28px; min-width: 28px; max-width: 28px; }}
QPushButton[role="ico"]:hover {{ background: {HOVER}; }}
QPushButton[role="ico"]:focus {{ border: 1px solid {INK3}; }}
QPushButton[role="link"] {{ border: 0; background: transparent; padding: 0; min-height: 20px; color: {INK}; text-decoration: underline; text-align: left; }}
QPushButton[role="link"]:hover {{ color: {INK2}; }}
QPushButton[role="adm"] {{ min-height: 24px; max-height: 26px; padding: 0 8px; font-size: 12px; color: {INK3}; border: 1px solid transparent; background: transparent; }}
QPushButton[role="adm"]:hover {{ border-color: {LINE2}; background: transparent; }}
QPushButton[role="adm"]:checked {{ background: {WARN_SOFT}; color: {WARN}; }}
QPushButton[role="nav"] {{ min-height: 32px; padding: 0 10px; border: 0; background: transparent; text-align: left; }}
QPushButton[role="nav"]:hover, QPushButton[role="nav"]:checked {{ background: {SEL}; }}
QPushButton[role="seg"] {{ min-height: 24px; padding: 0 12px; border: 0; border-radius: 5px; background: transparent; color: {INK2}; }}
QPushButton[role="seg"]:hover {{ color: {INK}; }}
QPushButton[role="seg"]:checked {{ background: {WIN}; color: {INK}; font-weight: 600; }}
QWidget#segment {{ background: {SEL}; border-radius: 7px; }}

QLineEdit {{ min-height: 30px; padding: 0 9px; border: 1px solid {LINE2}; border-radius: 6px; background: {WIN}; color: {INK}; selection-background-color: {INK}; }}
QLineEdit:focus {{ border: 2px solid {INK}; padding: 0 8px; }}
QLineEdit[role="mono"] {{ font-family: "{mono_family}"; font-size: 12px; }}
QLineEdit[role="bare"] {{ border: 0; min-height: 24px; padding: 0 4px; background: transparent; }}
QWidget#chips {{ border: 1px solid {LINE2}; border-radius: 6px; background: {WIN}; }}
QWidget#chips[focus="true"] {{ border: 2px solid {INK}; }}
QWidget[role="chip"] {{ background: {SEL}; border-radius: 4px; }}
QPushButton[role="chipx"] {{ border: 0; background: transparent; padding: 0; min-height: 16px; max-height: 16px; min-width: 16px; max-width: 16px; border-radius: 3px; }}
QPushButton[role="chipx"]:hover {{ background: {LINE2}; }}

QSlider::groove:horizontal {{ height: 4px; background: {LINE2}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {INK}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {INK}; }}

QListWidget {{ border: 0; outline: 0; background: {WIN}; padding: 6px; }}
QListWidget::item {{ border-radius: 6px; color: {INK}; }}
QListWidget::item:hover {{ background: {HOVER}; }}
QListWidget::item:selected {{ background: {SEL}; }}

QScrollArea {{ border: 0; background: {WIN}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE2}; border-radius: 2px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {INK3}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ height: 0; background: transparent; }}

QMenu {{ background: {WIN}; border: 1px solid {LINE2}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 12px; border-radius: 5px; color: {INK}; }}
QMenu::item:selected {{ background: {HOVER}; }}
QToolTip {{ background: {INK}; color: #FFFFFF; border: 0; padding: 4px 8px; }}
QMessageBox {{ background: {WIN}; }}
QMessageBox QLabel {{ min-width: 280px; }}
"""


def apply(app) -> None:
    """Install the application-wide font, stylesheet and window icon."""
    from PyQt5.QtGui import QFont, QIcon

    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(_UI_FAMILIES)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(stylesheet(_first_available(_MONO_FAMILIES)))
    path = icon_path()
    if path.is_file():
        app.setWindowIcon(QIcon(str(path)))
