"""
Tests for src/ui_shell.py

Run with: python -m pytest tests/test_ui.py -v
"""

import sys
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
    from src.ui_shell import GhostWindow
    win = GhostWindow()
    yield win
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
