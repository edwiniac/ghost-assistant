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

Three-layer defence strategy:

Layer 1 — ghost_shield.so (LD_PRELOAD) — BEST, works on any GPU
  Intercepts XGetImage/XShmGetImage at the X11 protocol level and blanks
  Ghost's window region in the returned pixel buffer before the browser
  reads it.  Active when a browser is launched via ShieldManager.
  Shows 🛡️ ACTIVE (green) or 🛡️ INACTIVE (grey) badge.

Layer 2 — _NET_WM_BYPASS_COMPOSITOR=1
  If the GPU has available hardware overlay planes, Muffin renders this
  window to a direct plane instead of its composited framebuffer.
  XGetImage misses hardware overlay content.
  Works on discrete GPUs (NVIDIA/AMD); silently ignored on integrated
  graphics or when no planes are available.
  Shows STEALTH ● (green) or STEALTH (grey) badge.

Layer 3 — Auto-hide on screen-share detection (reliable fallback)
  _ScreenShareMonitor polls every 0.5 s using five independent signals:
    A. X11 window title scan (wmctrl -l) — Chrome sharing banners + picker
    B. xdg-portal D-Bus session objects (covers portal-based capture)
    C. PipeWire Video/Source nodes (covers portal + PipeWire capture)
    D. xdotool window name search (broader regex match, same signals as A)
    E. Process-based detection (ffmpeg x11grab, GStreamer, etc.)

  Google Meet / Chrome on X11 limitation:
    Chrome uses XGetImage directly — it creates no OS-level sharing window
    and no portal/PipeWire nodes, so methods A–E cannot detect it.
    Fix: open chrome://flags → enable #enable-webrtc-pipewire-capturer →
    restart Chrome.  This routes Meet's capture through PipeWire/portal,
    making method C fire immediately.  Until then, use Ctrl+Shift+H to
    manually hide Ghost before sharing.

  Shows HIDDEN (orange) badge when auto-hide fires.

The green STEALTH badge shows bypass status.
The 🛡️ badge shows LD_PRELOAD shield status.
The orange HIDDEN badge shows when auto-hide fired.
"""

import json
import logging
import re
import struct
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

from .platform_detector import is_macos

if TYPE_CHECKING:
    from src.shield_manager import ShieldManager

from PyQt6.QtCore import QPoint, Qt, QThread, QTimer, pyqtSignal, pyqtSlot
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
        text,
        flags=re.DOTALL,
    )
    # Inline code
    text = re.sub(
        r"`([^`]+)`",
        r'<code style="background:#0a1628;padding:1px 4px;border-radius:2px;font-family:monospace;">\1</code>',
        text,
    )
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
# XRecord-based GetImage interceptor
# ---------------------------------------------------------------------------


class _XGetImageMonitor:
    """
    Uses the X11 RECORD extension to intercept GetImage requests on the root
    window.  Screen-capture apps call XGetImage on the root window repeatedly
    at their capture frame rate (15–60 calls/s).  We declare capture active
    when ≥5 such calls arrive within any 1-second window, and clear it 2 s
    after the last call.

    Runs in its own daemon thread; ``capturing`` is a thread-safe property.
    Falls back silently if python-xlib or the RECORD extension is unavailable.
    """

    _GET_IMAGE_OPCODE = 73
    _CALL_WINDOW = 1.0  # seconds — sliding window for rate counting
    _THRESHOLD = 5  # calls/window to declare capture active
    _IDLE_TIMEOUT = 2.0  # seconds without calls → capture cleared
    _MIN_DIMENSION = 200  # pixels — ignore thumbnail/cursor GetImage calls

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._capturing = False
        self._last_call = 0.0
        self._recent: list[float] = []
        # Xlib objects (untyped C-extension handles); created lazily in _run().
        self._record_dpy: Any = None
        self._ctx: Any = None

    @property
    def capturing(self) -> bool:
        with self._lock:
            if self._capturing and (time.time() - self._last_call) > self._IDLE_TIMEOUT:
                self._capturing = False
            return self._capturing

    def start(self) -> bool:
        """Start monitoring. Returns True if RECORD extension is available."""
        try:
            from Xlib import display as Xdisplay

            test = Xdisplay.Display()
            if not test.has_extension("RECORD"):
                test.close()
                logger.debug("XGetImageMonitor: RECORD extension unavailable.")
                return False
            test.close()
            t = threading.Thread(target=self._run, daemon=True, name="XGetImageMonitor")
            t.start()
            logger.info("XGetImageMonitor started (XRecord).")
            return True
        except Exception as e:
            logger.debug(f"XGetImageMonitor unavailable: {e}")
            return False

    def stop(self) -> None:
        try:
            if self._ctx and self._record_dpy:
                self._record_dpy.record_disable_context(self._ctx)
        except Exception:
            pass

    def _run(self) -> None:
        try:
            from Xlib import display as Xdisplay
            from Xlib.ext import record

            data_dpy = Xdisplay.Display()
            self._record_dpy = Xdisplay.Display()
            root_id = data_dpy.screen().root.id

            # MIT-SHM major opcode — modern browsers use XShmGetImage (minor=4)
            # instead of core GetImage (opcode 73) for performance.  We must
            # intercept both or screen capture goes undetected.
            shm_info = data_dpy.query_extension("MIT-SHM")
            shm_major = shm_info.major_opcode if shm_info else 0
            shm_minor = 4  # ShmGetImage minor opcode
            data_dpy.close()

            if shm_major:
                logger.debug(f"XGetImageMonitor: MIT-SHM major opcode = {shm_major}")
            else:
                logger.debug(
                    "XGetImageMonitor: MIT-SHM not available; "
                    "only core GetImage will be intercepted."
                )

            self._ctx = self._record_dpy.record_create_context(
                0,
                [record.AllClients],
                [
                    {
                        # Core GetImage (opcode 73)
                        "core_requests": (self._GET_IMAGE_OPCODE, self._GET_IMAGE_OPCODE),
                        "core_replies": (0, 0),
                        # MIT-SHM ShmGetImage (major=shm_major, minor=4).
                        # If MIT-SHM is absent shm_major==0; setting (0,0,0,0)
                        # is a no-op (matches nothing).
                        "ext_requests": (shm_major, shm_major, shm_minor, shm_minor),
                        "ext_replies": (0, 0, 0, 0),
                        "delivered_events": (0, 0),
                        "device_events": (0, 0),
                        "errors": (0, 0),
                        "client_started": False,
                        "client_died": False,
                    }
                ],
            )

            def handler(reply) -> None:
                if reply.category != record.FromClient:
                    return
                data = reply.data
                if len(data) < 20:
                    return

                opcode = data[0]

                # Accept core GetImage (opcode 73) or MIT-SHM ShmGetImage.
                # Both share the same drawable/width/height byte offsets:
                #   4-7  drawable XID
                #   12-13 width (CARD16)
                #   14-15 height (CARD16)
                is_core_getimage = opcode == self._GET_IMAGE_OPCODE
                is_shm_getimage = (
                    shm_major > 0 and opcode == shm_major and len(data) > 1 and data[1] == shm_minor
                )
                if not (is_core_getimage or is_shm_getimage):
                    return

                endian = ">" if getattr(reply, "client_swapped", False) else "<"
                drawable = struct.unpack_from(f"{endian}I", data, 4)[0]
                width = struct.unpack_from(f"{endian}H", data, 12)[0]
                height = struct.unpack_from(f"{endian}H", data, 14)[0]

                if (
                    drawable != root_id
                    or width < self._MIN_DIMENSION
                    or height < self._MIN_DIMENSION
                ):
                    return

                now = time.time()
                with self._lock:
                    self._last_call = now
                    self._recent = [t for t in self._recent if now - t < self._CALL_WINDOW]
                    self._recent.append(now)
                    if len(self._recent) >= self._THRESHOLD:
                        self._capturing = True

            self._record_dpy.record_enable_context(self._ctx, handler)
        except Exception as e:
            logger.debug(f"XGetImageMonitor run error: {e}")
        finally:
            try:
                if self._ctx and self._record_dpy:
                    self._record_dpy.record_free_context(self._ctx)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Screen-share detector (background QThread)
# ---------------------------------------------------------------------------


class _ScreenShareMonitor(QThread):
    """
    Polls for active screen capture every 0.5 seconds using five independent
    detection methods.  Emits ``sharing_changed(True)`` when sharing starts,
    ``sharing_changed(False)`` when it stops.

    Detection methods (ordered by reliability on this system):

    A. X11 window title scan (``wmctrl -l``)
       Chrome and Chromium create a small banner window when a tab is sharing
       the screen.  The window title contains keywords like "sharing" or
       "is sharing your screen".  Also catches Chrome's desktop capture picker
       dialog ("Choose what to share") which IS a separate OS-level window.

    B. xdg-portal D-Bus session enumeration
       When the portal has an active ScreenCast session, a session object
       appears at ``/org/freedesktop/portal/desktop/session/<token>``.
       We look for sub-paths under ``/session/`` via D-Bus introspect.

    C. PipeWire ``Video/Source`` node
       When screen sharing goes through PipeWire, a ``Video/Source`` node
       appears (its node.name usually contains "xdg-desktop-portal" or
       "pipewire-screencapture").  Enable via chrome://flags →
       #enable-webrtc-pipewire-capturer to make this catch Google Meet.

    D. xdotool window name search
       Broader regex-based window search; catches windows that wmctrl misses
       and provides a second path for Chrome's "Choose what to share" dialog.
       Requires ``xdotool`` (``sudo apt install xdotool``).

    E. Process-based screen-capture detection
       Detects ffmpeg x11grab, GStreamer ximagesource, RecordMyDesktop, and
       similar tools by examining the process argument list.
    """

    sharing_changed = pyqtSignal(bool)  # True = sharing started, False = stopped

    _POLL_INTERVAL = 0.5  # seconds (reduced from 1.5 for faster reaction)

    # Keywords matched against X11 window titles (case-insensitive).
    # Covers Chrome/Chromium sharing indicators, the desktop capture picker
    # dialog ("Choose what to share") that IS a separate OS window, Zoom
    # sharing banners, and generic screen-capture tool windows.
    _SHARING_KEYWORDS = [
        # Chrome/Chromium sharing indicators
        "is sharing",
        "you are sharing",
        "sharing your screen",
        "screen sharing",
        "tab sharing",
        "window sharing",
        "stop sharing",
        # Chrome desktop capture picker (separate OS-level dialog)
        "choose what to share",
        "share your screen",
        "entire screen",
        # Zoom
        "you are screen sharing",
        "zoom share",
        "sharing with",
        # Teams
        "is being shared",
        # Generic
        "screen capture",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self._running = True
        self._xgetimage = _XGetImageMonitor()

    def run(self) -> None:
        self._xgetimage.start()  # launches its own daemon thread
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
        self._xgetimage.stop()
        self.wait(3000)

    # ------------------------------------------------------------------

    def _detect(self) -> bool:
        if is_macos():
            # On macOS the window is natively excluded from capture via its
            # sharing type; this monitor is a secondary backup that scans for
            # active screen-recording/sharing activity.
            return self._check_macos_capture()
        return (
            self._xgetimage.capturing  # F: XRecord (O(1), no subprocess)
            or self._check_x11_windows()  # A
            or self._check_xdotool_windows()  # D
            or self._check_portal_sessions()  # B
            or self._check_pipewire_video_source()  # C
            or self._check_screen_capture_processes()  # E
        )

    def _check_macos_capture(self) -> bool:
        """macOS backup detection: scan the process list for active screen
        recording / sharing helpers.

        Catches the ``screencapture`` video recorder, QuickTime/OBS screen
        recording, and ffmpeg avfoundation screen grabs.  Conferencing apps
        (Zoom/Meet/Teams) don't expose a reliable process flag, but native
        window exclusion already hides Ghost from them.
        """
        try:
            r = subprocess.run(
                ["ps", "-eo", "args"],
                capture_output=True,
                text=True,
                timeout=2,
            )
        except Exception:
            return False
        output = r.stdout.lower()
        # Note: deliberately NOT matching bare "avfoundation" — Ghost's own
        # audio capture runs ffmpeg with -f avfoundation and would self-trigger.
        indicators = [
            "screencapture -v",  # screencapture video recording
            "screencapturekit",
            "com.apple.screencapture",
        ]
        return any(ind in output for ind in indicators)

    def _check_x11_windows(self) -> bool:
        """A: scan X11 window titles for Chrome's screen-sharing banner."""
        try:
            r = subprocess.run(
                ["wmctrl", "-l"],
                capture_output=True,
                text=True,
                timeout=2,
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
                    "gdbus",
                    "introspect",
                    "--session",
                    "--dest",
                    "org.freedesktop.portal.Desktop",
                    "--object-path",
                    "/org/freedesktop/portal/desktop",
                    "--recurse",
                ],
                capture_output=True,
                text=True,
                timeout=2,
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
                ["pw-dump"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            nodes = json.loads(r.stdout)
            for obj in nodes:
                if obj.get("type") != "PipeWire:Interface:Node":
                    continue
                props = obj.get("info", {}).get("props", {})
                if props.get("media.class") != "Video/Source":
                    continue
                name = (
                    props.get("node.name", "") + " " + props.get("node.description", "")
                ).lower()
                # Portal/screencast nodes — exclude webcam nodes
                if any(k in name for k in ["portal", "cast", "screen", "desktop"]):
                    return True
        except Exception:
            pass
        return False

    def _check_xdotool_windows(self) -> bool:
        """D: use xdotool for a broader window-name search.

        ``xdotool search --name`` uses a POSIX ERE, so the single call below
        is equivalent to running wmctrl for each keyword individually but
        catches windows that wmctrl's -l output might format differently.
        Falls back silently if xdotool is not installed.
        """
        try:
            pattern = "sharing|stop sharing|choose what to share|screen capture"
            r = subprocess.run(
                ["xdotool", "search", "--any", "--name", pattern],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return bool(r.stdout.strip())
        except FileNotFoundError:
            return False  # xdotool not installed — silent skip
        except Exception:
            return False

    def _check_screen_capture_processes(self) -> bool:
        """E: detect running screen-capture processes via their argument list.

        Catches ffmpeg x11grab sessions, GStreamer ximagesource pipelines,
        RecordMyDesktop, and SimpleScreenRecorder when they are actively
        recording.  Does NOT catch Chrome/Google Meet (they use XGetImage
        internally, not a visible subprocess flag).
        """
        try:
            r = subprocess.run(
                ["ps", "-eo", "args"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            output = r.stdout.lower()
            indicators = [
                "x11grab",  # ffmpeg -f x11grab
                "ximagesource",  # GStreamer X11 image source
                "recordmydesktop",
                "simplescreenrecorder",
            ]
            return any(ind in output for ind in indicators)
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Chat input widget
# ---------------------------------------------------------------------------


class _ChatInput(QLineEdit):
    submit_pressed = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent | None) -> None:
        if event is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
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
    _append_ai_sig = pyqtSignal(str, str)
    _append_note_sig = pyqtSignal(str)
    _status_sig = pyqtSignal(str)
    _context_sig = pyqtSignal(str)
    _toggle_sig = pyqtSignal()
    _clear_sig = pyqtSignal()
    _panic_sig = pyqtSignal()

    # Public signals
    chat_submitted = pyqtSignal(str)
    clear_requested = pyqtSignal()
    visibility_toggled = pyqtSignal(bool)

    def __init__(self, shield_manager: Optional["ShieldManager"] = None):
        super().__init__()
        self._drag_pos: QPoint | None = None
        self._hidden_by_sharing = False  # track auto-hide state
        self._user_hidden = False  # track manual-hide state
        self._shield_manager = shield_manager
        self._setup_window()
        self._build_ui()
        self._connect_signals()
        self.setStyleSheet(_STYLESHEET)
        self._position_on_right()
        self._start_share_monitor()
        self._start_stealth_keepalive()

    def _start_stealth_keepalive(self) -> None:
        """Periodically re-assert the compositor bypass and refresh bounds.

        A compositor restart, window remap, or workspace switch can drop the
        ``_NET_WM_BYPASS_COMPOSITOR`` hint and the hardware-overlay placement.
        Re-applying it on a timer keeps the overlay invisible to capture on a
        GPU desktop without any user action.
        """
        self._stealth_timer = QTimer(self)
        self._stealth_timer.setInterval(5000)  # every 5s — cheap X property set
        self._stealth_timer.timeout.connect(self._stealth_keepalive_tick)
        self._stealth_timer.start()

    @pyqtSlot()
    def _stealth_keepalive_tick(self) -> None:
        if self.isVisible() and not self._hidden_by_sharing:
            self._apply_capture_exclusion()
            self._write_bounds()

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

    def set_shield_status(self, active: bool, available: bool) -> None:
        """Update the shield badge in the UI header (thread-safe via signal)."""
        if active:
            self._shield_badge.setText("🛡️ ACTIVE")
            self._shield_badge.setStyleSheet(
                "color:#44aa44; background:#0d2a0d; border-radius:3px;"
            )
        elif available:
            self._shield_badge.setText("🛡️ INACTIVE")
            self._shield_badge.setStyleSheet(
                "color:#555577; background:#111122; border-radius:3px;"
            )
        else:
            self._shield_badge.setText("🛡️")
            self._shield_badge.setStyleSheet(
                "color:#444444; background:#0a0a15; border-radius:3px;"
            )

    def toggle_visibility(self) -> None:
        self._toggle_sig.emit()

    def panic_hide(self) -> None:
        """Instantly hide the overlay and clear its capture bounds (thread-safe).

        Unlike :meth:`toggle_visibility`, panic always hides — it never toggles
        the window back on — and marks the hide as user-initiated so the
        screen-share monitor won't auto-restore it.
        """
        self._panic_sig.emit()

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
            | Qt.WindowType.Tool  # keeps off taskbar / Alt-Tab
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

        # Shield badge: green = LD_PRELOAD shield active (Linux only)
        self._shield_badge = QLabel("🛡️")
        self._shield_badge.setObjectName("badge")
        self._shield_badge.setStyleSheet("color:#555577; background:#111122; border-radius:3px;")
        if is_macos():
            self._shield_badge.setToolTip(
                "Screen-capture stealth (macOS).\n"
                "Stealth is provided natively by the window's sharing type\n"
                "(NSWindowSharingNone) — see the STEALTH badge.  The Linux\n"
                "LD_PRELOAD shield does not apply on macOS."
            )
        else:
            self._shield_badge.setToolTip(
                "LD_PRELOAD screen-capture shield.\n"
                "🛡️ ACTIVE (green) = browser launched with ghost_shield.so;\n"
                "  your Ghost window is blanked from XGetImage captures.\n"
                "🛡️ INACTIVE (grey) = shield .so available but no browser loaded\n"
                "  with it yet.  Start browser via `--browser` or config.\n"
                "🛡️ UNAVAILABLE (dark) = ghost_shield.so not built.\n"
                '  Run setup.sh or: sudo apt install gcc libx11-dev libxext-dev"'
                "  libxcomposite-dev && cd src && make"
            )

        # Stealth badge: green = capture exclusion active
        self._stealth_badge = QLabel("STEALTH")
        self._stealth_badge.setObjectName("badge")
        self._stealth_badge.setStyleSheet("color:#2a4a2a; background:#0d1f0d; border-radius:3px;")
        if is_macos():
            self._stealth_badge.setToolTip(
                "Native window exclusion (macOS).\n"
                "Green ● = NSWindow.sharingType = none — the overlay is\n"
                "  invisible to ScreenCaptureKit, QuickTime, Zoom, Meet, etc.\n"
                "Grey = could not set sharing type (is pyobjc installed?);\n"
                "  the auto-hide monitor remains as a backup."
            )
        else:
            self._stealth_badge.setToolTip(
                "_NET_WM_BYPASS_COMPOSITOR (Layer 2).\n"
                "Green ● = hardware overlay active (invisible to XGetImage).\n"
                "Grey = bypass not available on this integrated GPU;\n"
                "  Layers 1 (shield) and 3 (auto-hide) are your protection."
            )

        # Share badge: shown when auto-hide fires
        self._share_badge = QLabel("HIDDEN")
        self._share_badge.setObjectName("badge")
        self._share_badge.setStyleSheet("color:#aa6600; background:#1a1000; border-radius:3px;")
        self._share_badge.setVisible(False)
        self._share_badge.setToolTip(
            "Auto-hide screen-share detection (Layer 3).\n"
            "Window hidden because screen capture was detected.\n"
            "Will reappear when sharing stops."
        )

        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(44)
        clear_btn.clicked.connect(self._on_clear_clicked)

        header.addWidget(title)
        header.addWidget(self._context_label)
        header.addStretch()
        header.addWidget(self._shield_badge)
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
        self._panic_sig.connect(self._do_panic)

    def _position_on_right(self) -> None:
        primary = QApplication.primaryScreen()
        if primary is None:  # no screen (e.g. headless) — leave default position
            return
        screen = primary.availableGeometry()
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
            self._share_badge.setVisible(True)  # badge stays visible if window is shown later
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
        self._write_bounds()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._write_bounds()  # writes 0 0 0 0 — shield blanks nothing

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._write_bounds()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._write_bounds()

    def _device_pixel_ratio(self) -> float:
        """Return the active display's scale factor (1.0 if unknown).

        X11 screen capture (and therefore ghost_shield.so) works in physical
        device pixels, while Qt geometry is reported in logical pixels. On a
        scaled GPU desktop (e.g. 1.5x/2x HiDPI) the two differ, so bounds must
        be converted or the shield blanks the wrong rectangle and the overlay
        leaks into the capture.
        """
        try:
            handle = self.windowHandle()
            if handle is not None:
                return float(handle.devicePixelRatio())
            return float(self.devicePixelRatioF())
        except Exception:
            return 1.0

    def _write_bounds(self) -> None:
        """Write current capture bounds (in device pixels) to /tmp/.ghost-bounds.

        When visible: writes ``x y w h`` so the shield knows what to blank.
        When hidden:  writes ``0 0 0 0`` so the shield blanks nothing.

        Geometry is scaled by the display's device-pixel ratio so the blanked
        region lines up with the physical pixels a capture actually reads.
        Uses ShieldManager.write_bounds if available, otherwise writes directly.

        No-op on macOS: there is no LD_PRELOAD shield reading the bounds file;
        stealth is handled natively via the window's sharing type.
        """
        if is_macos():
            return
        try:
            if self.isVisible():
                dpr = self._device_pixel_ratio()
                p = self.pos()
                # Round outward so the blanked rectangle fully covers the window
                # even on fractional scaling — never leave an exposed edge.
                x = int(p.x() * dpr)
                y = int(p.y() * dpr)
                w = int(self.width() * dpr + 0.999)
                h = int(self.height() * dpr + 0.999)
            else:
                x, y, w, h = 0, 0, 0, 0

            if self._shield_manager is not None:
                self._shield_manager.write_bounds(x, y, w, h)
            else:
                with open("/tmp/.ghost-bounds", "w") as f:
                    f.write(f"{x} {y} {w} {h}")
        except Exception as exc:
            logger.debug("Failed to write shield bounds: %s", exc)

    def _apply_capture_exclusion(self) -> None:
        """Exclude the window from screen capture.

        macOS: set the native ``NSWindow.sharingType`` (the whole-stack
        replacement for the Linux shield).  X11: set
        ``_NET_WM_BYPASS_COMPOSITOR`` via python-xlib (fallback: xprop).
        """
        if is_macos():
            ok = self._apply_macos_stealth()
        else:
            ok = self._try_xlib_exclusion() or self._try_xprop_exclusion()
        badge = self._stealth_badge
        if ok:
            badge.setStyleSheet("color:#44aa44; background:#0d2a0d; border-radius:3px;")
            badge.setText("STEALTH ●")
        else:
            badge.setStyleSheet("color:#2a4a2a; background:#0d1f0d; border-radius:3px;")
            badge.setText("STEALTH")

    def _apply_macos_stealth(self) -> bool:
        """Exclude the overlay from all screen capture/sharing on macOS.

        Sets ``NSWindow.sharingType = NSWindowSharingNone`` (via PyObjC), which
        hides the window from ScreenCaptureKit, QuickTime, Zoom, Meet, Teams,
        etc.  Also sets a collection behavior that keeps it on all Spaces and
        out of Mission Control / window cycling.  Returns True on success.
        """
        try:
            import objc
            from AppKit import (
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorIgnoresCycle,
                NSWindowCollectionBehaviorStationary,
                NSWindowSharingNone,
            )

            view = objc.objc_object(c_void_p=int(self.winId()))
            ns_window = view.window()
            if ns_window is None:
                return False
            ns_window.setSharingType_(NSWindowSharingNone)
            ns_window.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces
                | NSWindowCollectionBehaviorStationary
                | NSWindowCollectionBehaviorIgnoresCycle
            )
            return True
        except Exception as exc:
            logger.debug("macOS stealth (sharingType) failed: %s", exc)
            return False

    def _try_xlib_exclusion(self) -> bool:
        try:
            from Xlib import Xatom
            from Xlib import display as Xdisplay

            dpy = Xdisplay.Display()
            win = dpy.create_resource_object("window", int(self.winId()))
            bypass = dpy.intern_atom("_NET_WM_BYPASS_COMPOSITOR", False)
            win.change_property(bypass, Xatom.CARDINAL, 32, [1])
            skip_taskbar = dpy.intern_atom("_NET_WM_STATE_SKIP_TASKBAR", False)
            skip_pager = dpy.intern_atom("_NET_WM_STATE_SKIP_PAGER", False)
            state = dpy.intern_atom("_NET_WM_STATE", False)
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
                [
                    "xprop",
                    "-id",
                    win_id,
                    "-f",
                    "_NET_WM_BYPASS_COMPOSITOR",
                    "32c",
                    "-set",
                    "_NET_WM_BYPASS_COMPOSITOR",
                    "1",
                ],
                capture_output=True,
                check=False,
                timeout=3,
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
    def _do_panic(self) -> None:
        self._user_hidden = True
        self.hide()
        # hide() triggers hideEvent → _write_bounds writes "0 0 0 0", so the
        # shield blanks nothing; also clear bounds directly as a belt-and-braces.
        self._write_bounds()
        self.visibility_toggled.emit(False)
        logger.info("Panic hide engaged — overlay hidden and capture bounds cleared.")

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
        if sb is not None:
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
