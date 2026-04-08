"""
Structured meeting logger for Ghost Assistant.
Appends JSON entries to logs/meeting_log.json with file locking to prevent corruption.
"""

import datetime
import fcntl
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class MeetingLogger:
    """
    Appends structured log entries to a JSON array file.
    Uses fcntl.flock for safe concurrent access.
    """

    def __init__(self, log_path: str = "logs/meeting_log.json"):
        self._log_path = Path(log_path)
        self._log_path.parent.mkdir(parents=True, exist_ok=True)

        # Initialise file with an empty JSON array if it doesn't exist
        if not self._log_path.exists():
            self._log_path.write_text("[]")

        self.log_system("Session started")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def log_transcript(self, text: str) -> None:
        self._write_entry("transcript", text, {})

    def log_ai_response(self, text: str, provider: str, model: str) -> None:
        self._write_entry(
            "ai_response", text, {"provider": provider, "model": model}
        )

    def log_screenshot(self, filepath: str) -> None:
        self._write_entry("screenshot", filepath, {})

    def log_system(self, message: str) -> None:
        self._write_entry("system", message, {})

    def get_session_log(self) -> list[dict]:
        """Return all log entries as a list of dicts."""
        with open(self._log_path, "r") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            try:
                return json.load(f)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _write_entry(
        self,
        entry_type: str,
        content: str,
        metadata: dict[str, Any],
    ) -> None:
        entry = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "type": entry_type,
            "content": content,
            "metadata": metadata,
        }
        with open(self._log_path, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                data: list[dict] = json.load(f)
                data.append(entry)
                f.seek(0)
                f.truncate()
                json.dump(data, f, indent=2)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
