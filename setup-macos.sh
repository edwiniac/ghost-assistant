#!/bin/bash
set -e

echo "=== Ghost Assistant Setup (macOS) ==="

# ---------------------------------------------------------------------------
# Homebrew packages
# ---------------------------------------------------------------------------
if ! command -v brew &>/dev/null; then
    echo "Homebrew is required. Install it from https://brew.sh and re-run."
    exit 1
fi

echo "Installing system packages via Homebrew..."
brew install ffmpeg

# BlackHole virtual audio device — needed to capture system (meeting) audio.
# macOS has no built-in loopback, so we route output through BlackHole.
if ! ffmpeg -hide_banner -f avfoundation -list_devices true -i "" 2>&1 | grep -qi blackhole; then
    echo "Installing BlackHole (2ch) virtual audio device..."
    brew install blackhole-2ch || echo "WARNING: BlackHole install failed — install it manually from https://existential.audio/blackhole/"
fi

# ---------------------------------------------------------------------------
# Python environment
# ---------------------------------------------------------------------------
if command -v conda &>/dev/null; then
    echo "Conda detected — installing into current Python environment"
    pip install -e ".[dev]"
else
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -e ".[dev]"
fi

# ---------------------------------------------------------------------------
# Required directories + default context
# ---------------------------------------------------------------------------
mkdir -p logs context
if [ ! -f context/meeting_context.md ]; then
    cat > context/meeting_context.md << 'EOF'
# Meeting Context
Add your SOPs, project details, or notes here.
EOF
fi

# NOTE: ghost_shield.so is NOT built on macOS — stealth is provided natively
# by the window's sharing type (NSWindowSharingNone).

echo ""
echo "=== Setup Complete ==="
echo "1. Edit config.yaml with your API keys (cp config.yaml.example config.yaml)"
echo "2. Run: python -m src.main"
echo ""
echo "One-time macOS audio routing (so Ghost can hear the meeting):"
echo "  • Open 'Audio MIDI Setup' → '+' → 'Create Multi-Output Device'"
echo "  • Tick BOTH your speakers/headphones AND 'BlackHole 2ch'"
echo "  • Set that Multi-Output Device as the system output (Sound settings)"
echo "  • Ghost captures from BlackHole; you still hear audio normally"
echo ""
echo "macOS permissions to grant (System Settings → Privacy & Security):"
echo "  • Screen Recording   — for screenshots (Ctrl+Shift+S)"
echo "  • Accessibility      — for global hotkeys"
echo "  • Input Monitoring   — for global hotkeys"
echo ""
echo "Screen-capture stealth on macOS:"
echo "  👁️  Native window exclusion (NSWindowSharingNone) — invisible to"
echo "      ScreenCaptureKit, QuickTime, Zoom, Meet, Teams, etc."
echo "  👁️  Auto-hide on screen-recording detection — secondary backup"
