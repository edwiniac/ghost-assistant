"""
Tests for src/vision_capture.py

Run with: python -m pytest tests/test_vision.py -v
"""

import base64
import os
import subprocess
import tempfile

import pytest
from PIL import Image


# ---------------------------------------------------------------------------
# Module-level fixture: gates live capture tests on tool availability
# ---------------------------------------------------------------------------

def _find_screenshot_tool():
    for tool in ["maim", "scrot", "import"]:
        if subprocess.run(["which", tool], capture_output=True).returncode == 0:
            return tool
    return None


_SCREENSHOT_TOOL = _find_screenshot_tool()


@pytest.fixture(scope="module")
def screenshot_tool():
    if _SCREENSHOT_TOOL is None:
        pytest.skip(
            "No screenshot tool installed — run: sudo apt install maim slop"
        )
    return _SCREENSHOT_TOOL


# ---------------------------------------------------------------------------
# Test: tool availability (informational — never hard-fails)
# ---------------------------------------------------------------------------

class TestToolAvailability:

    def test_tool_detection_reports_correctly(self):
        """VisionCapture._detect_tool() should return the same tool we find manually."""
        from src.vision_capture import VisionCapture
        vc = VisionCapture()
        # Both should agree on what's installed
        assert vc._tool == _SCREENSHOT_TOOL  # may be None if nothing installed


# ---------------------------------------------------------------------------
# Test: live capture (skipped if no tool available)
# ---------------------------------------------------------------------------

class TestFullscreenCapture:

    def test_fullscreen_produces_valid_png(self, screenshot_tool, tmp_path):
        """capture_fullscreen() should produce a non-empty PNG file."""
        from src.vision_capture import VisionCapture
        vc = VisionCapture(save_dir=str(tmp_path))
        result = vc.capture_fullscreen()
        assert result.success, "capture_fullscreen() reported failure"
        assert os.path.exists(result.filepath)
        assert os.path.getsize(result.filepath) > 0

    def test_base64_output_is_valid(self, screenshot_tool, tmp_path):
        """base64_data in CaptureResult should decode without error."""
        from src.vision_capture import VisionCapture
        vc = VisionCapture(save_dir=str(tmp_path))
        result = vc.capture_fullscreen()
        assert result.success
        decoded = base64.b64decode(result.base64_data)
        assert len(decoded) > 0

    def test_get_latest_accessors(self, screenshot_tool, tmp_path):
        """After a capture, get_latest_base64 and get_latest_path should return values."""
        from src.vision_capture import VisionCapture
        vc = VisionCapture(save_dir=str(tmp_path))
        result = vc.capture_fullscreen()
        assert result.success
        assert vc.get_latest_base64() == result.base64_data
        assert vc.get_latest_path() == result.filepath


# ---------------------------------------------------------------------------
# Test: resize logic (no screenshot tool needed — pure Pillow)
# ---------------------------------------------------------------------------

class TestResizeLogic:

    def test_resize_large_image(self, tmp_path):
        """A 3000x2000 image should be resized to fit within 1920x1080."""
        from src.vision_capture import VisionCapture

        # Create synthetic oversized image
        img = Image.new("RGB", (3000, 2000), color=(100, 149, 237))
        img_path = str(tmp_path / "test_large.png")
        img.save(img_path, "PNG")

        vc = VisionCapture(save_dir=str(tmp_path), max_dimension=1920)
        b64 = vc._process_image(img_path)

        # Verify output is valid base64
        decoded = base64.b64decode(b64)
        assert len(decoded) > 0

        # Verify the saved image dimensions are within limits
        resized = Image.open(img_path)
        w, h = resized.size
        assert w <= 1920, f"Width {w} exceeds 1920"
        assert h <= 1080, f"Height {h} exceeds 1080"

    def test_small_image_not_resized(self, tmp_path):
        """An image smaller than max_dimension should not be resized."""
        from src.vision_capture import VisionCapture

        img = Image.new("RGB", (800, 600), color=(200, 200, 200))
        img_path = str(tmp_path / "test_small.png")
        img.save(img_path, "PNG")

        vc = VisionCapture(save_dir=str(tmp_path), max_dimension=1920)
        vc._process_image(img_path)

        result = Image.open(img_path)
        assert result.size == (800, 600)

    def test_process_image_returns_base64_string(self, tmp_path):
        """_process_image() must return a valid base64-encoded string."""
        from src.vision_capture import VisionCapture

        img = Image.new("RGB", (100, 100), color=(0, 0, 0))
        img_path = str(tmp_path / "test_b64.png")
        img.save(img_path, "PNG")

        vc = VisionCapture(save_dir=str(tmp_path))
        b64 = vc._process_image(img_path)

        assert isinstance(b64, str)
        assert len(b64) > 0
        # Should not raise
        base64.b64decode(b64)

    def test_save_dir_created_on_init(self, tmp_path):
        """VisionCapture should create save_dir if it does not exist."""
        from src.vision_capture import VisionCapture

        new_dir = str(tmp_path / "ghost_shots" / "nested")
        vc = VisionCapture(save_dir=new_dir)
        assert os.path.isdir(new_dir)

    def test_no_tool_returns_failure(self, tmp_path):
        """If no screenshot tool is available, capture should return success=False."""
        from src.vision_capture import VisionCapture

        vc = VisionCapture(save_dir=str(tmp_path))
        vc._tool = None  # Force no tool

        result = vc.capture_fullscreen()
        assert not result.success
        assert result.base64_data == ""
