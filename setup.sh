#!/usr/bin/env bash
#
# Ghost Assistant — cross-distro setup.
#
# Detects the host package manager (apt / dnf / pacman / zypper) and installs
# the system dependencies for BOTH display servers:
#   * X11     — maim, scrot, xdotool, wmctrl  + the ghost_shield.so build deps
#   * Wayland — grim, slurp                    (capture + region selection)
# plus the shared audio/build/portal stack.
#
# Safe to re-run (idempotent). Pass --no-system to skip system packages and
# only (re)build the shield + Python venv.

set -euo pipefail

INSTALL_SYSTEM=1
[[ "${1:-}" == "--no-system" ]] && INSTALL_SYSTEM=0

echo "=== Ghost Assistant Setup ==="

# ---------------------------------------------------------------------------
# 1. Detect package manager
# ---------------------------------------------------------------------------
detect_pm() {
    for pm in apt-get dnf pacman zypper; do
        command -v "$pm" &>/dev/null && { echo "$pm"; return; }
    done
    echo "none"
}
PM="$(detect_pm)"
echo "Package manager: $PM"

# Package name maps (common → distro-specific) ------------------------------
install_packages() {
    case "$PM" in
        apt-get)
            sudo apt-get update -qq
            sudo apt-get install -y \
                ffmpeg pulseaudio-utils pipewire-bin wireplumber \
                python3-pip python3-venv \
                maim scrot xdotool wmctrl \
                grim slurp wl-clipboard \
                xdg-desktop-portal \
                gcc libx11-dev libxext-dev libxcomposite-dev libxfixes-dev \
                || echo "WARNING: some apt packages were unavailable (continuing)."
            ;;
        dnf)
            sudo dnf install -y \
                ffmpeg-free pulseaudio-utils pipewire-utils wireplumber \
                python3-pip \
                maim scrot xdotool wmctrl \
                grim slurp wl-clipboard \
                xdg-desktop-portal \
                gcc libX11-devel libXext-devel libXcomposite-devel libXfixes-devel \
                || echo "WARNING: some dnf packages were unavailable (continuing)."
            ;;
        pacman)
            sudo pacman -Sy --needed --noconfirm \
                ffmpeg libpulse pipewire wireplumber \
                python-pip \
                maim scrot xdotool wmctrl \
                grim slurp wl-clipboard \
                xdg-desktop-portal \
                gcc libx11 libxext libxcomposite libxfixes \
                || echo "WARNING: some pacman packages were unavailable (continuing)."
            ;;
        zypper)
            sudo zypper install -y \
                ffmpeg pulseaudio-utils pipewire-tools wireplumber \
                python3-pip python3-virtualenv \
                maim scrot xdotool wmctrl \
                grim slurp wl-clipboard \
                xdg-desktop-portal \
                gcc libX11-devel libXext-devel libXcomposite-devel libXfixes-devel \
                || echo "WARNING: some zypper packages were unavailable (continuing)."
            ;;
        *)
            echo "WARNING: no supported package manager detected."
            echo "Install manually: ffmpeg, pulseaudio-utils/pipewire, python3-venv,"
            echo "  X11: maim scrot xdotool wmctrl;  Wayland: grim slurp;"
            echo "  build: gcc libx11-dev libxext-dev libxcomposite-dev libxfixes-dev"
            ;;
    esac
}

if [[ "$INSTALL_SYSTEM" -eq 1 ]]; then
    install_packages
else
    echo "Skipping system packages (--no-system)."
fi

# ---------------------------------------------------------------------------
# 2. Build ghost_shield.so (X11 LD_PRELOAD screen-capture shield)
# ---------------------------------------------------------------------------
echo "Building ghost_shield.so..."
if command -v gcc &>/dev/null; then
    gcc -shared -fPIC -O2 \
        -o ghost_shield.so src/ghost_shield.c \
        -ldl -lX11 -lXext -lXcomposite \
        && echo "✅ ghost_shield.so built OK" \
        || echo "⚠️  ghost_shield.so build failed — X11 shield unavailable (Wayland users: auto-hide is used instead)."
else
    echo "⚠️  gcc not found — skipping shield build."
fi

# ---------------------------------------------------------------------------
# 3. Python environment
# ---------------------------------------------------------------------------
if command -v conda &>/dev/null && [[ -n "${CONDA_DEFAULT_ENV:-}" ]]; then
    echo "Conda env active — installing into it."
    pip install -r requirements.txt
else
    python3 -m venv .venv
    # shellcheck disable=SC1091
    source .venv/bin/activate
    pip install --upgrade pip
    pip install -r requirements.txt
fi

# ---------------------------------------------------------------------------
# 4. Project scaffolding
# ---------------------------------------------------------------------------
mkdir -p logs context
if [[ ! -f context/meeting_context.md ]]; then
    cat > context/meeting_context.md << 'EOF'
# Meeting Context
Add your SOPs, project details, or notes here.
EOF
fi
if [[ ! -f config.yaml ]]; then
    cp config.yaml.example config.yaml
    echo "Created config.yaml from template — add your API keys before running."
fi

# ---------------------------------------------------------------------------
# 5. Summary
# ---------------------------------------------------------------------------
echo ""
echo "=== Setup Complete ==="
echo "1. Edit config.yaml with your API keys"
echo "2. Run: source .venv/bin/activate && python -m src.main"
echo ""
echo "Screen-capture protection depends on your display server + GPU:"
echo "  X11 + shielded app   → INVISIBLE  (launch via --browser/--exec)"
echo "  X11 + discrete GPU   → INVISIBLE  (hardware overlay)"
echo "  X11 + integrated GPU → AUTO-HIDE  (brief flicker)"
echo "  Wayland (any GPU)    → AUTO-HIDE  (portal-driven; no true exclusion)"
echo "Ghost prints your exact protection level at startup."
