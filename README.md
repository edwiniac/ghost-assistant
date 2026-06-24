# 🕶️ Ghost Assistant

> **Your invisible AI co-pilot for live meetings.** Listens, transcribes, and delivers real-time insights — never captured by screen share.

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-204%20passing-brightgreen)](./tests/)
[![License](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

---

## What It Does

Ghost Assistant sits as a floating overlay on your screen during Google Meet, Zoom, or Teams calls. It captures system audio, transcribes it in real-time via OpenAI Whisper, and feeds the transcript to an AI provider (OpenAI, Claude, or Gemini) that gives you instant co-pilot suggestions. Ask it anything — technical questions, action items, meeting summaries — and it answers directly in the chat overlay.

The overlay is **invisible to screen capture** via a three-layer defense strategy (see below). When screen sharing is detected, the window auto-hides.

---

## System Requirements

**Linux**
- **OS:** Linux with X11 (Ubuntu 22.04+, Debian 12+, Linux Mint 22, or compatible)
- **Display:** X11 session (not Wayland)
- **Audio:** PulseAudio, PipeWire, or PulseAudio-on-PipeWire (auto-detected)
- **Tools:** `ffmpeg`, `pactl` (installed by `setup.sh`)

**macOS**
- **OS:** macOS 12+ (Apple Silicon or Intel)
- **Audio:** [BlackHole](https://existential.audio/blackhole/) virtual device (system audio has no built-in loopback on macOS — see below)
- **Tools:** `ffmpeg`, built-in `screencapture` (BlackHole + ffmpeg installed by `setup-macos.sh`)
- **Permissions:** Screen Recording, Accessibility, and Input Monitoring

**Both**
- **Python:** 3.10 or higher
- **AI API key:** OpenAI, Anthropic (Claude), or Google Gemini

---

## Quick Start

**Linux**

```bash
# 1. Clone the repository
git clone https://github.com/your-username/ghost-assistant.git
cd ghost-assistant

# 2. Run setup (installs system deps + Python venv)
bash setup.sh

# 3. Edit config.yaml with your API keys
nano config.yaml

# 4. Launch Ghost Assistant
source .venv/bin/activate
python -m src.main
```

**macOS**

```bash
# 1. Clone and enter the repository
git clone https://github.com/your-username/ghost-assistant.git
cd ghost-assistant

# 2. Run macOS setup (installs ffmpeg + BlackHole, creates venv)
bash setup-macos.sh

# 3. Route system audio so Ghost can hear the meeting (one-time):
#    Audio MIDI Setup → Create Multi-Output Device → tick your speakers
#    AND "BlackHole 2ch" → set it as the system output device.

# 4. Edit config.yaml with your API keys, then launch
cp config.yaml.example config.yaml && nano config.yaml
source .venv/bin/activate
python -m src.main
```

> **macOS stealth:** the overlay is excluded from screen capture natively via
> `NSWindow.sharingType = none`, so it stays invisible to ScreenCaptureKit,
> QuickTime, Zoom, Meet, and Teams without any `LD_PRELOAD` shield. Grant
> Screen Recording, Accessibility, and Input Monitoring permissions when
> prompted (screenshots + global hotkeys).

Ghost appears as a subtle overlay on the right side of your screen. Start your meeting — Ghost listens and transcribes. Type questions or commands (like `summarize`) in the chat box.

### Try it instantly (demo mode)

No API keys, no audio setup, no live meeting required — see the overlay in action with a scripted meeting and canned co-pilot output:

```bash
python -m src.main --demo
```

Demo mode runs the real UI (hotkeys, chat, stealth badges, screen-share auto-hide) but swaps in a fake brain and a scripted transcript, so it's perfect for screenshots and showcasing.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     GHOST ASSISTANT                          │
├───────────────┬──────────────────┬──────────────────────────┤
│  AUDIO LAYER  │    AI LAYER      │       UI LAYER           │
│               │                  │                           │
│  PulseAudio ─►│  OpenAI Whisper  │  ┌─────────────────────┐ │
│  Monitor      │  (transcription) │  │   GhostWindow       │ │
│     │         │       │          │  │  ┌───────────────┐  │ │
│     ▼         │       ▼          │  │  │ Chat View     │  │ │
│  ffmpeg ─────►│  AIBrain        │  │  │ (conversation)│  │ │
│  (raw PCM)    │  (OpenAI/Claude/ │  │  ├───────────────┤  │ │
│               │   Gemini)       │  │  │ Chat Input    │  │ │
│               │       │          │  │  ├───────────────┤  │ │
│               │       ▼          │  │  │ Status Bar    │  │ │
│               │  Suggestions ────┼──►  │   + Provider  │  │ │
│               │  + Chat          │  │  └───────────────┘  │ │
│               │                  │  └─────────────────────┘ │
├───────────────┴──────────────────┴──────────────────────────┤
│                    SCREEN CAPTURE DEFENSE                     │
│  Layer 1: _NET_WM_BYPASS_COMPOSITOR (hardware overlay)       │
│  Layer 2: XRecord GetImage interceptor (detect raw capture)  │
│  Layer 3: Auto-hide on screen share (multi-signal detection) │
└─────────────────────────────────────────────────────────────┘
```

---

## Features

### 🤖 Multi-Provider AI
- **OpenAI** (GPT-4o) — default, fast, reliable
- **Anthropic Claude** (Sonnet 4) — nuanced reasoning
- **Google Gemini** (2.0 Flash) — multimodal vision
- Runtime provider switching via the UI header — no restart needed

### 🎙️ Real-Time Transcription
- Captures system audio via PulseAudio monitor source
- Raw PCM pipeline (no WAV header corruption across flush cycles)
- Silence detection (RMS-based) to skip empty buffers
- Retry on transient Whisper API failures

### 💬 Chat Interface
- Ask anything about the meeting — Ghost answers in context
- Real-time co-pilot suggestions on each audio chunk
- Type `summarize` (or `/summarize`) for structured meeting summaries
- Markdown rendering: bold, code blocks, inline code, bullet lists
- Streaming AI responses with live text animation

### 🛡️ Screen Capture Protection (Three-Layer Defense)

| Layer | Mechanism | How It Works |
|-------|-----------|--------------|
| **1** | `ghost_shield.so` (LD_PRELOAD) | Intercepts XGetImage/XShmGetImage at X11 protocol level, blanks Ghost's pixels. **Works on any GPU.** |
| **2** | `_NET_WM_BYPASS_COMPOSITOR` | Requests compositor place Ghost on hardware overlay plane. Only on discrete GPUs (NVIDIA/AMD). |
| **3** | Auto-Hide on Screen Share | 5 detection methods: X11 window titles, xdotool, D-Bus portal, PipeWire nodes, process list |

> **🛡️ Layer 1 (ghost_shield.so) is your strongest defense.** It works on integrated AND discrete GPUs. Launch your browser via `python -m src.main --browser chromium` or configure `shield.launch_browser` in config.yaml.

### ⌨️ Global Hotkeys

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+S` | Take screenshot + AI analysis |
| `Ctrl+Shift+F` | Force-flush audio buffer |
| `Ctrl+Shift+H` | Toggle Ghost visibility |
| `Ctrl+Shift+X` | **Panic hide** — instantly hide + clear capture bounds |
| `Ctrl+Shift+Q` | Quit Ghost |

### 🪵 Session Logging
- JSON structured logs in `logs/meeting_log.json`
- Auto-rotation: keeps last 10 sessions, archives old logs
- Thread-safe with file locking (`fcntl.flock`)

---

## Configuration Guide

Edit `config.yaml` to customize Ghost Assistant:

```yaml
ai:
  provider: "openai"          # openai | claude | gemini
  streaming: true             # Enable streaming AI responses

  openai:
    api_key: "sk-..."         # Your OpenAI API key
    model: "gpt-4o"           # Model name

  claude:
    api_key: "YOUR_CLAUDE_KEY"
    model: "claude-sonnet-4-20250514"

  gemini:
    api_key: "YOUR_GEMINI_KEY"
    model: "gemini-2.0-flash"

audio:
  buffer_seconds: 7           # Seconds between transcription flushes (1-30)

ui:
  opacity: 0.92               # Window opacity (0.0-1.0)
  width: 380                  # Window width in pixels (200-600)
  height: 500                 # Window height in pixels (200-800)
  position: "right"           # right | left
  max_sessions: 10            # Number of log sessions to keep
```

### Configuration Options Reference

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `ai.provider` | string | `openai` | Active AI provider |
| `ai.streaming` | boolean | `false` | Stream AI responses character-by-character |
| `ai.openai.api_key` | string | — | OpenAI API key |
| `ai.openai.model` | string | `gpt-4o` | OpenAI model |
| `ai.claude.api_key` | string | — | Anthropic API key |
| `ai.claude.model` | string | `claude-sonnet-4-20250514` | Claude model |
| `ai.gemini.api_key` | string | — | Google Gemini API key |
| `ai.gemini.model` | string | `gemini-2.0-flash` | Gemini model |
| `audio.buffer_seconds` | integer | `7` | Audio buffer flush interval |
| `ui.opacity` | float | `0.92` | Window opacity |
| `ui.width` | integer | `380` | Window width (px) |
| `ui.height` | integer | `500` | Window height (px) |
| `ui.max_sessions` | integer | `10` | Log rotation threshold |

---

## Troubleshooting

### Ghost doesn't hear my meeting audio

1. **Play audio first:** PulseAudio only creates a monitor source for active sinks. Play something in your meeting tab before launching Ghost.
2. **Check sink:** Run `pactl get-default-sink`. If the output is empty, restart PulseAudio: `pulseaudio -k && pulseaudio --start`.
3. **Verify ffmpeg:** Run `ffmpeg -f pulse -i $(pactl get-default-sink).monitor -t 5 -f null -` — you should see audio level indicators.

### "config.yaml not found" error

Launch Ghost from the project root directory, or avoid changing `cd` after sourcing the venv. The config path is now resolved relative to `src/main.py` location.

### AI responses are slow or failing

1. **Check API key:** Verify your API key is valid and has credits.
2. **Network:** Ensure you can reach `api.openai.com` (or the relevant provider endpoint).
3. **Timeout:** The AI call has a 30-second timeout with one automatic retry. If both fail, check your network.
4. **Provider:** Try switching providers (click the provider name in Ghost's header).

### Screen sharing captures Ghost

1. **Enable Chrome flag:** Go to `chrome://flags`, search for `#enable-webrtc-pipewire-capturer`, set to **Enabled**, restart Chrome. This routes Meet's capture through PipeWire where Ghost's auto-hide can detect it.
2. **Manual hide:** Press `Ctrl+Shift+H` to hide Ghost before sharing your screen.
3. **GPU check:** On discrete GPUs, `_NET_WM_BYPASS_COMPOSITOR` may make Ghost invisible to capture. The STEALTH badge turns green when active.

### PipeWire / pw-dump not found

Install PipeWire tools: `sudo apt install pipewire-pulse wireplumber pipewire-audio`. This is needed for one of the screen-share detection methods.

### Hotkeys not working

On some Linux desktop environments, `pynput` may not register global hotkeys. Use the UI buttons and chat input as fallback.

### Ghost is too dark / too small

Edit `ui.width`, `ui.height`, and `ui.opacity` in `config.yaml`.

---

## Security Note

**Screen capture protection is best-effort.** The three-layer defense provides strong protection but no software-based method can guarantee 100% invisibility against all capture mechanisms (e.g., external HDMI capture cards, some Wayland compositors, or virtualization).

- Always test Ghost in your specific meeting tool before relying on it in sensitive meetings.
- Use `Ctrl+Shift+H` to manually hide Ghost when in doubt.
- Ghost never records audio to disk — transcription happens in-memory and via API.

---

## Development

```bash
# Setup dev environment (editable install + full toolchain)
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"        # or: pip install -r requirements-dev.txt
pre-commit install              # lint/format/type-check on every commit

# Run tests (off-screen Qt for CI/CD)
QT_QPA_PLATFORM=offscreen python -m pytest tests/ -v

# Full local gate (matches CI)
ruff check src/ tests/ && ruff format --check src/ tests/ && mypy src/
QT_QPA_PLATFORM=offscreen python -m pytest tests/ --cov=src --cov-report=term-missing
```

See [CONTRIBUTING.md](./CONTRIBUTING.md) for the full contributor guide.

### Project Structure

```
ghost-assistant/
├── src/
│   ├── main.py              # Orchestrator + Qt event loop
│   ├── ai_brain.py           # Multi-provider AI with streaming
│   ├── audio_pipeline.py     # PulseAudio/PipeWire → ffmpeg → Whisper
│   ├── ui_shell.py           # Stealth Qt overlay window
│   ├── logger.py             # Structured JSON logging + rotation
│   ├── vision_capture.py     # Screenshot capture + resize
│   ├── platform_detector.py  # Auto-detect OS/GPU/Audio server
│   ├── shield_manager.py     # ghost_shield.so LD_PRELOAD manager
│   └── ghost_shield.c        # LD_PRELOAD XGetImage shield (C)
├── tests/
│   ├── test_ai.py
│   ├── test_audio.py
│   ├── test_logger.py
│   ├── test_ui.py
│   ├── test_vision.py
│   ├── test_platform.py      # Platform detection tests
│   └── test_shield.py        # Shield manager tests
├── context/
│   └── meeting_context.md    # Pre-loaded meeting context
├── logs/
│   ├── meeting_log.json
│   └── archive/
├── config.yaml               # Your API keys (git-ignored)
├── config.yaml.example        # Template to copy
├── setup.sh
├── requirements.txt
└── README.md
```

---

## License

MIT © 2025 — See [LICENSE](./LICENSE) for details.
