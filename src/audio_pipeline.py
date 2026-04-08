"""
Audio capture and transcription module for Ghost Assistant.
Captures system audio via PulseAudio monitor source and transcribes via OpenAI Whisper API.
"""

import io
import subprocess
import threading
import time
import logging
from typing import Callable, Optional

import openai

logger = logging.getLogger(__name__)


class AudioPipeline:
    """
    Captures system audio from PulseAudio monitor source and transcribes
    it using the OpenAI Whisper API in a background thread.
    """

    def __init__(
        self,
        api_key: str,
        buffer_seconds: int = 15,
        on_transcript: Optional[Callable[[str], None]] = None,
    ):
        self._api_key = api_key
        self._buffer_seconds = buffer_seconds
        self._on_transcript = on_transcript
        self._client = openai.OpenAI(api_key=api_key)

        self._lock = threading.Lock()
        self._buffer = io.BytesIO()
        self._full_transcript: list[str] = []

        self._running = False
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Begin audio capture and continuous transcription loop."""
        if self._running:
            return
        monitor_source = self._get_monitor_source()
        self._running = True
        self._ffmpeg_proc = self._start_ffmpeg(monitor_source)
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(monitor_source,),
            daemon=True,
            name="AudioPipelineThread",
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop audio capture and clean up the ffmpeg subprocess."""
        self._running = False
        if self._ffmpeg_proc:
            self._ffmpeg_proc.terminate()
            try:
                self._ffmpeg_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._ffmpeg_proc.kill()
            self._ffmpeg_proc = None
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None

    def force_flush(self) -> str:
        """
        Immediately transcribe whatever is currently in the buffer.
        Returns the transcribed text (may be empty). Safe to call without start().
        """
        with self._lock:
            wav_data = self._buffer.getvalue()
            self._buffer = io.BytesIO()

        if not wav_data:
            return ""

        text = self._transcribe(wav_data)
        if text:
            with self._lock:
                self._full_transcript.append(text)
            if self._on_transcript:
                self._on_transcript(text)
        return text

    def get_full_transcript(self) -> str:
        """Return all accumulated transcript text joined as a single string."""
        with self._lock:
            return " ".join(self._full_transcript)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_monitor_source(self) -> str:
        """Discover the PulseAudio monitor source for the default sink."""
        try:
            result = subprocess.run(
                ["pactl", "get-default-sink"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            sink = result.stdout.strip()
        except FileNotFoundError:
            raise RuntimeError("pactl not found. Is pulseaudio-utils installed?")
        except subprocess.TimeoutExpired:
            raise RuntimeError("pactl timed out discovering audio sink.")

        if not sink:
            raise RuntimeError("No default audio sink found. Is audio playing?")

        return sink + ".monitor"

    def _start_ffmpeg(self, monitor_source: str) -> subprocess.Popen:
        """Launch ffmpeg capturing from the given PulseAudio monitor source."""
        cmd = [
            "ffmpeg", "-y",
            "-f", "pulse",
            "-i", monitor_source,
            "-ac", "1",
            "-ar", "16000",
            "-f", "wav",
            "pipe:1",
            "-loglevel", "quiet",
        ]
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def _capture_loop(self, monitor_source: str) -> None:
        """
        Background thread: reads ffmpeg stdout into a rolling buffer.
        Every buffer_seconds, flushes and transcribes.
        """
        chunk_size = 4096
        deadline = time.monotonic() + self._buffer_seconds

        while self._running:
            # Check if ffmpeg is still alive; restart once if it died
            if self._ffmpeg_proc.poll() is not None:
                logger.warning("ffmpeg process died, attempting restart...")
                try:
                    self._ffmpeg_proc = self._start_ffmpeg(monitor_source)
                except Exception as e:
                    logger.error(f"Failed to restart ffmpeg: {e}")
                    self._running = False
                    break

            # Read a chunk from ffmpeg stdout
            try:
                chunk = self._ffmpeg_proc.stdout.read(chunk_size)
            except Exception:
                break

            if chunk:
                with self._lock:
                    self._buffer.write(chunk)

            # Flush and transcribe on interval
            if time.monotonic() >= deadline:
                self._flush_and_transcribe()
                deadline = time.monotonic() + self._buffer_seconds

    def _flush_and_transcribe(self) -> None:
        """Flush the current buffer, transcribe, and notify callback."""
        with self._lock:
            wav_data = self._buffer.getvalue()
            self._buffer = io.BytesIO()

        if not wav_data:
            return

        text = self._transcribe(wav_data)
        if text:
            with self._lock:
                self._full_transcript.append(text)
            if self._on_transcript:
                try:
                    self._on_transcript(text)
                except Exception as e:
                    logger.error(f"on_transcript callback error: {e}")

    def _transcribe(self, wav_data: bytes) -> str:
        """
        Send WAV bytes to OpenAI Whisper API and return transcribed text.
        Retries once on failure. Returns empty string on persistent failure.
        """
        # Skip very small buffers — likely silence or just the WAV header
        if len(wav_data) < 4096:
            return ""

        def _call() -> str:
            buf = io.BytesIO(wav_data)
            buf.name = "audio.wav"  # Required by openai v2 to detect file type
            response = self._client.audio.transcriptions.create(
                file=buf,
                model="whisper-1",
                timeout=30,
            )
            return (response.text or "").strip()

        try:
            return _call()
        except Exception as e:
            logger.warning(f"Whisper API call failed, retrying once: {e}")
            time.sleep(2)
            try:
                return _call()
            except Exception as e2:
                logger.error(f"Whisper API retry also failed: {e2}")
                return ""
