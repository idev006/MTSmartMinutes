"""The program's own controls: button, progress bar, short message and drop area."""

from __future__ import annotations

import ctypes

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QPushButton, QWidget

from .motion import FAST, FASTER, NORMAL, Motion
from .theme import Theme, blend

_ROUND_CORNERS = 33  # DWMWA_WINDOW_CORNER_PREFERENCE


def round_corners(window: QWidget) -> None:
    """Windows 11 draws the corners and the shadow of a menu; Windows 10 leaves them square."""
    if QGuiApplication.platformName() == "windows":
        choice = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(int(window.winId())), _ROUND_CORNERS, ctypes.byref(choice), 4
        )


class Button(QPushButton):
    """Its object name is its kind: primary, outline, play or nothing. `key` is a shortcut shown."""

    theme: Theme  # one for all, set by the window

    def __init__(self, text: str = "", key: str = "", **options) -> None:
        super().__init__(text, **options)
        self._key = key
        self._over = 0.0
        self._fade = Motion(self, self._shade, FASTER)
        self.setIconSize(QSize(18, 18))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _shade(self, over: float) -> None:
        self._over = over
        self.update()

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self._fade.go(self._over, float(event.type() == QEvent.Type.Enter))
        return super().event(event)

    def _fonts(self) -> tuple[QFont, QFont]:
        font, small = QFont(self.font()), QFont(self.font())
        filled = self.objectName() == "primary"
        font.setWeight(QFont.Weight.DemiBold if filled else QFont.Weight.Normal)
        small.setPointSizeF(font.pointSizeF() - 2)
        return font, small

    def _widths(self) -> tuple[int, int, int]:
        font, small = self._fonts()
        words = QFontMetrics(font).horizontalAdvance(self.text()) if self.text() else 0
        key = QFontMetrics(small).horizontalAdvance(self._key) + 12 if self._key else 0
        return (0 if self.icon().isNull() else 18), words, key

    def sizeHint(self) -> QSize:  # noqa: N802
        self.ensurePolished()
        parts = [part for part in self._widths() if part]
        return QSize(sum(parts) + 8 * (len(parts) - 1) + (28 if self.text() else 18), 36)

    minimumSizeHint = sizeHint  # noqa: N815

    def paintEvent(self, event) -> None:  # noqa: N802
        t, kind = self.theme, self.objectName()
        filled = kind in ("primary", "play")
        over = self._over if self.isEnabled() else 0.0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        back = QColor(t.accent if filled else t.page if kind == "outline" else t.hover)
        if filled:
            back = blend(t.text, t.accent, 0.14 * over + 0.1 * self.isDown())
        elif kind == "outline":
            back = blend(t.hover, t.page, over)
        else:
            back.setAlphaF(over)
        if self.isDown() and not filled:
            back = blend(t.text, t.hover, 0.06)
        if not self.isEnabled() and filled:
            back = QColor(t.hover)
        painter.setBrush(back)
        painter.setPen(QPen(QColor(t.line), 1) if kind == "outline" else Qt.PenStyle.NoPen)
        round_ = box.height() / 2 if kind == "play" else 7
        painter.drawRoundedRect(box, round_, round_)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(t.text if filled else t.accent), 1.5))
            painter.drawRoundedRect(box, round_, round_)
        ink = QColor(t.on_accent if filled and self.isEnabled() else t.text)
        if not self.isEnabled():
            ink = QColor(t.muted)
        image, words, key = self._widths()
        parts = [part for part in (image, words, key) if part]
        x = (self.width() - sum(parts) - 8 * (len(parts) - 1)) // 2
        if image:
            mode = self.icon().Mode.Normal if self.isEnabled() else self.icon().Mode.Disabled
            place = QRect(x, (self.height() - 18) // 2, 18, 18)
            self.icon().paint(painter, place, Qt.AlignmentFlag.AlignCenter, mode)
            x += image + 8
        font, small = self._fonts()
        painter.setPen(ink)
        if words:
            painter.setFont(font)
            painter.drawText(
                QRect(x, 0, words + 2, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text()
            )
            x += words + 8
        if key:
            cap = QRectF(x, self.height() / 2 - 9, key, 18)
            painter.setFont(small)
            painter.drawText(cap, Qt.AlignmentFlag.AlignCenter, self._key)
            ink.setAlphaF(0.45)
            painter.setPen(QPen(ink, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(cap.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)


class SmoothBar(QWidget):
    """A progress bar that moves to its new value."""

    def __init__(self) -> None:
        super().__init__()
        self.theme: Theme | None = None
        self._value, self._most, self._shown = 0, 1, 0.0
        self.complete = False
        self._motion = Motion(self, self._show, NORMAL)
        self.setFixedHeight(6)

    def _show(self, share: float) -> None:
        self._shown = share
        self.update()

    def value(self) -> int:
        return self._value

    def set_progress(self, value: int, most: int) -> None:
        if (value, most) != (self._value, self._most):
            self._value, self._most = value, most
            self._motion.go(self._shown, value / max(most, 1))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        box = QRectF(self.rect())
        painter.setBrush(QColor(self.theme.line))
        painter.drawRoundedRect(box, 3, 3)
        if self._shown > 0:
            painter.setBrush(QColor(self.theme.good if self.complete else self.theme.accent))
            box.setWidth(max(6.0, box.width() * self._shown))
            painter.drawRoundedRect(box, 3, 3)


class Toast(QWidget):
    """A short message that rises at the bottom of the window and goes away by itself."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.theme: Theme | None = None
        self._text, self._shown, self._level = "", "", 0.0
        self._motion = Motion(self, self._rise, FAST)
        self._timer = QTimer(self, singleShot=True, interval=5000)
        self._timer.timeout.connect(self.clear)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def text(self) -> str:
        return self._text

    def say(self, text: str) -> None:
        self._text = text
        self.setAccessibleName(text)
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))
        self.show()
        self.raise_()
        self._motion.go(self._level, 1.0)
        self._timer.start()

    def clear(self) -> None:
        self._timer.stop()
        self._text = ""
        self._motion.go(self._level, 0.0)

    def place(self) -> None:
        self._rise(self._level)

    def _rise(self, level: float) -> None:
        self._level = level
        if self._text:  # the old words stay while the message fades
            self._shown = self._text
            self.ensurePolished()
            self.resize(QFontMetrics(self.font()).horizontalAdvance(self._text) + 44, 40)
        room = self.parentWidget().rect()
        self.move((room.width() - self.width()) // 2, room.height() - 52 - round(12 * level))
        self.setVisible(level > 0 or bool(self._text))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._level)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.theme.text))
        painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setPen(QColor(self.theme.window))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._shown)


class DropArea(QWidget):
    """The dashed frame that shows where a file can be dropped."""

    def __init__(self) -> None:
        super().__init__()
        self.theme: Theme | None = None
        self.framed = True
        self._over = 0.0
        self._motion = Motion(self, self._shade, FAST)
        self.setFixedSize(560, 330)

    def _shade(self, over: float) -> None:
        self._over = over
        self.update()

    def invite(self, on: bool) -> None:
        self._motion.go(self._over, float(on))

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.framed:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(blend(self.theme.row, self.theme.page, self._over))
        pen = QPen(blend(self.theme.accent, self.theme.line, self._over), 1.5 + self._over / 2)
        pen.setDashPattern([5, 4])
        painter.setPen(pen)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 16, 16)
