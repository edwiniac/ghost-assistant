"""
Tests for src/hotkeys.py

Run with: python -m pytest tests/test_hotkeys.py -v
"""

from unittest.mock import MagicMock, patch

from src.hotkeys import (
    ACTION_LABELS,
    DEFAULT_BINDINGS,
    HotkeyManager,
    wayland_guidance,
)
from src.platform_detector import DisplayServer


def _actions():
    return {name: MagicMock() for name in DEFAULT_BINDINGS}


class TestBindings:

    def test_every_binding_has_a_label(self):
        assert set(DEFAULT_BINDINGS) == set(ACTION_LABELS)

    def test_hotkey_map_pairs_combos_to_callbacks(self):
        actions = _actions()
        mgr = HotkeyManager(actions)
        hk = mgr._hotkey_map()
        assert hk[DEFAULT_BINDINGS["quit"]] is actions["quit"]
        assert len(hk) == len(actions)


class TestStartX11:

    def test_x11_registers_successfully(self):
        mgr = HotkeyManager(_actions())
        mgr._display_server = DisplayServer.X11
        fake_listener = MagicMock()
        fake_keyboard = MagicMock()
        fake_keyboard.GlobalHotKeys.return_value = fake_listener
        with patch.dict("sys.modules", {"pynput": MagicMock(keyboard=fake_keyboard)}):
            status = mgr.start()
        assert status.registered is True
        assert status.backend == "pynput-x11"
        fake_listener.start.assert_called_once()


class TestStartWayland:

    def test_wayland_reports_degraded_with_guidance(self):
        mgr = HotkeyManager(_actions())
        mgr._display_server = DisplayServer.WAYLAND
        fake_keyboard = MagicMock()
        fake_keyboard.GlobalHotKeys.return_value = MagicMock()
        with patch.dict("sys.modules", {"pynput": MagicMock(keyboard=fake_keyboard)}):
            status = mgr.start()
        assert status.backend == "pynput-xwayland"
        assert status.guidance  # non-empty per-DE instructions

    def test_registration_failure_returns_guidance_on_wayland(self):
        mgr = HotkeyManager(_actions())
        mgr._display_server = DisplayServer.WAYLAND
        fake_keyboard = MagicMock()
        fake_keyboard.GlobalHotKeys.side_effect = RuntimeError("no display")
        with patch.dict("sys.modules", {"pynput": MagicMock(keyboard=fake_keyboard)}):
            status = mgr.start()
        assert status.registered is False
        assert status.backend == "none"
        assert status.guidance


class TestGuidance:

    def test_guidance_mentions_desktops(self):
        text = " ".join(wayland_guidance()).lower()
        assert "gnome" in text and "kde" in text
