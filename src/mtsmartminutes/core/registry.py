"""Where Core finds sub engines. A new ASR adapter needs one line here."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from .config import AsrProfile, Config, ConfigError
from .contracts import AsrEngine, Diarizer, Exporter, MediaEngine

ASR_ADAPTERS = {
    "pythaiasr": "mtsmartminutes.engines.asr.pythaiasr_adapter",
    "fake": "mtsmartminutes.engines.asr.fake_adapter",
}
DIARIZERS = {
    "sherpa": "mtsmartminutes.engines.diarization.sherpa_adapter",
    "fake": "mtsmartminutes.engines.diarization.fake_adapter",
}
MEDIA_ENGINE = "mtsmartminutes.engines.media.ffmpeg"
EXPORTERS = {"txt": "mtsmartminutes.engines.export.txt"}


def create_asr(profile: AsrProfile, config: Config) -> AsrEngine:
    if profile.adapter not in ASR_ADAPTERS:
        known = ", ".join(sorted(ASR_ADAPTERS))
        raise ConfigError(f"unknown ASR adapter {profile.adapter!r} (known: {known})")
    module = import_module(ASR_ADAPTERS[profile.adapter])
    return module.create(profile, Path(config.app.data_dir) / "models")


def check(config: Config) -> None:
    """Tell about a wrong name at the start, not after an hour of work."""
    for name, profile in config.asr.profiles.items():
        if profile.adapter not in ASR_ADAPTERS:
            raise ConfigError(f"asr.profiles.{name}.adapter: unknown {profile.adapter!r}")
    if config.diarization.adapter not in DIARIZERS:
        raise ConfigError(f"diarization.adapter: unknown {config.diarization.adapter!r}")


def create_diarizer(config: Config) -> Diarizer:
    settings = config.diarization
    if settings.adapter not in DIARIZERS:
        known = ", ".join(sorted(DIARIZERS))
        raise ConfigError(f"unknown diarization adapter {settings.adapter!r} (known: {known})")
    module = import_module(DIARIZERS[settings.adapter])
    return module.create(settings, Path(config.app.data_dir) / "models")


def create_media(config: Config) -> MediaEngine:
    return import_module(MEDIA_ENGINE).create(config.audio)


def create_exporter(kind: str) -> Exporter:
    return import_module(EXPORTERS[kind]).create()
