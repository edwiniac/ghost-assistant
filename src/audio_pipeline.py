"""
Audio capture and transcription module for Ghost Assistant.

Captures system audio via auto-detected backend (PulseAudio / PipeWire)
and transcribes via OpenAI Whisper API in a background thread.

Supported backends (auto-detected at init):
  - PulseAudio (native)      → ``ffmpeg -f pulse``
  - PipeWire (native)        → ``pw-cat --record``
  - PulseAudio-on-PipeWire   → ``ffmpeg -f pulse`` (compat layer)
  - Core Audio (macOS)       → ``ffmpeg -f avfoundation`` from a loopback
                               device (BlackHole)

Design — raw PCM pipeline
--------------------------
The capture subprocess outputs raw signed-16-bit little-endian mono PCM
(``-f s16le`` for ffmpeg, ``--format=s16`` for pw-cat), NOT a WAV stream.
This solves the "broken-after-first-chunk" problem: a WAV stream has a
file-size header written once at stream start; when we reset the buffer
between flush intervals the subsequent chunks contain only raw PCM with
no header, making Whisper return garbage or fail silently.

Instead we accumulate raw PCM in a ``bytearray``, then wrap it in a
proper WAV container (Python's ``wave`` stdlib module) immediately before
each Whisper API call.  The WAV container is always valid regardless of
how many flush cycles have occurred.
"""

import io
import logging
import shutil
import struct
import subprocess
import threading
import time
import wave
from collections.abc import Callable
from enum import Enum

import openai

from .platform_detector import (
    find_loopback_audio_device,
    is_macos,
    list_avfoundation_audio_devices,
)

logger = logging.getLogger(__name__)

# Default macOS loopback audio device name (overridable via config).
DEFAULT_MACOS_AUDIO_DEVICE = "BlackHole"

# ---------------------------------------------------------------------------
# PCM stream constants  (must match the capture backend flags)
# ---------------------------------------------------------------------------
SAMPLE_RATE = 16_000  # Hz
CHANNELS = 1  # mono
SAMPWIDTH = 2  # 16-bit LE → 2 bytes/sample
BYTES_PER_SEC = SAMPLE_RATE * CHANNELS * SAMPWIDTH  # 32 000 B/s

# Minimum PCM data before we bother calling Whisper (≈1 second of audio)
MIN_PCM_BYTES: int = BYTES_PER_SEC

# RMS level below which a buffer is considered silence
SILENCE_RMS_THRESHOLD: float = 150.0


# ---------------------------------------------------------------------------
# Audio backend enum
# ---------------------------------------------------------------------------


class AudioBackend(Enum):
    """Available audio capture backends."""

    PULSEAUDIO = "pulseaudio"
    PIPEWIRE = "pipewire"
    PULSEAUDIO_ON_PIPEWIRE = "pulseaudio-on-pipewire"
    COREAUDIO = "coreaudio"  # macOS — ffmpeg avfoundation loopback capture


# ---------------------------------------------------------------------------
# Module-level helpers  (backend-agnostic — do NOT modify)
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
# Backend detection (static helpers)
# ---------------------------------------------------------------------------


def detect_audio_backend() -> AudioBackend:
    """Auto-detect the running audio subsystem.

    Detection order:
    1. ``pactl info`` → check for "on PipeWire" in Server Name
    2. ``pw-cli info`` → check if PipeWire daemon is responding
    3. ``pactl info`` → pure PulseAudio
    4. Fall back to PulseAudio if pactl exists on PATH

    On macOS the audio subsystem is always Core Audio; we capture system
    output through an ffmpeg avfoundation loopback device (BlackHole).
    """
    if is_macos():
        logger.info("Audio backend: Core Audio (macOS, ffmpeg avfoundation)")
        return AudioBackend.COREAUDIO

    # Check for PulseAudio-on-PipeWire via pactl
    try:
        result = subprocess.run(
            ["pactl", "info"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            stdout_lower = result.stdout.lower()
            if "server name" in stdout_lower and "pipewire" in stdout_lower:
                logger.info("Audio backend: PulseAudio-on-PipeWire (compat layer)")
                return AudioBackend.PULSEAUDIO_ON_PIPEWIRE
            if "server name" in stdout_lower:
                logger.info("Audio backend: Pure PulseAudio")
                return AudioBackend.PULSEAUDIO
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Check for native PipeWire
    try:
        result = subprocess.run(
            ["pw-cli", "info"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and "PipeWire" in result.stdout:
            logger.info("Audio backend: Native PipeWire")
            return AudioBackend.PIPEWIRE
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Check if pactl is at least on PATH (PulseAudio fallback)
    if shutil.which("pactl"):
        logger.info("Audio backend: PulseAudio (pactl on PATH, server status unknown)")
        return AudioBackend.PULSEAUDIO

    # Last resort
    logger.warning("No audio backend detected — will try PulseAudio on start()")
    return AudioBackend.PULSEAUDIO


def _check_pipewire_tools() -> bool:
    """Return True if native PipeWire recording tools are available."""
    has_pw_cat = shutil.which("pw-cat") is not None
    has_pw_record = shutil.which("pw-record") is not None
    return has_pw_cat or has_pw_record


# ---------------------------------------------------------------------------
# AudioPipeline
# ---------------------------------------------------------------------------


class AudioPipeline:
    """
    Captures system audio from the default monitor source and transcribes
    it using the OpenAI Whisper API.

    Backend selection
    -----------------
    The ``backend`` parameter accepts ``"auto"`` (default), ``"pulseaudio"``,
    or ``"pipewire"``.  When set to ``"auto"``, the backend is detected at
    init time using ``detect_audio_backend()``.  Set it explicitly to force
    a particular capture path.

    Threading model
    ---------------
    ``start()`` spawns a single daemon thread (``AudioPipelineThread``) that
    reads raw PCM from the capture subprocess's stdout into ``_pcm_buf``.
    Every ``buffer_seconds`` the captured PCM is flushed: wrapped in WAV and
    sent to Whisper.  All buffer access is protected by ``_lock``.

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
        backend: str = "auto",
        on_transcript: Callable[[str], None] | None = None,
        on_transcribing: Callable[[], None] | None = None,
        device_name: str = DEFAULT_MACOS_AUDIO_DEVICE,
    ):
        self._api_key = api_key
        self._buffer_seconds = buffer_seconds
        self._on_transcript = on_transcript
        self._on_transcribing = on_transcribing
        # macOS: name of the avfoundation loopback device to capture from.
        self._device_name = device_name

        # Resolve backend
        if backend == "auto":
            self._backend = detect_audio_backend()
        else:
            try:
                self._backend = AudioBackend(backend)
            except ValueError:
                logger.warning(
                    "Unknown audio backend '%s' — falling back to auto-detection.",
                    backend,
                )
                self._backend = detect_audio_backend()

        # Validate tools for the selected backend
        if self._backend == AudioBackend.PIPEWIRE and not _check_pipewire_tools():
            logger.warning(
                "PipeWire backend selected but pw-cat/pw-record not found — "
                "will attempt fallback to PulseAudio compat at start()."
            )

        self._client = openai.OpenAI(api_key=api_key)

        self._lock = threading.Lock()
        self._pcm_buf = bytearray()  # raw PCM accumulator
        self._full_transcript: list[str] = []

        self._running = False
        self._capture_proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

        logger.info(
            "AudioPipeline initialised — backend: %s, buffer: %ds",
            self._backend.value,
            self._buffer_seconds,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def backend(self) -> AudioBackend:
        """The resolved audio backend in use."""
        return self._backend

    def start(self) -> None:
        """Begin audio capture and the continuous transcription loop."""
        if self._running:
            return
        monitor_source = self._get_monitor_source()
        self._running = True
        self._capture_proc = self._start_capture(monitor_source)
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(monitor_source,),
            daemon=True,
            name="AudioPipelineThread",
        )
        self._thread.start()
        logger.info(
            "AudioPipeline started — backend: %s, source: %s",
            self._backend.value,
            monitor_source,
        )

    def stop(self) -> None:
        """Stop audio capture and clean up the capture subprocess."""
        self._running = False
        if self._capture_proc:
            self._capture_proc.terminate()
            try:
                self._capture_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._capture_proc.kill()
            self._capture_proc = None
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
    # Monitor source discovery
    # ------------------------------------------------------------------

    def _get_monitor_source(self) -> str:
        """Return the monitor source name for the default audio sink.

        Uses ``pactl`` (works for PulseAudio, PulseAudio-on-PipeWire,
        and PipeWire-with-pulse-compat).  When pactl is unavailable
        (pure PipeWire), uses ``pw-cli`` to discover the monitor node.

        On macOS (Core Audio) the "monitor source" is the avfoundation
        input specifier ``":<index>"`` of the loopback device.
        """
        if self._backend == AudioBackend.COREAUDIO:
            return self._find_avfoundation_input()

        # Primary path: pactl (covers PA, PA-on-PW, PW-with-compat)
        try:
            result = subprocess.run(
                ["pactl", "get-default-sink"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                sink = result.stdout.strip()
                return sink + ".monitor"
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

        # Fallback for pure PipeWire without pulse compat
        if self._backend == AudioBackend.PIPEWIRE:
            pw_sink = self._get_pipewire_default_sink()
            if pw_sink:
                return pw_sink + ".monitor"

        raise RuntimeError(
            "Could not discover audio monitor source. "
            "Install pulseaudio-utils (pactl) or ensure PipeWire is running:\n"
            "  sudo apt install pulseaudio-utils    # Debian/Ubuntu/Mint\n"
            "  sudo dnf install pulseaudio-utils    # Fedora"
        )

    def _get_pipewire_default_sink(self) -> str | None:
        """Discover the default audio sink via native PipeWire metadata.

        Returns the sink node name (e.g. "alsa_output.pci-...") or None.
        """
        # Try wpctl (WirePlumber) first — most common on modern distros.
        # `wpctl inspect @DEFAULT_AUDIO_SINK@` resolves the default sink's
        # node.name directly, so there's no need to parse `wpctl status`.
        result2 = self._run_cmd(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
            check=False,
        )
        if result2 and result2.returncode == 0:
            for line in result2.stdout.splitlines():
                if "node.name" in line:
                    val = line.split("=", 1)[-1].strip().strip('"')
                    if val:
                        return val

        # Try pw-metadata
        result = self._run_cmd(
            ["pw-metadata", "0", "default.audio.sink"],
            check=False,
        )
        if result and result.returncode == 0:
            for line in result.stdout.splitlines():
                parts = line.strip().split()
                # pw-metadata output typically has name/value pairs
                for part in parts:
                    if "alsa_output" in part or "bluez" in part:
                        return part.strip('"').strip("'")

        # Try pw-dump to find the default sink
        result = self._run_cmd(["pw-dump"], check=False)
        if result and result.returncode == 0:
            import json

            try:
                data = json.loads(result.stdout)
                for obj in data:
                    props = obj.get("info", {}).get("props", {})
                    node_name = props.get("node.name", "")
                    media_class = props.get("media.class", "")
                    if media_class == "Audio/Sink" and node_name:
                        return node_name
            except (json.JSONDecodeError, KeyError, TypeError):
                pass

        return None

    def _find_avfoundation_input(self) -> str:
        """Resolve the avfoundation input specifier for the macOS loopback device.

        Returns ``":<index>"`` (video=none, audio=<index>) for the configured
        device name, preferring an exact-ish name match and falling back to any
        recognised loopback device (BlackHole/Loopback/Soundflower).
        """
        devices = list_avfoundation_audio_devices()

        # 1. Match the configured device name (case-insensitive substring).
        target = self._device_name.lower()
        for idx, name in devices:
            if target in name.lower():
                logger.info("macOS audio capture device: [%d] %s", idx, name)
                return f":{idx}"

        # 2. Fall back to any known loopback device.
        loopback = find_loopback_audio_device(devices)
        if loopback is not None:
            idx, name = loopback
            logger.info("macOS audio capture device (fallback loopback): [%d] %s", idx, name)
            return f":{idx}"

        raise RuntimeError(
            f"No avfoundation loopback audio device matching '{self._device_name}' found.\n"
            "Install BlackHole and route system output to it:\n"
            "  brew install blackhole-2ch\n"
            "Then create a Multi-Output Device (Audio MIDI Setup) that includes "
            "both your speakers and BlackHole, and select it as the system output."
        )

    # ------------------------------------------------------------------
    # Capture subprocess (dispatched by backend)
    # ------------------------------------------------------------------

    def _start_capture(self, monitor_source: str) -> subprocess.Popen:
        """Launch the appropriate capture subprocess for the current backend.

        Routes to ``_start_pulse_capture``, ``_start_pipewire_capture``, or
        ``_start_avfoundation_capture`` (macOS).
        """
        if self._backend == AudioBackend.COREAUDIO:
            return self._start_avfoundation_capture(monitor_source)

        if self._backend == AudioBackend.PIPEWIRE and _check_pipewire_tools():
            try:
                return self._start_pipewire_capture(monitor_source)
            except Exception as e:
                logger.warning(
                    "PipeWire native capture failed: %s — falling back to PulseAudio.", e
                )

        # Default / fallback: PulseAudio (native or compat layer)
        return self._start_pulse_capture(monitor_source)

    def _start_pulse_capture(self, monitor_source: str) -> subprocess.Popen:
        """Launch ffmpeg writing raw 16-bit LE mono PCM to stdout.

        Uses ``-f pulse`` PulseAudio input.  ``-f s16le`` (raw PCM, no
        container) means every byte piped out is usable audio data — there
        is no WAV header to worry about when we reset the accumulation
        buffer between flush intervals.
        """
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "pulse",
            "-i",
            monitor_source,
            "-ac",
            str(CHANNELS),
            "-ar",
            str(SAMPLE_RATE),
            "-f",
            "s16le",  # raw PCM — no RIFF/WAV wrapper
            "pipe:1",
            "-loglevel",
            "quiet",
        ]
        logger.debug("Starting PulseAudio capture: %s", " ".join(cmd))
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def _start_pipewire_capture(self, monitor_source: str) -> subprocess.Popen:
        """Launch pw-cat writing raw 16-bit LE mono PCM to stdout.

        Uses PipeWire's native ``pw-cat --record`` tool.  Output format
        is identical to the PulseAudio path: raw s16 LE mono PCM.
        """
        # Prefer pw-cat over pw-record (pw-cat is more universal)
        if shutil.which("pw-cat"):
            cmd = [
                "pw-cat",
                "--record",
                "--rate",
                str(SAMPLE_RATE),
                "--channels",
                str(CHANNELS),
                "--format",
                "s16",
                "--target",
                monitor_source,
                "-",  # stdout
            ]
        elif shutil.which("pw-record"):
            cmd = [
                "pw-record",
                "--rate",
                str(SAMPLE_RATE),
                "--channels",
                str(CHANNELS),
                "--format",
                "s16",
                "--target",
                monitor_source,
                "-",  # stdout
            ]
        else:
            raise RuntimeError(
                "No PipeWire recording tool found. Install pipewire-utils or pipewire-jack."
            )

        logger.debug("Starting PipeWire capture: %s", " ".join(cmd))
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def _start_avfoundation_capture(self, monitor_source: str) -> subprocess.Popen:
        """Launch ffmpeg capturing system audio on macOS via avfoundation.

        ``monitor_source`` is the avfoundation input specifier ``":<index>"``
        produced by :meth:`_find_avfoundation_input`.  Output format is the
        same raw 16-bit LE mono PCM as the other backends.
        """
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "avfoundation",
            "-i",
            monitor_source,
            "-ac",
            str(CHANNELS),
            "-ar",
            str(SAMPLE_RATE),
            "-f",
            "s16le",  # raw PCM — no RIFF/WAV wrapper
            "pipe:1",
            "-loglevel",
            "quiet",
        ]
        logger.debug("Starting avfoundation capture: %s", " ".join(cmd))
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    # ------------------------------------------------------------------
    # Capture loop (backend-agnostic)
    # ------------------------------------------------------------------

    def _capture_loop(self, monitor_source: str) -> None:
        """Background thread: read PCM chunks from capture subprocess, flush on interval."""
        READ_SIZE = 8192  # ~0.25 s per read at 16 kHz mono 16-bit
        deadline = time.monotonic() + self._buffer_seconds

        while self._running:
            proc = self._capture_proc
            # Restart capture if it died unexpectedly (or was never started).
            if proc is None or proc.poll() is not None:
                logger.warning("Capture process died — attempting restart…")
                try:
                    proc = self._start_capture(monitor_source)
                    self._capture_proc = proc
                except Exception as e:
                    logger.error(f"Capture restart failed: {e}")
                    self._running = False
                    break

            if proc.stdout is None:
                logger.error("Capture process has no stdout pipe — stopping.")
                break

            try:
                chunk = proc.stdout.read(READ_SIZE)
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
            buf.name = "audio.wav"  # openai v2 requires .name to detect MIME type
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

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _run_cmd(
        cmd: list[str],
        check: bool = False,
        timeout: float = 5.0,
    ) -> subprocess.CompletedProcess | None:
        """Run a command and return the CompletedProcess, or None on failure."""
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=check,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, PermissionError):
            return None
