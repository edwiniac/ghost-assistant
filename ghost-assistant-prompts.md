# Ghost Assistant — Claude Code Build Prompts

## Project Overview

**Ghost Assistant** is a stealth meeting companion for Linux Mint 22 (Cinnamon/X11) that captures system audio, transcribes it via API, takes on-demand screenshots, and surfaces AI-generated talking points in an unobtrusive side-window — all without touching the hardware microphone.

### System Profile

| Detail | Value |
|--------|-------|
| OS | Linux Mint 22 (Ubuntu 24.04 Noble base) |
| Desktop | Cinnamon / X11 |
| Kernel | 6.8.0-48-generic |
| Hardware | ASUS VivoBook X412FA (low-power, no dedicated GPU) |
| Audio Server | PulseAudio (default on Mint 22; PipeWire-compatible path included) |

### Architecture Diagram

```
┌─────────────────────────────────────────────────────────┐
│                    ORCHESTRATOR (main.py)                │
│          ties everything together, manages state         │
├──────────┬──────────┬──────────┬──────────┬──────────────┤
│  AUDIO   │  VISION  │    UI    │    AI    │   LOGGING    │
│ PIPELINE │ CAPTURE  │  SHELL   │  BRAIN   │   ENGINE     │
│          │          │          │          │              │
│ PulseAudio│ maim +  │ PyQt6    │ OpenAI   │ meeting_log  │
│ monitor  │ slop     │ stealth  │ Gemini   │ .json        │
│ sink →   │ hotkey   │ window   │ Claude   │              │
│ ffmpeg → │ trigger  │ always   │ (config  │ transcript + │
│ Whisper  │ → base64 │ on top   │  switch) │ AI responses │
│ API      │ → LLM    │ no focus │          │              │
└──────────┴──────────┴──────────┴──────────┴──────────────┘
```

### Directory Structure (Target)

```
ghost-assistant/
├── config.yaml              # API keys, model selection, audio settings
├── context/                 # Meeting context files (.txt, .md)
│   └── example_sop.md
├── logs/                    # Meeting logs
│   └── meeting_log.json
├── src/
│   ├── __init__.py
│   ├── main.py              # Orchestrator / entry point
│   ├── audio_pipeline.py    # Phase 1: Audio capture + transcription
│   ├── vision_capture.py    # Phase 2: Screenshot capture
│   ├── ui_shell.py          # Phase 3: Stealth PyQt6 window
│   ├── ai_brain.py          # Phase 4: Multi-LLM integration
│   └── logger.py            # Phase 5: Structured logging
├── tests/
│   ├── test_audio.py
│   ├── test_vision.py
│   ├── test_ui.py
│   ├── test_ai.py
│   └── test_logger.py
├── setup.sh                 # System dependency installer
├── requirements.txt         # Python dependencies
└── README.md
```

---

## How to Use These Prompts

Feed each phase to Claude Code **one at a time**. After each phase:

1. Run the test script included in that phase
2. Verify it works on your system
3. Only then move to the next phase

If a phase fails, paste the error back to Claude Code with the context: *"Phase N test failed with this error. Here is the current code for [file]. Fix it."*

---

## PHASE 1 — Audio Pipeline (The Listener)

### Prompt for Claude Code:

```
Role: Senior Linux System Developer specializing in audio pipelines.

Task: Build the audio capture and transcription module for a meeting assistant tool running on Linux Mint 22 (Cinnamon/X11, PulseAudio).

System context:
- Linux Mint 22, Cinnamon desktop, X11 session
- PulseAudio is the audio server (NOT PipeWire)
- Low-power laptop (ASUS VivoBook, no GPU) — all transcription must be API-based
- Python 3.12

Build the file: src/audio_pipeline.py

Requirements:

1. AUDIO CAPTURE:
   - Use `pactl` to discover the monitor source of the current default audio sink.
     Command: `pactl get-default-sink` → append `.monitor` to get the monitor source name.
   - Use `ffmpeg` (subprocess) to record from that monitor source to a WAV buffer.
   - ffmpeg command pattern:
     `ffmpeg -f pulse -i <monitor_source> -ac 1 -ar 16000 -f wav pipe:1`
   - Stream audio into a rolling in-memory buffer (using io.BytesIO or tempfile).
   - Buffer window: configurable, default 15 seconds.
   - The capture must run in a background thread, continuously filling the buffer.

2. TRANSCRIPTION:
   - Use the OpenAI Whisper API (`openai.audio.transcriptions.create`) with model "whisper-1".
   - Two modes, controlled by the caller:
     a) CONTINUOUS: Every N seconds (default 15), flush the buffer and send to Whisper API.
        Append the returned text to a running transcript string.
     b) FORCE-FLUSH: A method `force_flush()` that immediately sends the current buffer
        to the Whisper API and returns the transcript, regardless of the timer.
   - Handle empty/silent audio gracefully — if Whisper returns empty/whitespace, skip it.

3. CLASS DESIGN:
   - Class: `AudioPipeline`
   - Constructor takes: `api_key: str`, `buffer_seconds: int = 15`, `on_transcript: Callable[[str], None] = None`
   - Methods:
     - `start()` → begins capture + continuous transcription loop
     - `stop()` → stops capture, cleans up ffmpeg subprocess
     - `force_flush() -> str` → immediate transcription of current buffer
     - `get_full_transcript() -> str` → returns all accumulated transcript text
   - The `on_transcript` callback fires every time new text arrives (for UI updates).
   - Thread-safe: use threading.Lock for buffer access.

4. ERROR HANDLING:
   - If `pactl` can't find a sink, raise a clear error: "No default audio sink found. Is audio playing?"
   - If ffmpeg process dies, attempt one restart before raising.
   - If Whisper API call fails, log the error but don't crash the pipeline. Retry once.
   - Wrap API calls in try/except with timeout (30 seconds).

5. ALSO CREATE:
   - tests/test_audio.py:
     - Test that pactl sink discovery works (run `pactl get-default-sink` and verify non-empty).
     - Test that AudioPipeline can start and stop without error (5-second run).
     - Test force_flush returns a string (even if empty — no crash).
     - Use unittest, runnable with: `python -m pytest tests/test_audio.py -v`
   - requirements.txt (append to existing if present): openai>=1.0.0

Do NOT use PipeWire-specific APIs. Do NOT use local Whisper models.
Do NOT build the UI or any other module — only audio_pipeline.py and its test.
Create src/__init__.py if it doesn't exist.
```

### Verification Checklist:

- [ ] `pactl get-default-sink` returns a valid sink name
- [ ] `tests/test_audio.py` passes
- [ ] Play a YouTube video → start pipeline → stop after 15s → `get_full_transcript()` has text

---

## PHASE 2 — Vision Capture (The Eyes)

### Prompt for Claude Code:

```
Role: Senior Linux System Developer.

Task: Build the screenshot capture module for a meeting assistant on Linux Mint 22 (Cinnamon/X11).

System context:
- Linux Mint 22, Cinnamon desktop, X11 session (NOT Wayland)
- This module will be triggered by a global hotkey (handled in a later phase)
- Screenshots will be passed to an LLM as base64-encoded images

Build the file: src/vision_capture.py

Requirements:

1. SCREENSHOT TOOLS — X11 COMPATIBLE:
   - Use `maim` for screenshot capture (NOT `grim` — that's Wayland-only).
   - Two capture modes:
     a) FULL SCREEN: `maim --format=png /tmp/ghost_screenshot.png`
     b) REGION SELECT: `maim --select --format=png /tmp/ghost_screenshot.png`
        (Uses `slop` under the hood for the selection rectangle — maim bundles this.)
   - Fallback: if `maim` is not installed, fall back to `import` (ImageMagick) or `scrot`.

2. IMAGE PROCESSING:
   - After capture, read the PNG file.
   - Resize if larger than 1920x1080 (maintain aspect ratio) using Pillow.
     This keeps API costs down and speeds up LLM processing.
   - Convert to base64 string for LLM consumption.
   - Also keep the raw file path available for logging.

3. CLASS DESIGN:
   - Class: `VisionCapture`
   - Constructor takes: `save_dir: str = "/tmp/ghost_screenshots"`, `max_dimension: int = 1920`
   - Methods:
     - `capture_fullscreen() -> CaptureResult`
     - `capture_region() -> CaptureResult`
     - `get_latest_base64() -> Optional[str]`
     - `get_latest_path() -> Optional[str]`
   - `CaptureResult` is a dataclass: `success: bool, filepath: str, base64_data: str, timestamp: str`
   - Create the save_dir if it doesn't exist.

4. ERROR HANDLING:
   - If `maim` is not found, check for `scrot`, then `import`. Use the first available.
   - If region selection is cancelled by the user (ESC), return CaptureResult(success=False) — don't crash.
   - If the screenshot file is empty or missing after capture, return failure.

5. ALSO CREATE:
   - tests/test_vision.py:
     - Test that at least one screenshot tool is available on the system.
     - Test full-screen capture produces a valid PNG file with non-zero size.
     - Test base64 output is a valid base64 string.
     - Test resize logic with a synthetic test image (create a 3000x2000 image with Pillow, verify resize).
     - Use pytest. Runnable with: `python -m pytest tests/test_vision.py -v`
   - Append to requirements.txt: Pillow>=10.0.0

Do NOT implement global hotkey registration — that comes in Phase 5.
Do NOT build UI or any other module.
```

### Verification Checklist:

- [ ] `which maim` returns a path (or fallback tool is available)
- [ ] `tests/test_vision.py` passes
- [ ] Running `capture_fullscreen()` in a Python shell produces a valid PNG

---

## PHASE 3 — Stealth UI Shell (The Output)

### Prompt for Claude Code:

```
Role: Senior Python/Qt Developer.

Task: Build the stealth overlay UI for a meeting assistant on Linux Mint 22 (Cinnamon/X11).

System context:
- Linux Mint 22, Cinnamon desktop, X11 session
- The window must be unobtrusive — it should NOT appear in the taskbar, NOT appear in Alt-Tab,
  and NOT steal focus from other applications.
- Low-power laptop — keep rendering lightweight.

Build the file: src/ui_shell.py

Requirements:

1. WINDOW PROPERTIES (PyQt6):
   - Window flags combination:
     `Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool`
   - `Qt.WindowType.Tool` is the critical flag — it keeps the window off the taskbar and Alt-Tab list.
   - Set `self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)` so it never steals focus.
   - Set `self.setFocusPolicy(Qt.FocusPolicy.NoFocus)`.
   - Opacity: `self.setWindowOpacity(0.92)` — slightly transparent.
   - Default position: right edge of screen, vertically centered.
   - Default size: 380px wide, 500px tall.
   - Make the window draggable by clicking and dragging anywhere on it (override mousePressEvent/mouseMoveEvent).

2. LAYOUT:
   - Top bar: A thin header with the text "Ghost" (small, muted font) and a "Clear" button.
   - Main area: A QTextEdit (read-only) that displays the AI response with simple formatting.
     Support basic markdown rendering (bold, bullets, line breaks).
   - Bottom bar: A small status label showing "Listening..." / "Processing..." / "Ready".
   - Color scheme: Dark theme — background #1a1a2e, text #e0e0e0, accent #0f3460.
     Use Qt stylesheets, not system theme.

3. PUBLIC API (methods the orchestrator will call):
   - `update_response(text: str)` → sets the main text area content.
     Must be thread-safe — use `QMetaObject.invokeMethod` or signals/slots since
     this will be called from non-Qt threads.
   - `set_status(status: str)` → updates the bottom status label.
   - `toggle_visibility()` → show/hide the window.
   - `clear_display()` → clears the text area.

4. SIGNALS:
   - Define a custom signal `clear_requested = pyqtSignal()` that fires when the Clear button is pressed.
   - Define `visibility_toggled = pyqtSignal(bool)` that fires on show/hide.

5. THREAD SAFETY:
   - ALL public methods that modify the UI must be safe to call from any thread.
   - Use a pattern like:
     ```python
     class GhostWindow(QMainWindow):
         _update_signal = pyqtSignal(str)

         def __init__(self):
             self._update_signal.connect(self._do_update)

         def update_response(self, text: str):
             self._update_signal.emit(text)  # safe from any thread

         @pyqtSlot(str)
         def _do_update(self, text: str):
             self.text_area.setHtml(self._markdown_to_html(text))
     ```

6. MARKDOWN TO HTML:
   - Simple converter (no external deps needed):
     - `**bold**` → `<b>bold</b>`
     - `* item` or `- item` → `<li>item</li>` wrapped in `<ul>`
     - Newlines → `<br>`
   - Keep it simple — don't pull in a full markdown parser.

7. ALSO CREATE:
   - tests/test_ui.py:
     - Test that GhostWindow can be instantiated without error.
     - Test that update_response, set_status, clear_display don't crash.
     - Test that toggle_visibility changes window visibility.
     - Use QApplication in test setup. Use pytest-qt if available, otherwise basic pytest with
       `app = QApplication(sys.argv)` in a fixture.
     - Runnable with: `python -m pytest tests/test_ui.py -v`
   - Append to requirements.txt: PyQt6>=6.5.0

Do NOT implement global hotkey registration in this file.
Do NOT integrate with audio, vision, or AI modules — only the UI shell.
```

### Verification Checklist:

- [ ] `tests/test_ui.py` passes
- [ ] Running `ui_shell.py` standalone shows a dark floating window
- [ ] Window does NOT appear in taskbar or Alt-Tab
- [ ] Window is draggable and doesn't steal focus

---

## PHASE 4 — AI Brain (Multi-LLM Integration)

### Prompt for Claude Code:

```
Role: Senior Python Developer specializing in LLM API integration.

Task: Build a flexible, multi-provider AI integration layer for a meeting assistant.

System context:
- Must support three LLM providers: OpenAI (GPT-4o), Google Gemini (2.5 Flash), Anthropic Claude (Sonnet).
- Provider selection is config-driven (loaded from config.yaml).
- The module must handle both text-only and text+image (vision) requests.

Build the file: src/ai_brain.py

Requirements:

1. PROVIDER ABSTRACTION:
   - Abstract base class: `LLMProvider`
     - `async def generate(self, messages: list[dict], image_b64: Optional[str] = None) -> str`
   - Three concrete implementations:
     a) `OpenAIProvider` — uses `openai` library. Model: configurable, default "gpt-4o".
        For vision: pass image as a content block with type "image_url" using base64 data URI.
     b) `GeminiProvider` — uses `google-generativeai` library. Model: configurable, default "gemini-2.5-flash".
        For vision: pass image as `PIL.Image` or inline_data with mime_type.
     c) `ClaudeProvider` — uses `anthropic` library. Model: configurable, default "claude-sonnet-4-20250514".
        For vision: pass image as a content block with type "image" and base64 source.

2. AI BRAIN CLASS:
   - Class: `AIBrain`
   - Constructor takes: `config: dict` (loaded from config.yaml by the caller)
   - The config dict structure:
     ```yaml
     ai:
       provider: "openai"  # or "gemini" or "claude"
       openai:
         api_key: "sk-..."
         model: "gpt-4o"
       gemini:
         api_key: "AIza..."
         model: "gemini-2.5-flash"
       claude:
         api_key: "sk-ant-..."
         model: "claude-sonnet-4-20250514"
     ```
   - Methods:
     - `async def get_suggestions(self, transcript: str, image_b64: Optional[str] = None, context: str = "") -> str`
       Builds the full prompt, calls the active provider, returns the response text.
     - `def load_context(self, filepath: str) -> str`
       Reads a .txt or .md file and returns its contents as a string. Max 4000 chars (truncate with warning).
     - `def switch_provider(self, provider_name: str)` → hot-swap the active provider at runtime.

3. SYSTEM PROMPT:
   ```
   You are a silent meeting assistant. You are helping the user during a live meeting.
   Based on the transcript of what has been said and any screenshot provided, generate:
   - 3-5 concise, actionable talking points the user can say next
   - Any key facts, numbers, or names mentioned that the user should remember
   - If a question was asked that the user might need to answer, flag it clearly

   Be extremely brief. Use bullet points. No fluff. The user is reading this mid-meeting.

   If meeting context/SOPs are provided below, reference them when relevant.
   ```

4. PROMPT CONSTRUCTION:
   - Build the messages list:
     - System message: the system prompt above + context file contents (if any).
     - User message: "TRANSCRIPT:\n{transcript}" + image (if provided).
   - Token management: if transcript exceeds 3000 words, use only the last 3000 words
     (most recent context is most relevant).

5. ERROR HANDLING:
   - If the API call fails, retry once after 2 seconds.
   - If retry fails, return a string: "[AI Error: {provider} API call failed. Check your API key and network.]"
   - Never crash. Always return a string.
   - Timeout: 30 seconds per API call.

6. ALSO CREATE:
   - tests/test_ai.py:
     - Test provider instantiation for all three providers (mock the actual API calls).
     - Test prompt construction — verify transcript truncation at 3000 words.
     - Test context loading from a temp file.
     - Test switch_provider changes the active provider.
     - Test error handling returns the error string (mock a failed API call).
     - Use pytest + unittest.mock. Runnable with: `python -m pytest tests/test_ai.py -v`
   - config.yaml (template with placeholder keys):
     ```yaml
     ai:
       provider: "openai"
       openai:
         api_key: "YOUR_OPENAI_KEY"
         model: "gpt-4o"
       gemini:
         api_key: "YOUR_GEMINI_KEY"
         model: "gemini-2.5-flash"
       claude:
         api_key: "YOUR_CLAUDE_KEY"
         model: "claude-sonnet-4-20250514"
     audio:
       buffer_seconds: 15
     ui:
       opacity: 0.92
       width: 380
       height: 500
       position: "right"
     ```
   - Append to requirements.txt: google-generativeai>=0.5.0, anthropic>=0.30.0, pyyaml>=6.0

Do NOT integrate with audio, vision, or UI modules. Only build ai_brain.py and its test.
```

### Verification Checklist:

- [ ] `tests/test_ai.py` passes (all mocked, no real API calls)
- [ ] With a real API key in config.yaml, calling `get_suggestions("Hello, let's discuss the Q3 results")` returns a response
- [ ] `switch_provider()` works without error
- [ ] Context loading from a .txt file works

---

## PHASE 5 — Orchestrator, Hotkeys, and Logging (The Glue)

### Prompt for Claude Code:

```
Role: Senior Python Application Architect.

Task: Build the orchestrator that ties together all modules of the Ghost Assistant,
plus the global hotkey system and structured logging.

System context:
- Linux Mint 22, Cinnamon desktop, X11 session
- All four modules exist and are tested:
  - src/audio_pipeline.py (AudioPipeline class)
  - src/vision_capture.py (VisionCapture class)
  - src/ui_shell.py (GhostWindow class)
  - src/ai_brain.py (AIBrain class)
- The orchestrator must manage the lifecycle and data flow between these modules.

Build the files: src/main.py, src/logger.py, setup.sh

Requirements:

1. LOGGER (src/logger.py):
   - Class: `MeetingLogger`
   - Logs to `logs/meeting_log.json` (create dir if missing).
   - JSON structure per entry:
     ```json
     {
       "timestamp": "2025-01-15T14:30:00",
       "type": "transcript" | "ai_response" | "screenshot" | "system",
       "content": "...",
       "metadata": { "provider": "openai", "model": "gpt-4o" }
     }
     ```
   - The log file is a JSON array. On start, load existing entries (if file exists).
     Append new entries and write back. Use file locking (fcntl.flock) to prevent corruption.
   - Methods:
     - `log_transcript(text: str)`
     - `log_ai_response(text: str, provider: str, model: str)`
     - `log_screenshot(filepath: str)`
     - `log_system(message: str)`
     - `get_session_log() -> list[dict]`
   - Auto-create a new session marker when the orchestrator starts.

2. ORCHESTRATOR (src/main.py):
   - Load config from `config.yaml` (use PyYAML).
   - Initialize all modules: AudioPipeline, VisionCapture, GhostWindow, AIBrain, MeetingLogger.
   - DATA FLOW:
     a) AudioPipeline's `on_transcript` callback →
        Sends new transcript text to AIBrain.get_suggestions() →
        Result is passed to GhostWindow.update_response() →
        Both transcript and AI response are logged.
     b) Screenshot capture →
        Image base64 + current transcript sent to AIBrain.get_suggestions() →
        Result displayed in GhostWindow →
        Screenshot path and AI response are logged.
   - Run the Qt event loop (QApplication) on the main thread.
   - Run AudioPipeline in a background thread.
   - Run AI calls in a thread pool (concurrent.futures.ThreadPoolExecutor) to avoid blocking.

3. GLOBAL HOTKEYS (X11):
   - Use the `pynput` library for global hotkey detection (works on X11).
   - Register these hotkeys:
     - `Ctrl+Shift+S` → Trigger region screenshot → send to AI with transcript
     - `Ctrl+Shift+F` → Force-flush audio buffer → immediate transcription
     - `Ctrl+Shift+H` → Toggle GhostWindow visibility
     - `Ctrl+Shift+Q` → Quit the application gracefully
   - Hotkey listener runs in its own daemon thread.
   - Each hotkey action must be safe to call from outside the Qt thread.

4. GRACEFUL SHUTDOWN:
   - On Ctrl+Shift+Q or SIGINT/SIGTERM:
     - Stop AudioPipeline (kills ffmpeg subprocess).
     - Save final log.
     - Close GhostWindow.
     - Exit cleanly with code 0.
   - Register signal handlers for SIGINT and SIGTERM.

5. SETUP SCRIPT (setup.sh):
   ```bash
   #!/bin/bash
   # Ghost Assistant — System Dependency Installer
   # For: Linux Mint 22 (Cinnamon/X11, PulseAudio)

   set -e

   echo "=== Ghost Assistant Setup ==="

   # System packages
   sudo apt update
   sudo apt install -y \
       maim \
       slop \
       ffmpeg \
       pulseaudio-utils \
       python3-pip \
       python3-venv \
       python3-pyqt6 \
       xdotool

   # Python virtual environment
   python3 -m venv .venv
   source .venv/bin/activate

   # Python packages
   pip install -r requirements.txt

   # Create directories
   mkdir -p logs context

   # Create default context file
   if [ ! -f context/meeting_context.md ]; then
       echo "# Meeting Context" > context/meeting_context.md
       echo "Add your SOPs, project details, or notes here." >> context/meeting_context.md
   fi

   echo ""
   echo "=== Setup Complete ==="
   echo "1. Edit config.yaml with your API keys"
   echo "2. Activate venv: source .venv/bin/activate"
   echo "3. Run: python -m src.main"
   ```

6. README.md:
   - Brief project description.
   - Prerequisites section.
   - Installation steps (run setup.sh, edit config.yaml).
   - Usage section with hotkey reference table.
   - Troubleshooting: "No audio captured" → check `pactl get-default-sink`.

7. ALSO CREATE:
   - tests/test_logger.py:
     - Test log file creation.
     - Test each log method writes correct JSON structure.
     - Test session log retrieval.
     - Use temp directories for test log files.
     - Runnable with: `python -m pytest tests/test_logger.py -v`
   - Append to requirements.txt: pynput>=1.7.6

8. FINAL SANITY:
   - Ensure all imports across all modules resolve correctly.
   - Ensure requirements.txt has ALL dependencies:
     openai>=1.0.0, Pillow>=10.0.0, PyQt6>=6.5.0,
     google-generativeai>=0.5.0, anthropic>=0.30.0,
     pyyaml>=6.0, pynput>=1.7.6
   - Ensure config.yaml has all sections.

Do NOT modify the four existing modules (audio_pipeline, vision_capture, ui_shell, ai_brain)
unless there is a clear integration bug. If you find one, explain what you'd change and why.
```

### Verification Checklist:

- [ ] `setup.sh` runs without error
- [ ] `tests/test_logger.py` passes
- [ ] `python -m src.main` launches the window and starts listening
- [ ] `Ctrl+Shift+H` toggles the window
- [ ] `Ctrl+Shift+S` triggers a screenshot region selection
- [ ] `Ctrl+Shift+Q` shuts down cleanly
- [ ] `logs/meeting_log.json` contains entries after a session

---

## Post-Build Enhancement Prompts

Once all 5 phases are working, here are follow-up prompts for Claude Code:

### Enhancement A — Streaming AI Responses

```
Modify src/ai_brain.py to support streaming responses for OpenAI and Claude providers.
When streaming is enabled in config.yaml (ai.streaming: true), the generate() method should
yield chunks via a callback instead of returning a complete string. The UI should update
progressively as chunks arrive. Gemini can remain non-streaming for now.
```

### Enhancement B — PipeWire Compatibility

```
Add a PipeWire detection path to src/audio_pipeline.py. On init, check if PipeWire is running
(`pactl info | grep "Server Name"` will show "PulseAudio (on PipeWire)" if PipeWire is active).
If PipeWire is detected, use `pw-record` instead of ffmpeg for potentially better latency.
Keep the PulseAudio/ffmpeg path as the default fallback.
```

### Enhancement C — Tray Icon

```
Add a system tray icon to src/ui_shell.py using QSystemTrayIcon. The tray menu should have:
- Show/Hide Ghost Window
- Pause/Resume Listening
- Current Provider: [OpenAI ▸ Gemini ▸ Claude] (radio selection)
- Quit
This lets the user control the app without hotkeys.
```

---

## Troubleshooting Reference

| Problem | Diagnosis | Fix |
|---------|-----------|-----|
| No audio captured | `pactl get-default-sink` returns nothing | Play audio first, then retry |
| maim not found | Missing package | `sudo apt install maim` |
| PyQt6 import error | System vs venv conflict | Use `python3-pyqt6` system package OR pip in venv (not both) |
| Hotkeys don't work | pynput needs X11 access | Ensure running under X11, not Wayland |
| API timeout | Network or rate limit | Check internet; check API key validity |
| Window appears in Alt-Tab | Window flags wrong | Verify `Qt.WindowType.Tool` is set |
| ffmpeg permission denied | PulseAudio access | User must be in `audio` group: `sudo usermod -aG audio $USER` |

---

## Key Design Decisions & Rationale

**Why PulseAudio monitor source instead of PipeWire?**
Linux Mint 22 ships PulseAudio by default. While Ubuntu 24.04 (the base) has PipeWire, Mint's Cinnamon desktop overrides this. Using `pactl` and `ffmpeg -f pulse` works on both PulseAudio and PipeWire-with-PulseAudio-compat, making it the most portable choice.

**Why `maim`/`slop` instead of `grim`/`slurp`?**
`grim` and `slurp` are Wayland-only tools. Since Cinnamon runs on X11, they won't work. `maim` is the X11 equivalent and includes `slop` for interactive region selection.

**Why `pynput` for hotkeys?**
It's the most portable Python library for global hotkey detection on X11. Alternatives like `keyboard` require root privileges. `pynput` works in userspace.

**Why not local Whisper?**
The ASUS VivoBook X412FA has an Intel i5/i3 with integrated graphics. Running even `whisper-base` locally would introduce noticeable latency (5-10s per 15s chunk on CPU). The API returns in ~1-2s.

**Why PyQt6 over tkinter or GTK?**
PyQt6's `Qt.WindowType.Tool` flag is the most reliable way to create a window that stays off the taskbar and Alt-Tab list on X11. tkinter doesn't have a clean equivalent. GTK could work but requires more boilerplate for the same result.
