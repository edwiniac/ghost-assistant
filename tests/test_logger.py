"""
Tests for src/logger.py

Run with: python -m pytest tests/test_logger.py -v
"""

import json
import os

import pytest


@pytest.fixture
def logger(tmp_path):
    from src.logger import MeetingLogger

    log_file = str(tmp_path / "test_meeting_log.json")
    return MeetingLogger(log_path=log_file)


# ---------------------------------------------------------------------------
# File creation and structure
# ---------------------------------------------------------------------------


class TestFileInitialisation:
    def test_log_file_created_on_init(self, logger):
        assert os.path.exists(logger._log_path)

    def test_initial_content_is_valid_json_list(self, logger):
        data = logger.get_session_log()
        assert isinstance(data, list)

    def test_session_start_entry_created_on_init(self, logger):
        data = logger.get_session_log()
        system_entries = [e for e in data if e["type"] == "system"]
        assert len(system_entries) >= 1
        assert system_entries[0]["content"] == "Session started"

    def test_nested_log_dir_created(self, tmp_path):
        from src.logger import MeetingLogger

        nested = str(tmp_path / "deep" / "nested" / "log.json")
        ml = MeetingLogger(log_path=nested)
        assert os.path.exists(nested)


# ---------------------------------------------------------------------------
# Log methods write correct JSON structure
# ---------------------------------------------------------------------------


class TestLogTranscript:
    def test_log_transcript_type(self, logger):
        logger.log_transcript("hello world")
        data = logger.get_session_log()
        entries = [e for e in data if e["type"] == "transcript"]
        assert len(entries) == 1

    def test_log_transcript_content(self, logger):
        logger.log_transcript("hello world")
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "transcript")
        assert entry["content"] == "hello world"

    def test_log_transcript_has_timestamp(self, logger):
        logger.log_transcript("test")
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "transcript")
        assert "timestamp" in entry
        assert len(entry["timestamp"]) > 0

    def test_multiple_transcripts_accumulate(self, logger):
        logger.log_transcript("first")
        logger.log_transcript("second")
        data = logger.get_session_log()
        entries = [e for e in data if e["type"] == "transcript"]
        assert len(entries) == 2


class TestLogAIResponse:
    def test_ai_response_metadata(self, logger):
        logger.log_ai_response("- point 1\n- point 2", "openai", "gpt-4o")
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "ai_response")
        assert entry["metadata"]["provider"] == "openai"
        assert entry["metadata"]["model"] == "gpt-4o"

    def test_ai_response_content(self, logger):
        logger.log_ai_response("suggestions here", "claude", "claude-sonnet-4-20250514")
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "ai_response")
        assert entry["content"] == "suggestions here"


class TestLogScreenshot:
    def test_log_screenshot_content(self, logger):
        path = "/tmp/ghost_screenshots/test.png"
        logger.log_screenshot(path)
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "screenshot")
        assert entry["content"] == path

    def test_log_screenshot_type(self, logger):
        logger.log_screenshot("/tmp/img.png")
        data = logger.get_session_log()
        entry = next(e for e in data if e["type"] == "screenshot")
        assert entry["type"] == "screenshot"


class TestLogSystem:
    def test_log_system_message(self, logger):
        logger.log_system("Custom system event")
        data = logger.get_session_log()
        entries = [e for e in data if e["type"] == "system"]
        contents = [e["content"] for e in entries]
        assert "Custom system event" in contents


# ---------------------------------------------------------------------------
# Session log retrieval
# ---------------------------------------------------------------------------


class TestSessionLogRetrieval:
    def test_get_session_log_returns_all_entries(self, logger):
        logger.log_transcript("t1")
        logger.log_transcript("t2")
        logger.log_ai_response("r1", "openai", "gpt-4o")
        data = logger.get_session_log()
        # 1 from init + 2 transcript + 1 ai_response = 4
        assert len(data) >= 4

    def test_get_session_log_preserves_order(self, logger):
        logger.log_transcript("alpha")
        logger.log_transcript("beta")
        data = logger.get_session_log()
        transcripts = [e["content"] for e in data if e["type"] == "transcript"]
        assert transcripts.index("alpha") < transcripts.index("beta")

    def test_log_file_is_valid_json_after_multiple_writes(self, logger, tmp_path):
        for i in range(10):
            logger.log_transcript(f"entry {i}")
        # Re-read the raw file
        with open(logger._log_path) as f:
            raw = json.load(f)
        transcripts = [e for e in raw if e["type"] == "transcript"]
        assert len(transcripts) == 10
