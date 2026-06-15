"""
Tests for src/platform_detector.py

Run with: python -m pytest tests/test_platform.py -v
"""

import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.platform_detector import (
    AudioBackend,
    DisplayServer,
    GpuType,
    PlatformDetector,
    PlatformInfo,
    get_platform_info,
    reset_cache,
)

# ---------------------------------------------------------------------------
# PlatformInfo basic sanity
# ---------------------------------------------------------------------------


class TestPlatformInfo:
    def test_default_fields_are_sensible(self):
        info = PlatformInfo()
        assert info.os_id == "unknown"
        assert info.audio_backend == AudioBackend.UNKNOWN
        assert isinstance(repr(info), str)

    def test_repr_includes_key_fields(self):
        info = PlatformInfo(
            os_id="ubuntu",
            os_version="22.04",
            display_server=DisplayServer.X11,
            audio_backend=AudioBackend.PULSEAUDIO_ON_PIPEWIRE,
            gpu_type=GpuType.DISCRETE,
            gpu_vendor="nvidia",
        )
        r = repr(info)
        assert "ubuntu" in r
        assert "x11" in r
        assert "pulseaudio-on-pipewire" in r
        assert "nvidia" in r


# ---------------------------------------------------------------------------
# OS detection
# ---------------------------------------------------------------------------


class TestOsDetection:
    def test_detect_os_reads_pretty_name(self):
        """Parse a minimal /etc/os-release like file."""
        detector = PlatformDetector()
        info = PlatformInfo()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("ID=ubuntu\n")
            f.write('PRETTY_NAME="Ubuntu 22.04.5 LTS"\n')
            f.write('VERSION_ID="22.04"\n')
            os_release_path = f.name

        try:
            # Monkey-patch the path
            original = Path
            with patch.object(Path, "exists", return_value=True):
                with patch.object(
                    Path, "read_text", return_value=Path(os_release_path).read_text()
                ):
                    detector._detect_os(info)

            assert info.os_id == "ubuntu"
            assert "Ubuntu" in info.os_name
            assert info.os_version == "22.04"
        finally:
            os.unlink(os_release_path)

    def test_detect_os_handles_missing_file(self):
        detector = PlatformDetector()
        info = PlatformInfo()
        with patch.object(Path, "exists", return_value=False):
            detector._detect_os(info)
        assert info.os_id == "unknown"

    def test_detect_os_fedora(self):
        detector = PlatformDetector()
        info = PlatformInfo()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("ID=fedora\n")
            f.write('PRETTY_NAME="Fedora Linux 39 (Workstation Edition)"\n')
            f.write('VERSION_ID="39"\n')
            os_release_path = f.name

        try:
            with patch.object(Path, "exists", return_value=True):
                with patch.object(
                    Path, "read_text", return_value=Path(os_release_path).read_text()
                ):
                    detector._detect_os(info)
            assert info.os_id == "fedora"
            assert info.os_version == "39"
        finally:
            os.unlink(os_release_path)


# ---------------------------------------------------------------------------
# Display server detection
# ---------------------------------------------------------------------------


class TestDisplayServer:
    def test_x11_from_session_type(self):
        detector = PlatformDetector()
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}, clear=True):
            assert detector._detect_display_server() == DisplayServer.X11

    def test_wayland_from_session_type(self):
        detector = PlatformDetector()
        with patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"}, clear=True):
            assert detector._detect_display_server() == DisplayServer.WAYLAND

    def test_wayland_from_env_var_fallback(self):
        detector = PlatformDetector()
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ""}, clear=True):
            assert detector._detect_display_server() == DisplayServer.WAYLAND

    def test_x11_from_display_fallback(self):
        detector = PlatformDetector()
        with patch.dict(os.environ, {"DISPLAY": ":0", "XDG_SESSION_TYPE": ""}, clear=True):
            assert detector._detect_display_server() == DisplayServer.X11

    def test_unknown_when_no_env(self):
        detector = PlatformDetector()
        with patch.dict(os.environ, {}, clear=True):
            assert detector._detect_display_server() == DisplayServer.UNKNOWN


# ---------------------------------------------------------------------------
# Audio backend detection
# ---------------------------------------------------------------------------


class TestAudioBackendDetection:
    def test_pulse_on_pipewire_detected(self, monkeypatch):
        """pactl info shows Server Name containing 'on PipeWire'."""
        detector = PlatformDetector()
        fake_pactl = MagicMock(
            returncode=0,
            stdout="Server Name: pulseaudio (on PipeWire 1.2.0)\n",
        )

        def fake_run(cmd, **kwargs):
            if cmd == ["pw-cli", "info"]:
                return None  # not found
            if cmd == ["pactl", "info"]:
                return fake_pactl
            return None

        with patch.object(detector, "_run", side_effect=fake_run):
            backend, details = detector._detect_audio_backend()
            assert backend == AudioBackend.PULSEAUDIO_ON_PIPEWIRE
            assert "PipeWire" in details

    def test_pure_pulseaudio_detected(self, monkeypatch):
        """pactl info shows 'pulseaudio' in Server Name but no PipeWire."""
        detector = PlatformDetector()
        fake_pactl = MagicMock(
            returncode=0,
            stdout="Server Name: PulseAudio (on PulseAudio 16.1)\n",
        )

        def fake_run(cmd, **kwargs):
            if cmd == ["pw-cli", "info"]:
                return None
            if cmd == ["pactl", "info"]:
                return fake_pactl
            return None

        with patch.object(detector, "_run", side_effect=fake_run):
            backend, details = detector._detect_audio_backend()
            assert backend == AudioBackend.PULSEAUDIO
            assert "Pure PulseAudio" in details

    def test_native_pipewire_no_pulse(self, monkeypatch):
        """pw-cli info succeeds but pactl is not available."""
        detector = PlatformDetector()
        fake_pwcli = MagicMock(returncode=0, stdout="PipeWire 1.2.0\n")

        def fake_run(cmd, **kwargs):
            if cmd == ["pw-cli", "info"]:
                return fake_pwcli
            return None

        with patch.object(detector, "_run", side_effect=fake_run):
            backend, details = detector._detect_audio_backend()
            assert backend == AudioBackend.PIPEWIRE
            assert "Native PipeWire" in details

    def test_pipewire_with_compat_layers(self, monkeypatch):
        """Both pw-cli and pactl work, pactl shows PA-on-PW."""
        detector = PlatformDetector()
        fake_pwcli = MagicMock(returncode=0, stdout="PipeWire 1.2.0\n")
        fake_pactl = MagicMock(
            returncode=0,
            stdout="Server Name: pulseaudio (on PipeWire 1.2.0)\n",
        )

        def fake_run(cmd, **kwargs):
            if cmd == ["pw-cli", "info"]:
                return fake_pwcli
            if cmd == ["pactl", "info"]:
                return fake_pactl
            return None

        with patch.object(detector, "_run", side_effect=fake_run):
            backend, details = detector._detect_audio_backend()
            # Both available → PA-on-PW wins
            assert backend == AudioBackend.PULSEAUDIO_ON_PIPEWIRE
            assert "compatibility layer" in details

    def test_alsa_only_when_no_server(self, monkeypatch):
        """No PW, no PA, but /proc/asound exists."""
        detector = PlatformDetector()

        def fake_run(cmd, **kwargs):
            return None  # nothing works

        with patch.object(detector, "_run", side_effect=fake_run):
            with patch.object(Path, "exists", return_value=True):
                backend, details = detector._detect_audio_backend()
            assert backend == AudioBackend.ALSA_ONLY

    def test_unknown_when_nothing_available(self, monkeypatch):
        detector = PlatformDetector()

        def fake_run(cmd, **kwargs):
            return None

        with patch.object(detector, "_run", side_effect=fake_run):
            with patch.object(Path, "exists", return_value=False):
                backend, details = detector._detect_audio_backend()
            assert backend == AudioBackend.UNKNOWN


# ---------------------------------------------------------------------------
# GPU detection
# ---------------------------------------------------------------------------


class TestGpuDetection:
    FAKE_LSPCI_VGA = (
        "00:02.0 VGA compatible controller: Intel Corporation Alder Lake-P GT2 [Iris Xe Graphics] (rev 0c)\n"
        "01:00.0 VGA compatible controller: NVIDIA Corporation GA106M [GeForce RTX 3060 Mobile] (rev a1)\n"
    )

    def test_hybrid_gpu(self):
        """Intel integrated + Nvidia discrete → hybrid."""
        detector = PlatformDetector()
        with patch.object(detector, "_run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=self.FAKE_LSPCI_VGA)
            gpu_type, vendor, model = detector._detect_gpu()
        assert gpu_type == GpuType.HYBRID
        assert vendor == "nvidia"  # first discrete found

    def test_integrated_only(self):
        """Only Intel integrated."""
        detector = PlatformDetector()
        fake_out = (
            "00:02.0 VGA compatible controller: Intel Corporation UHD Graphics 620 (rev 07)\n"
        )
        with patch.object(detector, "_run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=fake_out)
            gpu_type, vendor, model = detector._detect_gpu()
        assert gpu_type == GpuType.INTEGRATED
        assert vendor == "intel"

    def test_discrete_only(self):
        """Only Nvidia discrete."""
        detector = PlatformDetector()
        fake_out = "01:00.0 VGA compatible controller: NVIDIA Corporation TU106 [GeForce RTX 2060] (rev a1)\n"
        with patch.object(detector, "_run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=fake_out)
            gpu_type, vendor, model = detector._detect_gpu()
        assert gpu_type == GpuType.DISCRETE
        assert vendor == "nvidia"

    def test_no_lspci_returns_unknown(self):
        """lspci not available → unknown."""
        detector = PlatformDetector()
        with patch.object(detector, "_run", return_value=None):
            gpu_type, vendor, model = detector._detect_gpu()
        assert gpu_type == GpuType.UNKNOWN
        assert vendor == ""


# ---------------------------------------------------------------------------
# Tool probing
# ---------------------------------------------------------------------------


class TestToolProbing:
    def test_available_tools_found(self):
        """shutil.which returns valid paths for known tools."""
        detector = PlatformDetector()
        # shutil.which("true") should always work
        result = detector._probe_tools(["true", "false", "nonexistent_tool_xyz"])
        assert "true" in result
        assert "false" in result
        assert "nonexistent_tool_xyz" not in result


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------


class TestSingleton:
    def test_get_platform_info_returns_same_instance(self):
        reset_cache()
        a = get_platform_info()
        b = get_platform_info()
        assert a is b  # same cached object

    def test_reset_cache_clears(self):
        reset_cache()
        a = get_platform_info()
        reset_cache()
        b = get_platform_info()
        assert a is not b  # new object after reset

    def test_detect_called_once(self, monkeypatch):
        reset_cache()
        detector = PlatformDetector()
        with patch.object(detector, "detect", return_value=PlatformInfo()) as mock_detect:
            # First call triggers detection
            _ = detector.detect()
            mock_detect.assert_called_once()
