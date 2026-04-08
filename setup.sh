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
    xdotool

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

echo ""
echo "=== Setup Complete ==="
echo "1. Edit config.yaml with your API keys"
echo "2. Run: python -m src.main"
