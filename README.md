# 🕶️ Ghost Assistant

> **Your AI co-pilot for live meetings.** Listens, transcribes, and delivers real-time insights in an overlay that stays out of your screen share — *as strongly as your platform physically allows* (see the honest [protection matrix](#-will-it-actually-be-invisible-read-this) below).

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-220%20passing-brightgreen)](./tests/)
[![Display](https://img.shields.io/badge/display-X11%20%2B%20Wayland-blueviolet)](#-system-requirements)
[![License](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

---

## What It Does

Ghost Assistant sits as a floating overlay on your screen during Google Meet, Zoom, or Teams calls. It captures system audio, transcribes it in real-time via OpenAI Whisper, and feeds the transcript to an AI provider (OpenAI, Claude, or Gemini) that gives you instant co-pilot suggestions. Ask it anything — technical questions, action items, meeting summaries — and it answers directly in the chat overlay.

It runs on **both X11 and Wayland**. How well it stays out of a screen share depends on your display server and GPU — read the matrix below; Ghost tells you your exact protection level at startup.

---

## 🔒 Will it actually be invisible? Read this.

There is **no single trick** that hides a window from screen capture on every Linux setup, and anyone who claims otherwise is hand-waving. Here is the honest truth, which Ghost also computes for *your* machine at launch (UI badge + log line: `Protection: INVISIBLE / AUTO-HIDE / VISIBLE`):

| Your setup | Mechanism | Truly invisible? | What you'll see |
|---|---|:---:|---|
| **X11 + app launched via shield** (`--browser`/`--exec`) | `ghost_shield.so` blanks the window in the captured pixels | ✅ **Yes** | Flicker-free. Works on **any GPU**. Only protects apps started through the shield. |
| **X11 + discrete GPU** (NVIDIA/AMD) | `_NET_WM_BYPASS_COMPOSITOR` hardware overlay | ✅ **Yes** | Flicker-free. No app launch needed. This is the "works on laptops with a GPU" case. |
| **X11 + integrated GPU, no shield** | Auto-hide on detection | ⚠️ **No** | The window leaks ≥1 frame before it hides, **and the hide itself is visible** in the recording. |
| **Wayland** (any GPU) | Auto-hide via portal/PipeWire session | ⚠️ **No** | The compositor captures *every* window — per-window exclusion is **impossible by design**. Ghost hides pre-emptively the instant a ScreenCast session is detected, but cannot guarantee zero frames. |

**So to be truly invisible:** be on **X11** and either (a) use a machine with a **discrete GPU**, or (b) **launch your meeting app through Ghost's shield** — that path is GPU-independent and flicker-free:

```bash
python -m src.main --browser chromium      # browser meetings (Meet)
python -m src.main --exec zoom              # native Zoom / Teams / OBS / any app
```

On integrated-GPU X11 without the shield, and on **all Wayland**, Ghost falls back to auto-hide. That is genuinely useful but it is *not* invisible — the hide is observable. Ghost will display a **red `VISIBLE` badge and refuse to pretend otherwise**.

---

## System Requirements

- **OS:** Any modern Linux — Ubuntu 22.04+, Debian 12+, Fedora, Arch, openSUSE, Mint, …
- **Python:** 3.10 or higher
- **Display:** **X11 or Wayland** (X11 unlocks the strongest invisibility; see matrix above)
- **Audio:** PulseAudio, PipeWire, or PulseAudio-on-PipeWire (auto-detected)
- **Tools:** `ffmpeg`, `pactl`; X11 → `maim`; Wayland → `grim`+`slurp`; `pipewire`+`xdg-desktop-portal` for Wayland auto-hide (all installed by `setup.sh`)
- **AI API key:** OpenAI (required for Whisper transcription), plus optionally Anthropic (Claude) or Google Gemini for chat

---

## Quick Start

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

Ghost appears as a subtle overlay on the right side of your screen. Start your meeting — Ghost listens and transcribes. Type questions or commands (like `summarize`) in the chat box.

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

### 🛡️ Screen Capture Protection

See the [honest matrix](#-will-it-actually-be-invisible-read-this) above for what each layer guarantees. The layers, by platform:

| Layer | Platform | Mechanism | Invisible? |
|-------|----------|-----------|:---:|
| **1** | X11 | `ghost_shield.so` (LD_PRELOAD) intercepts XGetImage/XShmGetImage and blanks Ghost's pixels — for apps launched through the shield, any GPU | ✅ |
| **2** | X11 | `_NET_WM_BYPASS_COMPOSITOR` hardware overlay plane — discrete GPUs (NVIDIA/AMD) only | ✅ |
| **3** | X11 + Wayland | Auto-hide on screen-share detection (XRecord, window titles, xdotool, D-Bus portal, PipeWire nodes, process list — display-aware) | ⚠️ best-effort |

> **For guaranteed invisibility on any GPU, route the capturing app through the shield:** `python -m src.main --browser chromium` (or `--exec zoom`), or set `shield.launch_browser` in config.yaml. On Wayland, no layer can truly exclude the window — Ghost uses pre-emptive auto-hide and reports a `VISIBLE`/`AUTO-HIDE` badge so you always know your real status.

### ⌨️ Hotkeys & toolbar buttons

Every action has both a global hotkey (X11) and an in-window button (works everywhere, including Wayland):

| Hotkey | Button | Action |
|--------|--------|--------|
| `Ctrl+Shift+S` | 📷 Shot | Take region screenshot + AI analysis |
| `Ctrl+Shift+F` | ⚡ Flush | Force-flush audio buffer |
| `Ctrl+Shift+H` | 👁 Hide | Toggle Ghost visibility |
| `Ctrl+Shift+Q` | ✕ Quit | Quit Ghost |

> **Wayland:** global hotkeys are blocked by the compositor's security model. Use the toolbar buttons, or bind these actions as compositor-level custom shortcuts (GNOME/KDE Settings → Keyboard; Sway/Hyprland config). Ghost prints per-desktop guidance at startup.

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

First, **check Ghost's protection badge / startup log** — it tells you whether you're `INVISIBLE`, `AUTO-HIDE`, or `VISIBLE` and why. Then, by platform:

**X11, integrated GPU (the common "no GPU" case):**
1. **Use the shield** — the only way to be truly invisible here. Launch your meeting app through Ghost: `python -m src.main --browser chromium` or `--exec zoom`. This blanks Ghost's pixels in that app's captures, flicker-free, regardless of GPU.
2. If you can't relaunch the app, auto-hide is the fallback — but the hide is visible in the recording. There is no software way around that without the shield or a discrete-GPU overlay.

**X11, discrete GPU:** `_NET_WM_BYPASS_COMPOSITOR` should make Ghost invisible automatically — the STEALTH badge turns green when active.

**Wayland:** per-window exclusion is impossible; Ghost relies on detecting the portal/PipeWire ScreenCast session and hiding pre-emptively. Make sure `pipewire` and `xdg-desktop-portal` are installed. For browser meetings, enabling `chrome://flags/#enable-webrtc-pipewire-capturer` makes detection fire immediately. If you need guaranteed invisibility, use an X11 session instead.

### PipeWire / pw-dump not found

Install PipeWire tools: `sudo apt install pipewire-pulse wireplumber pipewire-audio`. This is needed for one of the screen-share detection methods.

### Hotkeys not working

On some Linux desktop environments, `pynput` may not register global hotkeys. Use the UI buttons and chat input as fallback.

### Ghost is too dark / too small

Edit `ui.width`, `ui.height`, and `ui.opacity` in `config.yaml`.

---

## Security Note

**Screen-capture protection is platform-dependent and, outside the two ✅ cases in the [matrix](#-will-it-actually-be-invisible-read-this), best-effort.** No software method guarantees 100% invisibility against *all* capture mechanisms — external HDMI capture cards, kernel-level recorders, photographing the screen, and some virtualization setups defeat any in-OS approach.

- **Know your status:** Ghost computes and displays your real protection level (`INVISIBLE`/`AUTO-HIDE`/`VISIBLE`) at startup. Don't assume — read it.
- **For sensitive meetings, get into a ✅ configuration:** X11 with a discrete GPU, or launch the capturing app through the shield (`--browser`/`--exec`).
- **Auto-hide is observable:** when Ghost hides on detection, that hide is itself visible in the recording, and a frame or two may leak first. Treat it as a convenience, not a guarantee.
- Always test Ghost in your specific meeting tool before relying on it.
- Ghost never records audio to disk — transcription happens in-memory and via API.

---

## Development

```bash
# Setup dev environment
source .venv/bin/activate
pip install -r requirements.txt

# Run tests (off-screen Qt for CI/CD)
python -m pytest tests/ -v

# Run with real display
QT_QPA_PLATFORM=xcb python -m pytest tests/ -v
```

### Project Structure

```
ghost-assistant/
├── src/
│   ├── main.py               # Orchestrator + Qt event loop
│   ├── config.py             # config.yaml load + validation (actionable errors)
│   ├── ai_brain.py           # Multi-provider AI with streaming
│   ├── audio_pipeline.py     # PulseAudio/PipeWire → ffmpeg → Whisper
│   ├── ui_shell.py           # Stealth Qt overlay; toolbar; auto-hide monitor
│   ├── logger.py             # Structured JSON logging + rotation
│   ├── vision_capture.py     # Display-aware screenshot capture + resize
│   ├── platform_detector.py  # Auto-detect OS/GPU/Audio/display server
│   ├── protection.py         # Honest protection-level assessment (pure logic)
│   ├── hotkeys.py            # Cross-platform hotkeys (X11 grab / Wayland guidance)
│   ├── shield_manager.py     # ghost_shield.so build/launch + capturer scan
│   └── ghost_shield.c        # LD_PRELOAD XGetImage shield (C)
├── tests/
│   ├── test_ai.py
│   ├── test_audio.py
│   ├── test_config.py        # Config validation tests
│   ├── test_logger.py
│   ├── test_ui.py
│   ├── test_vision.py
│   ├── test_platform.py      # Platform detection tests
│   ├── test_protection.py    # Protection assessment tests
│   ├── test_hotkeys.py       # Hotkey manager tests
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
