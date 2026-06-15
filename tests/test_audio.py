"""
Tests for src/audio_pipeline.py

Run with: python -m pytest tests/test_audio.py -v
"""

import io
import shutil
import struct
import subprocess
import time
import wave as wavemod
from unittest.mock import MagicMock, patch

import pytest

from src.audio_pipeline import (
    MIN_PCM_BYTES,
    SAMPLE_RATE,
    SAMPWIDTH,
    _is_silence,
    _make_wav,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _has_active_sink() -> bool:
    try:
        result = subprocess.run(
            ["pactl", "get-default-sink"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return bool(result.stdout.strip())
    except Exception:
        return False


def _make_audio_pcm(duration_seconds: float = 1.1, amplitude: int = 8000) -> bytes:
    """Generate non-silent synthetic 16-bit LE mono PCM.

    Uses a square-wave pattern so RMS >> SILENCE_RMS_THRESHOLD.
    Duration > 1 s ensures the result exceeds MIN_PCM_BYTES.
    """
    n_samples = int(SAMPLE_RATE * duration_seconds)
    pattern = [amplitude if (i // 100) % 2 == 0 else -amplitude for i in range(n_samples)]
    return struct.pack(f"<{n_samples}h", *pattern)


# ---------------------------------------------------------------------------
# Unit: _make_wav
# ---------------------------------------------------------------------------


class TestMakeWav:
    def test_returns_riff_wav_header(self):
        wav = _make_wav(_make_audio_pcm(0.1))
        assert wav[:4] == b"RIFF"
        assert wav[8:12] == b"WAVE"

    def test_wav_larger_than_raw_pcm(self):
        pcm = _make_audio_pcm(0.5)
        assert len(_make_wav(pcm)) > len(pcm)

    def test_wav_readable_by_stdlib(self):
        pcm = _make_audio_pcm(0.5)
        buf = io.BytesIO(_make_wav(pcm))
        with wavemod.open(buf, "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == SAMPWIDTH
            assert wf.getframerate() == SAMPLE_RATE

    def test_multiple_calls_produce_independent_valid_wavs(self):
        """Each call produces a self-contained valid WAV — no shared state."""
        for _ in range(3):
            wav = _make_wav(_make_audio_pcm(0.5))
            buf = io.BytesIO(wav)
            with wavemod.open(buf, "rb") as wf:
                assert wf.getnchannels() == 1


# ---------------------------------------------------------------------------
# Unit: _is_silence
# ---------------------------------------------------------------------------


class TestIsSilence:
    def test_all_zeros_is_silence(self):
        assert _is_silence(b"\x00" * MIN_PCM_BYTES * 2) is True

    def test_loud_audio_not_silence(self):
        assert _is_silence(_make_audio_pcm(1.0, amplitude=8000)) is False

    def test_empty_buffer_is_silence(self):
        assert _is_silence(b"") is True

    def test_custom_high_threshold_treats_loud_as_silence(self):
        pcm = _make_audio_pcm(1.0, amplitude=100)
        assert _is_silence(pcm, threshold=50_000.0) is True


# ---------------------------------------------------------------------------
# Integration: pactl
# ---------------------------------------------------------------------------


class TestPactlSinkDiscovery:
    @pytest.mark.skipif(shutil.which("pactl") is None, reason="pactl not installed")
    def test_pactl_command_runs(self):
        result = subprocess.run(
            ["pactl", "get-default-sink"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert isinstance(result.returncode, int)


# ---------------------------------------------------------------------------
# AudioPipeline lifecycle
# ---------------------------------------------------------------------------


class TestAudioPipelineLifecycle:
    @pytest.mark.skipif(not _has_active_sink(), reason="No active audio sink")
    def test_start_stop(self):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_cls.return_value = MagicMock()
            pipeline = AudioPipeline(api_key="fake-key", buffer_seconds=15)
            pipeline.start()
            time.sleep(5)
            pipeline.stop()
            assert True


# ---------------------------------------------------------------------------
# force_flush
# ---------------------------------------------------------------------------


class TestForceFlush:
    def test_force_flush_returns_str_without_start(self):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI"):
            assert isinstance(AudioPipeline(api_key="fake").force_flush(), str)

    def test_force_flush_empty_buffer_no_api_call(self):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_cls.return_value = mock_client
            pipeline = AudioPipeline(api_key="fake")
            assert pipeline.force_flush() == ""
            mock_client.audio.transcriptions.create.assert_not_called()

    def test_force_flush_silent_buffer_skips_whisper(self):
        """All-zero PCM (silence) must NOT trigger a Whisper call."""
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_cls.return_value = mock_client
            pipeline = AudioPipeline(api_key="fake")
            pipeline._pcm_buf.extend(b"\x00" * MIN_PCM_BYTES * 2)
            assert pipeline.force_flush() == ""
            mock_client.audio.transcriptions.create.assert_not_called()

    def test_force_flush_with_audio_calls_whisper(self):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_client.audio.transcriptions.create.return_value = MagicMock(text="hello world")
            mock_cls.return_value = mock_client

            pipeline = AudioPipeline(api_key="fake")
            pipeline._pcm_buf.extend(_make_audio_pcm(1.1))
            result = pipeline.force_flush()

            assert result == "hello world"
            mock_client.audio.transcriptions.create.assert_called_once()

    def test_whisper_receives_valid_wav_not_raw_pcm(self):
        """The bytes sent to Whisper must pass through _make_wav — valid WAV."""
        from src.audio_pipeline import AudioPipeline

        captured: list[bytes] = []

        def fake_transcribe(**kwargs):
            captured.append(kwargs["file"].read())
            return MagicMock(text="ok")

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_client.audio.transcriptions.create.side_effect = fake_transcribe
            mock_cls.return_value = mock_client

            pipeline = AudioPipeline(api_key="fake")
            pipeline._pcm_buf.extend(_make_audio_pcm(1.1))
            pipeline.force_flush()

        assert len(captured) == 1
        buf = io.BytesIO(captured[0])
        with wavemod.open(buf, "rb") as wf:
            assert wf.getframerate() == SAMPLE_RATE

    def test_get_full_transcript_accumulates_across_flushes(self):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_client.audio.transcriptions.create.side_effect = [
                MagicMock(text="first"),
                MagicMock(text="second"),
            ]
            mock_cls.return_value = mock_client

            pipeline = AudioPipeline(api_key="fake")
            for _ in range(2):
                pipeline._pcm_buf.extend(_make_audio_pcm(1.1))
                pipeline.force_flush()

            t = pipeline.get_full_transcript()
            assert "first" in t
            assert "second" in t

    def test_on_transcribing_callback_fires_before_whisper(self):
        from src.audio_pipeline import AudioPipeline

        order: list[str] = []

        def on_transcribing():
            order.append("transcribing")

        def fake_transcribe(**kwargs):
            order.append("whisper")
            return MagicMock(text="hi")

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_client.audio.transcriptions.create.side_effect = fake_transcribe
            mock_cls.return_value = mock_client

            pipeline = AudioPipeline(api_key="fake", on_transcribing=on_transcribing)
            pipeline._pcm_buf.extend(_make_audio_pcm(1.1))
            pipeline.force_flush()

        assert order == ["transcribing", "whisper"]

    def test_on_transcript_callback_fires_with_text(self):
        from src.audio_pipeline import AudioPipeline

        received: list[str] = []

        with patch("src.audio_pipeline.openai.OpenAI") as mock_cls:
            mock_client = MagicMock()
            mock_client.audio.transcriptions.create.return_value = MagicMock(text="meeting insight")
            mock_cls.return_value = mock_client

            pipeline = AudioPipeline(
                api_key="fake",
                on_transcript=lambda t: received.append(t),
            )
            pipeline._pcm_buf.extend(_make_audio_pcm(1.1))
            pipeline.force_flush()

        assert received == ["meeting insight"]
