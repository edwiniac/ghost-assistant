# Contributing to Ghost Assistant

Thanks for your interest in improving Ghost Assistant. This guide covers how to
set up a development environment, the quality bar for changes, and how to get a
pull request merged.

## Development setup

Ghost Assistant targets Linux with X11 and Python 3.10+.

```bash
git clone https://github.com/edwiniac/ghost-assistant.git
cd ghost-assistant
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"      # editable install with the dev toolchain
pre-commit install            # run lint/format/type checks on every commit
```

The C shield (`ghost_shield.so`) is built by `setup.sh`, or manually:

```bash
gcc -shared -fPIC -O2 -o ghost_shield.so src/ghost_shield.c \
    -ldl -lX11 -lXext -lXcomposite
```

## Running the checks

Everything CI runs, you can run locally:

```bash
ruff check src/ tests/          # lint
ruff format --check src/ tests/ # formatting
mypy src/                       # static types
QT_QPA_PLATFORM=offscreen pytest tests/ --cov=src --cov-report=term-missing
pip-audit                       # dependency vulnerabilities
```

Tests run headless via the `offscreen` Qt platform (set in `conftest.py`), so no
display is required.

## Pull request checklist

Before opening a PR, please make sure:

- New behavior is covered by tests, and the full suite passes.
- `ruff check`, `ruff format --check`, and `mypy src/` are clean.
- User-facing changes are noted in `CHANGELOG.md` under `[Unreleased]`.
- Commits are scoped and have descriptive messages.

## Architecture notes

The orchestrator (`src/main.py`) wires together eight modules; see `CLAUDE.md`
and the README for the data flow and threading model. A few invariants worth
preserving:

- The Qt event loop owns the main thread. All `GhostWindow` mutations go through
  Qt signals — never touch widgets from a worker thread.
- Audio runs on a background thread; AI calls are dispatched on a thread pool.
  Shared state (e.g. conversation history) must be guarded.
- Screenshots use `maim`/`scrot`/`import` (X11 only). Do not introduce Wayland-
  only tools like `grim`/`slurp`.
- The window must keep `Qt.WindowType.Tool`, `WA_ShowWithoutActivating`, and
  `FocusPolicy.NoFocus` to stay off the taskbar and out of Alt-Tab.

## Security and stealth

The screen-capture defense is best-effort and security-sensitive. If you change
anything in `ghost_shield.c`, `shield_manager.py`, or the capture-exclusion path
in `ui_shell.py`, please describe how you verified the overlay stays hidden under
real screen sharing. See `SECURITY.md` for how to report vulnerabilities.
