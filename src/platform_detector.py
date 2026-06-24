"""
Platform detection module for Ghost Assistant.

Detects OS, display server, audio backend, GPU type, and available
system utilities. Used at startup to adapt behaviour to the host
environment.
"""

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

logger = logging.getLogger(__name__)


def is_macos() -> bool:
    """Return True when running on macOS (Darwin)."""
    return sys.platform == "darwin"


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class AudioBackend(Enum):
    """Detected audio subsystem."""

    PULSEAUDIO = "pulseaudio"
    PIPEWIRE = "pipewire"
    PULSEAUDIO_ON_PIPEWIRE = "pulseaudio-on-pipewire"
    ALSA_ONLY = "alsa-only"
    COREAUDIO = "coreaudio"  # macOS — capture via ffmpeg avfoundation (BlackHole)
    UNKNOWN = "unknown"


class DisplayServer(Enum):
    """Detected display server protocol."""

    X11 = "x11"
    WAYLAND = "wayland"
    QUARTZ = "quartz"  # macOS native windowing (Cocoa/Quartz)
    UNKNOWN = "unknown"


class GpuType(Enum):
    """GPU classification for stealth strategy selection."""

    INTEGRATED = "integrated"
    DISCRETE = "discrete"
    HYBRID = "hybrid"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# PlatformInfo dataclass
# ---------------------------------------------------------------------------


@dataclass
class PlatformInfo:
    """Snapshot of the host platform capabilities detected at startup."""

    # Operating system
    os_id: str = "unknown"  # e.g. "ubuntu", "linuxmint", "debian"
    os_name: str = "Unknown Linux"  # e.g. "Ubuntu 22.04.5 LTS"
    os_version: str = ""  # e.g. "22.04"

    # Display
    display_server: DisplayServer = DisplayServer.UNKNOWN

    # Audio
    audio_backend: AudioBackend = AudioBackend.UNKNOWN
    audio_backend_details: str = ""  # Human-readable extra info

    # GPU
    gpu_type: GpuType = GpuType.UNKNOWN
    gpu_vendor: str = ""  # "nvidia", "amd", "intel", etc.
    gpu_model: str = ""  # Human-readable model string

    # Tool availability
    available_screenshot_tools: list[str] = field(default_factory=list)
    available_utilities: list[str] = field(default_factory=list)
    missing_screenshot_tools: list[str] = field(default_factory=list)

    # Kernel / arch
    kernel: str = ""
    arch: str = ""

    def __repr__(self) -> str:
        return (
            f"PlatformInfo(os={self.os_id} {self.os_version}, "
            f"display={self.display_server.value}, "
            f"audio={self.audio_backend.value}, "
            f"gpu={self.gpu_type.value}/{self.gpu_vendor})"
        )


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------


class PlatformDetector:
    """Detect and cache platform information at startup.

    Usage::

        detector = PlatformDetector()
        info = detector.detect()
        print(info.os_id, info.audio_backend)
    """

    # Screenshot tools to probe for (X11 first, then Wayland)
    _SCREENSHOT_CANDIDATES: list[str] = [
        "maim",
        "scrot",
        "import",  # X11
        "grim",
        "slurp",
        "spectacle",  # Wayland / KDE
        "gnome-screenshot",
        "flameshot",  # DE-agnostic
        "screencapture",  # macOS built-in
    ]

    # General utilities to probe for
    _UTILITY_CANDIDATES: list[str] = [
        "xprop",
        "wmctrl",
        "xdotool",  # X11 window management
        "xrandr",  # X11 display info
        "wlr-randr",  # Wayland display info
        "notify-send",
        "zenity",  # Desktop notifications / dialogs
        "dbus-send",  # D-Bus messaging
    ]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def detect(self) -> PlatformInfo:
        """Run full platform detection and return a PlatformInfo snapshot."""
        info = PlatformInfo()

        # OS
        self._detect_os(info)

        # Kernel / arch
        info.kernel = self._run_quiet(["uname", "-r"]) or "unknown"
        info.arch = self._run_quiet(["uname", "-m"]) or "unknown"

        # Display server
        info.display_server = self._detect_display_server()

        # Audio backend
        info.audio_backend, info.audio_backend_details = self._detect_audio_backend()

        # GPU
        info.gpu_type, info.gpu_vendor, info.gpu_model = self._detect_gpu()

        # Tool availability
        info.available_screenshot_tools = self._probe_tools(self._SCREENSHOT_CANDIDATES)
        info.missing_screenshot_tools = [
            t for t in self._SCREENSHOT_CANDIDATES if t not in info.available_screenshot_tools
        ]
        info.available_utilities = self._probe_tools(self._UTILITY_CANDIDATES)

        logger.info("Platform detection complete: %s", info)
        return info

    # ------------------------------------------------------------------
    # OS detection
    # ------------------------------------------------------------------

    def _detect_os(self, info: PlatformInfo) -> None:
        """Populate OS fields from /etc/os-release (Linux) or sw_vers (macOS)."""
        if is_macos():
            self._detect_os_macos(info)
            return

        os_release = Path("/etc/os-release")
        if not os_release.exists():
            logger.warning("/etc/os-release not found — cannot identify OS.")
            return

        fields: dict[str, str] = {}
        try:
            for line in os_release.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                # Strip surrounding quotes
                val = val.strip().strip('"').strip("'")
                fields[key] = val
        except OSError as e:
            logger.warning("Failed to read /etc/os-release: %s", e)
            return

        info.os_id = fields.get("ID", "unknown")
        info.os_name = fields.get("PRETTY_NAME", fields.get("NAME", "Unknown Linux"))
        info.os_version = fields.get("VERSION_ID", "")

    def _detect_os_macos(self, info: PlatformInfo) -> None:
        """Populate OS fields on macOS via the ``sw_vers`` tool."""
        info.os_id = "macos"
        product = self._run_quiet(["sw_vers", "-productName"]) or "macOS"
        version = self._run_quiet(["sw_vers", "-productVersion"]) or ""
        info.os_version = version
        info.os_name = f"{product} {version}".strip()

    # ------------------------------------------------------------------
    # Display server detection
    # ------------------------------------------------------------------

    def _detect_display_server(self) -> DisplayServer:
        """Detect the native windowing system (Quartz on macOS, X11/Wayland on Linux)."""
        if is_macos():
            return DisplayServer.QUARTZ

        session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        if session_type == "wayland":
            return DisplayServer.WAYLAND
        if session_type == "x11":
            return DisplayServer.X11

        # Fallback: check for Wayland-specific env vars
        if os.environ.get("WAYLAND_DISPLAY"):
            return DisplayServer.WAYLAND
        if os.environ.get("DISPLAY"):
            return DisplayServer.X11

        logger.warning("Could not detect display server — assuming unknown.")
        return DisplayServer.UNKNOWN

    # ------------------------------------------------------------------
    # Audio backend detection
    # ------------------------------------------------------------------

    def _detect_audio_backend(self) -> tuple[AudioBackend, str]:
        """Probe the running audio subsystem.

        Priorities:
        1. Check if PipeWire server is running natively (``pw-cli info``)
        2. Check if PulseAudio-on-PipeWire via ``pactl info``
        3. Check for pure PulseAudio
        4. Fall back to ALSA-only
        """
        if is_macos():
            return self._detect_audio_backend_macos()

        is_pipewire_native = False
        pulse_on_pipewire = False
        pulse_running = False

        # 1. Probe native PipeWire
        result = self._run(["pw-cli", "info"], check=False)
        if result is not None and result.returncode == 0 and "PipeWire" in result.stdout:
            is_pipewire_native = True

        # 2. Probe pactl for PA-on-PW
        result = self._run(["pactl", "info"], check=False)
        if result is not None and result.returncode == 0:
            stdout = result.stdout.lower()
            if "server name" in stdout and "pipewire" in stdout:
                pulse_on_pipewire = True
            elif "server name" in stdout and "pulseaudio" in stdout:
                pulse_running = True
            elif "server string" in stdout:
                # pactl works — PulseAudio (or compat) is available
                pulse_running = True

        # 3. Determine the canonical backend
        if pulse_on_pipewire:
            details = "PulseAudio compatibility layer running on PipeWire"
            return AudioBackend.PULSEAUDIO_ON_PIPEWIRE, details

        if is_pipewire_native and not pulse_running:
            details = "Native PipeWire (no PulseAudio compatibility layer detected)"
            return AudioBackend.PIPEWIRE, details

        if pulse_running:
            details = "Pure PulseAudio server"
            return AudioBackend.PULSEAUDIO, details

        if is_pipewire_native and pulse_running:
            # PipeWire native + PulseAudio compat both available
            details = "PipeWire with PulseAudio compatibility layer"
            return AudioBackend.PULSEAUDIO_ON_PIPEWIRE, details

        # 4. Check if ALSA is at least present
        if Path("/proc/asound").exists():
            details = "ALSA available but no PulseAudio or PipeWire server detected"
            return AudioBackend.ALSA_ONLY, details

        return AudioBackend.UNKNOWN, "No audio subsystem detected"

    def _detect_audio_backend_macos(self) -> tuple[AudioBackend, str]:
        """macOS uses Core Audio; we capture system output via an ffmpeg
        avfoundation loopback device (BlackHole). Report whether such a
        device is present so the user gets an actionable hint at startup.
        """
        devices = list_avfoundation_audio_devices()
        loopback = find_loopback_audio_device(devices)
        if loopback is not None:
            idx, name = loopback
            return (
                AudioBackend.COREAUDIO,
                f"Core Audio via ffmpeg avfoundation (loopback device '{name}' at index {idx})",
            )
        return (
            AudioBackend.COREAUDIO,
            "Core Audio — no loopback device found; install BlackHole to capture system audio",
        )

    # ------------------------------------------------------------------
    # GPU detection
    # ------------------------------------------------------------------

    def _detect_gpu(self) -> tuple[GpuType, str, str]:
        """Detect GPU vendor, type, and model.

        Uses ``lspci`` for enumeration and ``glxinfo`` / ``vulkaninfo``
        for active renderer information.
        """
        if is_macos():
            return self._detect_gpu_macos()

        result = self._run(["lspci"], check=False)
        if result is None:
            return GpuType.UNKNOWN, "", ""

        gpu_lines = [
            line.strip()
            for line in result.stdout.splitlines()
            if any(tag in line.lower() for tag in ("vga", "3d", "display"))
        ]

        # Classify vendor — discrete GPU vendors take priority over integrated
        # (a hybrid system has both; the discrete card drives the display output)
        vendor = ""
        for line in gpu_lines:
            low = line.lower()
            if "nvidia" in low:
                vendor = "nvidia"
                break
        if not vendor:
            for line in gpu_lines:
                low = line.lower()
                if (
                    "amd " in low
                    or "amd/" in low
                    or "amd\t" in low
                    or low.endswith("amd")
                    or "radeon" in low
                    or "ati technologies" in low
                    or "ati mobility" in low
                    or "ati rage" in low
                    or "advanced micro devices" in low
                ):
                    vendor = "amd"
                    break
        if not vendor:
            for line in gpu_lines:
                low = line.lower()
                if "intel" in low:
                    vendor = "intel"
                    break
        if not vendor:
            vendor = "unknown"

        # Determine integrated vs discrete vs hybrid
        # Use word-boundary-aware vendor detection (same logic as above)
        def _is_amd_apu(line: str) -> bool:
            """AMD integrated (APU) — AMD without discrete GPU marker."""
            low = line.lower()
            return (
                "amd " in low
                or "amd/" in low
                or low.endswith("amd")
                or "amd ryzen" in low
                or "amd a-series" in low
                or "amd e-series" in low
            ) and "radeon" not in low

        def _is_amd_discrete(line: str) -> bool:
            """AMD discrete — Radeon card."""
            return "radeon" in line.lower()

        has_integrated = any("intel" in ln.lower() or _is_amd_apu(ln) for ln in gpu_lines)
        has_discrete = any("nvidia" in ln.lower() or _is_amd_discrete(ln) for ln in gpu_lines)

        # Check for hybrid (Optimus / AMD switchable)
        if has_integrated and has_discrete:
            gpu_type = GpuType.HYBRID
        elif has_discrete:
            gpu_type = GpuType.DISCRETE
        elif has_integrated:
            gpu_type = GpuType.INTEGRATED
        else:
            gpu_type = GpuType.UNKNOWN

        # Extract a human-readable model string from the first GPU line
        model = ""
        if gpu_lines:
            # lspci format: "00:02.0 VGA compatible controller: Intel ..."
            parts = gpu_lines[0].split(":", 2)
            if len(parts) >= 3:
                model = parts[2].strip()

        return gpu_type, vendor, model

    def _detect_gpu_macos(self) -> tuple[GpuType, str, str]:
        """Detect the GPU on macOS via ``system_profiler``.

        Apple Silicon and Intel-with-Iris machines are integrated; the GPU
        type only influenced the Linux compositor-bypass path (unused on
        macOS), so a best-effort classification is sufficient.
        """
        result = self._run(["system_profiler", "SPDisplaysDataType"], check=False)
        if result is None or result.returncode != 0:
            return GpuType.UNKNOWN, "", ""

        model = ""
        vendor = "unknown"
        for line in result.stdout.splitlines():
            stripped = line.strip()
            low = stripped.lower()
            if low.startswith("chipset model:"):
                model = stripped.split(":", 1)[1].strip()
            elif low.startswith("vendor:"):
                raw = stripped.split(":", 1)[1].strip().lower()
                if "apple" in raw:
                    vendor = "apple"
                elif "intel" in raw:
                    vendor = "intel"
                elif "amd" in raw or "ati" in raw:
                    vendor = "amd"
                elif "nvidia" in raw:
                    vendor = "nvidia"

        if vendor == "unknown" and model:
            low_model = model.lower()
            if "apple" in low_model:
                vendor = "apple"
            elif "intel" in low_model:
                vendor = "intel"
            elif "radeon" in low_model or "amd" in low_model:
                vendor = "amd"
            elif "nvidia" in low_model:
                vendor = "nvidia"

        # Apple Silicon and Intel iGPUs are integrated; discrete AMD/NVIDIA
        # cards (older Intel Macs) are the exception.
        if vendor in ("apple", "intel"):
            gpu_type = GpuType.INTEGRATED
        elif vendor in ("amd", "nvidia"):
            gpu_type = GpuType.DISCRETE
        else:
            gpu_type = GpuType.UNKNOWN

        return gpu_type, vendor, model

    # ------------------------------------------------------------------
    # Tool probing
    # ------------------------------------------------------------------

    def _probe_tools(self, candidates: list[str]) -> list[str]:
        """Return the subset of *candidates* that are on PATH."""
        available: list[str] = []
        for name in candidates:
            if shutil.which(name):
                available.append(name)
        return available

    # ------------------------------------------------------------------
    # Subprocess helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _run(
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
        except (FileNotFoundError, subprocess.TimeoutExpired, PermissionError) as e:
            logger.debug("Command %s failed: %s", cmd, e)
            return None

    @staticmethod
    def _run_quiet(cmd: list[str], timeout: float = 3.0) -> str | None:
        """Run a command and return stripped stdout, or None on failure."""
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return result.stdout.strip() if result.returncode == 0 else None
        except Exception:
            return None


# ---------------------------------------------------------------------------
# macOS avfoundation helpers
# ---------------------------------------------------------------------------

# Names that indicate a system-audio loopback device (case-insensitive).
_LOOPBACK_DEVICE_HINTS: tuple[str, ...] = ("blackhole", "loopback", "soundflower")


def list_avfoundation_audio_devices() -> list[tuple[int, str]]:
    """Enumerate ffmpeg avfoundation audio input devices on macOS.

    Returns a list of ``(index, name)`` tuples. ``ffmpeg`` prints the device
    listing to stderr and exits non-zero (because no real input was given),
    which is expected and not an error.
    """
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as e:
        logger.debug("avfoundation device listing failed: %s", e)
        return []

    return _parse_avfoundation_audio_devices(result.stderr)


def _parse_avfoundation_audio_devices(stderr: str) -> list[tuple[int, str]]:
    """Parse the audio section of ``ffmpeg -list_devices`` stderr output."""
    devices: list[tuple[int, str]] = []
    in_audio_section = False
    for line in stderr.splitlines():
        low = line.lower()
        if "avfoundation audio devices" in low:
            in_audio_section = True
            continue
        if "avfoundation video devices" in low:
            in_audio_section = False
            continue
        if not in_audio_section:
            continue
        # Lines look like: "[AVFoundation indev @ 0x..] [1] BlackHole 2ch"
        marker = line.find("] [")
        if marker == -1:
            continue
        rest = line[marker + 2 :]  # starts at "[<idx>] <name>"
        if not rest.startswith("[") or "]" not in rest:
            continue
        idx_str, _, name = rest[1:].partition("]")
        try:
            idx = int(idx_str.strip())
        except ValueError:
            continue
        devices.append((idx, name.strip()))
    return devices


def find_loopback_audio_device(
    devices: list[tuple[int, str]] | None = None,
) -> tuple[int, str] | None:
    """Return the first avfoundation audio device that looks like a loopback
    (BlackHole/Loopback/Soundflower), or None if none is present.
    """
    if devices is None:
        devices = list_avfoundation_audio_devices()
    for idx, name in devices:
        low = name.lower()
        if any(hint in low for hint in _LOOPBACK_DEVICE_HINTS):
            return idx, name
    return None


# ---------------------------------------------------------------------------
# Module-level convenience
# ---------------------------------------------------------------------------

_detector: PlatformDetector | None = None
_cached_info: PlatformInfo | None = None


def get_platform_info() -> PlatformInfo:
    """Return the cached PlatformInfo, detecting on first call."""
    global _detector, _cached_info
    if _cached_info is None:
        _detector = PlatformDetector()
        _cached_info = _detector.detect()
    return _cached_info


def reset_cache() -> None:
    """Clear cached platform info (useful in tests)."""
    global _cached_info, _detector
    _cached_info = None
    _detector = None
