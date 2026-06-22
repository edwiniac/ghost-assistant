"""
Tests for config loading and validation in src/main.py

Run with: python -m pytest tests/test_config.py -v
"""

import textwrap

import pytest

from src.main import ConfigError, _load_config, _validate_config


def _valid_config() -> dict:
    return {
        "ai": {
            "provider": "openai",
            "openai": {"api_key": "sk-real-key-123", "model": "gpt-4o"},
        },
        "audio": {"buffer_seconds": 7},
    }


class TestValidateConfig:
    def test_accepts_valid_config(self):
        _validate_config(_valid_config())  # should not raise

    def test_rejects_missing_ai_section(self):
        with pytest.raises(ConfigError):
            _validate_config({"audio": {"buffer_seconds": 7}})

    def test_rejects_unknown_provider(self):
        cfg = _valid_config()
        cfg["ai"]["provider"] = "not-a-provider"
        with pytest.raises(ConfigError):
            _validate_config(cfg)

    def test_rejects_missing_provider_section(self):
        cfg = {"ai": {"provider": "claude"}, "audio": {"buffer_seconds": 7}}
        with pytest.raises(ConfigError):
            _validate_config(cfg)

    def test_rejects_placeholder_api_key(self):
        cfg = _valid_config()
        cfg["ai"]["openai"]["api_key"] = "YOUR_KEY"
        with pytest.raises(ConfigError):
            _validate_config(cfg)

    def test_rejects_empty_api_key(self):
        cfg = _valid_config()
        cfg["ai"]["openai"]["api_key"] = "   "
        with pytest.raises(ConfigError):
            _validate_config(cfg)

    def test_requires_openai_key_even_for_claude_chat(self):
        # OpenAI Whisper is always used for transcription.
        cfg = {
            "ai": {
                "provider": "claude",
                "claude": {"api_key": "sk-ant-real", "model": "claude-sonnet-4"},
                # no openai section / key
            },
            "audio": {"buffer_seconds": 7},
        }
        with pytest.raises(ConfigError):
            _validate_config(cfg)

    def test_requires_buffer_seconds(self):
        cfg = _valid_config()
        del cfg["audio"]["buffer_seconds"]
        with pytest.raises(ConfigError):
            _validate_config(cfg)


class TestLoadConfig:
    def test_missing_file_raises_filenotfound(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            _load_config(str(tmp_path / "does-not-exist.yaml"))

    def test_loads_and_validates(self, tmp_path):
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text(
            textwrap.dedent(
                """
                ai:
                  provider: openai
                  openai:
                    api_key: sk-real-key-123
                    model: gpt-4o
                audio:
                  buffer_seconds: 7
                """
            )
        )
        cfg = _load_config(str(cfg_file))
        assert cfg["ai"]["provider"] == "openai"

    def test_invalid_config_rejected_on_load(self, tmp_path):
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text("ai:\n  provider: openai\n")  # no key, no audio
        with pytest.raises(ConfigError):
            _load_config(str(cfg_file))

    def test_non_mapping_rejected(self, tmp_path):
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text("- just\n- a\n- list\n")
        with pytest.raises(ConfigError):
            _load_config(str(cfg_file))
