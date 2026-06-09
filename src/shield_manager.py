"""
Shield Manager — LD_PRELOAD screen-capture shield integration.

Manages the ghost_shield.so build pipeline, provides browser launch commands
with LD_PRELOAD preloading, and reports combined three-layer defense status.

Three-layer screen-capture defense strategy
--------------------------------------------
1. **ghost_shield.so (LD_PRELOAD)** — intercepts XGetImage/XShmGetImage at the
   X11 protocol level and blanks the Ghost window region. Works on ANY GPU
   (integrated or discrete). This is the BEST layer.

2. **_NET_WM_BYPASS_COMPOSITOR** — asks the compositor to render Ghost on a
   hardware overlay plane (bypassing the composited framebuffer). Only works
   on discrete GPUs with available overlay planes (NVIDIA/AMD). Silently
   ignored on integrated graphics.

3. **Auto-hide on screen-share detection** — monitors for screen-capture
   activity (RECORD extension, window titles, PipeWire nodes, process args)
   and hides the window automatically. Reliable fallback for all GPUs.
"""

import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SHIELD_SO_FILENAME = "ghost_shield.so"
SHIELD_BOUNDS_FILE = "/tmp/.ghost-bounds"

# Map of browser nicknames → binary names (resolved via $PATH)
BROWSER_BINARIES: dict[str, str] = {
    "chromium":      "chromium",
    "google-chrome": "google-chrome",
    "firefox":       "firefox",
    "brave":         "brave-browser",
}

# Fallback binary names tried when the primary isn't found
BROWSER_FALLBACKS: dict[str, list[str]] = {
    "chromium":      ["chromium-browser"],
    "google-chrome": ["google-chrome-stable"],
    "brave":         ["brave"],
}

# Process-name fragments for apps capable of capturing/sharing the X11 screen.
# Used by :meth:`ShieldManager.find_unprotected_capturers` to warn the user
# when such an app is running WITHOUT the shield preloaded.  All are
# Chromium/Electron- or Xlib-based and therefore honour the LD_PRELOAD shield
# when launched through it.
CAPTURE_CAPABLE_PROCESSES: tuple[str, ...] = (
    "chrome", "chromium", "brave", "firefox", "msedge",
    "zoom", "teams", "slack", "discord", "webex",
    "obs", "vlc", "skypeforlinux",
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ShieldStatus:
    """Snapshot of all three screen-capture defense layers.

    Attributes:
        shield_active:      True if ghost_shield.so is loaded in a browser.
        shield_available:   True if the .so is built and ready (even if not
                            currently loaded).
        shield_so_path:     Absolute path to ghost_shield.so.
        compositor_bypass:  "ACTIVE" if discrete GPU with overlay planes,
                            "UNAVAILABLE" on integrated graphics.
        auto_hide:          "MONITORING" or "SHARING DETECTED".
    """
    shield_active:    bool = False
    shield_available: bool = False
    shield_so_path:   str  = ""
    compositor_bypass: str  = "UNKNOWN"
    auto_hide:         str  = "MONITORING"

    def shield_label(self) -> str:
        if self.shield_active:
            return "🛡️ ACTIVE"
        if self.shield_available:
            return "🛡️ INACTIVE"
        return "🛡️ UNAVAILABLE"

    def shield_color(self) -> str:
        """Return RGB tuple for the shield badge."""
        if self.shield_active:
            return (68, 170, 68)   # green
        if self.shield_available:
            return (85, 85, 119)   # grey
        return (68, 68, 68)        # dark grey

    def bypass_label(self) -> str:
        if "ACTIVE" in self.compositor_bypass:
            return "STEALTH ●"
        return "STEALTH"

    def bypass_color(self) -> str:
        if "ACTIVE" in self.compositor_bypass:
            return "#44aa44"
        return "#555555"

    def auto_hide_label(self) -> str:
        if self.auto_hide == "SHARING DETECTED":
            return "HIDDEN"
        return ""

    def auto_hide_color(self) -> str:
        if self.auto_hide == "SHARING DETECTED":
            return "#cc6600"
        return "#555555"


# ---------------------------------------------------------------------------
# ShieldManager
# ---------------------------------------------------------------------------

class ShieldManager:
    """Manages the ghost_shield.so LD_PRELOAD screen-capture shield.

    Responsibilities
    ----------------
    * Detect if ghost_shield.so exists and is a valid ELF shared object.
    * Auto-build it from ``src/ghost_shield.c`` if gcc + X11 headers are
      installed.
    * Generate LD_PRELOAD browser launch commands.
    * Check if the shield is loaded in any running browser process by
      scanning ``/proc/*/maps``.
    * Provide combined three-layer defense status for the UI.
    * Write ``/tmp/.ghost-bounds`` so the shield knows what to blank.
    """

    def __init__(self, project_root: Optional[Path] = None) -> None:
        """
        Args:
            project_root:
                Root directory of the Ghost Assistant project (containing
                ``ghost_shield.so`` and ``src/ghost_shield.c``).
                Defaults to the parent of the ``src/`` directory.
        """
        if project_root is None:
            project_root = Path(__file__).resolve().parent.parent
        self._project_root = Path(project_root)
        self._so_path: Path = self._project_root / SHIELD_SO_FILENAME
        self._source_path: Path = self._project_root / "src" / "ghost_shield.c"

    # ------------------------------------------------------------------
    # Build & availability
    # ------------------------------------------------------------------

    def is_built(self) -> bool:
        """Return True if ghost_shield.so exists and is a valid ELF shared object."""
        if not self._so_path.is_file():
            return False
        try:
            result = subprocess.run(
                ["file", str(self._so_path)],
                capture_output=True, text=True, timeout=5,
            )
            return "shared object" in result.stdout
        except Exception:
            return False

    @property
    def so_path(self) -> str:
        """Absolute path to ghost_shield.so as a string."""
        return str(self._so_path)

    @property
    def source_path(self) -> str:
        """Absolute path to the C source as a string."""
        return str(self._source_path)

    @staticmethod
    def is_gcc_available() -> bool:
        """Check if gcc is on $PATH."""
        return shutil.which("gcc") is not None

    def get_build_command(self) -> list[str]:
        """Return the gcc invocation to compile ghost_shield.so."""
        return [
            "gcc", "-shared", "-fPIC", "-O2",
            "-o", str(self._so_path),
            str(self._source_path),
            "-ldl", "-lX11", "-lXext", "-lXcomposite",
        ]

    def build(self) -> bool:
        """Compile ghost_shield.so from src/ghost_shield.c.

        Returns:
            ``True`` on success.

        Raises:
            FileNotFoundError: If gcc is not installed.
        """
        if not self.is_gcc_available():
            raise FileNotFoundError(
                "gcc is not installed. Install build dependencies:\n"
                "  sudo apt install gcc libx11-dev libxext-dev libxcomposite-dev"
            )
        if not self._source_path.is_file():
            logger.error("Shield source not found at %s", self._source_path)
            return False

        logger.info(
            "Building %s from %s ...", self._so_path.name, self._source_path
        )
        try:
            result = subprocess.run(
                self.get_build_command(),
                capture_output=True, text=True, timeout=30,
                cwd=str(self._project_root),
            )
            if result.returncode != 0:
                logger.error("Shield build failed:\n%s", result.stderr.rstrip())
                return False
            logger.info("ghost_shield.so built successfully.")
            return self.is_built()
        except subprocess.TimeoutExpired:
            logger.error("Shield build timed out.")
            return False
        except OSError as exc:
            logger.error("Shield build OS error: %s", exc)
            return False

    def ensure_built(self) -> bool:
        """Guarantee ghost_shield.so is available, building it if needed.

        Returns:
            ``True`` if the .so is ready to use.
        """
        if self.is_built():
            return True
        if not self._source_path.is_file():
            logger.warning("Shield source missing: %s", self._source_path)
            return False
        if not self.is_gcc_available():
            logger.warning(
                "gcc not installed — ghost_shield.so cannot be built.\n"
                "Install:  sudo apt install gcc libx11-dev libxext-dev "
                "libxcomposite-dev"
            )
            return False
        return self.build()

    # ------------------------------------------------------------------
    # Browser resolution & launch
    # ------------------------------------------------------------------

    @staticmethod
    def find_browser(browser: str) -> Optional[str]:
        """Resolve a browser nickname or path to its absolute binary path.

        Args:
            browser:
                One of ``"chromium"``, ``"google-chrome"``, ``"firefox"``,
                ``"brave"``, or an arbitrary path.

        Returns:
            Absolute binary path, or ``None`` if unresolvable.
        """
        # If a path was given, verify it exists
        if "/" in browser:
            p = Path(browser)
            return str(p.resolve()) if p.is_file() else None

        # Known nickname → binary name
        binary = BROWSER_BINARIES.get(browser, browser)
        found = shutil.which(binary)
        if found:
            return found

        # Fallback names
        for alt in BROWSER_FALLBACKS.get(browser, []):
            found = shutil.which(alt)
            if found:
                return found

        return None

    def get_launch_command(self, browser: str) -> list[str]:
        """Return the command to launch *browser* with LD_PRELOAD.

        The returned list is ready for :func:`subprocess.Popen` (program at
        index 0, no shell quoting needed).

        Args:
            browser: Nickname or path.

        Returns:
            ``[browser_path]`` — the environment is set separately via
            :meth:`get_launch_env`.

        Raises:
            FileNotFoundError: Browser binary not found.
            RuntimeError: If ghost_shield.so is not built.
        """
        if not self.is_built():
            raise RuntimeError(
                f"ghost_shield.so not found at {self._so_path}. "
                "Call ShieldManager.ensure_built() first."
            )
        binary = self.find_browser(browser)
        if not binary:
            raise FileNotFoundError(
                f"Browser '{browser}' not found. "
                f"Supported: {', '.join(BROWSER_BINARIES)}"
            )
        logger.info("Launching %s with shield (%s)", binary, self._so_path)
        return [binary]

    def get_launch_env(self) -> dict[str, str]:
        """Return ``os.environ`` extended with ``LD_PRELOAD`` pointing at the .so.

        Existing ``LD_PRELOAD`` entries are preserved (the shield is
        prepended).
        """
        env = os.environ.copy()
        existing = env.get("LD_PRELOAD", "")
        so = str(self._so_path)
        env["LD_PRELOAD"] = f"{so}:{existing}" if existing else so
        return env

    def launch_command(self, argv: list[str]) -> Optional[subprocess.Popen]:
        """Launch an arbitrary command with the shield preloaded.

        This is the aggressive-stealth entry point: it lets the user route
        *any* capture-capable application (Zoom, Teams, OBS, a browser, …)
        through ``ghost_shield.so`` so the Ghost window is blanked from its
        captures.

        Args:
            argv: Program and arguments. ``argv[0]`` is resolved via $PATH if
                it is a bare name.

        Returns:
            The detached :class:`~subprocess.Popen`, or ``None`` on failure.

        Raises:
            RuntimeError: If ghost_shield.so is not built.
        """
        if not argv:
            logger.error("launch_command called with empty argv.")
            return None
        if not self.is_built():
            raise RuntimeError(
                f"ghost_shield.so not found at {self._so_path}. "
                "Call ShieldManager.ensure_built() first."
            )
        binary = shutil.which(argv[0]) or argv[0]
        cmd = [binary, *argv[1:]]
        env = self.get_launch_env()
        try:
            logger.info("Launching shielded command: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            logger.info("Shielded process PID %d started.", proc.pid)
            return proc
        except (FileNotFoundError, OSError) as exc:
            logger.error("Cannot launch shielded command '%s': %s", argv[0], exc)
            return None

    def find_unprotected_capturers(self) -> list[str]:
        """Return names of capture-capable apps running WITHOUT the shield.

        Scans ``/proc`` for processes whose command matches
        :data:`CAPTURE_CAPABLE_PROCESSES` and checks whether the shield .so is
        mapped into each.  Any that are running but unshielded can still see
        the Ghost window on X11, so the orchestrator surfaces them as a
        warning.

        Returns a sorted, de-duplicated list of process names.  Best-effort:
        returns ``[]`` if ``/proc`` is unavailable (non-Linux) or on error.
        """
        so = str(self._so_path)
        proc_root = Path("/proc")
        if not proc_root.is_dir():
            return []

        unprotected: set[str] = set()
        for pid_dir in proc_root.iterdir():
            if not pid_dir.name.isdigit():
                continue
            try:
                comm = (pid_dir / "comm").read_text().strip().lower()
            except (OSError, ValueError):
                continue
            match = next(
                (kw for kw in CAPTURE_CAPABLE_PROCESSES if kw in comm), None
            )
            if not match:
                continue
            try:
                maps = (pid_dir / "maps").read_text()
            except (OSError, ValueError):
                # Can't read maps (permissions / race) — assume unshielded.
                unprotected.add(comm)
                continue
            if so not in maps:
                unprotected.add(comm)
        return sorted(unprotected)

    def launch_browser(self, browser: str) -> Optional[subprocess.Popen]:
        """Launch *browser* with the shield preloaded in a detached process.

        Returns the :class:`~subprocess.Popen` handle, or ``None`` on
        failure.
        """
        try:
            cmd = self.get_launch_command(browser)
            env = self.get_launch_env()
            logger.info("Launching shielded browser: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,   # detach so closing Ghost doesn't kill browser
            )
            logger.info("Browser PID %d started with shield.", proc.pid)
            return proc
        except (FileNotFoundError, RuntimeError) as exc:
            logger.error("Cannot launch browser: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Runtime status
    # ------------------------------------------------------------------

    def is_active(self) -> bool:
        """Check if ghost_shield.so is loaded in any running browser.

        Scans ``/proc/*/maps`` for the shield .so path.  This is the
        ground-truth check — if any browser process has the library mapped,
        the shield is operational.

        Note: requires read access to ``/proc/*/maps`` (no root needed).
        """
        so = str(self._so_path)
        try:
            # Use shell glob to expand /proc/*/maps — cheaper than a Python walk.
            result = subprocess.run(
                f'grep -lFq "{so}" /proc/*/maps 2>/dev/null',
                capture_output=True, timeout=5,
                shell=True, executable="/bin/bash",
            )
            return result.returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------------
    # GPU / compositor bypass detection
    # ------------------------------------------------------------------

    @staticmethod
    def _check_compositor_bypass() -> str:
        """Determine whether hardware overlay planes are likely available.

        Returns:
            ``"ACTIVE (discrete GPU)"`` if a discrete GPU is present,
            ``"UNAVAILABLE (integrated GPU)"`` otherwise.
        """
        try:
            result = subprocess.run(
                ["lspci"],
                capture_output=True, text=True, timeout=5,
            )
            output = result.stdout.lower()
            discrete_keywords = [
                "nvidia", "radeon", "geforce", "quadro", "rtx",
            ]
            if any(kw in output for kw in discrete_keywords):
                return "ACTIVE (discrete GPU)"
            return "UNAVAILABLE (integrated GPU)"
        except Exception:
            return "UNKNOWN"

    # ------------------------------------------------------------------
    # Combined status
    # ------------------------------------------------------------------

    def get_status(self, auto_hide_state: str = "MONITORING") -> ShieldStatus:
        """Return a full three-layer defense snapshot.

        Args:
            auto_hide_state:
                The current state from the screen-share monitor
                (``"MONITORING"`` or ``"SHARING DETECTED"``).

        Returns:
            :class:`ShieldStatus` with current truth for every layer.
        """
        return ShieldStatus(
            shield_active=self.is_built() and self.is_active(),
            shield_available=self.is_built(),
            shield_so_path=str(self._so_path),
            compositor_bypass=self._check_compositor_bypass(),
            auto_hide=auto_hide_state,
        )

    # ------------------------------------------------------------------
    # Bounds file management
    # ------------------------------------------------------------------

    @staticmethod
    def write_bounds(x: int, y: int, w: int, h: int) -> None:
        """Write Ghost window geometry to ``/tmp/.ghost-bounds``.

        The shield reads this file on every XGetImage call.  The format is
        four space-separated integers: ``x y w h``.

        When *w* ≤ 0 or *h* ≤ 0 the shield blanks nothing.
        """
        try:
            with open(SHIELD_BOUNDS_FILE, "w") as f:
                f.write(f"{x} {y} {w} {h}")
        except OSError as exc:
            logger.debug("Failed to write shield bounds: %s", exc)

    @staticmethod
    def clear_bounds() -> None:
        """Set bounds to zero so the shield blanks no region."""
        ShieldManager.write_bounds(0, 0, 0, 0)
