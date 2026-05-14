# Ghost Assistant — Build Progress

| Phase | Module | Status | Tests | Notes |
|-------|--------|--------|-------|-------|
| 0 | Scaffolding | ✅ | N/A | config.yaml, setup.sh, requirements.txt |
| 1 | AudioPipeline | ✅ | 15/15 | PCM pipeline + Whisper API |
| 2 | VisionCapture | ✅ | 9/9 | maim + Pillow resize |
| 3 | GhostWindow | ✅ | 42/42 | Stealth Qt window |
| 4 | AIBrain | ✅ | 17/17 | Multi-provider with streaming |
| 5 | Logger + Orchestrator | ✅ | 16/16 | JSON + fcntl locking |
| 6 | Chat Interface | ✅ | merged into Phase 3 | Chat UI + signals |
| 7 | Platform Detection | ✅ | 33/33 | OS/GPU/audio/tool detection |
| 8 | Shield Manager | ✅ | 30/30 | ghost_shield.so + browser launch |
| 9 | Production Hardening | ✅ | 18/18 | Streaming AI, UX, log rotation |

**Total: 180 passed, 0 failed**

**Legend:** ✅ Complete | ❌ Failed | 🔄 In Progress

---

## Production Upgrades (2026-05-14)

### Platform Portability (Phase 7) ✅
- `src/platform_detector.py` — auto-detects OS, display server, audio backend, GPU, tools
- Audio: Pure PulseAudio / PulseAudio-on-PipeWire / native PipeWire auto-detection
- Removed all "Linux Mint 22" hardcoding — works on any Linux with X11
- Config: `audio.backend: "auto"` selects best available backend

### Shield Integration (Phase 8) ✅
- `src/shield_manager.py` — manages ghost_shield.so build, browser launch, status
- Three-layer defense: ghost_shield.so (any GPU) + compositor bypass (discrete GPU) + auto-hide
- Shield status shown in Ghost window header
- Config: `shield.launch_browser: "chromium"` auto-launches with LD_PRELOAD

### Production Hardening (Phase 9) ✅
- Streaming AI responses (OpenAI + Claude)
- Config validation on startup
- Path resolution fix (works from any CWD)
- Log rotation (keeps last 10 sessions)
- README.md with full documentation
- UX polish: provider switcher, shield badges, typing indicator

---

## Environment

| Tool | Status | Notes |
|------|--------|-------|
| Python 3.12 | ✅ | venv with all deps |
| ffmpeg | ✅ | `/usr/bin/ffmpeg` |
| pactl | ✅ | `/usr/bin/pactl` |
| maim | ✅ | Installed |
| libxcb-cursor0 | ❌ | `sudo apt install libxcb-cursor0` for real X11 display |
| pw-cat / pw-cli | ✅ | PipeWire native tools |
| xdotool / wmctrl / xprop | ✅ | Screen-share detection |
| PyQt6 | ✅ | 6.11.0 |
| google-genai | ✅ | New SDK (not deprecated google-generativeai) |
| openai, anthropic, pynput, Pillow, pyyaml, pytest | ✅ | |

---

## To Run the Application

```bash
# 1. Install missing system packages (one time)
sudo apt install maim slop libxcb-cursor0 libxcomposite-dev

# 2. Fill in your API keys
cp config.yaml.example config.yaml
nano config.yaml

# 3. Run
source .venv/bin/activate
python -m src.main

# 4. (Optional) Launch with screen-capture shield:
python -m src.main --browser chromium
```

## Hotkeys

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+S` | Region screenshot → AI |
| `Ctrl+Shift+F` | Force-flush audio buffer |
| `Ctrl+Shift+H` | Toggle window visibility |
| `Ctrl+Shift+Q` | Graceful quit |

## Screen Capture Protection

| Layer | Works On | Status |
|-------|----------|--------|
| 1. ghost_shield.so (LD_PRELOAD) | Any GPU | 🛡️ Strongest defense |
| 2. Compositor bypass | Discrete GPU only | Unavailable on integrated |
| 3. Auto-hide detection | Any GPU | Fallback for all systems |
