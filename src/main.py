"""
Ghost Assistant — Orchestrator
Manages Qt event loop, audio background thread, global hotkeys,
AI thread pool, chat interface, and graceful shutdown.
"""

import argparse
import asyncio
import logging
import shutil
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from src.ai_brain import AIBrain
from src.audio_pipeline import AudioPipeline
from src.config import ConfigError, load_config
from src.hotkeys import HotkeyManager
from src.logger import MeetingLogger
from src.platform_detector import DisplayServer, get_platform_info
from src.protection import ProtectionLevel, assess, capability_matrix
from src.shield_manager import ShieldManager
from src.ui_shell import GhostWindow
from src.vision_capture import VisionCapture

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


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
        "--exec",
        dest="exec_cmd",
        default=None,
        nargs=argparse.REMAINDER,
        help=(
            "Launch ANY capture-capable app through the shield, e.g. "
            "`--exec zoom` or `--exec teams-for-linux`. Everything after "
            "--exec is passed to the program. (X11 only.)"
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
    # 1. Config (validated — fails fast with an actionable message)
    # ------------------------------------------------------------------
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"\n[config error] {exc}\n", file=sys.stderr)
        sys.exit(2)
    ai_cfg = config["ai"]
    ui_cfg = config["ui"]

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
        platform.os_name, platform.kernel, platform.arch,
        platform.audio_backend.value,
    )
    logger.info(
        "Display: %s | GPU: %s/%s",
        platform.display_server.value, platform.gpu_vendor, platform.gpu_model,
    )
    if platform.available_screenshot_tools:
        logger.info("Screenshot tools: %s", ", ".join(platform.available_screenshot_tools))
    if platform.missing_screenshot_tools:
        logger.debug("Missing screenshot tools: %s", ", ".join(platform.missing_screenshot_tools))

    # ------------------------------------------------------------------
    # 5. Module initialisation
    # ------------------------------------------------------------------
    meeting_logger = MeetingLogger(max_sessions=ui_cfg.get("max_sessions", 10))
    ghost = GhostWindow(
        shield_manager=shield if shield_available else None,
        width=ui_cfg.get("width", 420),
        height=ui_cfg.get("height", 620),
        opacity=ui_cfg.get("opacity", 0.93),
        position=ui_cfg.get("position", "right"),
    )
    vision = VisionCapture(display_server=platform.display_server)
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
    audio = AudioPipeline(
        api_key=ai_cfg["openai"]["api_key"],
        buffer_seconds=config["audio"]["buffer_seconds"],
        backend=config["audio"].get("backend", "auto"),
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

    # Wire the in-window toolbar buttons to the same actions (essential on
    # Wayland and any desktop where global hotkeys can't register).
    #
    # Button clicks arrive on the Qt main thread, but hotkey_screenshot and
    # hotkey_force_flush do BLOCKING work (interactive region selection,
    # synchronous Whisper flush). Running them inline would freeze the event
    # loop — and a frozen overlay can't repaint or hide. The pynput path is
    # safe because pynput invokes callbacks on its own daemon thread; we give
    # the toolbar path the same off-main-thread guarantee.
    def _run_off_main(fn) -> None:
        threading.Thread(target=fn, daemon=True, name="ghost-ui-action").start()

    ghost.screenshot_requested.connect(lambda: _run_off_main(hotkey_screenshot))
    ghost.flush_requested.connect(lambda: _run_off_main(hotkey_force_flush))

    # ------------------------------------------------------------------
    # 10. Cross-platform global hotkeys (X11 grab; Wayland → guidance)
    # ------------------------------------------------------------------
    hotkeys = HotkeyManager({
        "screenshot":  hotkey_screenshot,
        "force_flush": hotkey_force_flush,
        "toggle":      hotkey_toggle,
        "quit":        lambda: _shutdown(),
    })
    hotkey_status = hotkeys.start()
    if not hotkey_status.registered or hotkey_status.backend == "pynput-xwayland":
        for line in hotkey_status.guidance:
            logger.warning(line)

    # ------------------------------------------------------------------
    # 11. Launch shielded capturers (if configured / requested)
    # ------------------------------------------------------------------
    if args.exec_cmd:
        if shield_available:
            logger.info("Launching shielded command: %s", " ".join(args.exec_cmd))
            shield.launch_command(args.exec_cmd)
        else:
            logger.warning(
                "--exec requested but ghost_shield.so is unavailable; the app "
                "would run UNPROTECTED. Build the shield first (setup.sh)."
            )

    browser_choice = args.browser or config.get("shield", {}).get("launch_browser", "none")
    if browser_choice and browser_choice != "none":
        if shield_available:
            logger.info("Launching shielded browser: %s", browser_choice)
            shield.launch_browser(browser_choice)
        else:
            logger.warning(
                "Shielded browser requested but ghost_shield.so not available. "
                "Launching '%s' without shield.", browser_choice
            )

    # ------------------------------------------------------------------
    # 12. Graceful shutdown
    # ------------------------------------------------------------------

    def _shutdown(*_args) -> None:
        logger.info("Shutting down Ghost Assistant…")
        try:
            hotkeys.stop()
        except Exception:
            pass
        try:
            audio.stop()
        except Exception:
            pass
        executor.shutdown(wait=False, cancel_futures=True)
        meeting_logger.log_system("Session ended")
        app.quit()

    ghost.quit_requested.connect(_shutdown)
    signal.signal(signal.SIGINT,  _shutdown)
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

    # ------------------------------------------------------------------
    # 14. Honest protection assessment — the single source of truth for
    #     "am I actually safe to screen-share right now?"
    # ------------------------------------------------------------------
    shield_status = shield.get_status(auto_hide_state="MONITORING")
    ghost.set_shield_status(shield_status.shield_active, shield_status.shield_available)

    is_x11 = platform.display_server is DisplayServer.X11
    bypass_active = is_x11 and "ACTIVE" in shield_status.compositor_bypass
    if platform.display_server is DisplayServer.WAYLAND:
        # On Wayland, auto-hide depends on the portal/PipeWire session being
        # observable; require at least one of the tools that exposes it.
        auto_hide_available = bool(shutil.which("pw-dump") or shutil.which("gdbus"))
    else:
        auto_hide_available = is_x11  # X11 always has process/window/XRecord signals

    unprotected = shield.find_unprotected_capturers() if shield_available else []

    protection = assess(
        display_server=platform.display_server,
        gpu_type=platform.gpu_type,
        shield_available=shield_available,
        shield_active=shield_status.shield_active,
        bypass_active=bypass_active,
        auto_hide_available=auto_hide_available,
        unprotected_capturers=unprotected,
    )

    ghost.set_protection(
        protection.level.label,
        protection.level.badge_color,
        protection.headline,
    )
    ghost.append_system_note(f"🛡️ Protection: {protection.level.label} — {protection.headline}")
    for warn in protection.warnings:
        logger.warning("PROTECTION: %s", warn)
        ghost.append_system_note(f"⚠️ {warn}")
    for rec in protection.recommendations:
        logger.info("PROTECTION TIP: %s", rec)
    if protection.level is ProtectionLevel.VISIBLE:
        ghost.append_system_note(
            "⛔ You are currently CAPTURABLE. Do not screen-share until "
            "protection improves (see warnings above)."
        )

    logger.info("Screen-capture capability matrix:\n%s", capability_matrix())

    meeting_logger.log_system(f"Ghost Assistant started (protection={protection.level.label})")
    logger.info("Ghost Assistant running. Ctrl+Shift+Q to quit.")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
