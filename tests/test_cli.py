import json

from mtsmartminutes import cli
from mtsmartminutes.core.config import CONFIG_DIR


def test_transcribe_writes_json_and_text(monkeypatch, config, wav, tmp_path, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: config)
    assert cli.main(["transcribe", str(wav), "--out", str(tmp_path / "out")]) == 0
    path = capsys.readouterr().out.strip()
    data = json.loads(open(path, encoding="utf-8").read())
    assert data["engine"] == "fake/ก"
    assert data["utterances"]
    assert "bursts" not in path
    assert open(path[:-5] + ".txt", encoding="utf-8").read().startswith("[00:00:00.00 - ")


def test_missing_file_is_reported(monkeypatch, config, tmp_path, capsys):
    monkeypatch.setattr(cli, "load_config", lambda: config)
    assert cli.main(["transcribe", str(tmp_path / "none.mp3")]) == 1
    assert "error:" in capsys.readouterr().err


def test_compare_scores_profiles_and_reports_failures(monkeypatch, wav, tmp_path, capsys):
    """compare starts real subprocesses, so the profiles go in through a config folder."""
    lines = ["[asr.profiles.good]", 'adapter = "fake"', 'model = "ก"']
    lines += ["[asr.profiles.broken]", 'adapter = "missing"', 'model = "x"']
    (tmp_path / "default.toml").write_text(
        (CONFIG_DIR / "default.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "user.toml").write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setenv("MTSM_CONFIG_DIR", str(tmp_path))
    reference = tmp_path / "reference.txt"
    reference.write_text("ก" * 9 + "ข", encoding="utf-8")

    arguments = ["compare", str(wav), "--start", "0", "--duration", "10"]
    arguments += ["--reference", str(reference), "--out", str(tmp_path / "out")]
    assert cli.main([*arguments, "--profiles", "good,broken"]) == 1
    rows = capsys.readouterr().out.splitlines()
    assert rows[1].split("\t")[:5] == ["good", "10.0", "10.0", "0.0", "0.0"]
    assert rows[2].startswith("broken\tFAILED") and "missing" in rows[2]
