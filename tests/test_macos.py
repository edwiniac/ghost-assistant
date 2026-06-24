"""
macOS-specific behaviour tests for Ghost Assistant.

All tests run on any host by mocking ``is_macos()`` and the macOS-only
subprocess/PyObjC calls, so the Linux CI matrix exercises the darwin code
paths without a macOS runner.

Run with: python -m pytest tests/test_macos.py -v
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# Sample ffmpeg avfoundation device-listing stderr
# ---------------------------------------------------------------------------

FAKE_AVF_STDERR = """\
[AVFoundation indev @ 0x7f] AVFoundation video devices:
[AVFoundation indev @ 0x7f] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f] [1] Capture screen 0
[AVFoundation indev @ 0x7f] AVFoundation audio devices:
[AVFoundation indev @ 0x7f] [0] Built-in Microphone
[AVFoundation indev @ 0x7f] [1] BlackHole 2ch
"""

FAKE_SYSTEM_PROFILER = """\
Graphics/Displays:

    Apple M2:

      Chipset Model: Apple M2
      Type: GPU
      Bus: Built-In
      Vendor: Apple (0x106b)
      Total Number of Cores: 10
"""


# ===========================================================================
# platform_detector
# ===========================================================================


class TestPlatformDetectorMacos:
    def test_detect_os_macos_uses_sw_vers(self):
        from src.platform_detector import PlatformDetector, PlatformInfo

        detector = PlatformDetector()
        info = PlatformInfo()

        def fake_quiet(cmd, timeout=3.0):
            if cmd == ["sw_vers", "-productName"]:
                return "macOS"
            if cmd == ["sw_vers", "-productVersion"]:
                return "14.5"
            return None

        with patch("src.platform_detector.is_macos", return_value=True):
            with patch.object(detector, "_run_quiet", side_effect=fake_quiet):
                detector._detect_os(info)

        assert info.os_id == "macos"
        assert info.os_version == "14.5"
        assert "macOS" in info.os_name

    def test_display_server_is_quartz(self):
        from src.platform_detector import DisplayServer, PlatformDetector

        detector = PlatformDetector()
        with patch("src.platform_detector.is_macos", return_value=True):
            assert detector._detect_display_server() == DisplayServer.QUARTZ

    def test_audio_backend_coreaudio_with_loopback(self):
        from src.platform_detector import AudioBackend, PlatformDetector

        detector = PlatformDetector()
        with patch("src.platform_detector.is_macos", return_value=True):
            with patch(
                "src.platform_detector.list_avfoundation_audio_devices",
                return_value=[(0, "Built-in Microphone"), (1, "BlackHole 2ch")],
            ):
                backend, details = detector._detect_audio_backend()
        assert backend == AudioBackend.COREAUDIO
        assert "BlackHole" in details

    def test_audio_backend_coreaudio_without_loopback(self):
        from src.platform_detector import AudioBackend, PlatformDetector

        detector = PlatformDetector()
        with patch("src.platform_detector.is_macos", return_value=True):
            with patch(
                "src.platform_detector.list_avfoundation_audio_devices",
                return_value=[(0, "Built-in Microphone")],
            ):
                backend, details = detector._detect_audio_backend()
        assert backend == AudioBackend.COREAUDIO
        assert "BlackHole" in details  # actionable hint to install it

    def test_gpu_macos_apple_silicon_is_integrated(self):
        from src.platform_detector import GpuType, PlatformDetector

        detector = PlatformDetector()
        fake = MagicMock(returncode=0, stdout=FAKE_SYSTEM_PROFILER)
        with patch("src.platform_detector.is_macos", return_value=True):
            with patch.object(detector, "_run", return_value=fake):
                gpu_type, vendor, model = detector._detect_gpu()
        assert gpu_type == GpuType.INTEGRATED
        assert vendor == "apple"
        assert "M2" in model


class TestAvfoundationParsing:
    def test_parse_audio_devices_only(self):
        from src.platform_detector import _parse_avfoundation_audio_devices

        devices = _parse_avfoundation_audio_devices(FAKE_AVF_STDERR)
        # Only the audio section — not the video devices.
        assert devices == [(0, "Built-in Microphone"), (1, "BlackHole 2ch")]

    def test_find_loopback_device(self):
        from src.platform_detector import find_loopback_audio_device

        found = find_loopback_audio_device([(0, "Built-in Microphone"), (1, "BlackHole 2ch")])
        assert found == (1, "BlackHole 2ch")

    def test_find_loopback_device_none(self):
        from src.platform_detector import find_loopback_audio_device

        assert find_loopback_audio_device([(0, "Built-in Microphone")]) is None


# ===========================================================================
# audio_pipeline
# ===========================================================================


class TestAudioPipelineMacos:
    def test_detect_audio_backend_returns_coreaudio(self):
        from src.audio_pipeline import AudioBackend, detect_audio_backend

        with patch("src.audio_pipeline.is_macos", return_value=True):
            assert detect_audio_backend() == AudioBackend.COREAUDIO

    def _make_pipeline(self, device_name="BlackHole"):
        from src.audio_pipeline import AudioPipeline

        with patch("src.audio_pipeline.openai.OpenAI"):
            return AudioPipeline(
                api_key="fake",
                backend="coreaudio",
                device_name=device_name,
            )

    def test_find_avfoundation_input_matches_device(self):
        pipe = self._make_pipeline("BlackHole")
        with patch(
            "src.audio_pipeline.list_avfoundation_audio_devices",
            return_value=[(0, "Built-in Microphone"), (1, "BlackHole 2ch")],
        ):
            assert pipe._find_avfoundation_input() == ":1"

    def test_find_avfoundation_input_raises_when_missing(self):
        pipe = self._make_pipeline("BlackHole")
        with patch(
            "src.audio_pipeline.list_avfoundation_audio_devices",
            return_value=[(0, "Built-in Microphone")],
        ):
            with pytest.raises(RuntimeError, match="BlackHole"):
                pipe._find_avfoundation_input()

    def test_avfoundation_capture_command(self):
        from src.audio_pipeline import CHANNELS, SAMPLE_RATE

        pipe = self._make_pipeline()
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            return MagicMock()

        with patch("src.audio_pipeline.subprocess.Popen", side_effect=fake_popen):
            pipe._start_avfoundation_capture(":1")

        cmd = captured["cmd"]
        assert cmd[0] == "ffmpeg"
        assert "avfoundation" in cmd
        assert ":1" in cmd
        assert str(SAMPLE_RATE) in cmd
        assert str(CHANNELS) in cmd
        assert "s16le" in cmd


# ===========================================================================
# vision_capture
# ===========================================================================


class TestVisionCaptureMacos:
    def _vc(self, tmp_path):
        from src.vision_capture import VisionCapture

        return VisionCapture(save_dir=str(tmp_path))

    def test_screencapture_fullscreen_command(self, tmp_path):
        vc = self._vc(tmp_path)
        cmd = vc._build_command("screencapture", "/tmp/out.png", region=False)
        assert cmd == ["screencapture", "-x", "/tmp/out.png"]

    def test_screencapture_region_command(self, tmp_path):
        vc = self._vc(tmp_path)
        cmd = vc._build_command("screencapture", "/tmp/out.png", region=True)
        assert cmd == ["screencapture", "-x", "-i", "/tmp/out.png"]

    def test_detect_tool_prefers_screencapture_on_macos(self, tmp_path):
        vc = self._vc(tmp_path)
        with patch("src.vision_capture.is_macos", return_value=True):
            with patch(
                "src.vision_capture.shutil.which",
                side_effect=lambda t: "/usr/sbin/screencapture" if t == "screencapture" else None,
            ):
                assert vc._detect_tool() == "screencapture"


# ===========================================================================
# shield_manager
# ===========================================================================


class TestShieldManagerMacos:
    def _sm(self, tmp_path):
        from src.shield_manager import ShieldManager

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "ghost_shield.c").write_text("// stub\n")
        return ShieldManager(project_root=tmp_path)

    def test_inert_on_macos(self, tmp_path):
        sm = self._sm(tmp_path)
        with patch("src.shield_manager.is_macos", return_value=True):
            assert sm.is_built() is False
            assert sm.is_active() is False
            assert sm.ensure_built() is False
            # launch_browser swallows the "not built" error and returns None
            assert sm.launch_browser("chromium") is None


# ===========================================================================
# ui_shell
# ===========================================================================


@pytest.fixture(scope="session")
def qapp():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture
def ghost_window(qapp):
    from src.ui_shell import GhostWindow, _ScreenShareMonitor

    with patch.object(_ScreenShareMonitor, "start"):
        win = GhostWindow()
    yield win
    win._monitor.stop = lambda: None
    win.close()


class TestUiShellMacos:
    def test_capture_exclusion_routes_to_macos_stealth(self, ghost_window):
        with patch("src.ui_shell.is_macos", return_value=True):
            with patch.object(ghost_window, "_apply_macos_stealth", return_value=True) as stealth:
                ghost_window._apply_capture_exclusion()
        stealth.assert_called_once()
        assert "STEALTH" in ghost_window._stealth_badge.text()

    def test_write_bounds_is_noop_on_macos(self, ghost_window):
        # Would raise if it tried to touch the (mocked-away) shield manager.
        with patch("src.ui_shell.is_macos", return_value=True):
            with patch("builtins.open", side_effect=AssertionError("must not write")):
                ghost_window._write_bounds()  # no exception → no-op confirmed

    def test_macos_stealth_degrades_gracefully_without_pyobjc(self, ghost_window):
        # AppKit/objc are not installed on the Linux CI host, so the method
        # must catch the ImportError and return False rather than raising.
        assert ghost_window._apply_macos_stealth() is False

    def test_share_monitor_uses_macos_check(self):
        from src.ui_shell import _ScreenShareMonitor

        monitor = _ScreenShareMonitor()
        with patch("src.ui_shell.is_macos", return_value=True):
            with patch.object(monitor, "_check_macos_capture", return_value=True) as chk:
                assert monitor._detect() is True
        chk.assert_called_once()
