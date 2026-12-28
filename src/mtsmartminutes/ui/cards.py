"""Two-line list entries with an optional progress bar, for meetings and parts."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate

from .theme import Theme

DATA = Qt.ItemDataRole.UserRole
_DETAIL, _TONE, _PROGRESS = DATA + 1, DATA + 2, DATA + 3


class CardList(QListWidget):
    """`tone` is the name of a theme colour for the second line."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.theme: Theme | None = None
        self.setItemDelegate(_CardDelegate(self))
        self.setMouseTracking(True)
        self.setAccessibleName(name)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)

    def add(self, title: str, detail: str, data, tone="muted", progress=None) -> QListWidgetItem:
        item = QListWidgetItem(title)
        item.setToolTip(title)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title} {detail}")
        for role, value in ((DATA, data), (_DETAIL, detail), (_TONE, tone), (_PROGRESS, progress)):
            item.setData(role, value)
        self.addItem(item)
        return item

    def fit(self, most: int) -> None:
        """As tall as its entries, up to `most` of them; the rest is reached by scrolling."""
        heights = [self.sizeHintForRow(i) for i in range(min(self.count(), most))]
        self.setFixedHeight(sum(heights) + 4)


class _CardDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(100, 64 if index.data(_PROGRESS) is not None else 56)

    def paint(self, painter: QPainter, option, index) -> None:
        theme = self.parent().theme
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(option.rect).adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected or hovered:
            painter.setBrush(QColor(theme.row if selected else theme.hover))
            painter.drawRoundedRect(box, 7, 7)
        if selected:
            painter.setBrush(QColor(theme.accent))
            painter.drawRoundedRect(QRectF(box.left(), box.top() + 12, 3, box.height() - 24), 1, 1)
        inner = box.adjusted(13, 5, -10, -5)
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        self._line(painter, font, theme.text, QRectF(*inner.getRect()[:3], 22), index.data())
        font = QFont(option.font)
        font.setPointSizeF(9.5)
        below = QRectF(inner.left(), inner.top() + 22, inner.width(), 20)
        self._line(painter, font, getattr(theme, index.data(_TONE)), below, index.data(_DETAIL))
        progress = index.data(_PROGRESS)
        if progress is not None:
            track = QRectF(inner.left(), inner.bottom() - 3, inner.width(), 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.line))
            painter.drawRoundedRect(track, 2, 2)
            painter.setBrush(QColor(theme.accent))
            track.setWidth(track.width() * progress)
            painter.drawRoundedRect(track, 2, 2)
        painter.restore()

    @staticmethod
    def _line(painter: QPainter, font: QFont, color: str, box: QRectF, text: str) -> None:
        painter.setFont(font)
        painter.setPen(QColor(color))
        room = int(box.width())
        text = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, room)
        painter.drawText(box, Qt.AlignmentFlag.AlignVCenter, text)
