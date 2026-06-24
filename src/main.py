"""
Ghost Assistant — Orchestrator
Manages Qt event loop, audio background thread, global hotkeys,
AI thread pool, chat interface, and graceful shutdown.
"""

import argparse
import asyncio
import logging
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml
from PyQt6.QtWidgets import QApplication

from src.ai_brain import AIBrain
from src.audio_pipeline import DEFAULT_MACOS_AUDIO_DEVICE, AudioPipeline
from src.logger import MeetingLogger
from src.platform_detector import get_platform_info, is_macos
from src.shield_manager import ShieldManager
from src.ui_shell import GhostWindow
from src.vision_capture import VisionCapture

# NOTE: ``pynput`` is imported lazily inside main() — importing it connects to
# the X server at import time, which would crash ``--help`` and any headless
# invocation. Deferring it keeps the module importable everywhere.

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


_VALID_PROVIDERS = ("openai", "gemini", "claude")
_PLACEHOLDER_KEYS = {"", "YOUR_KEY", "YOUR_CLAUDE_KEY", "YOUR_GEMINI_KEY", "sk-..."}

# In-memory config used by --demo so the app runs with no config.yaml/keys.
_DEMO_CONFIG: dict[str, Any] = {
    "ai": {"provider": "demo", "demo": {"model": "ghost-demo"}},
    "audio": {"backend": "auto", "buffer_seconds": 7},
    "ui": {"opacity": 0.93, "width": 420, "height": 620, "position": "right"},
    "shield": {"launch_browser": "none"},
}


class ConfigError(ValueError):
    """Raised when config.yaml is missing required keys or has invalid values."""


def _load_config(path: str = "config.yaml") -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(
            f"config.yaml not found at '{config_path.resolve()}'. "
            "Copy config.yaml.example to config.yaml and fill in your API keys."
        )
    with open(config_path) as f:
        config = yaml.safe_load(f)
    if not isinstance(config, dict):
        raise ConfigError("config.yaml must contain a YAML mapping at the top level.")
    _validate_config(config)
    return config


def _validate_config(config: dict[str, Any]) -> None:
    """Validate required structure and that the active provider has an API key.

    Fails fast with an actionable message rather than crashing later with an
    opaque KeyError deep inside a worker thread.
    """
    ai = config.get("ai")
    if not isinstance(ai, dict):
        raise ConfigError("config.yaml is missing the 'ai:' section.")

    provider = ai.get("provider")
    if provider not in _VALID_PROVIDERS:
        raise ConfigError(
            f"ai.provider is '{provider}'. Must be one of: {', '.join(_VALID_PROVIDERS)}."
        )

    provider_cfg = ai.get(provider)
    if not isinstance(provider_cfg, dict):
        raise ConfigError(f"config.yaml is missing the 'ai.{provider}:' section.")

    api_key = str(provider_cfg.get("api_key", "")).strip()
    if api_key in _PLACEHOLDER_KEYS:
        raise ConfigError(
            f"ai.{provider}.api_key is empty or still a placeholder. "
            "Add your real API key to config.yaml."
        )

    # OpenAI Whisper is always used for transcription regardless of chat provider.
    openai_cfg = ai.get("openai")
    if (
        not isinstance(openai_cfg, dict)
        or not str(openai_cfg.get("api_key", "")).strip()
        or str(openai_cfg.get("api_key", "")).strip() in _PLACEHOLDER_KEYS
    ):
        raise ConfigError(
            "ai.openai.api_key is required for audio transcription (Whisper), "
            "even when the chat provider is gemini or claude. Add it to config.yaml."
        )

    audio = config.get("audio")
    if not isinstance(audio, dict) or "buffer_seconds" not in audio:
        raise ConfigError("config.yaml is missing 'audio.buffer_seconds'.")


def _parse_args() -> argparse.Namespace:
    """Parse CLI arguments (--browser overrides config.yaml)."""
    parser = argparse.ArgumentParser(
        description="Ghost Assistant — Stealth meeting companion",
    )
    parser.add_argument(
        "--browser",
        default=None,
        choices=["chromium", "google-chrome", "firefox", "brave", "none"],
        help=(
            "Launch a browser with the ghost_shield.so LD_PRELOAD shield. "
            "'none' disables browser launch. "
            "Overrides shield.launch_browser in config.yaml."
        ),
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help=(
            "Showcase mode: run the overlay with a scripted meeting and canned "
            "AI output. Requires no API keys, no config.yaml, and no audio "
            "capture — useful for demos and screenshots."
        ),
    )
    return parser.parse_args()


def _run_ai(coro) -> str:
    """Run an async coroutine synchronously inside a worker thread."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def main() -> None:
    # ------------------------------------------------------------------
    # 0. CLI arguments
    # ------------------------------------------------------------------
    args = _parse_args()

    # ------------------------------------------------------------------
    # 1. Config
    # ------------------------------------------------------------------
    if args.demo:
        logger.info("Running in DEMO mode — no API keys or audio capture used.")
        config = _DEMO_CONFIG
    else:
        config = _load_config()
    ai_cfg = config["ai"]

    # ------------------------------------------------------------------
    # 2. Qt app — must precede any QWidget creation
    # ------------------------------------------------------------------
    app = QApplication(sys.argv)

    # ------------------------------------------------------------------
    # 3. Shield Manager — screen-capture defense
    # ------------------------------------------------------------------
    shield = ShieldManager()
    shield_available = shield.ensure_built()
    if shield_available:
        logger.info("🛡️  ghost_shield.so ready at %s", shield.so_path)
    else:
        logger.warning(
            "🛡️  ghost_shield.so not available — LD_PRELOAD shield disabled.\n"
            "    Install build deps: sudo apt install gcc libx11-dev libxext-dev libxcomposite-dev"
        )

    # ------------------------------------------------------------------
    # 4. Platform detection — system environment info
    # ------------------------------------------------------------------
    platform = get_platform_info()
    logger.info(
        "Ghost Assistant starting on %s (%s), %s, audio=%s",
        platform.os_name,
        platform.kernel,
        platform.arch,
        platform.audio_backend.value,
    )
    logger.info(
        "Display: %s | GPU: %s/%s",
        platform.display_server.value,
        platform.gpu_vendor,
        platform.gpu_model,
    )
    if platform.available_screenshot_tools:
        logger.info("Screenshot tools: %s", ", ".join(platform.available_screenshot_tools))
    if platform.missing_screenshot_tools:
        logger.debug("Missing screenshot tools: %s", ", ".join(platform.missing_screenshot_tools))

    # ------------------------------------------------------------------
    # 5. Module initialisation
    # ------------------------------------------------------------------
    meeting_logger = MeetingLogger()
    ghost = GhostWindow(shield_manager=shield if shield_available else None)
    vision = VisionCapture()
    if args.demo:
        from src.demo import DemoAIBrain

        ai_brain: Any = DemoAIBrain()
    else:
        ai_brain = AIBrain(config)
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ai-worker")

    # Conversation history for the chat interface. Mutated from AI worker
    # threads and read from the Qt thread, so all access goes through this lock.
    conversation_history: list[dict] = []
    history_lock = threading.Lock()

    # Context from context/meeting_context.md (loaded once at startup)
    _meeting_context = ""
    _context_file = Path("context/meeting_context.md")
    if _context_file.exists():
        try:
            _meeting_context = ai_brain.load_context(str(_context_file))
            logger.info(f"Meeting context loaded: {len(_meeting_context)} chars")
        except Exception as e:
            logger.warning(f"Could not load meeting context: {e}")

    def _active_provider() -> str:
        return ai_cfg["provider"]

    def _active_model() -> str:
        p = _active_provider()
        return ai_cfg[p].get("model", "unknown")

    def _history_snapshot() -> list[dict]:
        with history_lock:
            return list(conversation_history)

    def _history_append(*entries: dict) -> None:
        with history_lock:
            conversation_history.extend(entries)

    # ------------------------------------------------------------------
    # 5. AI dispatch helpers
    # ------------------------------------------------------------------

    def _submit(fn) -> None:
        """Submit a callable to the thread pool, logging any exception."""

        def _safe():
            try:
                fn()
            except Exception as e:
                logger.error(f"AI worker error: {e}", exc_info=True)
                ghost.set_status("Error — check logs.")

        executor.submit(_safe)

    def _dispatch_chat(user_message: str, image_b64=None) -> None:
        """Handle a user-typed chat message — check for special commands first."""
        # Summarize shortcut
        if user_message.strip().lower() in ("summarize", "summary", "/summarize"):
            ghost.append_user_message(user_message)
            ghost.set_status("Summarizing…")
            transcript = audio.get_full_transcript()

            def _sum_task():
                result = _run_ai(ai_brain.summarize(transcript, context=_meeting_context))
                meeting_logger.log_ai_response(result, _active_provider(), _active_model())
                ghost.append_ai_message(result, label="SUMMARY")
                ghost.set_status("Listening…")

            _submit(_sum_task)
            return

        ghost.append_user_message(user_message)
        ghost.set_status("Thinking…")
        transcript = audio.get_full_transcript()

        def _task():
            result = _run_ai(
                ai_brain.chat(
                    user_message=user_message,
                    transcript=transcript,
                    history=_history_snapshot(),
                    image_b64=image_b64,
                    context=_meeting_context,
                )
            )
            _history_append(
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": result},
            )
            meeting_logger.log_ai_response(result, _active_provider(), _active_model())
            ghost.append_ai_message(result)
            ghost.set_status("Listening…")

        _submit(_task)

    def _dispatch_suggestions(
        transcript: str,
        image_b64=None,
        label: str = "GHOST",
        latest_chunk: str = "",
    ) -> None:
        """Generate automatic co-pilot suggestions (no user message)."""
        ghost.set_status("Thinking…")

        def _task():
            result = _run_ai(
                ai_brain.get_suggestions(
                    transcript,
                    image_b64,
                    context=_meeting_context,
                    latest_chunk=latest_chunk,
                )
            )
            # Suppress empty / filler responses ("-" is the no-op signal)
            if not result or result.strip() == "-":
                ghost.set_status("Listening…")
                return
            _history_append({"role": "assistant", "content": result})
            meeting_logger.log_ai_response(result, _active_provider(), _active_model())
            ghost.append_ai_message(result, label=label)
            ghost.set_status("Listening…")

        _submit(_task)

    # ------------------------------------------------------------------
    # 6. Audio transcript callbacks
    # ------------------------------------------------------------------

    def on_transcribing() -> None:
        """Fired from AudioPipeline thread before each Whisper API call."""
        ghost.set_status("Transcribing…")

    def on_transcript(text: str) -> None:
        """Called from AudioPipeline's background thread on each new chunk."""
        logger.info(f"Transcript chunk: {text[:80]}…")
        meeting_logger.log_transcript(text)

        full = audio.get_full_transcript()
        word_count = len(full.split())
        ghost.set_context_info(f"~{word_count} words")

        _dispatch_suggestions(full, latest_chunk=text)

    # ------------------------------------------------------------------
    # 7. Audio pipeline
    # ------------------------------------------------------------------
    if args.demo:
        from src.demo import DemoAudioPipeline

        audio: Any = DemoAudioPipeline(
            on_transcript=on_transcript,
            on_transcribing=on_transcribing,
        )
    else:
        audio = AudioPipeline(
            api_key=ai_cfg["openai"]["api_key"],
            buffer_seconds=config["audio"]["buffer_seconds"],
            backend=config["audio"].get("backend", "auto"),
            device_name=config["audio"].get("device_name", DEFAULT_MACOS_AUDIO_DEVICE),
            on_transcript=on_transcript,
            on_transcribing=on_transcribing,
        )

    # ------------------------------------------------------------------
    # 8. Chat input → AI
    # ------------------------------------------------------------------
    ghost.chat_submitted.connect(lambda msg: _dispatch_chat(msg))

    # ------------------------------------------------------------------
    # 9. Hotkey actions
    # ------------------------------------------------------------------

    def hotkey_screenshot() -> None:
        logger.info("Hotkey: screenshot")
        ghost.append_system_note("📷 Taking screenshot…")
        result = vision.capture_region()
        if result.success:
            meeting_logger.log_screenshot(result.filepath)
            ghost.append_system_note("📷 Screenshot captured — analysing…")
            _dispatch_suggestions(
                audio.get_full_transcript(),
                image_b64=result.base64_data,
                label="GHOST (screenshot)",
            )
        else:
            ghost.append_system_note("📷 Screenshot cancelled.")
            ghost.set_status("Listening…")

    def hotkey_force_flush() -> None:
        logger.info("Hotkey: force flush")
        ghost.append_system_note("⚡ Force-flushing audio…")
        text = audio.force_flush()
        if text:
            meeting_logger.log_transcript(text)
            full = audio.get_full_transcript()
            word_count = len(full.split())
            ghost.set_context_info(f"~{word_count} words")
            _dispatch_suggestions(full)
        else:
            ghost.append_system_note("⚡ No audio in buffer.")
            ghost.set_status("Listening…")

    def hotkey_toggle() -> None:
        ghost.toggle_visibility()

    def hotkey_panic() -> None:
        logger.info("Hotkey: panic hide")
        ghost.panic_hide()

    def hotkey_quit() -> None:
        _shutdown()

    # ------------------------------------------------------------------
    # 10. pynput global hotkeys
    # ------------------------------------------------------------------
    # Imported here (not at module top) because importing pynput connects to
    # the X server — deferring it keeps --help and headless imports working,
    # and a hotkey-backend failure degrades to "use the UI" instead of a crash.
    try:
        from pynput import keyboard

        hotkey_listener = keyboard.GlobalHotKeys(
            {
                "<ctrl>+<shift>+s": hotkey_screenshot,
                "<ctrl>+<shift>+f": hotkey_force_flush,
                "<ctrl>+<shift>+h": hotkey_toggle,
                "<ctrl>+<shift>+x": hotkey_panic,
                "<ctrl>+<shift>+q": hotkey_quit,
            }
        )
        hotkey_listener.daemon = True
        hotkey_listener.start()
        logger.info("Hotkeys registered: Ctrl+Shift+{S,F,H,X,Q}")
    except Exception as e:
        logger.warning(f"Could not register hotkeys: {e}. Use the UI instead.")
        if is_macos():
            logger.warning(
                "macOS: global hotkeys require permission. Grant Ghost (or your "
                "terminal) access under System Settings → Privacy & Security → "
                "Accessibility AND Input Monitoring, then restart."
            )

    # ------------------------------------------------------------------
    # 11. Launch shielded browser (if configured)
    # ------------------------------------------------------------------
    browser_choice = args.browser or config.get("shield", {}).get("launch_browser", "none")
    if browser_choice and browser_choice != "none":
        if shield_available:
            logger.info("Launching shielded browser: %s", browser_choice)
            shield.launch_browser(browser_choice)
        else:
            logger.warning(
                "Shielded browser requested but ghost_shield.so not available. "
                "Launching '%s' without shield.",
                browser_choice,
            )

    # ------------------------------------------------------------------
    # 12. Graceful shutdown
    # ------------------------------------------------------------------

    def _shutdown(*_args) -> None:
        logger.info("Shutting down Ghost Assistant…")
        try:
            audio.stop()
        except Exception:
            pass
        executor.shutdown(wait=False, cancel_futures=True)
        meeting_logger.log_system("Session ended")
        app.quit()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # ------------------------------------------------------------------
    # 13. Start
    # ------------------------------------------------------------------
    audio.start()
    ghost.show()
    ghost.set_status("Listening…")
    ghost.append_system_note(
        "Ghost is listening. Ask anything about the meeting, or type 'summarize'."
    )

    # Update shield badge in header
    if shield_available:
        shield_status = shield.get_status(auto_hide_state="MONITORING")
        ghost.set_shield_status(shield_status.shield_active, shield_status.shield_available)
        ghost.append_system_note(
            f"🛡️ Shield ready ({shield_status.shield_label()}). "
            f"Bypass: {shield_status.bypass_label()}. "
            f"Auto-hide: {shield_status.auto_hide_label() or 'MONITORING'}"
        )
    else:
        ghost.set_shield_status(False, False)
        ghost.append_system_note("🛡️ Shield unavailable — auto-hide is your primary defense.")

    meeting_logger.log_system("Ghost Assistant started")
    logger.info("Ghost Assistant running. Ctrl+Shift+Q to quit.")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
