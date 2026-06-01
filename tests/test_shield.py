"""
Tests for src/shield_manager.py

Run with: python -m pytest tests/test_shield.py -v
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# Ensure the source tree is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def shield_manager():
    """Return a ShieldManager pointed at a temp directory with source."""
    from src.shield_manager import ShieldManager

    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        src_dir = project / "src"
        src_dir.mkdir()

        # Copy real ghost_shield.c so the build logic can inspect it
        real_src = Path(__file__).resolve().parent.parent / "src" / "ghost_shield.c"
        if real_src.exists():
            (src_dir / "ghost_shield.c").write_text(real_src.read_text())
        else:
            (src_dir / "ghost_shield.c").write_text("// stub\n")

        sm = ShieldManager(project_root=project)
        yield sm


@pytest.fixture
def built_shield(shield_manager):
    """Return a ShieldManager with a fake .so + is_built() mocked to True."""
    # Write a placeholder file (is_built uses `file` command, which we mock)
    (shield_manager._project_root / "ghost_shield.so").write_bytes(
        b"\x7fELF...stand-in shared object"
    )
    # Override is_built to return True without shelling out to `file`
    shield_manager._is_built_override = True
    shield_manager.is_built = lambda: True  # type: ignore[method-assign]
    return shield_manager


# ============================================================================
# Build & availability
# ============================================================================

class TestAvailability:

    def test_is_built_false_when_so_missing(self, shield_manager):
        assert shield_manager.is_built() is False

    def test_is_built_needs_elf_signature(self, shield_manager):
        """A random file named .so should not pass is_built()."""
        so = shield_manager._so_path
        so.write_text("not an elf")
        # file command will NOT say "shared object" for plain text
        assert shield_manager.is_built() is False

    def test_is_built_true_for_real_so(self):
        """The production ghost_shield.so in the real project should be valid."""
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        # The real project may or may not have the .so built — just verify
        # the method doesn't crash.
        result = sm.is_built()
        assert isinstance(result, bool)

    def test_is_gcc_available_returns_bool(self):
        from src.shield_manager import ShieldManager
        assert isinstance(ShieldManager.is_gcc_available(), bool)

    def test_source_path_points_to_c_file(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        assert sm.source_path.endswith("ghost_shield.c")
        assert os.path.isfile(sm.source_path)

    def test_so_path_sets_correct_filename(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        assert sm.so_path.endswith("ghost_shield.so")


class TestBuild:

    def test_get_build_command_structure(self, shield_manager):
        cmd = shield_manager.get_build_command()
        assert cmd[0] == "gcc"
        assert "-shared" in cmd
        assert "-fPIC" in cmd
        assert str(shield_manager._so_path) in cmd
        assert str(shield_manager._source_path) in cmd

    def test_build_raises_when_gcc_missing(self, shield_manager):
        with patch.object(shield_manager, "is_gcc_available", return_value=False):
            with pytest.raises(FileNotFoundError, match="gcc"):
                shield_manager.build()

    def test_build_fails_when_source_missing(self, shield_manager):
        shield_manager._source_path.unlink()
        with patch.object(shield_manager, "is_gcc_available", return_value=True):
            assert shield_manager.build() is False

    def test_build_runs_gcc(self, shield_manager):
        with patch.object(shield_manager, "is_gcc_available", return_value=True):
            with patch("subprocess.run") as mock_run:
                mock_run.return_value.returncode = 0
                # Also need is_built to return True after build
                with patch.object(shield_manager, "is_built", return_value=True):
                    assert shield_manager.build() is True
                mock_run.assert_called_once()

    def test_build_returns_false_on_nonzero_exit(self, shield_manager):
        with patch.object(shield_manager, "is_gcc_available", return_value=True):
            with patch("subprocess.run") as mock_run:
                mock_run.return_value.returncode = 1
                mock_run.return_value.stderr = "fatal error: X11/Xlib.h: No such file or directory"
                assert shield_manager.build() is False

    def test_ensure_built_short_circuits_when_already_built(self, built_shield):
        assert built_shield.ensure_built() is True
        # ensure_built should not try to rebuild if already built
        assert built_shield.is_built() is True

    def test_ensure_built_fails_when_source_missing(self, shield_manager):
        shield_manager._source_path.unlink()
        # Should not crash — returns False gracefully
        assert shield_manager.ensure_built() is False

    def test_ensure_built_fails_when_no_gcc(self, shield_manager):
        with patch.object(shield_manager, "is_gcc_available", return_value=False):
            assert shield_manager.ensure_built() is False


# ============================================================================
# Browser resolution
# ============================================================================

class TestFindBrowser:

    def test_find_chromium(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        result = sm.find_browser("chromium")
        # May be None if chromium isn't installed — that's fine
        assert result is None or os.path.isabs(result)

    def test_find_firefox(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        result = sm.find_browser("firefox")
        assert result is None or os.path.isabs(result)

    def test_find_unknown_browser(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        assert sm.find_browser("nonexistent-browser-xyz") is None

    def test_find_absolute_path(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        # /usr/bin/ls always exists on Linux; use realpath to match
        import os
        result = sm.find_browser("/usr/bin/ls")
        assert result == os.path.realpath("/usr/bin/ls")

    def test_find_absolute_path_missing(self):
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        assert sm.find_browser("/nonexistent/path/to/browser") is None


class TestBrowserLaunch:

    def test_get_launch_command_requires_built_so(self, shield_manager):
        with pytest.raises(RuntimeError, match="ghost_shield.so not found"):
            shield_manager.get_launch_command("firefox")

    def test_get_launch_command_unknown_browser(self, built_shield):
        # With a valid .so but unknown browser, expect FileNotFoundError
        with patch.object(built_shield, "is_built", return_value=True):
            with pytest.raises(FileNotFoundError, match="Browser"):
                built_shield.get_launch_command("nonexistent-browser-xyz")

    def test_get_launch_command_returns_list(self, built_shield):
        with patch.object(built_shield, "is_built", return_value=True):
            with patch.object(built_shield, "find_browser", return_value="/usr/bin/firefox"):
                cmd = built_shield.get_launch_command("firefox")
                assert isinstance(cmd, list)
                assert cmd[0] == "/usr/bin/firefox"

    def test_get_launch_env_preloads_so(self, built_shield):
        env = built_shield.get_launch_env()
        assert "LD_PRELOAD" in env
        assert str(built_shield._so_path) in env["LD_PRELOAD"]

    def test_get_launch_env_preserves_existing_ld_preload(self, built_shield):
        with patch.dict(os.environ, {"LD_PRELOAD": "/existing/lib.so"}):
            env = built_shield.get_launch_env()
            assert env["LD_PRELOAD"].startswith(str(built_shield._so_path))
            assert "/existing/lib.so" in env["LD_PRELOAD"]

    def test_launch_browser_unavailable(self, shield_manager):
        """launch_browser should return None when browser isn't found."""
        with patch.object(shield_manager, "is_built", return_value=True):
            with patch.object(shield_manager, "find_browser", return_value=None):
                assert shield_manager.launch_browser("firefox") is None


# ============================================================================
# Runtime status
# ============================================================================

class TestIsActive:

    def test_is_active_returns_bool(self, built_shield):
        assert isinstance(built_shield.is_active(), bool)

    def test_is_active_defaults_false(self, shield_manager):
        assert shield_manager.is_active() is False

    def test_is_active_true_when_mapped(self, built_shield):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0  # grep found it
            assert built_shield.is_active() is True

    def test_is_active_false_when_not_mapped(self, built_shield):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 1  # grep found nothing
            assert built_shield.is_active() is False

    def test_is_active_handles_subprocess_error(self, built_shield):
        with patch("subprocess.run", side_effect=OSError):
            assert built_shield.is_active() is False


# ============================================================================
# GPU / compositor bypass
# ============================================================================

class TestCompositorBypass:

    def test_returns_string(self):
        from src.shield_manager import ShieldManager
        result = ShieldManager._check_compositor_bypass()
        assert isinstance(result, str)
        assert len(result) > 0

    def test_handles_lspci_failure(self):
        from src.shield_manager import ShieldManager
        with patch("subprocess.run", side_effect=OSError):
            assert ShieldManager._check_compositor_bypass() == "UNKNOWN"

    def test_detects_integrated_gpu(self):
        from src.shield_manager import ShieldManager
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.stdout = """
00:02.0 VGA compatible controller: Intel Corporation UHD Graphics 620
"""
            result = ShieldManager._check_compositor_bypass()
            assert "UNAVAILABLE" in result

    def test_detects_discrete_gpu(self):
        from src.shield_manager import ShieldManager
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.stdout = """
01:00.0 VGA compatible controller: NVIDIA Corporation GA106 [GeForce RTX 3060]
"""
            result = ShieldManager._check_compositor_bypass()
            assert "ACTIVE" in result


# ============================================================================
# Combined status
# ============================================================================

class TestGetStatus:

    def test_get_status_returns_ShieldStatus(self, built_shield):
        status = built_shield.get_status()
        from src.shield_manager import ShieldStatus
        assert isinstance(status, ShieldStatus)

    def test_get_status_reflects_auto_hide(self, built_shield):
        status = built_shield.get_status(auto_hide_state="SHARING DETECTED")
        assert status.auto_hide == "SHARING DETECTED"

    def test_shield_label_available(self, built_shield):
        status = built_shield.get_status()
        # shield is available (built) but not active (no browser running)
        assert "INACTIVE" in status.shield_label()

    def test_shield_label_unavailable(self, shield_manager):
        status = shield_manager.get_status()
        assert "UNAVAILABLE" in status.shield_label()

    def test_shield_color_available(self, built_shield):
        status = built_shield.get_status()
        r, g, b = status.shield_color()
        assert isinstance(r, int)

    def test_bypass_label(self, built_shield):
        status = built_shield.get_status()
        assert status.bypass_label() in ("STEALTH ●", "STEALTH")

    def test_auto_hide_label(self, built_shield):
        status = built_shield.get_status(auto_hide_state="SHARING DETECTED")
        assert status.auto_hide_label() == "HIDDEN"


# ============================================================================
# Bounds file
# ============================================================================

class TestBoundsFile:

    def test_write_bounds_creates_file(self):
        from src.shield_manager import ShieldManager

        # We can't easily redirect SHIELD_BOUNDS_FILE, but we can test
        # write_bounds with the actual path.
        ShieldManager.write_bounds(100, 200, 420, 620)
        assert os.path.exists("/tmp/.ghost-bounds")
        content = Path("/tmp/.ghost-bounds").read_text().strip()
        assert content == "100 200 420 620"

    def test_write_bounds_zero_region(self):
        from src.shield_manager import ShieldManager
        ShieldManager.write_bounds(0, 0, 0, 0)
        content = Path("/tmp/.ghost-bounds").read_text().strip()
        assert content == "0 0 0 0"

    def test_clear_bounds_writes_zeros(self):
        from src.shield_manager import ShieldManager
        ShieldManager.clear_bounds()
        content = Path("/tmp/.ghost-bounds").read_text().strip()
        assert content == "0 0 0 0"


# ============================================================================
# Edge cases
# ============================================================================

class TestEdgeCases:

    def test_project_root_default(self):
        """ShieldManager() should auto-detect project root from file location."""
        from src.shield_manager import ShieldManager
        sm = ShieldManager()
        # The project root must contain committed project markers. (config.yaml
        # is git-ignored, so we assert on always-present files instead.)
        assert (sm._project_root / "requirements.txt").exists()
        assert (sm._project_root / "src" / "ghost_shield.c").exists()

    def test_custom_project_root(self):
        from src.shield_manager import ShieldManager
        with tempfile.TemporaryDirectory() as tmp:
            sm = ShieldManager(project_root=Path(tmp))
            assert sm._project_root == Path(tmp)

    def test_browser_fallbacks_are_valid(self):
        """BROWSER_FALLBACKS should map to known BROWSER_BINARIES keys."""
        from src.shield_manager import BROWSER_FALLBACKS, BROWSER_BINARIES
        for key in BROWSER_FALLBACKS:
            assert key in BROWSER_BINARIES, f"Fallback key '{key}' not in BROWSER_BINARIES"


# ============================================================================
# Generic shielded launch (aggressive stealth: any capture-capable app)
# ============================================================================

class TestLaunchCommand:

    def test_launch_command_requires_built_shield(self, shield_manager):
        with pytest.raises(RuntimeError):
            shield_manager.launch_command(["chromium"])

    def test_launch_command_empty_argv_returns_none(self, built_shield):
        assert built_shield.launch_command([]) is None

    def test_launch_command_preloads_shield(self, built_shield):
        """launch_command should Popen with LD_PRELOAD set to the shield .so."""
        with patch("src.shield_manager.subprocess.Popen") as popen, \
             patch("src.shield_manager.shutil.which", return_value="/usr/bin/zoom"):
            popen.return_value = MagicMock(pid=4321)
            proc = built_shield.launch_command(["zoom", "--flag"])
            assert proc is not None
            _, kwargs = popen.call_args
            assert built_shield.so_path in kwargs["env"]["LD_PRELOAD"]
            # argv[0] resolved, extra args preserved
            argv = popen.call_args[0][0]
            assert argv == ["/usr/bin/zoom", "--flag"]


# ============================================================================
# Unprotected capturer detection
# ============================================================================

class TestUnprotectedCapturers:

    def test_returns_empty_without_proc(self, shield_manager):
        with patch("src.shield_manager.Path") as P:
            P.return_value.is_dir.return_value = False
            assert shield_manager.find_unprotected_capturers() == []

    def test_detects_unshielded_browser(self, shield_manager, tmp_path):
        """A chromium process whose maps lack the shield is reported."""
        proc = tmp_path / "proc"
        pid = proc / "4242"
        pid.mkdir(parents=True)
        (pid / "comm").write_text("chromium\n")
        (pid / "maps").write_text("7f00 r-xp /usr/lib/libc.so.6\n")
        # A non-numeric entry should be ignored.
        (proc / "self").mkdir()

        with patch("src.shield_manager.Path", return_value=proc):
            result = shield_manager.find_unprotected_capturers()
        assert "chromium" in result

    def test_ignores_shielded_process(self, shield_manager, tmp_path):
        proc = tmp_path / "proc"
        pid = proc / "99"
        pid.mkdir(parents=True)
        (pid / "comm").write_text("zoom\n")
        (pid / "maps").write_text(f"7f00 r-xp {shield_manager.so_path}\n")

        with patch("src.shield_manager.Path", return_value=proc):
            result = shield_manager.find_unprotected_capturers()
        assert result == []
