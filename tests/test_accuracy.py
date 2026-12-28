"""A model or package change must not make transcription worse than the recorded CER (%)."""

import json
import subprocess
from pathlib import Path

import pytest

from mtsmartminutes.core.config import load_config
from mtsmartminutes.core.service import transcribe_file
from mtsmartminutes.core.text import score

DATA = Path(__file__).parent / "data"
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "make_synthetic_speech.ps1"
BASELINE = json.loads((DATA / "accuracy_baseline.json").read_text(encoding="utf-8"))
TOLERANCE = 1.0


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    path = tmp_path_factory.mktemp("speech") / "synthetic.wav"
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]
    run = subprocess.run([*command, str(path)], capture_output=True, text=True, errors="replace")
    if run.returncode != 0:
        pytest.skip(f"no synthetic speech: {run.stderr.strip()[:200]}")
    return path


@pytest.mark.model
@pytest.mark.parametrize("profile", list(BASELINE))
def test_accuracy_has_not_dropped(speech, profile):
    result = transcribe_file(speech, load_config(), profile)
    reference = (DATA / "synthetic.txt").read_text(encoding="utf-8")
    assert 100 * score(reference, result.text).cer <= BASELINE[profile] + TOLERANCE
