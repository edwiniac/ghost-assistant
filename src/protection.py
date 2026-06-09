"""
Screen-capture protection assessment for Ghost Assistant.

This module is the single source of truth for the honest question:
*"Given this machine's display server, GPU, and shield state, will the Ghost
window actually stay hidden from a screen share — and if so, how?"*

It contains **no I/O and no side effects** — it is pure logic over a small set
of inputs so it can be unit-tested exhaustively and reused by both the
orchestrator (for startup logging / in-UI warnings) and the docs generator.

The three defense layers
------------------------
1. ``ghost_shield.so`` (LD_PRELOAD, X11 only) — intercepts XGetImage/
   XShmGetImage and blanks the window region.  **True, flicker-free
   invisibility, on any GPU — but only inside capturers launched through the
   shield.**  A normally-launched browser is NOT protected.
2. ``_NET_WM_BYPASS_COMPOSITOR`` (X11, discrete GPU only) — hardware overlay
   plane that the composited framebuffer (and thus XGetImage) never sees.
3. Auto-hide on screen-share detection (X11 + Wayland) — the universal
   fallback.  Reliable, but the hide is an *observable event* in the
   recording and a frame or two may leak before it fires.

The hard truth this module encodes
-----------------------------------
* On **Wayland**, a client cannot exclude itself from a compositor capture by
  any drawing trick (layers 1 and 2 are X11-only and meaningless here).
  The *only* lever is pre-emptive auto-hide driven by the
  xdg-desktop-portal / PipeWire ScreenCast session.
* On **X11**, flicker-free invisibility requires either a discrete-GPU
  hardware overlay OR routing the capturing application through the shield.
  Absent both, auto-hide is the best available and it is not perfectly
  invisible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

from src.platform_detector import DisplayServer, GpuType


class ProtectionLevel(IntEnum):
    """How well the window is protected, from worst to best.

    Ordered (IntEnum) so callers can compare/threshold on severity.
    """
    VISIBLE = 0       # No effective protection — window will be captured.
    AUTO_HIDE = 1     # Hidden on detection, but the hide is observable.
    INVISIBLE = 2     # Flicker-free exclusion for the covered capture path.

    @property
    def label(self) -> str:
        return {
            ProtectionLevel.VISIBLE: "VISIBLE",
            ProtectionLevel.AUTO_HIDE: "AUTO-HIDE",
            ProtectionLevel.INVISIBLE: "INVISIBLE",
        }[self]

    @property
    def badge_color(self) -> str:
        """Hex colour for the UI badge."""
        return {
            ProtectionLevel.VISIBLE: "#cc3333",     # red — danger
            ProtectionLevel.AUTO_HIDE: "#cc8800",   # amber — caution
            ProtectionLevel.INVISIBLE: "#44aa44",    # green — safe
        }[self]


@dataclass
class ProtectionAssessment:
    """Result of :func:`assess` — the full protection picture."""

    level: ProtectionLevel
    display_server: DisplayServer
    gpu_type: GpuType

    shield_available: bool = False
    shield_active: bool = False
    bypass_active: bool = False
    auto_hide_available: bool = False

    # Capturers (e.g. browsers) detected running WITHOUT the shield loaded.
    unprotected_capturers: list[str] = field(default_factory=list)

    headline: str = ""
    warnings: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)

    def is_guaranteed_invisible(self) -> bool:
        """True only when a flicker-free exclusion path is active."""
        return self.level is ProtectionLevel.INVISIBLE


# ---------------------------------------------------------------------------
# Assessment
# ---------------------------------------------------------------------------

def assess(
    *,
    display_server: DisplayServer,
    gpu_type: GpuType,
    shield_available: bool,
    shield_active: bool,
    bypass_active: bool,
    auto_hide_available: bool,
    unprotected_capturers: list[str] | None = None,
) -> ProtectionAssessment:
    """Compute the effective screen-capture protection.

    Parameters mirror runtime truth gathered by the orchestrator:

    * ``shield_active``  — ghost_shield.so is mapped into a running capturer.
    * ``bypass_active``  — _NET_WM_BYPASS_COMPOSITOR succeeded (discrete GPU).
    * ``auto_hide_available`` — the screen-share monitor is running and at
      least one detection method is viable on this platform.
    * ``unprotected_capturers`` — names of capture-capable apps (browsers,
      Zoom, OBS …) running WITHOUT the shield; surfaced as warnings.
    """
    unprotected = list(unprotected_capturers or [])
    warnings: list[str] = []
    recommendations: list[str] = []

    is_wayland = display_server is DisplayServer.WAYLAND
    is_x11 = display_server is DisplayServer.X11

    # ---- Determine the strongest active path ----------------------------
    if is_x11 and (shield_active or bypass_active):
        level = ProtectionLevel.INVISIBLE
        if shield_active and bypass_active:
            headline = "Invisible — shield + hardware overlay active."
        elif shield_active:
            headline = "Invisible to shielded apps — ghost_shield.so is live."
        else:
            headline = "Invisible — hardware overlay (discrete GPU) active."
    elif auto_hide_available:
        level = ProtectionLevel.AUTO_HIDE
        if is_wayland:
            headline = (
                "Auto-hide only (Wayland). The window hides the instant a "
                "screen-share session is detected."
            )
        else:
            headline = (
                "Auto-hide only. The window hides on capture detection, but "
                "the hide is observable in the recording."
            )
    else:
        level = ProtectionLevel.VISIBLE
        headline = "UNPROTECTED — the window may be captured by a screen share."

    # ---- Layer-specific warnings & recommendations ----------------------
    if is_wayland:
        warnings.append(
            "Wayland: per-window exclusion is impossible by design — the "
            "compositor captures every window. Protection relies entirely on "
            "pre-emptive auto-hide via the xdg-desktop-portal / PipeWire "
            "ScreenCast session."
        )
        if not auto_hide_available:
            warnings.append(
                "No Wayland screen-share detection is available. Install "
                "pipewire / xdg-desktop-portal so capture sessions can be seen."
            )
            recommendations.append(
                "sudo: install pipewire, wireplumber and xdg-desktop-portal."
            )
    elif is_x11:
        if not shield_active:
            if shield_available:
                warnings.append(
                    "ghost_shield.so is built but not loaded into any capturer. "
                    "A browser/app started outside the shield can still see the "
                    "window."
                )
                recommendations.append(
                    "Launch your meeting app through the shield: "
                    "`python -m src.main --browser chromium` or "
                    "`--exec '<app>'`."
                )
            else:
                warnings.append(
                    "ghost_shield.so is not built — the strongest X11 defense "
                    "(flicker-free, any-GPU) is unavailable."
                )
                recommendations.append(
                    "Build the shield: run setup.sh, or "
                    "`sudo apt install gcc libx11-dev libxext-dev "
                    "libxcomposite-dev` then rebuild."
                )
        if not bypass_active and gpu_type in (GpuType.INTEGRATED, GpuType.UNKNOWN):
            warnings.append(
                "Integrated GPU: the hardware-overlay bypass "
                "(_NET_WM_BYPASS_COMPOSITOR) is unavailable, so without the "
                "shield the only fallback is auto-hide — which flickers."
            )
    else:
        warnings.append(
            "Display server could not be determined; protection cannot be "
            "guaranteed."
        )

    if unprotected:
        warnings.append(
            "Capture-capable apps running WITHOUT the shield: "
            + ", ".join(sorted(set(unprotected)))
            + ". Relaunch them through Ghost to make the window invisible to "
            "them."
        )

    if level is ProtectionLevel.AUTO_HIDE and is_x11:
        recommendations.append(
            "For true invisibility on X11, route the capturing app through the "
            "shield (see above)."
        )

    return ProtectionAssessment(
        level=level,
        display_server=display_server,
        gpu_type=gpu_type,
        shield_available=shield_available,
        shield_active=shield_active,
        bypass_active=bypass_active,
        auto_hide_available=auto_hide_available,
        unprotected_capturers=unprotected,
        headline=headline,
        warnings=warnings,
        recommendations=recommendations,
    )


# ---------------------------------------------------------------------------
# Human-readable capability matrix (for README / startup banner)
# ---------------------------------------------------------------------------

def capability_matrix() -> str:
    """Return a static, honest support matrix as plain text."""
    rows = [
        ("Display / GPU", "Best protection", "Invisible?", "Notes"),
        ("X11 + shielded app", "ghost_shield.so", "Yes",
         "Flicker-free; any GPU; only for apps launched via shield"),
        ("X11 + discrete GPU", "Hardware overlay", "Yes",
         "Compositor bypass; no app launch needed"),
        ("X11 + integrated GPU (no shield)", "Auto-hide", "No",
         "Brief flicker; hide is visible in recording"),
        ("Wayland (any GPU)", "Auto-hide (portal)", "No",
         "Per-window exclusion impossible; pre-emptive hide only"),
    ]
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    out = []
    for idx, row in enumerate(rows):
        out.append("  ".join(c.ljust(widths[i]) for i, c in enumerate(row)))
        if idx == 0:
            out.append("  ".join("-" * widths[i] for i in range(4)))
    return "\n".join(out)
