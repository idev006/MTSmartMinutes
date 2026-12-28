"""Decode with FFmpeg and split long audio at its quietest points."""

from __future__ import annotations

import subprocess
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from mtsmartminutes.core.config import AudioConfig
from mtsmartminutes.core.contracts import SAMPLE_RATE, AudioSegment, EngineError

_FRAME = SAMPLE_RATE // 50  # 20 ms
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes in the app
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
        if self._config.denoise:
            command += ["-af", "afftdn"]
        command += ["-f", "f32le", "-"]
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
            energy = _frame_energy(window)
            smooth = np.convolve(energy, np.ones(_SMOOTH_FRAMES), mode="valid")
            quiet = int(np.argmin(smooth)) + _SMOOTH_FRAMES // 2
            cut = position + limit // 2 + quiet * _FRAME
            cuts.append((position, cut - position))
            position = cut
        if position < total:
            cuts.append((position, total - position))
        return cuts

    def write_cache(self, source: Path, target: Path, denoise: bool) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".partial")
        command = [self._config.ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(source), "-vn"]
        command += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le"]
        if denoise:
            command += ["-af", "afftdn"]
        command += ["-map_metadata", "-1", "-fflags", "+bitexact", "-f", "wav", str(partial)]
        try:
            result = subprocess.run(command, capture_output=True, creationflags=_NO_WINDOW)
        except FileNotFoundError as exc:
            raise EngineError("FFMPEG_MISSING") from exc
        if result.returncode != 0:
            partial.unlink(missing_ok=True)
            full = b"No space left" in result.stderr
            raise EngineError("DISK_FULL" if full else "MEDIA_UNREADABLE")
        partial.replace(target)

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

    def is_silent(self, samples: np.ndarray) -> bool:
        loudest = float(_frame_energy(samples).max(initial=0.0))
        return loudest <= 10 ** (self._config.silence_dbfs / 10)


def _frame_energy(samples: np.ndarray) -> np.ndarray:
    count = len(samples) // _FRAME
    if count == 0:
        return np.array([np.mean(samples**2)]) if len(samples) else np.zeros(0)
    return np.mean(samples[: count * _FRAME].reshape(count, _FRAME) ** 2, axis=1)


def create(config: AudioConfig) -> FfmpegMedia:
    return FfmpegMedia(config)
