# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Ghost Assistant** is a stealth meeting companion for Linux (X11 **and** Wayland). It captures system audio via auto-detected backend (PulseAudio, PulseAudio-on-PipeWire, or native PipeWire), transcribes via OpenAI Whisper API, takes on-demand screenshots (X11 *and* Wayland tools), and surfaces AI-generated talking points in a frameless PyQt6 overlay window that never appears in the taskbar or Alt-Tab list.

**Target platform:** Any Linux with X11 or Wayland, PulseAudio or PipeWire, Python 3.10+.

## Implementation Status

Production-grade (220+ tests). Cross-platform (X11 + Wayland) with platform auto-detection, an honest protection-assessment layer, three-layer X11 screen-capture defense, pre-emptive Wayland auto-hide, config validation, streaming AI, and multi-provider support.

## Screen-Capture Protection — the honest truth

There is **no single mechanism** that hides a window from screen capture on every Linux setup. Protection is computed at startup by `src/protection.py`, shown in the UI protection badge, and logged. The real support matrix:

| Display / GPU | Best layer | Truly invisible? | Notes |
|---|---|---|---|
| X11 + app launched via shield | `ghost_shield.so` | **Yes** | Flicker-free, any GPU — but only for apps started through the shield (`--browser`/`--exec`) |
| X11 + discrete GPU | `_NET_WM_BYPASS_COMPOSITOR` | **Yes** | Hardware overlay plane; no app launch needed |
| X11 + integrated GPU, no shield | Auto-hide | **No** | Window leaks ≥1 frame; the hide itself is visible in the recording |
| Wayland (any GPU) | Auto-hide (portal/PipeWire) | **No** | Per-window exclusion is impossible by design — the compositor captures everything; only pre-emptive hide on ScreenCast-session detection is possible |

**Implication:** to *guarantee* invisibility you must be on X11 and either (a) have a discrete GPU, or (b) launch the capturing app through the shield. On integrated-GPU X11 and on all Wayland, the window relies on auto-hide, which is best-effort: the orchestrator prints `Protection: VISIBLE/AUTO-HIDE/INVISIBLE` at startup and warns loudly when you are capturable.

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

Modules + C shield wired together by the orchestrator:

```
ORCHESTRATOR (src/main.py)
├── load_config (src/config.py)
│   └── Parse + validate config.yaml, fill defaults, actionable errors
├── PlatformDetector (src/platform_detector.py)
│   └── Auto-detect OS, display server, audio backend, GPU, tools
│       (+ cheap env-only helpers: current_display_server / is_wayland / is_x11)
├── ShieldManager (src/shield_manager.py)
│   └── ghost_shield.so build/load; shielded browser + generic --exec launch;
│       find_unprotected_capturers() scans /proc for unshielded capture apps
├── assess (src/protection.py)
│   └── Pure-logic protection level (INVISIBLE/AUTO-HIDE/VISIBLE) + warnings
├── HotkeyManager (src/hotkeys.py)
│   └── pynput global grab on X11; Wayland → degraded status + per-DE guidance
├── AudioPipeline (src/audio_pipeline.py)
│   └── Audio backend detection → pactl / pw-cli → ffmpeg/pw-cat → Whisper API → on_transcript callback
├── VisionCapture (src/vision_capture.py)
│   └── Display-aware tool select (X11: maim/scrot/import; Wayland: grim+slurp/
│       spectacle/gnome-screenshot) → Pillow resize → base64
├── GhostWindow (src/ui_shell.py)
│   └── PyQt6 frameless Tool window; protection badge; toolbar buttons mirror
│       every hotkey (Wayland-safe); display-aware screen-share auto-hide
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
- **Screenshots (display-aware):** On **X11** use ``maim`` → ``scrot`` → ``import``. On **Wayland** use ``grim`` (+ ``slurp`` for region) → ``spectacle`` → ``gnome-screenshot``. Selection is driven by `current_display_server()`; never assume X11. (The old "grim must not be used" rule is obsolete — it is required for Wayland.)
- **Window stealth:** ``Qt.WindowType.Tool`` is mandatory to keep the window off taskbar/Alt-Tab. Must also set ``WA_ShowWithoutActivating`` and ``FocusPolicy.NoFocus``.
- **Screen-capture defense (X11):** Three layers — ``ghost_shield.so`` (LD_PRELOAD X11 interception, works on any GPU but only inside shielded apps), ``_NET_WM_BYPASS_COMPOSITOR`` (hardware overlay, discrete GPU only), and auto-hide on screen-share detection.
- **Screen-capture defense (Wayland):** Layers 1–2 are X11-only and meaningless here. The screen-share monitor skips X11 signals (XRecord/wmctrl/xdotool) and uses the xdg-desktop-portal session + PipeWire ``Video/Source`` node as the authoritative, pre-emptive signal. There is **no** true per-window exclusion — see the protection matrix above.
- **Hotkeys:** ``pynput`` global grab works on **X11** only. On **Wayland** global grabs are blocked by design; `HotkeyManager` reports a degraded status and the orchestrator logs per-DE setup guidance. Every hotkey also has an in-window toolbar button, so the app is fully usable without hotkeys. The ``keyboard`` library requires root and must not be used.
- **Config:** Loaded + validated via `src/config.py`. All API keys come from ``config.yaml`` — never hardcoded. ``config.yaml`` is git-ignored. Invalid config fails fast at startup with an actionable message.

## Global Hotkeys

| Hotkey | Toolbar button | Action |
|--------|----------------|--------|
| `Ctrl+Shift+S` | 📷 Shot | Region screenshot → AI |
| `Ctrl+Shift+F` | ⚡ Flush | Force-flush audio buffer |
| `Ctrl+Shift+H` | 👁 Hide | Toggle window visibility |
| `Ctrl+Shift+Q` | ✕ Quit | Graceful quit |

On Wayland the hotkeys may not fire (compositor blocks global grabs) — use the toolbar buttons, or bind the actions as compositor-level custom shortcuts.

## CLI flags

- `--browser <chromium|google-chrome|firefox|brave|none>` — launch a browser through the shield (X11 invisibility).
- `--exec <cmd> [args…]` — launch ANY capture-capable app (Zoom, Teams, OBS…) through the shield. Everything after `--exec` is passed through.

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
| Hotkeys unresponsive | On Wayland (`echo $XDG_SESSION_TYPE`) global grabs are blocked — use toolbar buttons or bind compositor shortcuts |
| Window visible in screen share | Check the startup `Protection:` line / UI badge. INVISIBLE needs X11 + (discrete GPU **or** app launched via `--browser`/`--exec`). Integrated-GPU X11 and all Wayland are auto-hide only |
| No Wayland screenshot | Install `grim` + `slurp` (wlroots) or `spectacle`/`gnome-screenshot` |
| Wayland not auto-hiding | Ensure `pipewire` + `xdg-desktop-portal` are installed; detection uses the portal/PipeWire ScreenCast session |
| Window in Alt-Tab | Verify `Qt.WindowType.Tool` flag is set alongside `FramelessWindowHint` |
| ffmpeg permission denied | `sudo usermod -aG audio $USER`, then re-login |
| PyQt6 import error | Don't mix system `python3-pyqt6` with venv pip install — pick one |
