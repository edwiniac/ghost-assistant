# Changelog

All notable changes to Ghost Assistant are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `--demo` showcase mode (`python -m src.main --demo`): runs the full overlay
  with a scripted meeting transcript and canned co-pilot output, requiring no
  API keys, no `config.yaml`, and no audio capture. Backed by `src/demo.py`.
- `pyproject.toml` with full project metadata, a `ghost-assistant` console entry
  point, and centralized tooling config (ruff, mypy, pytest, coverage).
- `LICENSE` (MIT) — the README advertised an MIT badge but no license file shipped.
- `CONTRIBUTING.md`, `SECURITY.md`, `.pre-commit-config.yaml`, and a Dependabot
  config for routine dependency hygiene.
- Split dependencies: runtime in `requirements.txt`, tooling in `requirements-dev.txt`.
- CI now runs across Python 3.10/3.11/3.12 with type checking (mypy), coverage
  reporting, a `pip-audit` security scan, and `ruff format --check`.
- Thread-safe conversation history in the orchestrator (guarded by a lock).
- Startup config validation with clear, actionable error messages for missing
  keys or absent API credentials.
- HiDPI-aware screen-capture bounds: the shield now blanks the correct device
  pixels on fractional/2x display scaling, so the overlay stays hidden from
  capture on scaled GPU desktops.
- Panic hotkey `Ctrl+Shift+X` to instantly hide the overlay and clear its
  capture bounds.
- Periodic re-assertion of `_NET_WM_BYPASS_COMPOSITOR` so hardware-overlay
  stealth survives compositor restarts and window remaps.

### Security
- Bumped Pillow to `>=12.2.0` to clear 7 known CVEs in 11.x flagged by
  `pip-audit` (PYSEC-2026-165, CVE-2026-25990/40192/42309/42310/42311).
  Pillow 12 still supports the project's Python 3.10 floor.

### Changed
- `ShieldManager.is_active()` no longer shells out with `shell=True`; it scans
  `/proc/*/maps` via an argument-list `grep`, removing the injection surface.

### Fixed
- **Claude streaming was broken:** `ClaudeProvider.generate_stream` used a
  synchronous `with`/`for` on Anthropic's *async* stream manager, which would
  raise at runtime. Now uses `async with` / `async for`; covered by a new test.
- **Headless/`--help` crash:** `pynput` was imported at module load, which
  connects to X at import time. It's now imported lazily inside `main()`, so
  `--help` and headless imports work and a hotkey-backend failure degrades to
  "use the UI" instead of crashing.
- Defensive `None` handling for Qt accessors (`primaryScreen`, scrollbar) and
  the PIL `Resampling.LANCZOS` API; mypy is clean.
- Removed dead/no-op parsing branch in native-PipeWire default-sink discovery.
- `AIBrain.load_context()` and `MeetingLogger` now fail soft on unreadable or
  full-disk conditions instead of crashing the app.
- AI retry path no longer wastes a retry on terminal authentication errors.
- Two environment-coupled tests (`config.yaml` presence, missing `pactl`) made
  hermetic so the suite is green on a clean checkout.

## [2.0.0] - 2025
### Added
- Production-grade release: platform auto-detection, three-layer screen-capture
  defense, streaming AI, and multi-provider support (OpenAI, Claude, Gemini).
- 180-test suite across audio, vision, UI, AI, logging, platform, and shield.

## [1.2.0] - 2025
### Added
- AI scope fix and screen-share auto-hide (`_ScreenShareMonitor`).

## [1.1.0] - 2025
### Added
- Real-time transcription fix and screen-share stealth.

## [1.0.0] - 2025
### Added
- Initial release of the stealth meeting companion.
