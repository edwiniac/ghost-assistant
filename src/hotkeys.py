"""
Cross-platform global hotkey management for Ghost Assistant.

X11
---
``pynput`` registers a userspace X11 global key grab — no root required.

Wayland
-------
Wayland deliberately forbids one client from grabbing another client's input,
so ``pynput`` cannot deliver global hotkeys (it may see nothing, or only keys
sent to XWayland windows).  Rather than silently failing, this manager
detects Wayland, attempts registration anyway (some XWayland setups partially
work), and—if the user's compositor can't deliver global keys—returns a
*degraded* status plus concrete per-desktop instructions for binding the same
actions as compositor-level custom shortcuts.

The orchestrator always wires the same actions to in-window buttons too, so
the app is fully usable even when no global hotkey backend is available.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from src.platform_detector import DisplayServer, current_display_server

logger = logging.getLogger(__name__)

# Canonical action → pynput hotkey string.  Kept in one place so the UI,
# docs, and listener never drift apart.
DEFAULT_BINDINGS: dict[str, str] = {
    "screenshot":  "<ctrl>+<shift>+s",
    "force_flush": "<ctrl>+<shift>+f",
    "toggle":      "<ctrl>+<shift>+h",
    "quit":        "<ctrl>+<shift>+q",
}

# Human-friendly labels for logging / the README.
ACTION_LABELS: dict[str, str] = {
    "screenshot":  "Region screenshot → AI",
    "force_flush": "Force-flush audio buffer",
    "toggle":      "Toggle window visibility",
    "quit":        "Graceful quit",
}


@dataclass
class HotkeyStatus:
    """Outcome of attempting to register global hotkeys."""
    registered: bool
    backend: str                       # "pynput-x11", "pynput-xwayland", "none"
    display_server: DisplayServer
    message: str = ""
    guidance: list[str] = field(default_factory=list)


def wayland_guidance() -> list[str]:
    """Per-desktop instructions for binding Ghost actions on Wayland."""
    return [
        "Wayland blocks global key grabs. Bind these as compositor shortcuts:",
        "  GNOME:  Settings → Keyboard → Custom Shortcuts → add a command per action.",
        "  KDE:    System Settings → Shortcuts → Custom Shortcuts.",
        "  Sway/Hyprland: add `bindsym`/`bind` lines to your config.",
        "Or just use the in-window buttons — every hotkey has an equivalent button.",
    ]


class HotkeyManager:
    """Registers global hotkeys for the supplied action callbacks.

    Parameters
    ----------
    actions:
        Mapping of action name (see :data:`DEFAULT_BINDINGS`) → callback.
    bindings:
        Optional override of the action → hotkey-string map.
    """

    def __init__(
        self,
        actions: dict[str, Callable[[], None]],
        bindings: Optional[dict[str, str]] = None,
    ):
        self._actions = actions
        self._bindings = bindings or DEFAULT_BINDINGS
        self._listener = None
        self._display_server = current_display_server()

    def _hotkey_map(self) -> dict[str, Callable[[], None]]:
        """Build the {hotkey_string: callback} dict pynput expects."""
        out: dict[str, Callable[[], None]] = {}
        for action, cb in self._actions.items():
            combo = self._bindings.get(action)
            if combo:
                out[combo] = cb
        return out

    def start(self) -> HotkeyStatus:
        """Attempt to register global hotkeys; return a status report."""
        ds = self._display_server
        try:
            from pynput import keyboard
        except Exception as exc:  # pragma: no cover - import guard
            logger.warning("pynput unavailable: %s", exc)
            return HotkeyStatus(
                registered=False, backend="none", display_server=ds,
                message=f"pynput import failed: {exc}",
                guidance=wayland_guidance() if ds is DisplayServer.WAYLAND else [],
            )

        try:
            self._listener = keyboard.GlobalHotKeys(self._hotkey_map())
            self._listener.daemon = True
            self._listener.start()
        except Exception as exc:
            logger.warning("Could not register global hotkeys: %s", exc)
            return HotkeyStatus(
                registered=False, backend="none", display_server=ds,
                message=str(exc),
                guidance=wayland_guidance() if ds is DisplayServer.WAYLAND else [],
            )

        if ds is DisplayServer.WAYLAND:
            # Registration "succeeded" but Wayland likely won't deliver events.
            logger.warning(
                "Global hotkeys registered under Wayland — they may not fire. "
                "Use the in-window buttons or bind compositor shortcuts."
            )
            return HotkeyStatus(
                registered=True, backend="pynput-xwayland", display_server=ds,
                message="Hotkeys registered but unreliable on Wayland.",
                guidance=wayland_guidance(),
            )

        logger.info(
            "Global hotkeys registered (%s): %s",
            ds.value, ", ".join(self._bindings.values()),
        )
        return HotkeyStatus(
            registered=True, backend="pynput-x11", display_server=ds,
            message="Global hotkeys active.",
        )

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
