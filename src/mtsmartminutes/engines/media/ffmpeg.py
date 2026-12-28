"""Decode with FFmpeg and split long audio at its quietest points."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import AudioConfig
from mtsmartminutes.core.contracts import SAMPLE_RATE, AudioSegment, EngineError

_FRAME = SAMPLE_RATE // 50  # 20 ms
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes in the app
# Sound that begins after the picture, or stops for a while, keeps its place in time.
_IN_PLACE = "aresample=async=1:first_pts=0"
_SMOOTH_FRAMES = 15  # a cut point is judged over 300 ms


class FfmpegMedia:
    def __init__(self, config: AudioConfig) -> None:
        self._config = config

    def load(self, path: Path, start: float = 0.0, duration: float | None = None) -> np.ndarray:
        if not path.is_file():
            raise FileNotFoundError(path)
        command = [self._config.ffmpeg, "-nostdin", "-v", "error", "-ss", str(start)]
        if duration is not None:
            command += ["-t", str(duration)]
        command += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE)]
        command += ["-af", _filters(self._config.denoise), "-f", "f32le", "-"]
        result = subprocess.run(command, capture_output=True, creationflags=_NO_WINDOW)
        if result.returncode != 0:
            message = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"FFmpeg could not read {path.name}: {message}")
        return np.frombuffer(result.stdout, dtype="<f4").astype(np.float32)

    def split(self, samples: np.ndarray) -> list[AudioSegment]:
        cuts = self._cuts(lambda start, count: samples[start : start + count], len(samples))
        return [AudioSegment(start, samples[start : start + count]) for start, count in cuts]

    def _cuts(self, read: Callable[[int, int], np.ndarray], total: int) -> list[tuple[int, int]]:
        limit = int(self._config.max_segment_sec * SAMPLE_RATE)
        cuts, position = [], 0
        while total - position > limit:
            # Search the second half of the window, so that no segment gets very short.
            window = read(position + limit // 2, limit - limit // 2)
            cut = position + limit // 2 + _quietest(window)
            cuts.append((position, cut - position))
            position = cut
        if position < total:
            cuts.append((position, total - position))
        return cuts

    def write_cache(self, source: Path, target: Path, denoise: bool) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The player and the transcription may ask for the same file at the same time.
        partial = target.with_suffix(f".{os.getpid()}-{threading.get_ident()}.partial")
        command = [self._config.ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(source), "-vn"]
        command += ["-af", _filters(denoise)]
        command += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le"]
        command += ["-map_metadata", "-1", "-fflags", "+bitexact", "-f", "wav", str(partial)]
        try:
            result = subprocess.run(command, capture_output=True, creationflags=_NO_WINDOW)
        except FileNotFoundError as exc:
            raise EngineError("FFMPEG_MISSING") from exc
        if result.returncode != 0:
            partial.unlink(missing_ok=True)
            full = b"No space left" in result.stderr
            raise EngineError("DISK_FULL" if full else "MEDIA_UNREADABLE")
        try:
            partial.replace(target)
        except PermissionError:  # the other one was first, and the file is in use
            partial.unlink(missing_ok=True)
            if not self.is_whole(target):
                raise

    def is_whole(self, cache: Path) -> bool:
        """Whether the file can be read to its end; a power cut may leave an empty one."""
        try:
            with wave.open(str(cache), "rb") as source:
                size = source.getnframes() * source.getsampwidth()
            return 0 < size <= cache.stat().st_size
        except (OSError, EOFError, wave.Error):
            return False

    def describe(self, source: Path) -> tuple[bool, float | None]:
        """Whether there is sound, and the seconds that the file claims to have."""
        command = [self._config.ffmpeg, "-nostdin", "-hide_banner", "-i", str(source)]
        result = subprocess.run(command, capture_output=True, creationflags=_NO_WINDOW)
        text = result.stderr.decode("utf-8", "replace")
        length = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
        if not length or "Estimating duration" in text:
            return "Audio:" in text, None
        hours, minutes, seconds = length.groups()
        return "Audio:" in text, int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    def read_cache(self, cache: Path, start_sample: int, count: int) -> np.ndarray:
        with wave.open(str(cache), "rb") as source:
            source.setpos(min(start_sample, source.getnframes()))
            data = source.readframes(count)
        return np.frombuffer(data, "<i2").astype(np.float32) / 32768

    def length(self, cache: Path) -> int:
        with wave.open(str(cache), "rb") as source:
            return source.getnframes()

    def plan(self, cache: Path, start: int, count: int) -> list[tuple[int, int]]:
        cuts = self._cuts(lambda a, size: self.read_cache(cache, start + a, size), count)
        return [(start + a, size) for a, size in cuts]

    def quietest(self, cache: Path, start: int, end: int) -> int:
        return start + _quietest(self.read_cache(cache, start, end - start))

    def is_silent(self, samples: np.ndarray) -> bool:
        loudest = float(_frame_energy(samples).max(initial=0.0))
        return loudest <= 10 ** (self._config.silence_dbfs / 10)


def _quietest(samples: np.ndarray) -> int:
    energy = _frame_energy(samples)
    if len(energy) < _SMOOTH_FRAMES:
        return len(samples) // 2
    smooth = np.convolve(energy, np.ones(_SMOOTH_FRAMES), mode="valid")
    # Equally quiet places, such as digital silence: the middle one is furthest from the words.
    places = np.flatnonzero(smooth <= smooth.min())
    return int(places[len(places) // 2] + _SMOOTH_FRAMES // 2) * _FRAME


def _filters(denoise: bool) -> str:
    return _IN_PLACE + (",afftdn" if denoise else "")


def _frame_energy(samples: np.ndarray) -> np.ndarray:
    count = len(samples) // _FRAME
    if count == 0:
        return np.array([np.mean(samples**2)]) if len(samples) else np.zeros(0)
    return np.mean(samples[: count * _FRAME].reshape(count, _FRAME) ** 2, axis=1)


def create(config: AudioConfig) -> FfmpegMedia:
    return FfmpegMedia(config)
