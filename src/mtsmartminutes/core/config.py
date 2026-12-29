"""The only module that reads configuration files."""

from __future__ import annotations

import os
import tomllib
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AppConfig:
    data_dir: str


@dataclass(frozen=True)
class AudioConfig:
    ffmpeg: str
    max_segment_sec: float
    silence_dbfs: float
    denoise: bool
    part_minutes: int

    def __post_init__(self) -> None:
        if not 2 <= self.max_segment_sec <= 30:
            raise ConfigError("audio.max_segment_sec must be between 2 and 30")
        if self.silence_dbfs >= 0:
            raise ConfigError("audio.silence_dbfs must be below 0")
        if not 1 <= self.part_minutes <= 60:
            raise ConfigError("audio.part_minutes must be between 1 and 60")


@dataclass(frozen=True)
class UiConfig:
    theme: str
    pause_on_typing: bool

    def __post_init__(self) -> None:
        if self.theme not in ("system", "light", "dark"):
            raise ConfigError("ui.theme must be system, light or dark")


@dataclass(frozen=True)
class AsrProfile:
    adapter: str
    model: str
    options: dict = field(default_factory=dict)
    needs: str = ""  # a package that is not installed with the program itself


@dataclass(frozen=True)
class AsrConfig:
    profile: str
    profiles: dict[str, AsrProfile]

    def __post_init__(self) -> None:
        self.get(self.profile)

    def get(self, name: str) -> AsrProfile:
        if name not in self.profiles:
            known = ", ".join(sorted(self.profiles))
            raise ConfigError(f"asr.profile: unknown profile {name!r} (known: {known})")
        return self.profiles[name]


@dataclass(frozen=True)
class DiarizationConfig:
    """Who speaks when; the model files are below the folder of the models."""

    adapter: str
    segmentation: str
    embedding: str


@dataclass(frozen=True)
class Config:
    app: AppConfig
    audio: AudioConfig
    ui: UiConfig
    asr: AsrConfig
    diarization: DiarizationConfig


_TYPES = {"str": str, "bool": bool, "dict": dict, "float": float, "int": int}


def _build(cls: type, data: Any, where: str) -> Any:
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a table")
    known = {f.name: f for f in fields(cls)}
    for key in data:
        if key not in known:
            raise ConfigError(f"{where}.{key}: unknown setting")
    values = {}
    for name, spec in known.items():
        if name not in data:
            if spec.default is MISSING and spec.default_factory is MISSING:
                raise ConfigError(f"{where}.{name}: missing")
            continue
        value = data[name]
        expected = _TYPES[str(spec.type)]
        if expected is float and type(value) is int:
            value = float(value)
        if type(value) is not expected:
            raise ConfigError(f"{where}.{name}: expected {spec.type}, got {type(value).__name__}")
        values[name] = value
    return cls(**values)


def _merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        both_tables = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = _merge(merged[key], value) if both_tables else value
    return merged


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def parse_config(data: dict) -> Config:
    for key in data:
        if key not in ("app", "audio", "ui", "asr", "diarization"):
            raise ConfigError(f"{key}: unknown section")
    asr = data.get("asr", {})
    for key in asr:
        if key not in ("profile", "profiles"):
            raise ConfigError(f"asr.{key}: unknown setting")
    if not isinstance(asr.get("profile"), str):
        raise ConfigError("asr.profile: missing or not a string")
    profiles = {
        name: _build(AsrProfile, table, f"asr.profiles.{name}")
        for name, table in asr.get("profiles", {}).items()
    }
    return Config(
        app=_build(AppConfig, data.get("app", {}), "app"),
        audio=_build(AudioConfig, data.get("audio", {}), "audio"),
        ui=_build(UiConfig, data.get("ui", {}), "ui"),
        asr=AsrConfig(profile=asr["profile"], profiles=profiles),
        diarization=_build(DiarizationConfig, data.get("diarization", {}), "diarization"),
    )


def load_config(config_dir: Path | None = None) -> Config:
    """Settings folder: the argument, else MTSM_CONFIG_DIR, else the one in the repository."""
    config_dir = config_dir or Path(os.environ.get("MTSM_CONFIG_DIR") or CONFIG_DIR)
    data = _read(config_dir / "default.toml")
    user = config_dir / "user.toml"
    if user.exists():
        data = _merge(data, _read(user))
    return parse_config(data)
