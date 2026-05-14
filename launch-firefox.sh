#!/bin/bash
# Launch Firefox with Ghost Assistant screen-capture shield active.
# Ghost's window will be invisible on shared screens while visible to you.
#
# ⚠️  DEPRECATED — Use the Python ShieldManager instead:
#   python -m src.main --browser firefox
#
# Or set in config.yaml:
#   shield:
#     launch_browser: "firefox"

DIR="$(cd "$(dirname "$0")" && pwd)"
LD_PRELOAD="$DIR/ghost_shield.so" firefox "$@"
