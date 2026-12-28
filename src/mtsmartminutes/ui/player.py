"""Playback of the cached audio, by sentence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

SPEEDS = (1.0, 1.25, 1.5, 0.75)


class Player(QObject):
    moved = Signal(int)  # position in milliseconds
    state_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self._output = QAudioOutput()
        self._player = QMediaPlayer()
        self._player.setAudioOutput(self._output)
        self._stop_at: int | None = None
        self._back_to: int | None = None
        self._waiting: int | None = None
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._tick)
        self._player.playbackStateChanged.connect(self._on_state)
        self._player.mediaStatusChanged.connect(self._on_status)

    @property
    def playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    @property
    def position(self) -> int:
        return self._player.position() if self._waiting is None else self._waiting

    @property
    def ready(self) -> bool:
        return not self._player.source().isEmpty()

    def load(self, path: Path | None) -> None:
        self._player.stop()
        self._waiting = None
        self._player.setSource(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def play_from(self, position: int, stop_at: int | None = None, back_to: int | None = None):
        """Play until `stop_at`, then wait at `back_to`."""
        self._stop_at, self._back_to = stop_at, back_to
        self.seek(position)
        self._player.play()

    def seek(self, position: int) -> None:
        position = max(0, position)
        loading = self._player.mediaStatus() in (
            QMediaPlayer.MediaStatus.LoadingMedia,
            QMediaPlayer.MediaStatus.NoMedia,
        )
        # A position set before the file is open would be lost.
        self._waiting = position if loading else None
        self._player.setPosition(position)
        self.moved.emit(position)

    def resume(self) -> None:
        self._player.play()

    def pause(self) -> None:
        self._player.pause()

    def set_speed(self, speed: float) -> None:
        self._player.setPlaybackRate(speed)

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._waiting is not None:
            position, self._waiting = self._waiting, None
            self._player.setPosition(position)

    def _on_state(self) -> None:
        if self.playing:
            self._timer.start()
        else:
            self._timer.stop()
        self.state_changed.emit(self.playing)

    def _tick(self) -> None:
        position = self.position
        if self._stop_at is not None and position >= self._stop_at:
            self._player.pause()
            self._stop_at = None
            if self._back_to is not None:
                self.seek(self._back_to)
            return
        self.moved.emit(position)
