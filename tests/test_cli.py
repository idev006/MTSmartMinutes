import json

from mtsmartminutes import cli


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
