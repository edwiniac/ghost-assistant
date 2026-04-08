"""
Audio capture and transcription module for Ghost Assistant.

Captures system audio via PulseAudio monitor source and transcribes via
OpenAI Whisper API in a background thread.

Design — raw PCM pipeline
--------------------------
ffmpeg outputs raw signed-16-bit little-endian mono PCM (``-f s16le``),
NOT a WAV stream.  This solves the "broken-after-first-chunk" problem:
a WAV stream has a file-size header written once at stream start; when
we reset the buffer between flush intervals the subsequent chunks contain
only raw PCM with no header, making Whisper return garbage or fail silently.

Instead we accumulate raw PCM in a ``bytearray``, then wrap it in a
proper WAV container (Python's ``wave`` stdlib module) immediately before
each Whisper API call.  The WAV container is always valid regardless of
how many flush cycles have occurred.
"""

import io
import struct
import subprocess
import threading
import time
import wave
import logging
from typing import Callable, Optional

import openai

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# PCM stream constants  (must match the ffmpeg -ar / -ac / format flags)
# ---------------------------------------------------------------------------
SAMPLE_RATE   = 16_000          # Hz
CHANNELS      = 1               # mono
SAMPWIDTH     = 2               # 16-bit LE → 2 bytes/sample
BYTES_PER_SEC = SAMPLE_RATE * CHANNELS * SAMPWIDTH   # 32 000 B/s

# Minimum PCM data before we bother calling Whisper (≈1 second of audio)
MIN_PCM_BYTES: int = BYTES_PER_SEC

# RMS level below which a buffer is considered silence
SILENCE_RMS_THRESHOLD: float = 150.0


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def _make_wav(pcm_data: bytes) -> bytes:
    """Wrap raw 16-bit LE mono PCM in a valid WAV container.

    Returns the complete WAV file bytes including the RIFF/fmt/data headers.
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPWIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_data)
    buf.seek(0)
    return buf.read()


def _is_silence(pcm_data: bytes, threshold: float = SILENCE_RMS_THRESHOLD) -> bool:
    """Return True when the audio buffer is effectively silence.

    Computes RMS over a sub-sampled set of samples for speed.
    An all-zero buffer (no audio device active) has RMS = 0 which is
    always below threshold.
    """
    n = len(pcm_data) // SAMPWIDTH
    if n == 0:
        return True
    samples = struct.unpack_from(f"<{n}h", pcm_data)
    # Sub-sample: inspect at most 1 000 evenly spaced points
    step = max(1, n // 1000)
    subset = samples[::step]
    rms = (sum(s * s for s in subset) / len(subset)) ** 0.5
    return rms < threshold


# ---------------------------------------------------------------------------
# AudioPipeline
# ---------------------------------------------------------------------------

class AudioPipeline:
    """
    Captures system audio from the default PulseAudio monitor source and
    transcribes it using the OpenAI Whisper API.

    Threading model
    ---------------
    ``start()`` spawns a single daemon thread (``AudioPipelineThread``) that
    reads raw PCM from ffmpeg's stdout into ``_pcm_buf``.  Every
    ``buffer_seconds`` the captured PCM is flushed: wrapped in WAV and sent
    to Whisper.  All buffer access is protected by ``_lock``.

    Callbacks (called from the background thread)
    ---------------------------------------------
    ``on_transcript(text)``   — fired after a successful Whisper response.
    ``on_transcribing()``     — fired *before* each Whisper API call so the
                                UI can show a "Transcribing…" status.
    """

    def __init__(
        self,
        api_key: str,
        buffer_seconds: int = 5,
        on_transcript: Optional[Callable[[str], None]] = None,
        on_transcribing: Optional[Callable[[], None]] = None,
    ):
        self._api_key         = api_key
        self._buffer_seconds  = buffer_seconds
        self._on_transcript   = on_transcript
        self._on_transcribing = on_transcribing

        self._client = openai.OpenAI(api_key=api_key)

        self._lock    = threading.Lock()
        self._pcm_buf = bytearray()              # raw PCM accumulator
        self._full_transcript: list[str] = []

        self._running      = False
        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._thread:      Optional[threading.Thread]  = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Begin audio capture and the continuous transcription loop."""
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
        logger.info(f"AudioPipeline started — source: {monitor_source}")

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
        logger.info("AudioPipeline stopped.")

    def force_flush(self) -> str:
        """Immediately transcribe the current PCM buffer and return the text.

        Safe to call at any time, including before ``start()``.
        Returns an empty string when the buffer is too short or silent.
        """
        with self._lock:
            pcm_data = bytes(self._pcm_buf)
            self._pcm_buf.clear()

        if len(pcm_data) < MIN_PCM_BYTES:
            return ""
        if _is_silence(pcm_data):
            logger.debug("force_flush: buffer is silence, skipping Whisper.")
            return ""

        text = self._transcribe(pcm_data)
        if text:
            with self._lock:
                self._full_transcript.append(text)
            if self._on_transcript:
                try:
                    self._on_transcript(text)
                except Exception as e:
                    logger.error(f"on_transcript callback error: {e}")
        return text

    def get_full_transcript(self) -> str:
        """Return all accumulated transcript text as a single space-joined string."""
        with self._lock:
            return " ".join(self._full_transcript)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_monitor_source(self) -> str:
        """Return the PulseAudio monitor source for the current default sink."""
        try:
            result = subprocess.run(
                ["pactl", "get-default-sink"],
                capture_output=True, text=True, timeout=5,
            )
            sink = result.stdout.strip()
        except FileNotFoundError:
            raise RuntimeError(
                "pactl not found — install pulseaudio-utils:\n"
                "  sudo apt install pulseaudio-utils"
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("pactl timed out discovering audio sink.")

        if not sink:
            raise RuntimeError(
                "No default audio sink found.  Play audio in your meeting tab "
                "first so PulseAudio registers an active sink, then restart."
            )
        return sink + ".monitor"

    def _start_ffmpeg(self, monitor_source: str) -> subprocess.Popen:
        """Launch ffmpeg writing raw 16-bit LE mono PCM to stdout.

        Using ``-f s16le`` (raw PCM, no container) means every byte piped
        out is usable audio data — there is no WAV header to worry about
        when we reset the accumulation buffer between flush intervals.
        """
        cmd = [
            "ffmpeg", "-y",
            "-f", "pulse",
            "-i", monitor_source,
            "-ac", str(CHANNELS),
            "-ar", str(SAMPLE_RATE),
            "-f", "s16le",       # raw PCM — no RIFF/WAV wrapper
            "pipe:1",
            "-loglevel", "quiet",
        ]
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def _capture_loop(self, monitor_source: str) -> None:
        """Background thread: read PCM chunks from ffmpeg, flush on interval."""
        READ_SIZE = 8192   # ~0.25 s per read at 16 kHz mono 16-bit
        deadline  = time.monotonic() + self._buffer_seconds

        while self._running:
            # Restart ffmpeg if it died unexpectedly
            if self._ffmpeg_proc.poll() is not None:
                logger.warning("ffmpeg process died — attempting restart…")
                try:
                    self._ffmpeg_proc = self._start_ffmpeg(monitor_source)
                except Exception as e:
                    logger.error(f"ffmpeg restart failed: {e}")
                    self._running = False
                    break

            try:
                chunk = self._ffmpeg_proc.stdout.read(READ_SIZE)
            except Exception:
                break

            if chunk:
                with self._lock:
                    self._pcm_buf.extend(chunk)

            if time.monotonic() >= deadline:
                self._flush_and_transcribe()
                deadline = time.monotonic() + self._buffer_seconds

    def _flush_and_transcribe(self) -> None:
        """Flush the PCM buffer, transcribe, and invoke the callback."""
        with self._lock:
            pcm_data = bytes(self._pcm_buf)
            self._pcm_buf.clear()

        if len(pcm_data) < MIN_PCM_BYTES:
            return
        if _is_silence(pcm_data):
            logger.debug("Skipping silent buffer.")
            return

        text = self._transcribe(pcm_data)
        if text:
            with self._lock:
                self._full_transcript.append(text)
            if self._on_transcript:
                try:
                    self._on_transcript(text)
                except Exception as e:
                    logger.error(f"on_transcript callback error: {e}")

    def _transcribe(self, pcm_data: bytes) -> str:
        """Wrap PCM in WAV, call Whisper API, return transcribed text.

        Fires ``on_transcribing`` before the API call so the UI can show
        a status update.  Retries once on transient API failure.
        """
        if self._on_transcribing:
            try:
                self._on_transcribing()
            except Exception:
                pass

        wav_data = _make_wav(pcm_data)

        def _call() -> str:
            buf = io.BytesIO(wav_data)
            buf.name = "audio.wav"   # openai v2 requires .name to detect MIME type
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
