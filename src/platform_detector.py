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
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class AudioBackend(Enum):
    """Detected audio subsystem."""
    PULSEAUDIO = "pulseaudio"
    PIPEWIRE = "pipewire"
    PULSEAUDIO_ON_PIPEWIRE = "pulseaudio-on-pipewire"
    ALSA_ONLY = "alsa-only"
    UNKNOWN = "unknown"


class DisplayServer(Enum):
    """Detected display server protocol."""
    X11 = "x11"
    WAYLAND = "wayland"
    UNKNOWN = "unknown"


def current_display_server() -> DisplayServer:
    """Cheap, dependency-free display-server probe (environment only).

    Reads ``XDG_SESSION_TYPE`` / ``WAYLAND_DISPLAY`` / ``DISPLAY`` without
    spawning any subprocess, so it is safe to call from hot paths and from
    modules that must not pull in the full :class:`PlatformDetector` scan.

    Note: under XWayland a process may see ``DISPLAY`` set even though the
    session is Wayland; we therefore trust ``XDG_SESSION_TYPE`` and
    ``WAYLAND_DISPLAY`` first.
    """
    session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session_type == "wayland":
        return DisplayServer.WAYLAND
    if session_type == "x11":
        return DisplayServer.X11
    if os.environ.get("WAYLAND_DISPLAY"):
        return DisplayServer.WAYLAND
    if os.environ.get("DISPLAY"):
        return DisplayServer.X11
    return DisplayServer.UNKNOWN


def is_wayland() -> bool:
    """True when the active session is Wayland (env-only probe)."""
    return current_display_server() is DisplayServer.WAYLAND


def is_x11() -> bool:
    """True when the active session is X11 (env-only probe)."""
    return current_display_server() is DisplayServer.X11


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
    os_id: str = "unknown"                # e.g. "ubuntu", "linuxmint", "debian"
    os_name: str = "Unknown Linux"        # e.g. "Ubuntu 22.04.5 LTS"
    os_version: str = ""                  # e.g. "22.04"

    # Display
    display_server: DisplayServer = DisplayServer.UNKNOWN

    # Audio
    audio_backend: AudioBackend = AudioBackend.UNKNOWN
    audio_backend_details: str = ""       # Human-readable extra info

    # GPU
    gpu_type: GpuType = GpuType.UNKNOWN
    gpu_vendor: str = ""                  # "nvidia", "amd", "intel", etc.
    gpu_model: str = ""                   # Human-readable model string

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
        "maim", "scrot", "import",          # X11
        "grim", "slurp", "spectacle",       # Wayland / KDE
        "gnome-screenshot", "flameshot",    # DE-agnostic
    ]

    # General utilities to probe for
    _UTILITY_CANDIDATES: list[str] = [
        "xprop", "wmctrl", "xdotool",       # X11 window management
        "xrandr",                            # X11 display info
        "wlr-randr",                         # Wayland display info
        "notify-send", "zenity",             # Desktop notifications / dialogs
        "dbus-send",                         # D-Bus messaging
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
        info.available_screenshot_tools = self._probe_tools(
            self._SCREENSHOT_CANDIDATES
        )
        info.missing_screenshot_tools = [
            t for t in self._SCREENSHOT_CANDIDATES
            if t not in info.available_screenshot_tools
        ]
        info.available_utilities = self._probe_tools(self._UTILITY_CANDIDATES)

        logger.info("Platform detection complete: %s", info)
        return info

    # ------------------------------------------------------------------
    # OS detection
    # ------------------------------------------------------------------

    def _detect_os(self, info: PlatformInfo) -> None:
        """Parse /etc/os-release to populate OS fields."""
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

    # ------------------------------------------------------------------
    # Display server detection
    # ------------------------------------------------------------------

    def _detect_display_server(self) -> DisplayServer:
        """Detect X11 vs Wayland via environment variables."""
        server = current_display_server()
        if server is DisplayServer.UNKNOWN:
            logger.warning("Could not detect display server — assuming unknown.")
        return server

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

    # ------------------------------------------------------------------
    # GPU detection
    # ------------------------------------------------------------------

    def _detect_gpu(self) -> tuple[GpuType, str, str]:
        """Detect GPU vendor, type, and model.

        Uses ``lspci`` for enumeration and ``glxinfo`` / ``vulkaninfo``
        for active renderer information.
        """
        result = self._run(["lspci"], check=False)
        if result is None:
            return GpuType.UNKNOWN, "", ""

        gpu_lines = [
            line.strip() for line in result.stdout.splitlines()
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
                if ("amd " in low or "amd/" in low or "amd\t" in low
                        or low.endswith("amd") or "radeon" in low
                        or "ati technologies" in low or "ati mobility" in low
                        or "ati rage" in low or "advanced micro devices" in low):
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
            return ("amd " in low or "amd/" in low or low.endswith("amd")
                    or "amd ryzen" in low or "amd a-series" in low
                    or "amd e-series" in low) and "radeon" not in low

        def _is_amd_discrete(line: str) -> bool:
            """AMD discrete — Radeon card."""
            return "radeon" in line.lower()

        has_integrated = any(
            "intel" in line.lower() or _is_amd_apu(line) for line in gpu_lines
        )
        has_discrete = any(
            "nvidia" in line.lower() or _is_amd_discrete(line) for line in gpu_lines
        )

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
    ) -> Optional[subprocess.CompletedProcess]:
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
    def _run_quiet(cmd: list[str], timeout: float = 3.0) -> Optional[str]:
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
# Module-level convenience
# ---------------------------------------------------------------------------

_detector: Optional[PlatformDetector] = None
_cached_info: Optional[PlatformInfo] = None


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
