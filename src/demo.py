"""
Demo / showcase mode for Ghost Assistant.

Provides drop-in, dependency-free stand-ins for :class:`AudioPipeline` and
:class:`AIBrain` so the overlay can be demonstrated on any machine without an
OpenAI/Claude/Gemini key, without system-audio capture, and without a live
meeting. A scripted meeting transcript plays out over time and the fake brain
returns canned-but-plausible co-pilot output.

Enable with ``python -m src.main --demo``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

# A short scripted "meeting" that plays out one line at a time.
_DEMO_TRANSCRIPT: list[str] = [
    "Okay, thanks everyone for joining. Today we're reviewing the Q3 roadmap "
    "for the payments service.",
    "The main concern from last sprint was the latency spike on the checkout "
    "endpoint during peak traffic.",
    "Right, we saw p99 latency go from 180 milliseconds to almost 900 under "
    "load. We think it's the synchronous fraud check.",
    "Can we move the fraud check off the critical path? Maybe make it async "
    "and reconcile afterward?",
    "That's the proposal. We'd queue the transaction, return optimistically, "
    "and roll back if the fraud score comes back high.",
    "What's the deadline for the migration? Finance wants this stable before the November sale.",
    "Let's target end of October for the rollout, with a feature flag so we "
    "can fall back instantly.",
    "Action item: Priya owns the async fraud-check spike, due next Friday. "
    "I'll write up the rollback plan.",
]

# Canned co-pilot reactions, returned in rotation as new transcript arrives.
_DEMO_SUGGESTIONS: list[str] = [
    "**Latency root cause:** a synchronous fraud check on the checkout path is "
    "a classic p99 amplifier — every request waits on the slowest dependency.",
    "**Trade-off to flag:** optimistic-return + async reconcile improves "
    "latency but opens a fraud window. Quantify the expected loss before "
    "committing.",
    "**Ask about idempotency:** if you queue and retry transactions, the "
    "rollback path must be idempotent or you risk double refunds.",
    "**Deadline risk:** end-of-October rollout before a November sale leaves "
    "almost no buffer. Push for a hard feature-flag kill switch.",
    "- Capture the p99 target explicitly (e.g. < 250 ms under peak)\n"
    "- Confirm who owns the rollback runbook\n"
    "- Decide the fraud-score threshold for auto-rollback",
]


class DemoAIBrain:
    """Canned stand-in for :class:`src.ai_brain.AIBrain` (no network calls)."""

    def __init__(self) -> None:
        self._i = 0

    def load_context(self, filepath: str) -> str:
        return ""

    def switch_provider(self, provider_name: str) -> None:
        pass

    async def get_suggestions(
        self,
        transcript: str,
        image_b64: str | None = None,
        context: str = "",
        latest_chunk: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        if image_b64:
            return (
                "**Screenshot read:** I can see the shared screen. In a live "
                "session I'd extract the key figures and flag anything that "
                "contradicts what's being said."
            )
        msg = _DEMO_SUGGESTIONS[self._i % len(_DEMO_SUGGESTIONS)]
        self._i += 1
        return msg

    async def chat(
        self,
        user_message: str,
        transcript: str,
        history: list[dict],
        image_b64: str | None = None,
        context: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        return (
            f"*(demo)* You asked: “{user_message.strip()}”. With a real API "
            "key I'd answer this in full using the live meeting transcript as "
            "context. For example, I'd pull the relevant decision, cite who "
            "said it, and give concrete next steps."
        )

    async def summarize(
        self,
        transcript: str,
        context: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        return (
            "**Topic:** Q3 roadmap — reducing checkout latency in the payments "
            "service.\n"
            "**Key decisions:**\n"
            "- Move the fraud check off the critical path (async + reconcile)\n"
            "- Gate the rollout behind a feature flag with instant fallback\n"
            "**Action items:**\n"
            "- Priya — async fraud-check spike (due Friday)\n"
            "- Host — write the rollback plan\n"
            "**Open questions:**\n"
            "- Acceptable fraud window vs. latency gain?"
        )


class DemoAudioPipeline:
    """Scripted stand-in for :class:`src.audio_pipeline.AudioPipeline`.

    Plays :data:`_DEMO_TRANSCRIPT` one line at a time on a background thread,
    firing the same ``on_transcribing`` / ``on_transcript`` callbacks the real
    pipeline uses, so the rest of the orchestrator is unchanged.
    """

    def __init__(
        self,
        on_transcript: Callable[[str], None] | None = None,
        on_transcribing: Callable[[], None] | None = None,
        line_interval: float = 6.0,
    ) -> None:
        self._on_transcript = on_transcript
        self._on_transcribing = on_transcribing
        self._interval = line_interval
        self._lines: list[str] = []
        self._idx = 0
        self._running = False
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="DemoAudioThread")
        self._thread.start()
        logger.info("Demo audio pipeline started (scripted transcript).")

    def _loop(self) -> None:
        # Small initial delay so the window is visible before text appears.
        time.sleep(2.0)
        while self._running and self._idx < len(_DEMO_TRANSCRIPT):
            line = _DEMO_TRANSCRIPT[self._idx]
            self._idx += 1
            if self._on_transcribing:
                try:
                    self._on_transcribing()
                except Exception:
                    pass
            time.sleep(0.8)
            with self._lock:
                self._lines.append(line)
            if self._on_transcript:
                try:
                    self._on_transcript(line)
                except Exception as e:
                    logger.error(f"demo on_transcript error: {e}")
            time.sleep(self._interval)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        logger.info("Demo audio pipeline stopped.")

    def force_flush(self) -> str:
        with self._lock:
            return self._lines[-1] if self._lines else ""

    def get_full_transcript(self) -> str:
        with self._lock:
            return " ".join(self._lines)
