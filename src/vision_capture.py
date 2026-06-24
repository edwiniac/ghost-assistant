"""
Screenshot capture module for Ghost Assistant.
Captures screenshots via X11-compatible tools (maim, scrot, or ImageMagick import)
on Linux and the built-in ``screencapture`` tool on macOS, then prepares them
as base64-encoded strings for LLM consumption.
"""

import base64
import io
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass

from PIL import Image

from .platform_detector import is_macos

logger = logging.getLogger(__name__)

_DEFAULT_SAVE_DIR = os.path.join(tempfile.gettempdir(), "ghost_screenshots")


@dataclass
class CaptureResult:
    success: bool
    filepath: str
    base64_data: str
    timestamp: str


class VisionCapture:
    """
    Captures screenshots using the best available X11 tool.
    Resizes large images and converts to base64 for LLM APIs.
    """

    # Fallback order (Linux): maim (primary) → scrot → import (ImageMagick).
    # macOS uses the built-in ``screencapture`` tool, preferred on Darwin.
    _TOOLS = ["maim", "scrot", "import"]
    _MACOS_TOOLS = ["screencapture"]

    def __init__(
        self,
        save_dir: str = _DEFAULT_SAVE_DIR,
        max_dimension: int = 1920,
    ):
        self._save_dir = save_dir
        self._max_dimension = max_dimension
        self._latest_filepath: str | None = None
        self._latest_base64: str | None = None

        os.makedirs(save_dir, exist_ok=True)
        self._tool = self._detect_tool()
        if self._tool:
            logger.info(f"Screenshot tool: {self._tool}")
        elif is_macos():
            logger.warning("No screenshot tool found — 'screencapture' should be built in.")
        else:
            logger.warning("No screenshot tool found (maim, scrot, import). Install maim.")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def capture_fullscreen(self) -> CaptureResult:
        """Capture the full screen and return a CaptureResult."""
        filepath = self._new_filepath()
        return self._capture(filepath, region=False)

    def capture_region(self) -> CaptureResult:
        """
        Open an interactive region selector and capture selected area.
        Returns CaptureResult(success=False) if user presses ESC.
        """
        filepath = self._new_filepath()
        return self._capture(filepath, region=True)

    def get_latest_base64(self) -> str | None:
        """Return the base64 string of the most recent successful capture."""
        return self._latest_base64

    def get_latest_path(self) -> str | None:
        """Return the file path of the most recent successful capture."""
        return self._latest_filepath

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _detect_tool(self) -> str | None:
        """Return the first available screenshot tool, preferring the
        platform-native tool (``screencapture`` on macOS)."""
        candidates = self._MACOS_TOOLS + self._TOOLS if is_macos() else self._TOOLS
        for tool in candidates:
            if shutil.which(tool):
                return tool
        return None

    def _new_filepath(self) -> str:
        """Generate a unique file path for a new screenshot."""
        ts = int(time.time() * 1000)
        return os.path.join(self._save_dir, f"ghost_{ts}.png")

    def _capture(self, filepath: str, region: bool) -> CaptureResult:
        """Run the appropriate screenshot command and process the result."""
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")

        if not self._tool:
            logger.error("No screenshot tool available.")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)

        cmd = self._build_command(self._tool, filepath, region)
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            logger.error("Screenshot command timed out.")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)
        except FileNotFoundError:
            logger.error(f"Screenshot tool '{self._tool}' not found.")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)

        # Non-zero exit (e.g. ESC pressed during region select) → cancelled
        if proc.returncode != 0:
            logger.info("Screenshot cancelled or failed (user may have pressed ESC).")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)

        # Verify file exists and is non-empty
        if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
            logger.error("Screenshot file missing or empty after capture.")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)

        b64 = self._process_image(filepath)
        if not b64:
            logger.error("Captured screenshot could not be processed.")
            return CaptureResult(success=False, filepath="", base64_data="", timestamp=timestamp)
        self._latest_filepath = filepath
        self._latest_base64 = b64

        return CaptureResult(
            success=True,
            filepath=filepath,
            base64_data=b64,
            timestamp=timestamp,
        )

    def _build_command(self, tool: str, filepath: str, region: bool) -> list[str]:
        """Build the shell command list for the given tool and capture mode."""
        if tool == "maim":
            if region:
                return ["maim", "--select", "--format=png", filepath]
            return ["maim", "--format=png", filepath]
        elif tool == "scrot":
            if region:
                return ["scrot", "-s", filepath]
            return ["scrot", filepath]
        elif tool == "import":
            if region:
                return ["import", filepath]
            return ["import", "-window", "root", filepath]
        elif tool == "screencapture":
            # -x mutes the shutter sound; -i opens interactive selection.
            if region:
                return ["screencapture", "-x", "-i", filepath]
            return ["screencapture", "-x", filepath]
        raise ValueError(f"Unknown screenshot tool: {tool}")

    def _process_image(self, filepath: str) -> str:
        """
        Resize image if larger than max_dimension × 1080, then return base64 string.
        Resizes in-place (overwrites the file).

        Returns an empty string if the file is not a valid image or cannot be
        written, so a corrupt capture degrades gracefully instead of crashing.
        """
        try:
            img: Image.Image = Image.open(filepath)
            w, h = img.size

            if w > self._max_dimension or h > 1080:
                ratio = min(self._max_dimension / w, 1080 / h)
                new_size = (int(w * ratio), int(h * ratio))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
                img.save(filepath, "PNG")

            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("utf-8")
        except (OSError, ValueError) as exc:
            logger.error(f"Failed to process screenshot '{filepath}': {exc}")
            return ""
