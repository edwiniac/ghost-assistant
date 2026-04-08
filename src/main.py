"""
Ghost Assistant — Orchestrator
Manages Qt event loop, audio background thread, global hotkeys,
AI thread pool, chat interface, and graceful shutdown.
"""

import asyncio
import logging
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from PyQt6.QtWidgets import QApplication
from pynput import keyboard

from src.ai_brain import AIBrain
from src.audio_pipeline import AudioPipeline
from src.logger import MeetingLogger
from src.ui_shell import GhostWindow
from src.vision_capture import VisionCapture

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _load_config(path: str = "config.yaml") -> dict:
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(
            f"config.yaml not found at '{config_path.resolve()}'. "
            "Copy the template and fill in your API keys."
        )
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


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
    # 1. Config
    # ------------------------------------------------------------------
    config = _load_config()
    ai_cfg = config["ai"]

    # ------------------------------------------------------------------
    # 2. Qt app — must precede any QWidget creation
    # ------------------------------------------------------------------
    app = QApplication(sys.argv)

    # ------------------------------------------------------------------
    # 3. Module initialisation
    # ------------------------------------------------------------------
    meeting_logger = MeetingLogger()
    ghost = GhostWindow()
    vision = VisionCapture()
    ai_brain = AIBrain(config)
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ai-worker")

    # Conversation history for the chat interface
    conversation_history: list[dict] = []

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
        return ai_cfg[p]["model"]

    # ------------------------------------------------------------------
    # 4. AI dispatch helpers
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
                result = _run_ai(
                    ai_brain.summarize(transcript, context=_meeting_context)
                )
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
                    history=list(conversation_history),
                    image_b64=image_b64,
                    context=_meeting_context,
                )
            )
            conversation_history.append({"role": "user",      "content": user_message})
            conversation_history.append({"role": "assistant",  "content": result})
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
            conversation_history.append({"role": "assistant", "content": result})
            meeting_logger.log_ai_response(result, _active_provider(), _active_model())
            ghost.append_ai_message(result, label=label)
            ghost.set_status("Listening…")

        _submit(_task)

    # ------------------------------------------------------------------
    # 5. Audio transcript callbacks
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
    # 6. Audio pipeline
    # ------------------------------------------------------------------
    audio = AudioPipeline(
        api_key=ai_cfg["openai"]["api_key"],
        buffer_seconds=config["audio"]["buffer_seconds"],
        on_transcript=on_transcript,
        on_transcribing=on_transcribing,
    )

    # ------------------------------------------------------------------
    # 7. Chat input → AI
    # ------------------------------------------------------------------
    ghost.chat_submitted.connect(lambda msg: _dispatch_chat(msg))

    # ------------------------------------------------------------------
    # 8. Hotkey actions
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

    def hotkey_quit() -> None:
        _shutdown()

    # ------------------------------------------------------------------
    # 9. pynput global hotkeys
    # ------------------------------------------------------------------
    try:
        hotkey_listener = keyboard.GlobalHotKeys({
            "<ctrl>+<shift>+s": hotkey_screenshot,
            "<ctrl>+<shift>+f": hotkey_force_flush,
            "<ctrl>+<shift>+h": hotkey_toggle,
            "<ctrl>+<shift>+q": hotkey_quit,
        })
        hotkey_listener.daemon = True
        hotkey_listener.start()
        logger.info("Hotkeys registered: Ctrl+Shift+{S,F,H,Q}")
    except Exception as e:
        logger.warning(f"Could not register hotkeys: {e}. Use the UI instead.")

    # ------------------------------------------------------------------
    # 10. Graceful shutdown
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

    signal.signal(signal.SIGINT,  _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # ------------------------------------------------------------------
    # 11. Start
    # ------------------------------------------------------------------
    audio.start()
    ghost.show()
    ghost.set_status("Listening…")
    ghost.append_system_note(
        "Ghost is listening. Ask anything about the meeting, or type 'summarize'."
    )
    meeting_logger.log_system("Ghost Assistant started")
    logger.info("Ghost Assistant running. Ctrl+Shift+Q to quit.")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
