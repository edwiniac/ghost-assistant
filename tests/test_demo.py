"""
Tests for src/demo.py — the no-keys/no-audio showcase mode.

Run with: python -m pytest tests/test_demo.py -v
"""

import asyncio
import time

from src.demo import DemoAIBrain, DemoAudioPipeline


def run(coro):
    return asyncio.run(coro)


class TestDemoAIBrain:
    def test_get_suggestions_returns_text(self):
        brain = DemoAIBrain()
        out = run(brain.get_suggestions("anything", latest_chunk="latency spike"))
        assert isinstance(out, str) and out.strip()

    def test_suggestions_rotate(self):
        brain = DemoAIBrain()
        first = run(brain.get_suggestions("a"))
        second = run(brain.get_suggestions("b"))
        # Rotation means consecutive calls should differ.
        assert first != second

    def test_image_branch(self):
        brain = DemoAIBrain()
        out = run(brain.get_suggestions("x", image_b64="ZmFrZQ=="))
        assert "screen" in out.lower()

    def test_chat_echoes_question(self):
        brain = DemoAIBrain()
        out = run(brain.chat("what is the deadline?", "transcript", []))
        assert "deadline" in out.lower()

    def test_summarize_is_structured(self):
        brain = DemoAIBrain()
        out = run(brain.summarize("transcript"))
        assert "Topic" in out and "Action items" in out

    def test_load_context_is_noop(self):
        assert DemoAIBrain().load_context("/nonexistent") == ""


class TestDemoAudioPipeline:
    def test_lifecycle_and_callbacks(self):
        chunks: list[str] = []
        transcribing: list[bool] = []
        pipe = DemoAudioPipeline(
            on_transcript=chunks.append,
            on_transcribing=lambda: transcribing.append(True),
            line_interval=0.05,
        )
        pipe.start()
        # Wait for a few scripted lines to play out (initial 2s delay + lines).
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and len(chunks) < 2:
            time.sleep(0.1)
        pipe.stop()

        assert len(chunks) >= 2
        assert transcribing  # on_transcribing fired at least once
        assert pipe.get_full_transcript().startswith(chunks[0])

    def test_force_flush_returns_last_line(self):
        pipe = DemoAudioPipeline(line_interval=0.05)
        assert pipe.force_flush() == ""  # nothing yet
        pipe.start()
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and not pipe.get_full_transcript():
            time.sleep(0.1)
        pipe.stop()
        assert pipe.force_flush()  # non-empty after playback

    def test_double_start_is_safe(self):
        pipe = DemoAudioPipeline(line_interval=0.05)
        pipe.start()
        pipe.start()  # should not raise or spawn a second thread
        pipe.stop()
