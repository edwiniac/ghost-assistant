import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

# Use offscreen Qt platform for tests (no xcb-cursor0 / display needed).
# Remove or override this when running tests on a real X11 display that has
# libxcb-cursor0 installed (`sudo apt install libxcb-cursor0`).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
