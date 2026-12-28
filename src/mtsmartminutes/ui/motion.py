"""Short movements with the timing of Windows 11; none when Windows is set to show none."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QVariantAnimation

FASTER, FAST, NORMAL = 83, 167, 250  # milliseconds
_ANIMATIONS_SHOWN = 0x1042  # SPI_GETCLIENTAREAANIMATION


def enabled() -> bool:
    """The choice under Settings > Accessibility > Visual effects."""
    if sys.platform != "win32":
        return True
    shown = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(_ANIMATIONS_SHOWN, 0, ctypes.byref(shown), 0)
    return bool(shown.value)


class Motion(QVariantAnimation):
    """Calls `step` with numbers from start to end, fast at first and slow at the end."""

    def __init__(self, parent: QObject, step: Callable[[float], None], duration: int) -> None:
        super().__init__(parent)
        self._step = step
        self.setDuration(duration)
        curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
        curve.addCubicBezierSegment(QPointF(0.1, 0.9), QPointF(0.2, 1), QPointF(1, 1))
        self.setEasingCurve(curve)
        self.valueChanged.connect(step)

    @property
    def running(self) -> bool:
        return self.state() == QVariantAnimation.State.Running

    def go(self, start: float, end: float) -> None:
        self.stop()
        if start == end or not enabled():
            self._step(float(end))
            return
        self.setStartValue(float(start))
        self.setEndValue(float(end))
        self._step(float(start))
        self.start()
