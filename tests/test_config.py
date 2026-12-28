import pytest

from mtsmartminutes.core.config import CONFIG_DIR, ConfigError, load_config, parse_config


@pytest.mark.parametrize(
    ("section", "key", "value", "message"),
    [
        ("audio", "denoize", True, "audio.denoize: unknown"),
        ("audio", "denoise", "yes", "audio.denoise: expected bool"),
        ("audio", "max_segment_sec", 90, "audio.max_segment_sec"),
        ("audio", "part_minutes", 61, "audio.part_minutes"),
        ("ui", "theme", "blue", "ui.theme"),
        ("asr", "profile", "nope", "unknown profile 'nope'"),
    ],
)
def test_bad_values_are_rejected_by_name(config_data, section, key, value, message):
    config_data[section][key] = value
    with pytest.raises(ConfigError, match=message):
        parse_config(config_data)


def test_missing_value_is_rejected(config_data):
    del config_data["app"]["data_dir"]
    with pytest.raises(ConfigError, match="app.data_dir: missing"):
        parse_config(config_data)


def test_user_file_overrides_only_what_it_names(tmp_path):
    default = (CONFIG_DIR / "default.toml").read_text(encoding="utf-8")
    (tmp_path / "default.toml").write_text(default, encoding="utf-8")
    (tmp_path / "user.toml").write_text("[audio]\ndenoise = true\n", encoding="utf-8")
    config = load_config(tmp_path)
    assert config.audio.denoise is True
    assert config.audio.max_segment_sec == 28


def test_syntax_error_names_the_line(tmp_path):
    (tmp_path / "default.toml").write_text("[app]\ndata_dir = \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="line 2"):
        load_config(tmp_path)
