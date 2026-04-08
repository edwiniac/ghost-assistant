"""
Stealth overlay UI for Ghost Assistant.
Chat-first interface: conversation history + input box.
Always-on-top, frameless, off taskbar/Alt-Tab, never steals focus.
All public methods are thread-safe via Qt signals.

Screen-capture invisibility
---------------------------
On X11, Chrome/Google Meet uses raw XGetImage on the root window for
screen capture (no PipeWire ScreenCast portal is installed on this system).
XGetImage captures the compositor's composited framebuffer — every window
visible on screen is included.

Two-layer defence:

Layer 1 — _NET_WM_BYPASS_COMPOSITOR=1
  If the GPU has available hardware overlay planes, Muffin renders this
  window to a direct plane instead of its composited framebuffer.
  XGetImage misses hardware overlay content.
  Works on discrete GPUs with overlay plane support; silently ignored on
  integrated graphics or when no planes are available.

Layer 2 — Auto-hide on screen-share detection (reliable fallback)
  _ScreenShareMonitor polls every 1.5 s using three independent signals:
    A. X11 window enumeration: Chrome creates a floating "sharing" banner
    B. xdg-portal D-Bus session objects (covers portal-based capture)
    C. PipeWire Video/Source nodes (covers portal + PipeWire capture)
  When any signal fires, the window hides itself automatically.
  When all signals clear, it reappears.

The green STEALTH badge shows bypass status.
The orange SHARING badge shows when auto-hide fired.
"""

import json
import re
import logging
import subprocess
import time
from typing import Optional

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, pyqtSlot, QPoint
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Stylesheet
# ---------------------------------------------------------------------------

_STYLESHEET = """
QMainWindow, QWidget#central { background-color: #1a1a2e; }
QWidget {
    background-color: #1a1a2e;
    color: #e0e0e0;
    font-family: "DejaVu Sans", "Segoe UI", sans-serif;
    font-size: 12px;
}
QTextBrowser {
    background-color: #16213e; color: #e0e0e0;
    border: 1px solid #0f3460; border-radius: 4px;
    padding: 6px; font-size: 12px;
}
QLineEdit {
    background-color: #16213e; color: #e0e0e0;
    border: 1px solid #0f3460; border-radius: 4px;
    padding: 6px 8px; font-size: 12px;
}
QLineEdit:focus { border: 1px solid #3a7bd5; }
QPushButton {
    background-color: #0f3460; color: #e0e0e0;
    border: none; padding: 6px 12px;
    border-radius: 4px; font-size: 11px;
}
QPushButton:hover  { background-color: #1a5276; }
QPushButton:pressed{ background-color: #0a2540; }
QPushButton#send_btn {
    background-color: #1a5276; font-weight: bold; min-width: 40px;
}
QPushButton#send_btn:hover { background-color: #2e86c1; }
QLabel#title {
    color: #5d8aa8; font-size: 10px;
    font-weight: bold; letter-spacing: 2px;
}
QLabel#status { color: #555577; font-size: 10px; padding: 2px 0; }
QLabel#context_label { color: #445566; font-size: 9px; padding: 1px 0; }
QLabel#badge {
    font-size: 9px; padding: 1px 5px;
    border-radius: 3px; font-weight: bold;
}
"""

# ---------------------------------------------------------------------------
# HTML templates
# ---------------------------------------------------------------------------

_USER_MSG_HTML = """
<div style="margin:6px 0; text-align:right;">
  <span style="display:inline-block; background:#1a3a5c; color:#c8e0f4;
               padding:5px 10px; border-radius:10px 10px 2px 10px;
               font-size:11px; max-width:90%;">{text}</span>
</div>"""

_AI_MSG_HTML = """
<div style="margin:6px 0;">
  <span style="color:#5d8aa8; font-size:9px; font-weight:bold;">{label}</span><br>
  <span style="display:inline-block; background:#0d2137; color:#d8eaf6;
               padding:5px 10px; border-radius:10px 10px 10px 2px;
               font-size:11px; max-width:95%;">{text}</span>
</div>"""

_SYSTEM_NOTE_HTML = """
<div style="margin:3px 0; text-align:center;">
  <span style="color:#3a5066; font-size:9px; font-style:italic;">{text}</span>
</div>"""


# ---------------------------------------------------------------------------
# Markdown helper
# ---------------------------------------------------------------------------

def _md_to_inline_html(text: str) -> str:
    """Minimal markdown → inline HTML for chat bubbles."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    # Code blocks
    text = re.sub(
        r"```(?:\w+\n)?(.*?)```",
        r'<pre style="background:#0a1628;padding:6px;border-radius:4px;'
        r'font-family:monospace;font-size:10px;white-space:pre-wrap;">\1</pre>',
        text, flags=re.DOTALL
    )
    # Inline code
    text = re.sub(r"`([^`]+)`", r'<code style="background:#0a1628;padding:1px 4px;border-radius:2px;font-family:monospace;">\1</code>', text)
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


# ---------------------------------------------------------------------------
# Screen-share detector (background QThread)
# ---------------------------------------------------------------------------

class _ScreenShareMonitor(QThread):
    """
    Polls for active screen capture every 1.5 seconds using three independent
    detection methods.  Emits ``sharing_changed(True)`` when sharing starts,
    ``sharing_changed(False)`` when it stops.

    Detection methods (ordered by reliability on this system):

    A. X11 window title scan (``wmctrl -l``)
       Chrome and Chromium create a small banner window when a tab is sharing
       the screen.  The window title contains keywords like "sharing" or
       "is sharing your screen".

    B. xdg-portal D-Bus session enumeration
       When the portal has an active ScreenCast session, a session object
       appears at ``/org/freedesktop/portal/desktop/session/<token>``.
       We look for sub-paths under ``/session/`` via D-Bus introspect.

    C. PipeWire ``Video/Source`` node
       When screen sharing goes through PipeWire, a ``Video/Source`` node
       appears (its node.name usually contains "xdg-desktop-portal" or
       "pipewire-screencapture").
    """

    sharing_changed = pyqtSignal(bool)   # True = sharing started, False = stopped

    _POLL_INTERVAL = 1.5   # seconds

    # Keywords that appear in Chrome's screen-sharing indicator window title
    _SHARING_KEYWORDS = [
        "is sharing",
        "you are sharing",
        "sharing your screen",
        "screen sharing",
        "tab sharing",
        "window sharing",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self._running = True

    def run(self) -> None:
        while self._running:
            try:
                now_sharing = self._detect()
                if now_sharing != self._active:
                    self._active = now_sharing
                    self.sharing_changed.emit(now_sharing)
            except Exception as e:
                logger.debug(f"ScreenShareMonitor poll error: {e}")
            time.sleep(self._POLL_INTERVAL)

    def stop(self) -> None:
        self._running = False
        self.wait(3000)

    # ------------------------------------------------------------------

    def _detect(self) -> bool:
        return (
            self._check_x11_windows()
            or self._check_portal_sessions()
            or self._check_pipewire_video_source()
        )

    def _check_x11_windows(self) -> bool:
        """A: scan X11 window titles for Chrome's screen-sharing banner."""
        try:
            r = subprocess.run(
                ["wmctrl", "-l"],
                capture_output=True, text=True, timeout=2,
            )
            titles = r.stdout.lower()
            return any(kw in titles for kw in self._SHARING_KEYWORDS)
        except Exception:
            return False

    def _check_portal_sessions(self) -> bool:
        """B: check if the xdg-portal has any active session objects."""
        try:
            r = subprocess.run(
                [
                    "gdbus", "introspect",
                    "--session",
                    "--dest", "org.freedesktop.portal.Desktop",
                    "--object-path", "/org/freedesktop/portal/desktop",
                    "--recurse",
                ],
                capture_output=True, text=True, timeout=2,
            )
            # Active session objects appear as child nodes like /session/TOKEN
            # Only present when a capture or screencast is live
            return "/session/" in r.stdout
        except Exception:
            return False

    def _check_pipewire_video_source(self) -> bool:
        """C: check for an active PipeWire Video/Source node from the portal."""
        try:
            r = subprocess.run(
                ["pw-dump"], capture_output=True, text=True, timeout=3,
            )
            nodes = json.loads(r.stdout)
            for obj in nodes:
                if obj.get("type") != "PipeWire:Interface:Node":
                    continue
                props = obj.get("info", {}).get("props", {})
                if props.get("media.class") != "Video/Source":
                    continue
                name = (props.get("node.name", "") + " " +
                        props.get("node.description", "")).lower()
                # Portal/screencast nodes — exclude webcam nodes
                if any(k in name for k in ["portal", "cast", "screen", "desktop"]):
                    return True
        except Exception:
            pass
        return False


# ---------------------------------------------------------------------------
# Chat input widget
# ---------------------------------------------------------------------------

class _ChatInput(QLineEdit):
    submit_pressed = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submit_pressed.emit()
        else:
            super().keyPressEvent(event)


# ---------------------------------------------------------------------------
# GhostWindow
# ---------------------------------------------------------------------------

class GhostWindow(QMainWindow):
    """
    Stealth floating chat window.  Thread-safe public API via Qt signals.

    Auto-hide on screen share
    -------------------------
    _ScreenShareMonitor runs in a background QThread.  When it signals that
    sharing has started, the window hides itself automatically.  A status
    badge in the header shows the current state.
    """

    # Internal signals (worker threads → Qt main thread)
    _append_user_sig = pyqtSignal(str)
    _append_ai_sig   = pyqtSignal(str, str)
    _append_note_sig = pyqtSignal(str)
    _status_sig      = pyqtSignal(str)
    _context_sig     = pyqtSignal(str)
    _toggle_sig      = pyqtSignal()
    _clear_sig       = pyqtSignal()

    # Public signals
    chat_submitted     = pyqtSignal(str)
    clear_requested    = pyqtSignal()
    visibility_toggled = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self._drag_pos: Optional[QPoint] = None
        self._hidden_by_sharing = False   # track auto-hide state
        self._user_hidden = False         # track manual-hide state
        self._setup_window()
        self._build_ui()
        self._connect_signals()
        self.setStyleSheet(_STYLESHEET)
        self._position_on_right()
        self._start_share_monitor()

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
            | Qt.WindowType.Tool          # keeps off taskbar / Alt-Tab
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

        # Header
        header = QHBoxLayout()
        title = QLabel("GHOST")
        title.setObjectName("title")

        self._context_label = QLabel("")
        self._context_label.setObjectName("context_label")

        # Stealth badge: green = bypass compositor active
        self._stealth_badge = QLabel("STEALTH")
        self._stealth_badge.setObjectName("badge")
        self._stealth_badge.setStyleSheet(
            "color:#2a4a2a; background:#0d1f0d; border-radius:3px;"
        )
        self._stealth_badge.setToolTip(
            "Screen-capture bypass status.\n"
            "Green = hardware overlay active (invisible to XGetImage).\n"
            "Grey = bypass not available on this GPU; auto-hide is your protection."
        )

        # Share badge: shown when auto-hide fires
        self._share_badge = QLabel("HIDDEN")
        self._share_badge.setObjectName("badge")
        self._share_badge.setStyleSheet(
            "color:#aa6600; background:#1a1000; border-radius:3px;"
        )
        self._share_badge.setVisible(False)

        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(44)
        clear_btn.clicked.connect(self._on_clear_clicked)

        header.addWidget(title)
        header.addWidget(self._context_label)
        header.addStretch()
        header.addWidget(self._stealth_badge)
        header.addWidget(self._share_badge)
        header.addWidget(clear_btn)
        root.addLayout(header)

        # Chat view
        self._chat_view = QTextBrowser()
        self._chat_view.setReadOnly(True)
        self._chat_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chat_view.setOpenExternalLinks(False)
        root.addWidget(self._chat_view, stretch=1)

        # Input row
        input_row = QHBoxLayout()
        input_row.setSpacing(4)
        self._chat_input = _ChatInput()
        self._chat_input.setPlaceholderText("Ask anything…  'summarize' for meeting summary")
        self._chat_input.submit_pressed.connect(self._on_send)
        send_btn = QPushButton("↑")
        send_btn.setObjectName("send_btn")
        send_btn.setFixedWidth(36)
        send_btn.clicked.connect(self._on_send)
        input_row.addWidget(self._chat_input)
        input_row.addWidget(send_btn)
        root.addLayout(input_row)

        # Status bar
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

    def _position_on_right(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        x = screen.width() - self.width() - 10
        y = (screen.height() - self.height()) // 2
        self.move(x, y)

    # ------------------------------------------------------------------
    # Screen-share auto-hide
    # ------------------------------------------------------------------

    def _start_share_monitor(self) -> None:
        self._monitor = _ScreenShareMonitor(self)
        self._monitor.sharing_changed.connect(self._on_sharing_changed)
        self._monitor.start()
        logger.info("Screen-share monitor started.")

    @pyqtSlot(bool)
    def _on_sharing_changed(self, sharing: bool) -> None:
        if sharing:
            logger.info("Screen share detected — hiding Ghost window.")
            self._hidden_by_sharing = True
            self.hide()
            self._share_badge.setVisible(True)   # badge stays visible if window is shown later
        else:
            logger.info("Screen share ended — restoring Ghost window.")
            self._hidden_by_sharing = False
            self._share_badge.setVisible(False)
            # Only restore if the user didn't manually hide it
            if not self._user_hidden:
                self.show()

    # ------------------------------------------------------------------
    # Screen-capture exclusion (best-effort)
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(300, self._apply_capture_exclusion)

    def _apply_capture_exclusion(self) -> None:
        """Set _NET_WM_BYPASS_COMPOSITOR via python-xlib (fallback: xprop)."""
        ok = self._try_xlib_exclusion() or self._try_xprop_exclusion()
        badge = self._stealth_badge
        if ok:
            badge.setStyleSheet("color:#44aa44; background:#0d2a0d; border-radius:3px;")
            badge.setText("STEALTH ●")
        else:
            badge.setStyleSheet("color:#2a4a2a; background:#0d1f0d; border-radius:3px;")
            badge.setText("STEALTH")

    def _try_xlib_exclusion(self) -> bool:
        try:
            from Xlib import display as Xdisplay, Xatom
            dpy = Xdisplay.Display()
            win = dpy.create_resource_object("window", int(self.winId()))
            bypass = dpy.intern_atom("_NET_WM_BYPASS_COMPOSITOR", False)
            win.change_property(bypass, Xatom.CARDINAL, 32, [1])
            skip_taskbar = dpy.intern_atom("_NET_WM_STATE_SKIP_TASKBAR", False)
            skip_pager   = dpy.intern_atom("_NET_WM_STATE_SKIP_PAGER",   False)
            state        = dpy.intern_atom("_NET_WM_STATE", False)
            win.change_property(state, Xatom.ATOM, 32, [skip_taskbar, skip_pager])
            dpy.flush()
            dpy.close()
            return True
        except Exception:
            return False

    def _try_xprop_exclusion(self) -> bool:
        try:
            win_id = str(int(self.winId()))
            r = subprocess.run(
                ["xprop", "-id", win_id,
                 "-f", "_NET_WM_BYPASS_COMPOSITOR", "32c",
                 "-set", "_NET_WM_BYPASS_COMPOSITOR", "1"],
                capture_output=True, check=False, timeout=3,
            )
            return r.returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Slots (Qt main thread only)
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
        self._user_hidden = not visible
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
        if (event.buttons() == Qt.MouseButton.LeftButton
                and self._drag_pos is not None):
            delta = event.globalPosition().toPoint() - self._drag_pos
            self.move(self.pos() + delta)
            self._drag_pos = event.globalPosition().toPoint()

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:
        self._monitor.stop()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Legacy compat
    # ------------------------------------------------------------------

    def _markdown_to_html(self, text: str) -> str:
        return _md_to_inline_html(text)
