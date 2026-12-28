"""The sound of one sentence as bars; a click plays from that place."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from .theme import Theme

_STEP = 5  # pixels from one bar to the next


class Waveform(QWidget):
    clicked = Signal(int)  # milliseconds in the recording

    def __init__(self) -> None:
        super().__init__()
        self.theme: Theme | None = None
        self._path: Path | None = None
        self._start = self._end = self._position = 0
        self._bars = np.zeros(0)
        self.setMinimumWidth(80)
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("เสียงของประโยคนี้")

    def set_audio(self, path: Path | None) -> None:
        self._path = path
        self._measure()

    def set_span(self, start: int, end: int) -> None:
        if (start, end) != (self._start, self._end):
            self._start, self._end, self._position = start, end, start
            self._measure()

    def set_position(self, position: int) -> None:
        self._position = position
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._measure()

    def _measure(self) -> None:
        """The loudest sample under each bar."""
        count = max(1, self.width() // _STEP)
        self._bars = np.zeros(count)
        self.update()
        if self._path is None or self._end <= self._start:
            return
        try:
            with wave.open(str(self._path), "rb") as source:
                rate, frames = source.getframerate(), source.getnframes()
                first = min(self._start * rate // 1000, frames)
                source.setpos(first)
                raw = source.readframes((self._end - self._start) * rate // 1000)
        except (OSError, wave.Error, EOFError):
            return  # the sentence can still be read and corrected
        sound = np.abs(np.frombuffer(raw, "<i2").astype(np.int32))
        if len(sound) >= count:
            size = len(sound) // count
            peaks = sound[: size * count].reshape(count, size).max(axis=1)
            self._bars = np.sqrt(peaks / max(peaks.max(), 500))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        length = max(1, self._end - self._start)
        heard = (self._position - self._start) / length * len(self._bars)
        for number, level in enumerate(self._bars):
            painter.setBrush(QColor(self.theme.accent if number < heard else self.theme.line))
            height = max(3.0, level * (self.height() - 6))
            top = (self.height() - height) / 2
            painter.drawRoundedRect(QRectF(number * _STEP, top, 3, height), 1.5, 1.5)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        share = min(1.0, max(0.0, event.position().x() / max(1, self.width())))
        self.clicked.emit(round(self._start + share * (self._end - self._start)))
