"""
Configuration loading and validation for Ghost Assistant.

Centralises everything about ``config.yaml``: locating it, parsing it,
filling defaults, and validating it with **actionable** error messages so a
misconfiguration fails fast at startup rather than deep inside a worker
thread.

Public API
----------
``load_config(path)``      → validated, defaults-filled dict (raises ConfigError)
``ConfigError``            → raised with a human-readable, fixable message
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

VALID_PROVIDERS = ("openai", "gemini", "claude")
VALID_AUDIO_BACKENDS = ("auto", "pulseaudio", "pipewire")
VALID_BROWSERS = ("chromium", "google-chrome", "firefox", "brave", "none")
VALID_POSITIONS = ("right", "left")

# Substrings that mark an API key as an un-filled template placeholder.
_PLACEHOLDER_FRAGMENTS = (
    "your-", "your_", "yourkey", "_key", "xxxx", "changeme", "...",
)

_DEFAULTS: dict[str, Any] = {
    "ai": {
        "provider": "openai",
        "streaming": False,
        "openai": {"api_key": "", "model": "gpt-4o"},
        "gemini": {"api_key": "", "model": "gemini-2.0-flash"},
        "claude": {"api_key": "", "model": "claude-sonnet-4-20250514"},
    },
    "audio": {"backend": "auto", "buffer_seconds": 7},
    "ui": {
        "opacity": 0.92, "width": 420, "height": 620,
        "position": "right", "max_sessions": 10,
    },
    "shield": {"launch_browser": "none"},
}


class ConfigError(Exception):
    """Raised when config.yaml is missing, malformed, or invalid."""


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_config(path: str = "config.yaml") -> dict:
    """Load, default-fill, and validate the configuration.

    Raises:
        ConfigError: with a message explaining exactly what to fix.
    """
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(
            f"config.yaml not found at '{config_path.resolve()}'.\n"
            "Copy the template and add your API key:\n"
            "  cp config.yaml.example config.yaml"
        )

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config.yaml is not valid YAML:\n{exc}") from exc

    if raw is None:
        raise ConfigError("config.yaml is empty.")
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml must be a mapping (key: value pairs).")

    merged = _deep_merge(_DEFAULTS, raw)
    _validate(merged)
    return merged


# ---------------------------------------------------------------------------
# Merge & validation
# ---------------------------------------------------------------------------

def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge *override* onto a copy of *base*."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def is_placeholder_key(value: Any) -> bool:
    """True if *value* looks like an un-filled template API key."""
    if not isinstance(value, str) or not value.strip():
        return True
    low = value.lower()
    return any(frag in low for frag in _PLACEHOLDER_FRAGMENTS)


def _validate(cfg: dict) -> None:
    ai = cfg["ai"]
    provider = ai.get("provider")
    if provider not in VALID_PROVIDERS:
        raise ConfigError(
            f"ai.provider must be one of {VALID_PROVIDERS}, got {provider!r}."
        )

    # The active provider must have a real API key.
    provider_cfg = ai.get(provider)
    if not isinstance(provider_cfg, dict):
        raise ConfigError(f"Missing ai.{provider} configuration block.")
    if is_placeholder_key(provider_cfg.get("api_key")):
        raise ConfigError(
            f"ai.{provider}.api_key is missing or still set to the template "
            f"placeholder. Add your real {provider} API key to config.yaml."
        )

    # OpenAI key is always needed for Whisper transcription, regardless of the
    # chat provider.
    openai_key = ai.get("openai", {}).get("api_key")
    if is_placeholder_key(openai_key):
        raise ConfigError(
            "ai.openai.api_key is required for audio transcription (Whisper), "
            "even when the chat provider is gemini/claude. Add your OpenAI key."
        )

    audio = cfg["audio"]
    if audio.get("backend") not in VALID_AUDIO_BACKENDS:
        raise ConfigError(
            f"audio.backend must be one of {VALID_AUDIO_BACKENDS}, "
            f"got {audio.get('backend')!r}."
        )
    # bool is a subclass of int — reject it explicitly so `true`/`false` don't
    # sneak through the numeric checks below.
    buf = audio.get("buffer_seconds")
    if isinstance(buf, bool) or not isinstance(buf, int) or not (1 <= buf <= 60):
        raise ConfigError(
            f"audio.buffer_seconds must be an integer in 1..60, got {buf!r}."
        )

    ui = cfg["ui"]
    opacity = ui.get("opacity")
    if (isinstance(opacity, bool)
            or not isinstance(opacity, (int, float))
            or not (0.1 <= opacity <= 1.0)):
        raise ConfigError(
            f"ui.opacity must be a number in 0.1..1.0, got {opacity!r}."
        )
    for dim in ("width", "height"):
        val = ui.get(dim)
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ConfigError(f"ui.{dim} must be a positive integer.")
    if ui.get("position") not in VALID_POSITIONS:
        raise ConfigError(
            f"ui.position must be one of {VALID_POSITIONS}, "
            f"got {ui.get('position')!r}."
        )

    browser = cfg["shield"].get("launch_browser")
    if browser not in VALID_BROWSERS:
        raise ConfigError(
            f"shield.launch_browser must be one of {VALID_BROWSERS}, "
            f"got {browser!r}."
        )
