# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Ghost Assistant** is a stealth meeting companion for Linux Mint 22 (Cinnamon/X11). It captures system audio via PulseAudio monitor source, transcribes via OpenAI Whisper API, takes on-demand screenshots, and surfaces AI-generated talking points in a frameless PyQt6 overlay window that never appears in the taskbar or Alt-Tab list.

**Target platform:** Linux Mint 22, Cinnamon/X11, PulseAudio (not PipeWire), Python 3.12.

## Implementation Status

The project currently contains only `ghost-assistant-prompts.md` — a phased build specification. Code must be implemented phase by phase, verifying each phase before proceeding to the next.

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

# Run all tests
python -m pytest tests/ -v
```

## Architecture

Five modules wired together by the orchestrator:

```
ORCHESTRATOR (src/main.py)
├── AudioPipeline (src/audio_pipeline.py)
│   └── pactl → ffmpeg -f pulse → Whisper API → on_transcript callback
├── VisionCapture (src/vision_capture.py)
│   └── maim (fullscreen/region) → Pillow resize → base64
├── GhostWindow (src/ui_shell.py)
│   └── PyQt6 frameless Tool window, always-on-top, no focus steal
├── AIBrain (src/ai_brain.py)
│   └── Abstract LLMProvider → OpenAI / Gemini / ClaudeProvider
└── MeetingLogger (src/logger.py)
    └── JSON array log at logs/meeting_log.json, fcntl-locked
```

**Data flow:**
1. `AudioPipeline.on_transcript` callback → `AIBrain.get_suggestions()` → `GhostWindow.update_response()` + log both
2. Hotkey `Ctrl+Shift+S` → `VisionCapture.capture_region()` → `AIBrain.get_suggestions(image_b64=...)` → same display/log path

**Threading model:** Qt event loop on main thread; `AudioPipeline` runs in a background thread; AI calls dispatched via `ThreadPoolExecutor`; hotkey listener in a daemon thread. All `GhostWindow` public methods use Qt signals for thread safety.

## Key Implementation Constraints

- **Audio:** Must use `pactl get-default-sink` + `.monitor` suffix, then `ffmpeg -f pulse`. No PipeWire-specific APIs, no local Whisper.
- **Screenshots:** `maim` only (X11). `grim`/`slurp` are Wayland-only and must not be used. Fallback order: `maim` → `scrot` → `import`.
- **Window stealth:** `Qt.WindowType.Tool` is mandatory to keep the window off taskbar/Alt-Tab. Must also set `WA_ShowWithoutActivating` and `FocusPolicy.NoFocus`.
- **Hotkeys:** `pynput` (userspace X11). The `keyboard` library requires root and must not be used.
- **Config:** All API keys come from `config.yaml` — never hardcoded.

## Global Hotkeys

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+S` | Region screenshot → AI |
| `Ctrl+Shift+F` | Force-flush audio buffer |
| `Ctrl+Shift+H` | Toggle window visibility |
| `Ctrl+Shift+Q` | Graceful quit |

## Config Structure (`config.yaml`)

```yaml
ai:
  provider: "openai"   # or "gemini" or "claude"
  openai:
    api_key: "YOUR_KEY"
    model: "gpt-4o"
  gemini:
    api_key: "YOUR_KEY"
    model: "gemini-2.5-flash"
  claude:
    api_key: "YOUR_KEY"
    model: "claude-sonnet-4-20250514"
audio:
  buffer_seconds: 15
ui:
  opacity: 0.92
  width: 380
  height: 500
  position: "right"
```

## Troubleshooting

| Problem | Fix |
|---------|-----|
| No audio captured | Run `pactl get-default-sink`; must return a sink name (play audio first) |
| Hotkeys unresponsive | Confirm X11 session (`echo $XDG_SESSION_TYPE`); pynput requires X11 |
| Window in Alt-Tab | Verify `Qt.WindowType.Tool` flag is set alongside `FramelessWindowHint` |
| ffmpeg permission denied | `sudo usermod -aG audio $USER`, then re-login |
| PyQt6 import error | Don't mix system `python3-pyqt6` with venv pip install — pick one |
