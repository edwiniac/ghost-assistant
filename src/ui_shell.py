"""
Stealth overlay UI for Ghost Assistant.
Chat-first interface: conversation history + input box.
Always-on-top, frameless, off taskbar/Alt-Tab, never steals focus.
All public methods are thread-safe via Qt signals.

Screen-capture exclusion
------------------------
On X11/Cinnamon, the window is hidden from compositor-based screen capture
(Chrome/Firefox PipeWire portal, XGetImage) by setting two X11 properties:

  _NET_WM_BYPASS_COMPOSITOR = 1
      Instructs the Muffin compositor to render this window to a direct
      hardware overlay plane rather than its composited framebuffer.
      Screen-share tools that capture the compositor's output won't see it;
      your physical monitor will.

  _NET_WM_STATE_SKIP_TASKBAR + _NET_WM_STATE_SKIP_PAGER
      Belt-and-suspenders with Qt.WindowType.Tool — ensures the window
      never appears in taskbar, pager, or window-picker dialogs.

Implementation uses python-xlib when available (synchronous, no subprocess
race conditions), falling back to xprop subprocess.

Limitation: Tools that capture the raw DRM/KMS framebuffer (e.g. OBS
Display Capture) will still see this window.  Mitigation: share a specific
browser *window* instead of the whole screen.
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
QLabel#stealth_indicator {
    color: #1a4a1a;
    font-size: 9px;
    padding: 1px 4px;
    border-radius: 3px;
    background-color: #0d1f0d;
}
QLabel#stealth_indicator[active="true"] {
    color: #44aa44;
    background-color: #0d2a0d;
}
"""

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
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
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

    _append_user_sig  = pyqtSignal(str)
    _append_ai_sig    = pyqtSignal(str, str)
    _append_note_sig  = pyqtSignal(str)
    _status_sig       = pyqtSignal(str)
    _context_sig      = pyqtSignal(str)
    _toggle_sig       = pyqtSignal()
    _clear_sig        = pyqtSignal()

    chat_submitted      = pyqtSignal(str)
    clear_requested     = pyqtSignal()
    visibility_toggled  = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self._drag_pos: Optional[QPoint] = None
        self._stealth_active = False
        self._setup_window()
        self._build_ui()
        self._connect_signals()
        self._apply_theme()
        self._position_on_right()

    # ------------------------------------------------------------------
    # Public thread-safe API
    # ------------------------------------------------------------------

    def append_user_message(self, text: str) -> None:
        self._append_user_sig.emit(text)

    def append_ai_message(self, text: str, label: str = "GHOST") -> None:
        self._append_ai_sig.emit(label, text)

    def append_system_note(self, text: str) -> None:
        self._append_note_sig.emit(text)

    def set_status(self, status: str) -> None:
        self._status_sig.emit(status)

    def set_context_info(self, text: str) -> None:
        self._context_sig.emit(text)

    def toggle_visibility(self) -> None:
        self._toggle_sig.emit()

    def clear_display(self) -> None:
        self._clear_sig.emit()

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
        self._stealth_label = QLabel("STEALTH")
        self._stealth_label.setObjectName("stealth_indicator")
        self._stealth_label.setToolTip(
            "Green = bypass compositor active (hidden from screen share)\n"
            "Dark = bypass not confirmed\n\n"
            "If visible in screen share: share a specific browser window\n"
            "instead of the whole screen."
        )
        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(44)
        clear_btn.clicked.connect(self._on_clear_clicked)
        header.addWidget(title)
        header.addWidget(self._context_label)
        header.addStretch()
        header.addWidget(self._stealth_label)
        header.addWidget(clear_btn)
        root.addLayout(header)

        self._chat_view = QTextBrowser()
        self._chat_view.setReadOnly(True)
        self._chat_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chat_view.setOpenExternalLinks(False)
        root.addWidget(self._chat_view, stretch=1)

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
        """Apply screen-capture exclusion after the window is mapped."""
        super().showEvent(event)
        # Give the WM time to map the window, then set X11 properties.
        # 300 ms is enough for Muffin to process the MapNotify.
        QTimer.singleShot(300, self._apply_capture_exclusion)

    def _apply_capture_exclusion(self) -> None:
        """
        Set X11 window properties to hide from compositor-based screen capture.

        Primary strategy: python-xlib (synchronous, no subprocess race).
        Fallback strategy: xprop subprocess.

        Properties set:
          _NET_WM_BYPASS_COMPOSITOR = 1
              Compositor renders this window to a hardware overlay plane,
              bypassing the composited framebuffer that PipeWire/XGetImage
              captures.

          _NET_WM_STATE with SKIP_TASKBAR + SKIP_PAGER
              Belt-and-suspenders: ensures the window never appears in
              taskbar, pager, or the alt-tab / window-sharing picker.
        """
        success = self._try_xlib_exclusion()
        if not success:
            success = self._try_xprop_exclusion()

        self._stealth_active = success
        label = self._stealth_label
        label.setProperty("active", "true" if success else "false")
        # Force Qt to re-evaluate the stylesheet property selector
        label.style().unpolish(label)
        label.style().polish(label)
        if success:
            logger.info("Screen-capture exclusion active.")
        else:
            logger.warning("Screen-capture exclusion could not be applied.")

    def _try_xlib_exclusion(self) -> bool:
        """Use python-xlib to set bypass-compositor and state atoms."""
        try:
            from Xlib import display as Xdisplay, Xatom
            dpy = Xdisplay.Display()
            win_id = int(self.winId())
            win = dpy.create_resource_object("window", win_id)

            # _NET_WM_BYPASS_COMPOSITOR = 1  →  render to hardware overlay
            bypass_atom = dpy.intern_atom("_NET_WM_BYPASS_COMPOSITOR", False)
            win.change_property(bypass_atom, Xatom.CARDINAL, 32, [1])

            # Add SKIP_TASKBAR + SKIP_PAGER to _NET_WM_STATE
            state_atom      = dpy.intern_atom("_NET_WM_STATE", False)
            skip_taskbar    = dpy.intern_atom("_NET_WM_STATE_SKIP_TASKBAR", False)
            skip_pager      = dpy.intern_atom("_NET_WM_STATE_SKIP_PAGER", False)
            win.change_property(state_atom, Xatom.ATOM, 32,
                                [skip_taskbar, skip_pager])

            dpy.flush()
            dpy.close()
            logger.debug("Capture exclusion set via python-xlib.")
            return True
        except ImportError:
            logger.debug("python-xlib not installed — falling back to xprop.")
            return False
        except Exception as exc:
            logger.debug(f"python-xlib exclusion failed: {exc}")
            return False

    def _try_xprop_exclusion(self) -> bool:
        """Fallback: set bypass-compositor via xprop subprocess."""
        try:
            win_id = str(int(self.winId()))
            r = subprocess.run(
                ["xprop", "-id", win_id,
                 "-f", "_NET_WM_BYPASS_COMPOSITOR", "32c",
                 "-set", "_NET_WM_BYPASS_COMPOSITOR", "1"],
                capture_output=True, check=False, timeout=3,
            )
            success = r.returncode == 0
            if success:
                logger.debug("Capture exclusion set via xprop.")
            return success
        except Exception as exc:
            logger.warning(f"xprop exclusion also failed: {exc}")
            return False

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
    # Legacy compat helpers
    # ------------------------------------------------------------------

    def _markdown_to_html(self, text: str) -> str:
        return _md_to_inline_html(text)
