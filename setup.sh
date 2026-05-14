#!/bin/bash
set -e

echo "=== Ghost Assistant Setup ==="

# System packages
sudo apt update
sudo apt install -y \
    maim \
    slop \
    ffmpeg \
    pulseaudio-utils \
    python3-pip \
    python3-venv \
    xdotool \
    gcc \
    libx11-dev \
    libxext-dev \
    libxcomposite-dev \
    libxfixes-dev

# Build ghost_shield.so (screen-capture exclusion LD_PRELOAD library)
echo "Building ghost_shield.so..."
gcc -shared -fPIC -O2 \
    -o ghost_shield.so src/ghost_shield.c \
    -ldl -lX11 -lXext -lXcomposite \
    && echo "ghost_shield.so built OK" \
    || echo "WARNING: ghost_shield.so build failed — screen-capture exclusion unavailable"

# Python environment: prefer miniconda if present, else create venv
if command -v conda &>/dev/null; then
    echo "Miniconda detected — installing into current Python environment"
    pip install -r requirements.txt
else
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
fi

# Create required directories
mkdir -p logs context

# Create default context file if missing
if [ ! -f context/meeting_context.md ]; then
    cat > context/meeting_context.md << 'EOF'
# Meeting Context
Add your SOPs, project details, or notes here.
EOF
fi

# Verify shield build
if [ -f ghost_shield.so ]; then
    FILE_TYPE=$(file ghost_shield.so | grep -c "shared object" || true)
    if [ "$FILE_TYPE" -gt 0 ]; then
        echo "✅ ghost_shield.so verified: valid shared object"
    else
        echo "⚠️  ghost_shield.so exists but may be corrupted — rebuild with make"
    fi
else
    echo "⚠️  ghost_shield.so not found — screen-capture shield unavailable."
    echo "   Build manually: gcc -shared -fPIC -O2 -o ghost_shield.so src/ghost_shield.c -ldl -lX11 -lXext -lXcomposite"
fi

echo ""
echo "=== Setup Complete ==="
echo "1. Edit config.yaml with your API keys"
echo "2. Run: python -m src.main"
echo "3. (Optional) Launch a shielded browser: python -m src.main --browser chromium"
echo ""

echo "Screen-capture defense layers:"
echo "  🛡️  Layer 1 — LD_PRELOAD shield (ghost_shield.so) — BEST"
echo "  🖥️  Layer 2 — compositor bypass (discrete GPU only)"
echo "  👁️  Layer 3 — auto-hide on screen-share detection — fallback"
