"""
Structured meeting logger for Ghost Assistant.
Appends JSON entries to logs/meeting_log.json with file locking to prevent
corruption.  Supports automatic log rotation — keeps only the most recent
N sessions and archives older files into logs/archive/.
"""

import datetime
import fcntl
import json
import logging
import shutil
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Number of sessions before rotation kicks in.  Each session is one
# invocation of the app (start → stop).  A "session" marker is written on
# shutdown, and the rotation check runs on startup.
_DEFAULT_MAX_SESSIONS = 10


class MeetingLogger:
    """
    Appends structured log entries to a JSON array file.
    Uses fcntl.flock for safe concurrent access.

    Log rotation
    ------------
    On startup the logger inspects ``logs/meeting_log.json``.  If it
    contains more than *max_sessions* session markers, the file is archived
    to ``logs/archive/meeting_log_YYYY-MM-DDTHH:MM:SS.json`` and a fresh
    log file is started.  A session marker is an entry with
    ``type == "system"`` and ``content == "Session ended"``.

    Parameters
    ----------
    log_path : str
        Path to the JSON log file.
    max_sessions : int, optional
        Maximum number of sessions to keep before rotation.
        Defaults to ``_DEFAULT_MAX_SESSIONS``.
    """

    def __init__(
        self,
        log_path: str = "logs/meeting_log.json",
        max_sessions: int | None = None,
    ):
        self._log_path = Path(log_path)
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_sessions = max_sessions if max_sessions is not None else _DEFAULT_MAX_SESSIONS

        # Initialise file with an empty JSON array if it doesn't exist
        if not self._log_path.exists():
            self._log_path.write_text("[]")
        else:
            self._maybe_rotate()

        self.log_system("Session started")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def log_transcript(self, text: str) -> None:
        """Log a transcript chunk."""
        self._write_entry("transcript", text, {})

    def log_ai_response(self, text: str, provider: str, model: str) -> None:
        """Log an AI response with provider/model metadata."""
        self._write_entry("ai_response", text, {"provider": provider, "model": model})

    def log_screenshot(self, filepath: str) -> None:
        """Log a screenshot file path."""
        self._write_entry("screenshot", filepath, {})

    def log_system(self, message: str) -> None:
        """Log a system event (start, stop, error, etc.)."""
        self._write_entry("system", message, {})

    def get_session_log(self) -> list[dict]:
        """Return all log entries as a list of dicts."""
        if not self._log_path.exists():
            return []
        with open(self._log_path) as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            try:
                return json.load(f)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    # ------------------------------------------------------------------
    # Log rotation
    # ------------------------------------------------------------------

    def _maybe_rotate(self) -> None:
        """Archive the current log if it exceeds the session limit."""
        try:
            with open(self._log_path) as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                try:
                    data: list[dict] = json.load(f)
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
        except (json.JSONDecodeError, FileNotFoundError):
            return  # corrupt or missing — start fresh

        session_ended = [
            e for e in data if e.get("type") == "system" and e.get("content") == "Session ended"
        ]
        if len(session_ended) < self._max_sessions:
            return

        # Create archive directory
        archive_dir = self._log_path.parent / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)

        # Generate archive filename with timestamp
        ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        archive_name = f"meeting_log_{ts}.json"
        archive_path = archive_dir / archive_name

        # Move the current log to archive, start fresh
        shutil.move(str(self._log_path), str(archive_path))
        self._log_path.write_text("[]")
        logger.info(
            "Log rotated: %d sessions exceeded max %d → archived to %s",
            len(session_ended),
            self._max_sessions,
            archive_name,
        )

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
        try:
            with open(self._log_path, "r+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                try:
                    f.seek(0)
                    try:
                        data: list[dict] = json.load(f)
                        if not isinstance(data, list):
                            data = []
                    except json.JSONDecodeError:
                        # Corrupt log — don't lose the new entry; start fresh.
                        logger.warning("Log file was corrupt; reinitialising.")
                        data = []
                    data.append(entry)
                    f.seek(0)
                    f.truncate()
                    json.dump(data, f, indent=2)
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
        except OSError as exc:
            # Disk full, read-only fs, etc. Logging must never crash the app.
            logger.error("Failed to write log entry (%s): %s", entry_type, exc)
