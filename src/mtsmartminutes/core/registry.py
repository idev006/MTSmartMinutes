"""Where Core finds sub engines. A new ASR adapter needs one line here."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from .config import AsrProfile, Config, ConfigError
from .contracts import AsrEngine, Exporter, MediaEngine

ASR_ADAPTERS = {
    "pythaiasr": "mtsmartminutes.engines.asr.pythaiasr_adapter",
    "fake": "mtsmartminutes.engines.asr.fake_adapter",
}
MEDIA_ENGINE = "mtsmartminutes.engines.media.ffmpeg"
EXPORTERS = {"txt": "mtsmartminutes.engines.export.txt"}


def create_asr(profile: AsrProfile, config: Config) -> AsrEngine:
    if profile.adapter not in ASR_ADAPTERS:
        known = ", ".join(sorted(ASR_ADAPTERS))
        raise ConfigError(f"unknown ASR adapter {profile.adapter!r} (known: {known})")
    module = import_module(ASR_ADAPTERS[profile.adapter])
    return module.create(profile, Path(config.app.data_dir) / "models")


def create_media(config: Config) -> MediaEngine:
    return import_module(MEDIA_ENGINE).create(config.audio)


def create_exporter(kind: str) -> Exporter:
    return import_module(EXPORTERS[kind]).create()
