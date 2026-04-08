"""
Stealth overlay UI for Ghost Assistant.
Chat-first interface: conversation history + input box.
Always-on-top, frameless, off taskbar/Alt-Tab, never steals focus.
All public methods are thread-safe via Qt signals.
"""

import re
import logging
import subprocess
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot, QPoint
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

_STYLESHEET = """
QMainWindow, QWidget#central {
    background-color: #1a1a2e;
}
QWidget {
    background-color: #1a1a2e;
    color: #e0e0e0;
    font-family: "DejaVu Sans", "Segoe UI", sans-serif;
    font-size: 12px;
}
QTextBrowser {
    background-color: #16213e;
    color: #e0e0e0;
    border: 1px solid #0f3460;
    border-radius: 4px;
    padding: 6px;
    font-size: 12px;
}
QLineEdit {
    background-color: #16213e;
    color: #e0e0e0;
    border: 1px solid #0f3460;
    border-radius: 4px;
    padding: 6px 8px;
    font-size: 12px;
}
QLineEdit:focus {
    border: 1px solid #3a7bd5;
}
QPushButton {
    background-color: #0f3460;
    color: #e0e0e0;
    border: none;
    padding: 6px 12px;
    border-radius: 4px;
    font-size: 11px;
}
QPushButton:hover { background-color: #1a5276; }
QPushButton:pressed { background-color: #0a2540; }
QPushButton#send_btn {
    background-color: #1a5276;
    font-weight: bold;
    min-width: 40px;
}
QPushButton#send_btn:hover { background-color: #2e86c1; }
QLabel#title {
    color: #5d8aa8;
    font-size: 10px;
    font-weight: bold;
    letter-spacing: 2px;
}
QLabel#status {
    color: #555577;
    font-size: 10px;
    padding: 2px 0;
}
QLabel#context_label {
    color: #445566;
    font-size: 9px;
    padding: 1px 0;
}
"""

# HTML templates for chat bubbles
_USER_MSG_HTML = """
<div style="margin:6px 0; text-align:right;">
  <span style="display:inline-block; background:#1a3a5c; color:#c8e0f4;
               padding:5px 10px; border-radius:10px 10px 2px 10px;
               font-size:11px; max-width:90%;">{text}</span>
</div>
"""

_AI_MSG_HTML = """
<div style="margin:6px 0;">
  <span style="color:#5d8aa8; font-size:9px; font-weight:bold;">{label}</span><br>
  <span style="display:inline-block; background:#0d2137; color:#d8eaf6;
               padding:5px 10px; border-radius:10px 10px 10px 2px;
               font-size:11px; max-width:95%;">{text}</span>
</div>
"""

_SYSTEM_NOTE_HTML = """
<div style="margin:3px 0; text-align:center;">
  <span style="color:#3a5066; font-size:9px; font-style:italic;">{text}</span>
</div>
"""


def _md_to_inline_html(text: str) -> str:
    """Minimal markdown → HTML for inside chat bubbles."""
    # Escape HTML first
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Bold
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    # Bullet lines
    lines = text.split("\n")
    result: list[str] = []
    in_list = False
    for line in lines:
        if re.match(r"^\s*[\*\-]\s+(.+)", line):
            if not in_list:
                result.append("<ul style='margin:2px 0 2px 12px; padding:0;'>")
                in_list = True
            content = re.sub(r"^\s*[\*\-]\s+", "", line)
            result.append(f"<li style='margin:1px 0;'>{content}</li>")
        else:
            if in_list:
                result.append("</ul>")
                in_list = False
            if line.strip():
                result.append(line + "<br>")
    if in_list:
        result.append("</ul>")
    return "".join(result).removesuffix("<br>")


class _ChatInput(QLineEdit):
    """QLineEdit that emits submit_pressed on Enter."""
    submit_pressed = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submit_pressed.emit()
        else:
            super().keyPressEvent(event)


class GhostWindow(QMainWindow):
    """
    Stealth floating chat window.
    Shows conversation history, accepts user questions, displays AI replies.
    All public methods are thread-safe.
    """

    # Internal signals (thread → Qt main thread)
    _append_user_sig  = pyqtSignal(str)
    _append_ai_sig    = pyqtSignal(str, str)   # (label, text)
    _append_note_sig  = pyqtSignal(str)
    _status_sig       = pyqtSignal(str)
    _context_sig      = pyqtSignal(str)
    _toggle_sig       = pyqtSignal()
    _clear_sig        = pyqtSignal()
    _set_input_sig    = pyqtSignal(str)

    # Public signals
    chat_submitted      = pyqtSignal(str)   # user typed a message and hit send
    clear_requested     = pyqtSignal()
    visibility_toggled  = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self._drag_pos: Optional[QPoint] = None
        self._setup_window()
        self._build_ui()
        self._connect_signals()
        self._apply_theme()
        self._position_on_right()

    # ------------------------------------------------------------------
    # Public thread-safe API
    # ------------------------------------------------------------------

    def append_user_message(self, text: str) -> None:
        """Add a user chat bubble. Safe from any thread."""
        self._append_user_sig.emit(text)

    def append_ai_message(self, text: str, label: str = "GHOST") -> None:
        """Add an AI chat bubble. Safe from any thread."""
        self._append_ai_sig.emit(label, text)

    def append_system_note(self, text: str) -> None:
        """Add a small centred system note. Safe from any thread."""
        self._append_note_sig.emit(text)

    def set_status(self, status: str) -> None:
        """Update the bottom status label. Safe from any thread."""
        self._status_sig.emit(status)

    def set_context_info(self, text: str) -> None:
        """Update the tiny context counter (e.g. '142 words captured'). Safe from any thread."""
        self._context_sig.emit(text)

    def toggle_visibility(self) -> None:
        """Show/hide. Safe from any thread."""
        self._toggle_sig.emit()

    def clear_display(self) -> None:
        """Clear chat history. Safe from any thread."""
        self._clear_sig.emit()

    # Backward-compat alias used by orchestrator
    def update_response(self, text: str) -> None:
        self.append_ai_message(text)

    # ------------------------------------------------------------------
    # Window setup
    # ------------------------------------------------------------------

    def _setup_window(self) -> None:
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowOpacity(0.93)
        self.resize(420, 620)
        self.setWindowTitle("Ghost")

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)

        # ── Header ──────────────────────────────────────────────────
        header = QHBoxLayout()
        title = QLabel("GHOST")
        title.setObjectName("title")
        self._context_label = QLabel("")
        self._context_label.setObjectName("context_label")
        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(44)
        clear_btn.clicked.connect(self._on_clear_clicked)
        header.addWidget(title)
        header.addWidget(self._context_label)
        header.addStretch()
        header.addWidget(clear_btn)
        root.addLayout(header)

        # ── Chat history ─────────────────────────────────────────────
        self._chat_view = QTextBrowser()
        self._chat_view.setReadOnly(True)
        self._chat_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chat_view.setOpenExternalLinks(False)
        root.addWidget(self._chat_view, stretch=1)

        # ── Input row ────────────────────────────────────────────────
        input_row = QHBoxLayout()
        input_row.setSpacing(4)
        self._chat_input = _ChatInput()
        self._chat_input.setPlaceholderText("Ask about the meeting…")
        self._chat_input.submit_pressed.connect(self._on_send)
        send_btn = QPushButton("↑")
        send_btn.setObjectName("send_btn")
        send_btn.setFixedWidth(36)
        send_btn.clicked.connect(self._on_send)
        input_row.addWidget(self._chat_input)
        input_row.addWidget(send_btn)
        root.addLayout(input_row)

        # ── Status bar ───────────────────────────────────────────────
        self._status_label = QLabel("Ready")
        self._status_label.setObjectName("status")
        root.addWidget(self._status_label)

    def _connect_signals(self) -> None:
        self._append_user_sig.connect(self._do_append_user)
        self._append_ai_sig.connect(self._do_append_ai)
        self._append_note_sig.connect(self._do_append_note)
        self._status_sig.connect(self._do_set_status)
        self._context_sig.connect(self._do_set_context)
        self._toggle_sig.connect(self._do_toggle)
        self._clear_sig.connect(self._do_clear)

    def _apply_theme(self) -> None:
        self.setStyleSheet(_STYLESHEET)

    def _position_on_right(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        x = screen.width() - self.width() - 10
        y = (screen.height() - self.height()) // 2
        self.move(x, y)

    # ------------------------------------------------------------------
    # Screen-capture exclusion
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        """Apply screen-capture exclusion after the window is mapped in X11."""
        super().showEvent(event)
        # Delay slightly so the window is fully mapped before we touch its X11 id
        QTimer.singleShot(250, self._apply_capture_exclusion)

    def _apply_capture_exclusion(self) -> None:
        """
        Tell the compositor to render this window directly to the display output,
        bypassing the compositor's off-screen framebuffer.

        Effect: screen-sharing tools that capture via PipeWire / XComposite
        (Chrome, Firefox, Zoom on Linux with portal) will NOT see this window,
        but you will see it on your physical display.

        Limitation: tools that capture the raw DRM/KMS framebuffer (e.g. OBS
        with a display capture source) will still see it.  In that case, share
        a specific *window* rather than the whole screen instead.
        """
        try:
            win_id = str(int(self.winId()))
            # _NET_WM_BYPASS_COMPOSITOR = 1  →  bypass compositor when possible
            subprocess.run(
                ["xprop", "-id", win_id,
                 "-f", "_NET_WM_BYPASS_COMPOSITOR", "32c",
                 "-set", "_NET_WM_BYPASS_COMPOSITOR", "1"],
                capture_output=True, timeout=2,
            )
            logger.debug("Screen-capture exclusion applied (bypass compositor)")
        except Exception as exc:
            logger.warning(f"Could not apply capture exclusion: {exc}")

    # ------------------------------------------------------------------
    # Slots (Qt main thread)
    # ------------------------------------------------------------------

    @pyqtSlot(str)
    def _do_append_user(self, text: str) -> None:
        safe = _md_to_inline_html(text)
        self._chat_view.append(_USER_MSG_HTML.format(text=safe))
        self._scroll_to_bottom()

    @pyqtSlot(str, str)
    def _do_append_ai(self, label: str, text: str) -> None:
        safe = _md_to_inline_html(text)
        self._chat_view.append(_AI_MSG_HTML.format(label=label, text=safe))
        self._scroll_to_bottom()

    @pyqtSlot(str)
    def _do_append_note(self, text: str) -> None:
        self._chat_view.append(_SYSTEM_NOTE_HTML.format(text=text))
        self._scroll_to_bottom()

    @pyqtSlot(str)
    def _do_set_status(self, status: str) -> None:
        self._status_label.setText(status)

    @pyqtSlot(str)
    def _do_set_context(self, text: str) -> None:
        self._context_label.setText(text)

    @pyqtSlot()
    def _do_toggle(self) -> None:
        visible = not self.isVisible()
        self.show() if visible else self.hide()
        self.visibility_toggled.emit(visible)

    @pyqtSlot()
    def _do_clear(self) -> None:
        self._chat_view.clear()
        self.clear_requested.emit()

    def _on_clear_clicked(self) -> None:
        self._do_clear()

    def _on_send(self) -> None:
        text = self._chat_input.text().strip()
        if text:
            self._chat_input.clear()
            self.chat_submitted.emit(text)

    def _scroll_to_bottom(self) -> None:
        sb = self._chat_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ------------------------------------------------------------------
    # Drag
    # ------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() == Qt.MouseButton.LeftButton and self._drag_pos is not None:
            delta = event.globalPosition().toPoint() - self._drag_pos
            self.move(self.pos() + delta)
            self._drag_pos = event.globalPosition().toPoint()

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None

    # ------------------------------------------------------------------
    # Legacy compat helpers (tests use these directly)
    # ------------------------------------------------------------------

    def _markdown_to_html(self, text: str) -> str:
        return _md_to_inline_html(text)
