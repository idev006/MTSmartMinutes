"""Every engine must pass the same tests. Real models: pytest -m model."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from mtsmartminutes.core.config import load_config, parse_config
from mtsmartminutes.core.contracts import SAMPLE_RATE, TextSpan
from mtsmartminutes.core.registry import create_asr
from mtsmartminutes.core.service import sha256, transcribe_file
from mtsmartminutes.engines.asr.pythaiasr_adapter import _SecondReading, expose_pauses

REAL = [pytest.param(name, marks=pytest.mark.model) for name in load_config().asr.profiles]


@pytest.mark.parametrize("profile", ["fake", *REAL])
def test_engine_contract(config, profile):
    engine = create_asr(config.asr.get(profile), config)
    assert engine.name
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 0.05, 3 * SAMPLE_RATE).astype(np.float32)
    for samples in (noise, np.zeros(2 * SAMPLE_RATE, np.float32), noise[: SAMPLE_RATE // 5]):
        previous = 0.0
        for span in engine.transcribe(samples):
            assert previous <= span.start <= span.end <= len(samples) / SAMPLE_RATE + 0.01
            previous = span.start


def test_model_is_changed_by_config_alone(config_data, wav):
    config_data["asr"]["profiles"]["other"] = {"adapter": "fake", "model": "ข"}
    config = parse_config(config_data)
    first = transcribe_file(wav, config)
    second = transcribe_file(wav, config, "other")
    assert (first.engine, second.engine) == ("fake/ก", "fake/ข")
    assert first.text.replace("ก", "ข") == second.text


def test_source_is_untouched_and_times_cover_the_requested_part(config, wav):
    before = sha256(wav)
    result = transcribe_file(wav, config, start=10, duration=40)
    assert sha256(wav) == before == result.source_sha256
    assert result.utterances[0].start == 10
    assert result.utterances[-1].end == pytest.approx(50, abs=0.1)


_OFFLINE = """
import json, socket, sys
def blocked(*args, **kwargs): raise OSError("network is blocked by the test")
socket.socket.connect = socket.create_connection = socket.getaddrinfo = blocked
import numpy as np
from mtsmartminutes.core.config import load_config
from mtsmartminutes.core.registry import create_asr
config = load_config()
engine = create_asr(config.asr.get(sys.argv[1]), config)
print(json.dumps(len(engine.transcribe(np.zeros(16000, np.float32)))))
"""


@pytest.mark.model
@pytest.mark.parametrize("profile", list(load_config().asr.profiles))
def test_downloaded_model_runs_without_network(profile):
    environment = os.environ | {"PYTHONIOENCODING": "utf-8"}
    run = subprocess.run(
        [sys.executable, "-c", _OFFLINE, profile],
        capture_output=True,
        encoding="utf-8",
        env=environment,
    )
    assert run.returncode == 0, run.stderr[-800:]
    assert json.loads(run.stdout.splitlines()[-1]) >= 0


def test_pause_hidden_in_a_syllable_becomes_a_gap():
    lengths = [0.2, 0.2, 1.2, 0.2, 0.2, 1.0]
    spans, start = [], 0.0
    for length in lengths:
        spans.append(TextSpan(start, start + length, "ก"))
        start += length
    result = expose_pauses(spans)
    assert result[2].start == pytest.approx(1.2) and result[2].end == spans[2].end
    # The last syllable is followed by silence, so it keeps its start.
    assert result[5].start == spans[5].start and result[5].end == pytest.approx(2.4)
    assert [result[i] for i in (0, 1, 3, 4)] == [spans[i] for i in (0, 1, 3, 4)]


def test_skipped_silence_is_reported_with_source_times(config, tmp_path):
    samples = np.full(60 * SAMPLE_RATE, 0.1, np.float32)
    samples[10 * SAMPLE_RATE :] = 0
    path = tmp_path / "quiet.wav"
    command = [config.audio.ffmpeg, "-v", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE)]
    subprocess.run([*command, "-ac", "1", "-i", "-", path], input=samples.tobytes(), check=True)

    result = transcribe_file(path, config, start=5)
    assert result.utterances[0].start == 5
    assert result.skipped_silence
    assert result.skipped_silence[-1][1] == pytest.approx(60, abs=0.01)
    # Every second is either in a transcribed segment or in the skipped list.
    skipped = sum(end - start for start, end in result.skipped_silence)
    assert result.utterances[-1].end + skipped == pytest.approx(60, abs=0.1)


def test_the_second_reading_of_the_encoder_is_kept():
    ids = np.array([[0, 5, 5, 0, 5, 7, 7, 0, 9]])  # the last one is outside the length

    class Session:
        def get_outputs(self):
            return [SimpleNamespace(name=n) for n in ("enc", "enc_lens", "ctc_ids")]

        def run(self, names, feeds):
            return [None, np.array([8]), ids]

    detok = SimpleNamespace(decode=lambda tokens: "-".join(map(str, tokens)))
    model = SimpleNamespace(enc_sess=Session(), spec=SimpleNamespace(blank_id=0), detok=detok)
    second = _SecondReading.of(model)
    assert model.enc_sess is second
    second.run(["enc", "enc_lens", "ctc_ids"], {})
    assert second.text() == "5-5-7"
    assert _SecondReading.of(SimpleNamespace()) is None
