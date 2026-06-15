"""
Tests for src/ui_shell.py

Run with: python -m pytest tests/test_ui.py -v
"""

import sys
import time

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

# ---------------------------------------------------------------------------
# Session-scoped QApplication fixture
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture
def ghost_window(qapp):
    from unittest.mock import patch

    from src.ui_shell import GhostWindow, _ScreenShareMonitor

    # Patch the monitor so it never spawns a real background thread in tests
    with patch.object(_ScreenShareMonitor, "start"):
        win = GhostWindow()
    yield win
    win._monitor.stop = lambda: None  # prevent wait() on a never-started thread
    win.close()


# ---------------------------------------------------------------------------
# Instantiation
# ---------------------------------------------------------------------------


class TestInstantiation:
    def test_creates_without_error(self, ghost_window):
        assert ghost_window is not None

    def test_default_size(self, ghost_window):
        assert ghost_window.width() == 420
        assert ghost_window.height() == 620

    def test_has_chat_input(self, ghost_window):
        assert ghost_window._chat_input is not None

    def test_has_chat_view(self, ghost_window):
        assert ghost_window._chat_view is not None

    def test_has_status_label(self, ghost_window):
        assert ghost_window._status_label is not None


# ---------------------------------------------------------------------------
# Thread-safe public API
# ---------------------------------------------------------------------------


class TestPublicAPI:
    def test_append_user_message_no_crash(self, ghost_window, qapp):
        ghost_window.append_user_message("What was the deadline?")
        qapp.processEvents()

    def test_append_ai_message_no_crash(self, ghost_window, qapp):
        ghost_window.append_ai_message("The deadline was March 15.")
        qapp.processEvents()

    def test_append_system_note_no_crash(self, ghost_window, qapp):
        ghost_window.append_system_note("Listening…")
        qapp.processEvents()

    def test_set_status_updates_label(self, ghost_window, qapp):
        ghost_window.set_status("Processing…")
        qapp.processEvents()
        assert ghost_window._status_label.text() == "Processing…"

    def test_set_context_info_updates_label(self, ghost_window, qapp):
        ghost_window.set_context_info("~120 words captured")
        qapp.processEvents()
        assert "120" in ghost_window._context_label.text()

    def test_update_response_alias_no_crash(self, ghost_window, qapp):
        """update_response() is a backward-compat alias for append_ai_message()."""
        ghost_window.update_response("- Point 1\n- Point 2")
        qapp.processEvents()

    def test_clear_display_clears_chat(self, ghost_window, qapp):
        ghost_window.append_ai_message("Some content")
        qapp.processEvents()
        ghost_window.clear_display()
        qapp.processEvents()
        assert ghost_window._chat_view.toPlainText().strip() == ""


# ---------------------------------------------------------------------------
# Chat input signal
# ---------------------------------------------------------------------------


class TestChatInput:
    def test_chat_submitted_signal_fires_on_send(self, ghost_window, qapp):
        received = []
        ghost_window.chat_submitted.connect(lambda m: received.append(m))
        ghost_window._chat_input.setText("hello world")
        ghost_window._on_send()
        qapp.processEvents()
        assert received == ["hello world"]

    def test_send_clears_input_field(self, ghost_window, qapp):
        ghost_window._chat_input.setText("test message")
        ghost_window._on_send()
        qapp.processEvents()
        assert ghost_window._chat_input.text() == ""

    def test_empty_send_does_not_emit(self, ghost_window, qapp):
        received = []
        ghost_window.chat_submitted.connect(lambda m: received.append(m))
        ghost_window._chat_input.setText("   ")
        ghost_window._on_send()
        qapp.processEvents()
        assert received == []


# ---------------------------------------------------------------------------
# Visibility toggle
# ---------------------------------------------------------------------------


class TestVisibilityToggle:
    def test_toggle_hides_visible_window(self, ghost_window, qapp):
        ghost_window.show()
        qapp.processEvents()
        ghost_window.toggle_visibility()
        qapp.processEvents()
        assert not ghost_window.isVisible()

    def test_toggle_shows_hidden_window(self, ghost_window, qapp):
        ghost_window.hide()
        qapp.processEvents()
        ghost_window.toggle_visibility()
        qapp.processEvents()
        assert ghost_window.isVisible()

    def test_toggle_emits_signal(self, ghost_window, qapp):
        received = []
        ghost_window.visibility_toggled.connect(lambda v: received.append(v))
        ghost_window.show()
        qapp.processEvents()
        ghost_window.toggle_visibility()
        qapp.processEvents()
        assert len(received) == 1
        assert received[0] is False


# ---------------------------------------------------------------------------
# Panic hide
# ---------------------------------------------------------------------------


class TestPanicHide:
    def test_panic_hides_window(self, ghost_window, qapp):
        ghost_window.show()
        qapp.processEvents()
        ghost_window.panic_hide()
        qapp.processEvents()
        assert not ghost_window.isVisible()
        assert ghost_window._user_hidden is True

    def test_panic_never_toggles_back_on(self, ghost_window, qapp):
        ghost_window.hide()
        qapp.processEvents()
        ghost_window.panic_hide()
        qapp.processEvents()
        # Panic always hides, even if the window was already hidden.
        assert not ghost_window.isVisible()

    def test_panic_emits_false(self, ghost_window, qapp):
        received = []
        ghost_window.visibility_toggled.connect(lambda v: received.append(v))
        ghost_window.show()
        qapp.processEvents()
        ghost_window.panic_hide()
        qapp.processEvents()
        assert received and received[-1] is False


# ---------------------------------------------------------------------------
# Capture bounds (HiDPI scaling)
# ---------------------------------------------------------------------------


class TestCaptureBounds:
    def test_bounds_scaled_by_device_pixel_ratio(self, ghost_window, qapp, tmp_path):
        from unittest.mock import patch

        bounds_file = tmp_path / "bounds"

        ghost_window.show()
        qapp.processEvents()

        # Compute expectations from the window's actual geometry (offscreen Qt
        # may not honor an explicit move/resize), at a forced 2x scale.
        pos = ghost_window.pos()
        win_w, win_h = ghost_window.width(), ghost_window.height()
        ghost_window._shield_manager = None
        with (
            patch.object(ghost_window, "_device_pixel_ratio", return_value=2.0),
            patch("src.ui_shell.open", lambda *a, **k: open(bounds_file, "w"), create=True),
        ):
            ghost_window._write_bounds()

        x, y, w, h = (int(v) for v in bounds_file.read_text().split())
        assert x == pos.x() * 2
        assert y == pos.y() * 2
        assert w >= win_w * 2  # rounded outward, never under-covers
        assert h >= win_h * 2

    def test_hidden_window_writes_zero_bounds(self, ghost_window, qapp, tmp_path):
        from unittest.mock import patch

        bounds_file = tmp_path / "bounds"
        ghost_window.hide()
        qapp.processEvents()
        ghost_window._shield_manager = None
        with patch("src.ui_shell.open", lambda *a, **k: open(bounds_file, "w"), create=True):
            ghost_window._write_bounds()
        assert bounds_file.read_text().split() == ["0", "0", "0", "0"]


# ---------------------------------------------------------------------------
# Window flags
# ---------------------------------------------------------------------------


class TestWindowFlags:
    def test_frameless(self, ghost_window):
        assert ghost_window.windowFlags() & Qt.WindowType.FramelessWindowHint

    def test_stays_on_top(self, ghost_window):
        assert ghost_window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint

    def test_tool_type(self, ghost_window):
        assert ghost_window.windowFlags() & Qt.WindowType.Tool


# ---------------------------------------------------------------------------
# Markdown helper
# ---------------------------------------------------------------------------


class TestMarkdownHelper:
    def test_bold(self, ghost_window):
        html = ghost_window._markdown_to_html("**hello**")
        assert "<b>hello</b>" in html

    def test_bullet_list(self, ghost_window):
        html = ghost_window._markdown_to_html("- item one\n- item two")
        assert "<ul" in html
        assert "item one" in html
        assert "item two" in html

    def test_plain_text_passes_through(self, ghost_window):
        html = ghost_window._markdown_to_html("hello world")
        assert "hello world" in html

    def test_code_block_rendered(self, ghost_window):
        html = ghost_window._markdown_to_html("```python\nprint('hi')\n```")
        assert "<pre" in html
        assert "print" in html

    def test_inline_code_rendered(self, ghost_window):
        html = ghost_window._markdown_to_html("use `len(x)` here")
        assert "<code" in html
        assert "len(x)" in html


# ---------------------------------------------------------------------------
# Screen-share auto-hide
# ---------------------------------------------------------------------------


class TestScreenShareAutoHide:
    def test_sharing_signal_hides_window(self, ghost_window, qapp):
        ghost_window.show()
        qapp.processEvents()
        assert ghost_window.isVisible()

        # Simulate monitor detecting screen share
        ghost_window._on_sharing_changed(True)
        qapp.processEvents()

        assert not ghost_window.isVisible()
        assert ghost_window._hidden_by_sharing is True

    def test_sharing_stopped_restores_window(self, ghost_window, qapp):
        ghost_window.show()
        qapp.processEvents()

        ghost_window._on_sharing_changed(True)
        qapp.processEvents()
        assert not ghost_window.isVisible()

        ghost_window._on_sharing_changed(False)
        qapp.processEvents()

        assert ghost_window.isVisible()
        assert ghost_window._hidden_by_sharing is False

    def test_sharing_stopped_respects_user_hidden(self, ghost_window, qapp):
        """If the user manually hid the window, sharing end should NOT show it."""
        ghost_window.show()
        qapp.processEvents()

        # User manually hides
        ghost_window._user_hidden = True
        ghost_window.hide()
        qapp.processEvents()

        # Screen share cycle
        ghost_window._on_sharing_changed(True)
        ghost_window._on_sharing_changed(False)
        qapp.processEvents()

        # Should still be hidden (user chose to hide it)
        assert not ghost_window.isVisible()

    def test_share_badge_visible_during_sharing(self, ghost_window, qapp):
        ghost_window._on_sharing_changed(True)
        qapp.processEvents()
        # isVisible() checks parent chain — parent is auto-hidden.
        # Show parent directly to verify the badge's explicit visibility was set.
        ghost_window.show()
        qapp.processEvents()
        assert ghost_window._share_badge.isVisible()

    def test_share_badge_hidden_after_sharing_ends(self, ghost_window, qapp):
        ghost_window._on_sharing_changed(True)
        ghost_window._on_sharing_changed(False)
        qapp.processEvents()
        assert not ghost_window._share_badge.isVisible()


# ---------------------------------------------------------------------------
# ScreenShareMonitor unit tests
# ---------------------------------------------------------------------------


class TestXGetImageMonitor:
    def test_instantiates(self, qapp):
        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        assert m is not None

    def test_capturing_starts_false(self, qapp):
        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        assert m.capturing is False

    def test_capturing_true_when_threshold_exceeded(self, qapp):
        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        now = time.time()
        with m._lock:
            m._last_call = now
            m._recent = [now] * m._THRESHOLD
            m._capturing = True
        assert m.capturing is True

    def test_capturing_auto_clears_after_idle(self, qapp):
        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        with m._lock:
            m._capturing = True
            m._last_call = time.time() - (m._IDLE_TIMEOUT + 1)
        assert m.capturing is False

    def test_start_returns_bool(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        mock_dpy = MagicMock()
        mock_dpy.has_extension.return_value = False
        with patch("Xlib.display.Display", return_value=mock_dpy):
            result = m.start()
        assert isinstance(result, bool)

    def test_start_false_when_record_unavailable(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        mock_dpy = MagicMock()
        mock_dpy.has_extension.return_value = False
        with patch("Xlib.display.Display", return_value=mock_dpy):
            assert m.start() is False

    def test_start_false_when_xlib_unavailable(self, qapp):
        from unittest.mock import patch

        from src.ui_shell import _XGetImageMonitor

        m = _XGetImageMonitor()
        with patch.dict("sys.modules", {"Xlib": None, "Xlib.display": None}):
            result = m.start()
        assert result is False


class TestScreenShareMonitor:
    def test_instantiates(self, qapp):
        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        assert m is not None
        m.stop = lambda: None

    def test_check_x11_windows_returns_bool(self, qapp):
        from unittest.mock import patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.stdout = "1234 N some-desktop Chrome"
            result = m._check_x11_windows()
            assert isinstance(result, bool)
        m.stop = lambda: None

    def test_check_x11_windows_detects_sharing(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "1234 N desktop Chrome – You are sharing your screen"
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_x11_windows() is True
        m.stop = lambda: None

    def test_check_x11_windows_no_false_positive(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "1234 N desktop Chrome – Google Meet\n5678 N terminal bash"
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_x11_windows() is False
        m.stop = lambda: None

    def test_check_xdotool_windows_returns_bool(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "12345\n"
        with patch("subprocess.run", return_value=mock_r):
            result = m._check_xdotool_windows()
            assert isinstance(result, bool)
        m.stop = lambda: None

    def test_check_xdotool_windows_detects_sharing(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "12345\n"  # non-empty = window found
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_xdotool_windows() is True
        m.stop = lambda: None

    def test_check_xdotool_windows_silent_when_not_installed(self, qapp):
        from unittest.mock import patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        with patch("subprocess.run", side_effect=FileNotFoundError):
            assert m._check_xdotool_windows() is False
        m.stop = lambda: None

    def test_check_xdotool_windows_no_false_positive(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = ""  # empty = no matching window
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_xdotool_windows() is False
        m.stop = lambda: None

    def test_check_screen_capture_processes_returns_bool(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "bash\npython main.py\n"
        with patch("subprocess.run", return_value=mock_r):
            result = m._check_screen_capture_processes()
            assert isinstance(result, bool)
        m.stop = lambda: None

    def test_check_screen_capture_processes_detects_x11grab(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "ffmpeg -f x11grab -r 30 -s 1920x1080 -i :0 out.mp4\n"
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_screen_capture_processes() is True
        m.stop = lambda: None

    def test_check_screen_capture_processes_no_false_positive(self, qapp):
        from unittest.mock import MagicMock, patch

        from src.ui_shell import _ScreenShareMonitor

        m = _ScreenShareMonitor()
        mock_r = MagicMock()
        mock_r.stdout = "chrome --type=renderer\nffmpeg -f pulse -i default out.mp3\n"
        with patch("subprocess.run", return_value=mock_r):
            assert m._check_screen_capture_processes() is False
        m.stop = lambda: None
