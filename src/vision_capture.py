"""
Screenshot capture module for Ghost Assistant.

Captures screenshots using the best available tool for the active display
server and prepares them as base64-encoded strings for LLM consumption.

Display-server awareness
------------------------
X11 and Wayland expose entirely different screenshot tooling:

  * **X11**     — ``maim`` (preferred), ``scrot``, ImageMagick ``import``.
  * **Wayland** — ``grim`` (+ ``slurp`` for region selection, wlroots: Sway/
    Hyprland), ``spectacle`` (KDE Plasma), ``gnome-screenshot`` (GNOME).

The active display server is detected via :func:`platform_detector.current_display_server`
and the candidate list is ordered accordingly.  When the server is unknown
(e.g. a headless CI box) both tool sets are probed so tests still find any
installed tool.
"""

import base64
import io
import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image

from src.platform_detector import DisplayServer, current_display_server

logger = logging.getLogger(__name__)


@dataclass
class CaptureResult:
    success: bool
    filepath: str
    base64_data: str
    timestamp: str


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------
#
# Each entry describes how to build the capture command for a given tool.
# ``region`` builders may rely on a companion selector (e.g. grim needs slurp).

@dataclass(frozen=True)
class _ScreenshotTool:
    name: str
    server: DisplayServer
    # Build the argv list. region=True → interactive region selection.
    build: Callable[[str, bool], Optional[list[str]]]
    # Extra binaries that must also be present for region selection to work.
    region_requires: tuple[str, ...] = ()


def _maim_cmd(path: str, region: bool) -> list[str]:
    if region:
        return ["maim", "--select", "--format=png", path]
    return ["maim", "--format=png", path]


def _scrot_cmd(path: str, region: bool) -> list[str]:
    return ["scrot", "-s", path] if region else ["scrot", path]


def _import_cmd(path: str, region: bool) -> list[str]:
    # ImageMagick: interactive selection is the default; root window for full.
    return ["import", path] if region else ["import", "-window", "root", path]


def _grim_cmd(path: str, region: bool) -> Optional[list[str]]:
    # grim captures the full output; region selection is delegated to slurp.
    if region:
        if not shutil.which("slurp"):
            return None
        geom = subprocess.run(
            ["slurp"], capture_output=True, text=True, timeout=60,
        )
        sel = geom.stdout.strip()
        if geom.returncode != 0 or not sel:
            return None   # user cancelled selection
        return ["grim", "-g", sel, path]
    return ["grim", path]


def _spectacle_cmd(path: str, region: bool) -> list[str]:
    # -b background, -n no notification, -o output file. -r region, -f full.
    mode = "-r" if region else "-f"
    return ["spectacle", "-b", "-n", mode, "-o", path]


def _gnome_screenshot_cmd(path: str, region: bool) -> list[str]:
    # -a interactive area selection, -f file. Full screen otherwise.
    if region:
        return ["gnome-screenshot", "-a", "-f", path]
    return ["gnome-screenshot", "-f", path]


_X11_TOOLS = [
    _ScreenshotTool("maim", DisplayServer.X11, _maim_cmd),
    _ScreenshotTool("scrot", DisplayServer.X11, _scrot_cmd),
    _ScreenshotTool("import", DisplayServer.X11, _import_cmd),
]

_WAYLAND_TOOLS = [
    _ScreenshotTool("grim", DisplayServer.WAYLAND, _grim_cmd, region_requires=("slurp",)),
    _ScreenshotTool("spectacle", DisplayServer.WAYLAND, _spectacle_cmd),
    _ScreenshotTool("gnome-screenshot", DisplayServer.WAYLAND, _gnome_screenshot_cmd),
]

_TOOLS_BY_NAME = {t.name: t for t in (_X11_TOOLS + _WAYLAND_TOOLS)}


class VisionCapture:
    """
    Captures screenshots using the best available tool for the display server.
    Resizes large images and converts to base64 for LLM APIs.
    """

    # Legacy X11 ordering kept for backwards compatibility / introspection.
    _TOOLS = ["maim", "scrot", "import"]

    def __init__(
        self,
        save_dir: str = "/tmp/ghost_screenshots",
        max_dimension: int = 1920,
        display_server: Optional[DisplayServer] = None,
    ):
        self._save_dir = save_dir
        self._max_dimension = max_dimension
        self._latest_filepath: Optional[str] = None
        self._latest_base64: Optional[str] = None
        self._display_server = display_server or current_display_server()

        os.makedirs(save_dir, exist_ok=True)
        self._tool = self._detect_tool()
        if self._tool:
            logger.info(
                "Screenshot tool: %s (display server: %s)",
                self._tool, self._display_server.value,
            )
        else:
            logger.warning(
                "No screenshot tool found for %s. "
                "Install:  X11 → maim/scrot;  Wayland → grim+slurp / spectacle / "
                "gnome-screenshot.",
                self._display_server.value,
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def capture_fullscreen(self) -> CaptureResult:
        """Capture the full screen and return a CaptureResult."""
        filepath = self._new_filepath()
        return self._capture(filepath, region=False)

    def capture_region(self) -> CaptureResult:
        """
        Open an interactive region selector and capture the selected area.
        Returns CaptureResult(success=False) if the user cancels (ESC).
        """
        filepath = self._new_filepath()
        return self._capture(filepath, region=True)

    def get_latest_base64(self) -> Optional[str]:
        """Return the base64 string of the most recent successful capture."""
        return self._latest_base64

    def get_latest_path(self) -> Optional[str]:
        """Return the file path of the most recent successful capture."""
        return self._latest_filepath

    # ------------------------------------------------------------------
    # Tool selection
    # ------------------------------------------------------------------

    def _candidate_tools(self) -> list[_ScreenshotTool]:
        """Return screenshot tools ordered by suitability for the display server."""
        if self._display_server is DisplayServer.WAYLAND:
            return _WAYLAND_TOOLS + _X11_TOOLS   # X11 tools work under XWayland too
        if self._display_server is DisplayServer.X11:
            return _X11_TOOLS
        # Unknown: probe X11 first (matches legacy behaviour), then Wayland.
        return _X11_TOOLS + _WAYLAND_TOOLS

    def _detect_tool(self) -> Optional[str]:
        """Return the name of the first available screenshot tool, or None."""
        for tool in self._candidate_tools():
            if shutil.which(tool.name):
                return tool.name
        return None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _new_filepath(self) -> str:
        """Generate a unique file path for a new screenshot."""
        ts = int(time.time() * 1000)
        return os.path.join(self._save_dir, f"ghost_{ts}.png")

    def _capture(self, filepath: str, region: bool) -> CaptureResult:
        """Run the appropriate screenshot command and process the result."""
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")

        def _fail() -> CaptureResult:
            return CaptureResult(
                success=False, filepath="", base64_data="", timestamp=timestamp
            )

        if not self._tool:
            logger.error("No screenshot tool available.")
            return _fail()

        try:
            cmd = self._build_command(self._tool, filepath, region)
        except Exception as e:
            logger.error("Failed to build screenshot command: %s", e)
            return _fail()

        if cmd is None:
            # Region selector cancelled or a required helper (e.g. slurp) missing.
            logger.info("Screenshot cancelled or region selector unavailable.")
            return _fail()

        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            logger.error("Screenshot command timed out.")
            return _fail()
        except FileNotFoundError:
            logger.error("Screenshot tool '%s' not found.", self._tool)
            return _fail()

        # Non-zero exit (e.g. ESC pressed during region select) → cancelled
        if proc.returncode != 0:
            logger.info("Screenshot cancelled or failed (user may have pressed ESC).")
            return _fail()

        # Verify file exists and is non-empty
        if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
            logger.error("Screenshot file missing or empty after capture.")
            return _fail()

        b64 = self._process_image(filepath)
        self._latest_filepath = filepath
        self._latest_base64 = b64

        return CaptureResult(
            success=True,
            filepath=filepath,
            base64_data=b64,
            timestamp=timestamp,
        )

    def _build_command(
        self, tool: str, filepath: str, region: bool
    ) -> Optional[list[str]]:
        """Build the argv list for the given tool and capture mode.

        Returns ``None`` when the capture cannot proceed (region selection
        cancelled, or a required companion tool such as ``slurp`` is missing).
        """
        spec = _TOOLS_BY_NAME.get(tool)
        if spec is None:
            raise ValueError(f"Unknown screenshot tool: {tool}")
        return spec.build(filepath, region)

    def _process_image(self, filepath: str) -> str:
        """
        Resize image if larger than max_dimension × 1080, then return base64.
        Resizes in-place (overwrites the file).
        """
        img = Image.open(filepath)
        w, h = img.size

        if w > self._max_dimension or h > 1080:
            ratio = min(self._max_dimension / w, 1080 / h)
            new_size = (int(w * ratio), int(h * ratio))
            img = img.resize(new_size, Image.LANCZOS)
            img.save(filepath, "PNG")

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")
