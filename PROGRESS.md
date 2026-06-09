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
| 10 | Cross-platform (X11+Wayland) | ✅ | +40 | Wayland capture/detect, config validation, protection assessment, hotkey abstraction |

**Total: 220 passed, 0 failed**

**Legend:** ✅ Complete | ❌ Failed | 🔄 In Progress

---

## Cross-Platform & Production Quality (2026-06-01)

Goal: run on **all Linux devices** (X11 **and** Wayland) and be honest about
screen-share invisibility, which is platform-dependent.

### Wayland support
- `vision_capture.py` — display-aware tool selection (X11: maim/scrot/import;
  Wayland: grim+slurp / spectacle / gnome-screenshot).
- `ui_shell.py` screen-share monitor — skips X11-only signals (XRecord/wmctrl/
  xdotool) on Wayland and uses the portal/PipeWire ScreenCast session as the
  authoritative, pre-emptive hide trigger. Poll 0.5s→0.3s, XRecord threshold
  5→2 (hide sooner = less leak).
- `hotkeys.py` — `HotkeyManager`: pynput global grab on X11; on Wayland reports
  degraded status + per-DE setup guidance. Every hotkey also has a toolbar
  button (`ui_shell`) so the app is fully usable without global hotkeys.
- `platform_detector.py` — cheap env-only `current_display_server()/is_wayland()/is_x11()`.

### Honest protection model
- `protection.py` — pure-logic `assess()` → `INVISIBLE / AUTO-HIDE / VISIBLE`
  with warnings + recommendations and a static `capability_matrix()`.
- `main.py` surfaces it: UI protection badge, startup log, loud warnings, and a
  "you are CAPTURABLE" note when VISIBLE.
- `shield_manager.py` — `launch_command()` (shield ANY app via `--exec`) and
  `find_unprotected_capturers()` (scan /proc for unshielded browsers/Zoom/OBS).

### Production quality
- `config.py` — schema validation with actionable errors; fails fast.
- Multi-distro `setup.sh` (apt/dnf/pacman/zypper) installing both X11 + Wayland
  tool sets; idempotent; `--no-system` flag.
- Added `LICENSE` (MIT, referenced by README), CI runs on `claude/**` branches,
  fixed all ruff E/F/W lint, fixed a fragile `test_project_root_default`.
- New tests: `test_config.py`, `test_protection.py`, `test_hotkeys.py` +
  shield launch/capturer tests.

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
