"""Command line shell: transcribe a file, compare model profiles, or check the installation."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np
import psutil

from mtsmartminutes.core import registry
from mtsmartminutes.core.config import ConfigError, load_config
from mtsmartminutes.core.contracts import SAMPLE_RATE, Transcript, clock
from mtsmartminutes.core.service import transcribe_file
from mtsmartminutes.core.text import score


def _write(transcript: Transcript, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    # Named by content hash, so meeting names do not leak into result folders.
    stem = out_dir / f"{transcript.source_sha256[:12]}-{transcript.profile}"
    data = asdict(transcript) | {"peak_ram_mb": _peak_ram_mb()}
    json_path = Path(f"{stem}.json")
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"[{clock(u.start)} - {clock(u.end)}] {u.text}" for u in transcript.utterances]
    Path(f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path


def _peak_ram_mb() -> int:
    info = psutil.Process().memory_info()
    return round(getattr(info, "peak_wset", info.rss) / 2**20)


def _transcribe(args: argparse.Namespace) -> int:
    config = load_config()

    def progress(done: float, total: float) -> None:
        print(f"\r{done:.0f}/{total:.0f} s", end="", file=sys.stderr, flush=True)

    transcript = transcribe_file(
        args.file, config, args.profile, args.start, args.duration, progress
    )
    print(file=sys.stderr)
    print(_write(transcript, args.out or Path(config.app.data_dir) / "results"))
    return 0


def _compare(args: argparse.Namespace) -> int:
    config = load_config()
    names = args.profiles.split(",") if args.profiles else list(config.asr.profiles)
    reference = args.reference.read_text(encoding="utf-8-sig") if args.reference else None
    for name in names:
        config.asr.get(name)

    print("profile\tCER%\tsub%\tdel%\tins%\tspeed(x)\tload(s)\tRAM(MB)")
    failed = False
    for name in names:
        # One process each, one after another, so that time and memory are not shared.
        command = [sys.executable, "-m", "mtsmartminutes.cli", "transcribe", str(args.file)]
        command += ["--profile", name, "--start", str(args.start)]
        if args.duration is not None:
            command += ["--duration", str(args.duration)]
        if args.out:
            command += ["--out", str(args.out)]
        run = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
        if run.returncode != 0:
            failed = True
            print(f"{name}\tFAILED: {run.stderr.strip().splitlines()[-1:]}")
            continue
        path = Path(run.stdout.strip().splitlines()[-1])
        data = json.loads(path.read_text(encoding="utf-8"))
        cells = ["-"] * 4
        if reference:
            result = score(reference, "\n".join(u["text"] for u in data["utterances"]))
            counts = (result.substitutions, result.deletions, result.insertions)
            rates = [result.cer, *(n / result.reference_chars for n in counts)]
            cells = [f"{100 * rate:.1f}" for rate in rates]
        speed = data["audio_seconds"] / data["transcribe_seconds"]
        cells += [f"{speed:.1f}", f"{data['load_seconds']:.1f}", str(data["peak_ram_mb"])]
        print("\t".join([name, *cells]), flush=True)
    return int(failed)


def _check(args: argparse.Namespace) -> int:
    """Try every part that a transcription needs, without a recording."""
    config = load_config()
    second = np.random.default_rng(0).normal(0, 0.01, SAMPLE_RATE).astype(np.float32)

    def ffmpeg() -> None:
        run = [config.audio.ffmpeg, "-hide_banner", "-version"]
        subprocess.run(run, capture_output=True, check=True)

    def window() -> None:
        import PySide6.QtMultimedia
        import PySide6.QtWidgets  # noqa: F401

    parts = {
        "FFmpeg": ffmpeg,
        "speech model": lambda: registry.create_asr(
            config.asr.get(config.asr.profile), config
        ).transcribe(second),
        "speaker model": lambda: registry.create_diarizer(config),
        "window": window,
    }
    failed = False
    for name, attempt in parts.items():
        try:
            attempt()
            print(f"OK      {name}", flush=True)
        except Exception as exc:  # whatever is wrong, the other parts are still worth knowing
            failed = True
            print(f"FAILED  {name}: {type(exc).__name__}: {exc}", flush=True)
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="mtsm")
    commands = parser.add_subparsers(required=True)
    for name, handler in (("transcribe", _transcribe), ("compare", _compare)):
        command = commands.add_parser(name)
        command.set_defaults(handler=handler)
        command.add_argument("file", type=Path)
        command.add_argument("--start", type=float, default=0.0, help="seconds")
        command.add_argument("--duration", type=float, help="seconds")
        command.add_argument("--out", type=Path)
        if name == "transcribe":
            command.add_argument("--profile")
        else:
            command.add_argument("--profiles", help="comma separated; default: all")
            command.add_argument("--reference", type=Path, help="correct transcript, UTF-8 text")
    check = commands.add_parser("check", help="try every part of the installation")
    check.set_defaults(handler=_check)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (ConfigError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
