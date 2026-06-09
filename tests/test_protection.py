"""
Tests for src/protection.py

Run with: python -m pytest tests/test_protection.py -v
"""

from src.platform_detector import DisplayServer, GpuType
from src.protection import (
    ProtectionLevel,
    assess,
    capability_matrix,
)


def _assess(**overrides):
    base = dict(
        display_server=DisplayServer.X11,
        gpu_type=GpuType.INTEGRATED,
        shield_available=False,
        shield_active=False,
        bypass_active=False,
        auto_hide_available=True,
    )
    base.update(overrides)
    return assess(**base)


class TestX11:

    def test_shield_active_is_invisible(self):
        a = _assess(shield_available=True, shield_active=True)
        assert a.level is ProtectionLevel.INVISIBLE
        assert a.is_guaranteed_invisible()

    def test_discrete_bypass_is_invisible(self):
        a = _assess(gpu_type=GpuType.DISCRETE, bypass_active=True)
        assert a.level is ProtectionLevel.INVISIBLE

    def test_integrated_no_shield_is_auto_hide(self):
        a = _assess(shield_available=True, shield_active=False)
        assert a.level is ProtectionLevel.AUTO_HIDE
        # Should warn that the shield isn't loaded and flicker remains.
        joined = " ".join(a.warnings).lower()
        assert "not loaded" in joined or "flicker" in joined

    def test_no_protection_at_all_is_visible(self):
        a = _assess(auto_hide_available=False)
        assert a.level is ProtectionLevel.VISIBLE
        assert not a.is_guaranteed_invisible()

    def test_unbuilt_shield_recommends_build(self):
        a = _assess(shield_available=False)
        joined = " ".join(a.recommendations).lower()
        assert "setup.sh" in joined or "libx11-dev" in joined


class TestWayland:

    def test_wayland_never_invisible_even_with_shield_flags(self):
        # Shield/bypass are X11-only; they must not grant INVISIBLE on Wayland.
        a = _assess(
            display_server=DisplayServer.WAYLAND,
            shield_available=True,
            shield_active=True,
            bypass_active=True,
        )
        assert a.level is ProtectionLevel.AUTO_HIDE
        assert not a.is_guaranteed_invisible()

    def test_wayland_warns_about_compositor(self):
        a = _assess(display_server=DisplayServer.WAYLAND)
        assert any("compositor" in w.lower() for w in a.warnings)

    def test_wayland_no_detection_is_visible(self):
        a = _assess(
            display_server=DisplayServer.WAYLAND, auto_hide_available=False
        )
        assert a.level is ProtectionLevel.VISIBLE


class TestUnprotectedCapturers:

    def test_unprotected_capturers_surface_as_warning(self):
        a = _assess(
            shield_available=True,
            shield_active=True,
            unprotected_capturers=["chromium", "zoom"],
        )
        joined = " ".join(a.warnings).lower()
        assert "chromium" in joined and "zoom" in joined


class TestLevelMetadata:

    def test_levels_are_ordered(self):
        assert ProtectionLevel.VISIBLE < ProtectionLevel.AUTO_HIDE
        assert ProtectionLevel.AUTO_HIDE < ProtectionLevel.INVISIBLE

    def test_labels_and_colors_present(self):
        for lvl in ProtectionLevel:
            assert lvl.label
            assert lvl.badge_color.startswith("#")


class TestMatrix:

    def test_matrix_mentions_both_servers(self):
        m = capability_matrix()
        assert "Wayland" in m and "X11" in m
