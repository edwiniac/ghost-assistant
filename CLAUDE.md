# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Ghost Assistant** is a stealth meeting companion for Linux (X11/Wayland). It captures system audio via auto-detected backend (PulseAudio, PulseAudio-on-PipeWire, or native PipeWire), transcribes via OpenAI Whisper API, takes on-demand screenshots, and surfaces AI-generated talking points in a frameless PyQt6 overlay window that never appears in the taskbar or Alt-Tab list.

**Target platform:** Any Linux with X11, PulseAudio or PipeWire, Python 3.12.

## Implementation Status

All 6 phases complete (204 tests). Production-grade with platform auto-detection, three-layer screen-capture defense, streaming AI, and multi-provider support. Packaged via `pyproject.toml` (`pip install -e ".[dev]"`); CI enforces ruff lint+format, mypy, a Python 3.10–3.12 test matrix with coverage, and a pip-audit security scan. A `--demo` flag runs the full overlay with a scripted meeting and canned AI output (no keys/audio) for showcasing.

## Commands

```bash
# Install system + Python dependencies
chmod +x setup.sh && ./setup.sh

# Activate venv and run
source .venv/bin/activate
python -m src.main

# Run individual test suites
python -m pytest tests/test_audio.py -v
python -m pytest tests/test_vision.py -v
python -m pytest tests/test_ui.py -v
python -m pytest tests/test_ai.py -v
python -m pytest tests/test_logger.py -v
python -m pytest tests/test_platform.py -v
python -m pytest tests/test_shield.py -v

# Run all tests
python -m pytest tests/ -v
```

## Architecture

Seven modules + C shield wired together by the orchestrator:

```
ORCHESTRATOR (src/main.py)
├── PlatformDetector (src/platform_detector.py)
│   └── Auto-detect OS, display server, audio backend, GPU, tools
├── ShieldManager (src/shield_manager.py)
│   └── ghost_shield.so build/load/browser launch management
├── AudioPipeline (src/audio_pipeline.py)
│   └── Audio backend detection → pactl / pw-cli → ffmpeg/pw-cat → Whisper API → on_transcript callback
├── VisionCapture (src/vision_capture.py)
│   └── maim (fullscreen/region) → Pillow resize → base64
├── GhostWindow (src/ui_shell.py)
│   └── PyQt6 frameless Tool window, always-on-top, no focus steal
├── AIBrain (src/ai_brain.py)
│   └── Abstract LLMProvider → OpenAI / Gemini / ClaudeProvider (with streaming)
└── MeetingLogger (src/logger.py)
    └── JSON array log at logs/meeting_log.json, fcntl-locked, auto-rotation
```

**Data flow:**
1. `AudioPipeline.on_transcript` callback → `AIBrain.get_suggestions()` → `GhostWindow.update_response()` + log both
2. Hotkey `Ctrl+Shift+S` → `VisionCapture.capture_region()` → `AIBrain.get_suggestions(image_b64=...)` → same display/log path

**Threading model:** Qt event loop on main thread; `AudioPipeline` runs in a background thread; AI calls dispatched via `ThreadPoolExecutor`; hotkey listener in a daemon thread. All `GhostWindow` public methods use Qt signals for thread safety.

## Key Implementation Constraints

- **Audio:** Auto-detects backend at init: PulseAudio (``pactl get-default-sink`` + ``.monitor`` + ``ffmpeg -f pulse``), PulseAudio-on-PipeWire (same ffmpeg path), or native PipeWire (``pw-cat --record``). Falls back to PulseAudio when PipeWire capture fails.
- **Screenshots:** ``maim`` only (X11). ``grim``/``slurp`` are Wayland-only and must not be used. Fallback order: ``maim`` → ``scrot`` → ``import``.
- **Window stealth:** ``Qt.WindowType.Tool`` is mandatory to keep the window off taskbar/Alt-Tab. Must also set ``WA_ShowWithoutActivating`` and ``FocusPolicy.NoFocus``.
- **Screen-capture defense:** Three layers — ``ghost_shield.so`` (LD_PRELOAD X11 interception, works on any GPU), ``_NET_WM_BYPASS_COMPOSITOR`` (hardware overlay, discrete GPU only), and auto-hide on screen-share detection (5 signal types). The compositor bypass is re-asserted on a 5 s timer so hardware-overlay stealth survives compositor restarts/remaps.
- **Capture bounds are device pixels:** ``/tmp/.ghost-bounds`` (read by ``ghost_shield.so``) must be written in **physical** pixels. ``GhostWindow._write_bounds`` multiplies Qt's logical geometry by the display's ``devicePixelRatio`` and rounds the size outward — without this the blanked rectangle misaligns on HiDPI/scaled GPU desktops and the overlay leaks into captures.
- **Hotkeys:** ``pynput`` (userspace X11). The ``keyboard`` library requires root and must not be used.
- **Config:** All API keys come from ``config.yaml`` — never hardcoded. ``config.yaml`` is git-ignored.

## Global Hotkeys

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+S` | Region screenshot → AI |
| `Ctrl+Shift+F` | Force-flush audio buffer |
| `Ctrl+Shift+H` | Toggle window visibility |
| `Ctrl+Shift+X` | Panic hide — force-hide + clear capture bounds |
| `Ctrl+Shift+Q` | Graceful quit |

## Config Structure (`config.yaml`)

```yaml
ai:
  provider: "openai"   # or "gemini" or "claude"
  streaming: false      # enable streaming AI responses
  openai:
    api_key: "YOUR_KEY"
    model: "gpt-4o"
  gemini:
    api_key: "YOUR_KEY"
    model: "gemini-2.0-flash"
  claude:
    api_key: "YOUR_KEY"
    model: "claude-sonnet-4-20250514"
audio:
  backend: "auto"       # auto, pulseaudio, or pipewire
  buffer_seconds: 7
ui:
  opacity: 0.92
  width: 420
  height: 620
  position: "right"
  max_sessions: 10
shield:
  launch_browser: "none"  # chromium, google-chrome, firefox, brave, or none
```

## Troubleshooting

| Problem | Fix |
|---------|-----|
| No audio captured | Run `pactl get-default-sink`; must return a sink name (play audio first) |
| Hotkeys unresponsive | Confirm X11 session (`echo $XDG_SESSION_TYPE`); pynput requires X11 |
| Window in Alt-Tab | Verify `Qt.WindowType.Tool` flag is set alongside `FramelessWindowHint` |
| ffmpeg permission denied | `sudo usermod -aG audio $USER`, then re-login |
| PyQt6 import error | Don't mix system `python3-pyqt6` with venv pip install — pick one |
