"""What goes to another machine, and the check that ends the installation there."""

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

from mtsmartminutes import cli
from mtsmartminutes.core import jobs
from mtsmartminutes.core.config import CONFIG_DIR, _read, parse_config

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build", ROOT / "scripts" / "build_release.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def test_package_holds_the_program_and_nothing_private():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, check=True)
    names = set(tracked.stdout.decode().split())
    for source in build.FILES:
        assert source.endswith("/") or source in names, source
    allowed = re.compile(r"src/|installer/|config/default\.toml|constraints|pyproject")
    assert all(allowed.match(source) for source in build.FILES)


def test_installer_downloads_the_models_that_the_settings_name():
    config = parse_config(_read(CONFIG_DIR / "default.toml"))
    lines = (ROOT / "installer" / "models.txt").read_text(encoding="utf-8").splitlines()
    models = [line.split("  ") for line in lines if not line.startswith("#")]
    names = [name for _, name, _ in models]
    assert config.diarization.segmentation in names
    assert config.diarization.embedding in names
    for digest, _, url in models:
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert re.match(r"https://huggingface\.co/[^/]+/[^/]+/resolve/[0-9a-f]{40}/", url), url
    assert config.asr.get(config.asr.profile).model == "visai_openspeech_offline_int8"


def test_scripts_can_be_read_by_windows():
    """cmd reads bytes, and Windows PowerShell reads Thai only behind a byte order mark."""
    for name in ("install.bat", "startUI.bat"):
        assert (ROOT / "installer" / name).read_bytes().isascii()
    script = ROOT / "installer" / "install.ps1"
    assert script.read_bytes().startswith(b"\xef\xbb\xbf")
    parse = (
        "$e = $null; [void][Management.Automation.Language.Parser]::ParseFile("
        f"'{script}', [ref]$null, [ref]$e); exit $e.Count"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", parse], check=True)


def test_start_without_installation_explains(tmp_path):
    start = tmp_path / "startUI.bat"
    start.write_bytes((ROOT / "installer" / "startUI.bat").read_bytes())
    run = subprocess.run(
        ["cmd", "/c", str(start)], capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    assert run.returncode == 1 and "install.bat" in run.stdout


def test_check_names_the_part_that_fails(monkeypatch, config, config_data, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: config)
    assert cli.main(["check"]) == 0
    assert capsys.readouterr().out.count("OK ") == 4
    config_data["audio"]["ffmpeg"] = "no-such-program"
    monkeypatch.setattr(cli, "load_config", lambda: parse_config(config_data))
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "FAILED  FFmpeg" in out and out.count("OK ") == 3


@pytest.mark.parametrize("found", [None, object()])
def test_models_without_their_package_are_not_offered(monkeypatch, config, found):
    monkeypatch.setattr(jobs, "find_spec", lambda name: found)
    engine = jobs.CoreEngine.__new__(jobs.CoreEngine)
    engine.config = config
    assert ("accurate" in engine.profiles()) == (found is not None)
    assert "visai" in engine.profiles()
