"""Colours, icons and the style sheet for light and dark, using the accent colour of Windows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRect, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap

THEMES = {"system": "ตามระบบ", "light": "สว่าง", "dark": "มืด"}
SCHEMES = {
    "system": Qt.ColorScheme.Unknown,
    "light": Qt.ColorScheme.Light,
    "dark": Qt.ColorScheme.Dark,
}
FONT = "Leelawadee UI"
_ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
ICONS = {
    "open": "\ue8e5",
    "start": "\ue768",
    "stop": "\ue71a",
    "undo": "\ue7a7",
    "redo": "\ue7a6",
    "next": "\ue893",
    "down": "\ue70d",
    "check": "\ue73e",
    "export": "\uede1",
    "settings": "\ue713",
    "play": "\ue768",
    "pause": "\ue769",
    "back": "\ueb9e",
    "repeat": "\ue8ed",
    "people": "\ue716",
    "audio": "\ue8d6",
}


@dataclass(frozen=True)
class Theme:
    window: str
    panel: str
    page: str
    line: str
    text: str
    muted: str
    hover: str
    row: str
    good: str
    good_back: str
    warn: str
    warn_back: str
    bad: str
    accent: str
    on_accent: str
    people: tuple[str, ...]  # one colour for each speaker, always beside a letter or a name


_LIGHT = {
    "window": "#f3f4f6",
    "panel": "#fafbfc",
    "page": "#ffffff",
    "line": "#dfe2e7",
    "text": "#1b1f24",
    "muted": "#5f6873",
    "hover": "#e9ecf0",
    "good": "#1f6f3a",
    "good_back": "#dff3e4",
    "warn": "#8a5200",
    "warn_back": "#fdeecf",
    "bad": "#b3261e",
    "people": (
        "#0b62c4",
        "#a84300",
        "#1d7038",
        "#9c2788",
        "#00697a",
        "#6b4fc9",
        "#7a5300",
        "#4f5b66",
    ),
}
_DARK = {
    "window": "#1b1d21",
    "panel": "#212429",
    "page": "#26292f",
    "line": "#4a505a",
    "text": "#eceef1",
    "muted": "#a3abb6",
    "hover": "#30353c",
    "good": "#84d79b",
    "good_back": "#1f3d2a",
    "warn": "#f2c46d",
    "warn_back": "#463617",
    "bad": "#ff9b92",
    "people": (
        "#7db8ff",
        "#ffb077",
        "#84d79b",
        "#f09be0",
        "#5fd0d8",
        "#b9a6ff",
        "#e8c26a",
        "#b8c2cc",
    ),
}


def _luminance(color: QColor) -> float:
    def linear(value: float) -> float:
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * linear(color.redF())
        + 0.7152 * linear(color.greenF())
        + 0.0722 * linear(color.blueF())
    )


def contrast(first: str | QColor, second: str | QColor) -> float:
    light, dark = sorted((_luminance(QColor(first)), _luminance(QColor(second))), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _mix(front: QColor, back: str, share: float) -> str:
    base = QColor(back)
    parts = zip(front.getRgb()[:3], base.getRgb()[:3], strict=True)
    return QColor(*(round(f * share + b * (1 - share)) for f, b in parts)).name()


def blend(front: str, back: str, share: float) -> QColor:
    return QColor(_mix(QColor(front), back, share))


def logo(size: int) -> QPixmap:
    return QIcon(str(Path(__file__).parent / "icons" / "app.svg")).pixmap(QSize(size, size), 3.0)


def windows_accent() -> QColor:
    """The accent colour chosen in Windows settings; stored there as 0xAABBGGRR."""
    key = QSettings(
        r"HKEY_CURRENT_USER\Software\Microsoft\Windows\DWM", QSettings.Format.NativeFormat
    )
    try:
        value = int(key.value("AccentColor"))
    except (TypeError, ValueError):
        return QColor("#0067c0")
    return QColor(value & 0xFF, value >> 8 & 0xFF, value >> 16 & 0xFF)


def make_theme(dark: bool, accent: QColor) -> Theme:
    colors = _DARK if dark else _LIGHT
    accent = QColor(accent)
    # The user may have picked any accent in Windows; keep it readable on our surfaces.
    for _ in range(20):
        if contrast(accent, colors["page"]) >= 4.5:
            break
        accent = QColor(_mix(accent, "#ffffff" if dark else "#000000", 0.88))
    on_accent = max(("#ffffff", "#14171b"), key=lambda c: contrast(accent, c))
    share = 0.16 if dark else 0.11
    while contrast(colors["muted"], row := _mix(accent, colors["page"], share)) < 4.5:
        share -= 0.01
    return Theme(**colors, row=row, accent=accent.name(), on_accent=on_accent)


def icon(name: str, color: str, disabled: str, size: int = 20) -> QIcon:
    """Icons come from the Windows icon font, so they follow the theme and stay sharp."""
    families = set(QFontDatabase.families())
    family = next((f for f in _ICON_FONTS if f in families), _ICON_FONTS[-1])
    result = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, disabled)):
        pixmap = QPixmap(QSize(size, size) * 3)
        pixmap.setDevicePixelRatio(3)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont(family)
        font.setPixelSize(size - 2)
        painter.setFont(font)
        painter.setPen(QColor(tint))
        painter.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, ICONS[name])
        painter.end()
        result.addPixmap(pixmap, mode)
    return result


def palette(theme: Theme) -> QPalette:
    result = QPalette()
    role = QPalette.ColorRole
    for name, color in (
        (role.Window, theme.window),
        (role.WindowText, theme.text),
        (role.Base, theme.page),
        (role.AlternateBase, theme.panel),
        (role.Text, theme.text),
        (role.Button, theme.panel),
        (role.ButtonText, theme.text),
        (role.ToolTipBase, theme.panel),
        (role.ToolTipText, theme.text),
        (role.PlaceholderText, theme.muted),
        (role.Highlight, theme.accent),
        (role.HighlightedText, theme.on_accent),
        (role.Accent, theme.accent),
        (role.Mid, theme.line),
    ):
        result.setColor(name, QColor(color))
    for name in (role.Text, role.ButtonText, role.WindowText):
        result.setColor(QPalette.ColorGroup.Disabled, name, QColor(theme.muted))
    return result


def style_sheet(t: Theme) -> str:
    files = (Path(__file__).parent / "icons").as_posix()
    check = "check-light" if t.on_accent == "#ffffff" else "check-dark"
    return f"""
* {{ font-family: "{FONT}"; font-size: 10.5pt; }}
QMainWindow, QDialog {{ background: {t.window}; }}
QToolTip {{ background: {t.panel}; color: {t.text}; border: 1px solid {t.line}; padding: 4px; }}
#top {{ background: {t.panel}; }}
#top {{ border-bottom: 1px solid {t.line}; }}
#title {{ font-size: 13pt; font-weight: 600; }}
QPushButton#title {{ padding: 2px 4px; text-align: left; }}
QPushButton#link {{ color: {t.accent}; border: none; background: transparent; padding: 0; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QPushButton#title:disabled {{ color: {t.text}; }}
#popup {{ background: {t.panel}; }}
#chip {{ color: {t.muted}; background: {t.hover}; border-radius: 9px; padding: 2px 10px;
    font-size: 9pt; }}
#welcome {{ font-size: 16pt; font-weight: 600; }}
#muted, #heading {{ color: {t.muted}; }}
#heading {{ font-size: 9.5pt; font-weight: 600; padding: 10px 6px 2px 6px; }}
#job {{ background: {t.row}; }}
#warning {{ background: {t.warn_back}; }}
#warning QLabel {{ color: {t.warn}; }}
QMenu::section {{ color: {t.muted}; padding: 6px 10px 2px 10px; }}
QPushButton, QToolButton {{ background: transparent; color: {t.text};
    border: 1px solid transparent; border-radius: 6px; padding: 6px 11px; }}
QPushButton:hover, QToolButton:hover {{ background: {t.hover}; }}
QPushButton:focus {{ border-color: {t.accent}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {t.muted}; }}
QPushButton#primary {{ background: {t.accent}; color: {t.on_accent}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {_mix(QColor(t.accent), t.text, 0.86)}; }}
QPushButton#primary:focus {{ border-color: {t.text}; }}
QPushButton#outline {{ background: {t.panel}; border-color: {t.line}; }}
QPushButton#outline:hover {{ background: {t.hover}; }}
QToolButton::menu-indicator {{ image: none; }}
QMenu {{ background: {t.panel}; border: none; padding: 6px; }}
QMenu::item {{ padding: 6px 26px 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: {t.hover}; color: {t.text}; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QTextEdit {{ background: {t.window}; border: none; color: {t.text};
    selection-background-color: {t.accent}; selection-color: {t.on_accent}; }}
QLineEdit {{ background: {t.page}; border: 1px solid {t.line}; border-radius: 6px;
    padding: 6px 10px; min-height: 22px; selection-background-color: {t.accent};
    selection-color: {t.on_accent}; }}
QLineEdit:focus {{ border-color: {t.accent}; }}
QComboBox, QSpinBox {{ background: {t.page}; border: 1px solid {t.line};
    border-radius: 6px; padding: 5px 8px; min-height: 20px; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow, QSpinBox::down-arrow {{ image: url("{files}/down.svg");
    width: 14px; height: 14px; }}
QSpinBox::up-arrow {{ image: url("{files}/up.svg"); width: 14px; height: 14px; }}
QSpinBox::up-button, QSpinBox::down-button {{ border: none; width: 26px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {t.hover}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {t.muted};
    border-radius: 4px; background: {t.page}; }}
QCheckBox::indicator:checked {{ background: {t.accent}; border-color: {t.accent};
    image: url("{files}/{check}.svg"); }}
QComboBox:focus, QSpinBox:focus {{ border-color: {t.accent}; }}
QComboBox QAbstractItemView {{ background: {t.panel}; border: 1px solid {t.line};
    selection-background-color: {t.hover}; selection-color: {t.text}; }}
QProgressBar {{ background: {t.line}; border: none; border-radius: 3px; max-height: 6px; }}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.line}; border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: {t.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none; border: none; height: 0; }}
"""
