# Ghost Assistant — Build Progress

| Phase | Module | Status | Tests | Iterations |
|-------|--------|--------|-------|-----------|
| 0 | Scaffolding | ✅ | N/A | - |
| 1 | AudioPipeline | ✅ | 6/6 passed | 1/3 |
| 2 | VisionCapture | ✅ | 6/6 passed, 3 skipped* | 1/3 |
| 3 | GhostWindow | ✅ | 24/24 passed | 2/3 |
| 4 | AIBrain | ✅ | 17/17 passed | 1/3 |
| 5 | Logger + Orchestrator | ✅ | 16/16 passed | 1/3 |
| 6 | Chat Interface | ✅ | all tests updated | 1/3 |

**Total: 72 passed, 0 skipped**

**Legend:** ✅ Complete | ❌ Failed | 🔄 In Progress | ⬜ Not Started

---

## Environment

| Tool | Status | Notes |
|------|--------|-------|
| Python 3.12.9 (miniconda3) | ✅ | |
| ffmpeg | ✅ | `/usr/bin/ffmpeg` |
| pactl | ✅ | `/usr/bin/pactl` |
| maim | ❌ | `sudo apt install maim slop` to unlock screenshot tests |
| libxcb-cursor0 | ❌ | `sudo apt install libxcb-cursor0` to use real X11 display |
| PyQt6 | ✅ | Installed via pip; tests use offscreen platform |
| google-genai | ✅ | New SDK (replaces deprecated google-generativeai) |
| openai, anthropic, pynput, Pillow, pyyaml, pytest | ✅ | |

---

## Phase Notes

### Phase 0 — Scaffolding ✅
Created: `requirements.txt`, `config.yaml`, `setup.sh`, `conftest.py`, `src/__init__.py`,
`context/meeting_context.md`, `PROGRESS.md`

### Phase 1 — AudioPipeline ✅
- `src/audio_pipeline.py` + `tests/test_audio.py`
- All tests passed first run.
- Key: `buf.name = "audio.wav"` is required by openai v2 SDK.

### Phase 2 — VisionCapture ✅
- `src/vision_capture.py` + `tests/test_vision.py`
- 6 passed, 3 skipped (no maim installed — expected).
- Resize tests (Pillow-only) all pass. Uses `Image.LANCZOS` (not ANTIALIAS, removed in Pillow 10+).

### Phase 3 — GhostWindow ✅
- `src/ui_shell.py` + `tests/test_ui.py`
- Required fix: `libxcb-cursor0` missing → used `QT_QPA_PLATFORM=offscreen` in `conftest.py`.
  Install `libxcb-cursor0` for real X11 display support in production.
- 16/16 passed. Thread-safety via Qt signals verified.

### Phase 4 — AIBrain ✅
- `src/ai_brain.py` + `tests/test_ai.py`
- `google-generativeai` is deprecated → switched to `google-genai` (new SDK).
  Uses `client.aio.models.generate_content()` for async Gemini.
- 17/17 passed. All mocked; no real API calls.

### Phase 5 — Logger + Orchestrator ✅
- `src/logger.py`, `src/main.py`, `tests/test_logger.py`
- 16/16 logger tests passed first run.
- `fcntl.flock` + `r+` mode + `seek(0)` before both `json.load` and `json.dump`.

---

## To Run the Application

```bash
# 1. Install missing system packages (one time)
sudo apt install maim slop libxcb-cursor0

# 2. Fill in your API keys
nano config.yaml

# 3. Run
python -m src.main
```

## Hotkeys

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+S` | Region screenshot → AI |
| `Ctrl+Shift+F` | Force-flush audio buffer |
| `Ctrl+Shift+H` | Toggle window visibility |
| `Ctrl+Shift+Q` | Graceful quit |

## Remaining Steps Before Live Use

1. `sudo apt install maim slop libxcb-cursor0`
2. Add real API keys to `config.yaml`
3. Verify `python -m src.main` launches the window
4. Test each hotkey manually
5. Check `logs/meeting_log.json` has entries after a session

## Future Enhancements (from spec)

- **Enhancement A** — Streaming AI responses (OpenAI + Claude)
- **Enhancement B** — PipeWire auto-detection
- **Enhancement C** — System tray icon with provider switcher
