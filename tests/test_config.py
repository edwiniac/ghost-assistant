"""
Tests for src/config.py

Run with: python -m pytest tests/test_config.py -v
"""

import textwrap

import pytest

from src.config import ConfigError, is_placeholder_key, load_config


def _write(tmp_path, body: str):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(body))
    return str(p)


_VALID = """
ai:
  provider: openai
  openai:
    api_key: sk-realkey1234567890
    model: gpt-4o
audio:
  backend: auto
  buffer_seconds: 7
ui:
  opacity: 0.9
  width: 420
  height: 620
  position: right
shield:
  launch_browser: none
"""


class TestLoading:

    def test_valid_config_loads_with_defaults(self, tmp_path):
        cfg = load_config(_write(tmp_path, _VALID))
        assert cfg["ai"]["provider"] == "openai"
        # default filled
        assert cfg["ui"]["max_sessions"] == 10
        assert cfg["ai"]["streaming"] is False

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            load_config(str(tmp_path / "nope.yaml"))

    def test_empty_file_raises(self, tmp_path):
        with pytest.raises(ConfigError, match="empty"):
            load_config(_write(tmp_path, ""))

    def test_bad_yaml_raises(self, tmp_path):
        with pytest.raises(ConfigError, match="valid YAML"):
            load_config(_write(tmp_path, "ai: [unbalanced\n"))


class TestValidation:

    def test_bad_provider(self, tmp_path):
        body = _VALID.replace("provider: openai", "provider: llama")
        with pytest.raises(ConfigError, match="ai.provider"):
            load_config(_write(tmp_path, body))

    def test_placeholder_key_rejected(self, tmp_path):
        body = _VALID.replace("sk-realkey1234567890", "sk-your-openai-key")
        with pytest.raises(ConfigError, match="api_key"):
            load_config(_write(tmp_path, body))

    def test_openai_key_required_even_for_claude(self, tmp_path):
        body = """
        ai:
          provider: claude
          openai:
            api_key: "sk-your-openai-key"
          claude:
            api_key: sk-ant-realkey-value
        audio: {backend: auto, buffer_seconds: 7}
        ui: {opacity: 0.9, width: 420, height: 620, position: right}
        shield: {launch_browser: none}
        """
        with pytest.raises(ConfigError, match="Whisper"):
            load_config(_write(tmp_path, body))

    def test_buffer_seconds_range(self, tmp_path):
        body = _VALID.replace("buffer_seconds: 7", "buffer_seconds: 999")
        with pytest.raises(ConfigError, match="buffer_seconds"):
            load_config(_write(tmp_path, body))

    def test_buffer_seconds_rejects_bool(self, tmp_path):
        # bool is an int subclass — `true` must not be accepted as 1.
        body = _VALID.replace("buffer_seconds: 7", "buffer_seconds: true")
        with pytest.raises(ConfigError, match="buffer_seconds"):
            load_config(_write(tmp_path, body))

    def test_width_rejects_bool(self, tmp_path):
        body = _VALID.replace("width: 420", "width: true")
        with pytest.raises(ConfigError, match="width"):
            load_config(_write(tmp_path, body))

    def test_opacity_range(self, tmp_path):
        body = _VALID.replace("opacity: 0.9", "opacity: 5.0")
        with pytest.raises(ConfigError, match="opacity"):
            load_config(_write(tmp_path, body))

    def test_bad_browser(self, tmp_path):
        body = _VALID.replace("launch_browser: none", "launch_browser: lynx")
        with pytest.raises(ConfigError, match="launch_browser"):
            load_config(_write(tmp_path, body))


class TestPlaceholderDetection:

    @pytest.mark.parametrize("val", [
        "", "   ", None, "sk-your-openai-key", "AIza-your-gemini-key",
        "CHANGEME", "...",
    ])
    def test_placeholders(self, val):
        assert is_placeholder_key(val) is True

    @pytest.mark.parametrize("val", [
        "sk-proj-abc123def456", "AIzaSyRealLookingValue", "sk-ant-api03-xyz",
    ])
    def test_real_keys(self, val):
        assert is_placeholder_key(val) is False
