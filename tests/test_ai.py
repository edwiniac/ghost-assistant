"""
Tests for src/ai_brain.py

All tests use mocked API clients — no real API calls are made.
Run with: python -m pytest tests/test_ai.py -v
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Shared test config fixture
# ---------------------------------------------------------------------------


@pytest.fixture
def config():
    return {
        "ai": {
            "provider": "openai",
            "openai": {"api_key": "fake-openai-key", "model": "gpt-4o"},
            "gemini": {"api_key": "fake-gemini-key", "model": "gemini-2.0-flash"},
            "claude": {"api_key": "fake-claude-key", "model": "claude-sonnet-4-20250514"},
        }
    }


def run(coro):
    """Helper to run a coroutine synchronously in tests."""
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Provider instantiation
# ---------------------------------------------------------------------------


class TestProviderInstantiation:
    def test_openai_provider_instantiation(self):
        from src.ai_brain import OpenAIProvider

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            p = OpenAIProvider(api_key="fake", model="gpt-4o")
            assert p._model == "gpt-4o"

    def test_gemini_provider_instantiation(self):
        from src.ai_brain import GeminiProvider

        with patch("src.ai_brain.GeminiProvider.__init__", return_value=None):
            p = GeminiProvider.__new__(GeminiProvider)
            p._api_key = "fake"
            p._model = "gemini-2.0-flash"
            assert p._model == "gemini-2.0-flash"

    def test_claude_provider_instantiation(self):
        from src.ai_brain import ClaudeProvider

        with patch("src.ai_brain.anthropic.AsyncAnthropic"):
            p = ClaudeProvider(api_key="fake", model="claude-sonnet-4-20250514")
            assert p._model == "claude-sonnet-4-20250514"

    def test_unknown_provider_raises(self, config):
        from src.ai_brain import AIBrain

        config["ai"]["provider"] = "unknown"
        with patch("src.ai_brain.openai.AsyncOpenAI"):
            with pytest.raises(ValueError, match="Unknown provider"):
                AIBrain(config)


# ---------------------------------------------------------------------------
# Streaming (regression: Claude streaming must use async with / async for)
# ---------------------------------------------------------------------------


class _FakeClaudeStream:
    """Async context manager mimicking AsyncAnthropic.messages.stream()."""

    def __init__(self, chunks):
        self._chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def _gen():
            for c in self._chunks:
                yield c

        return _gen()


class TestStreaming:
    def test_claude_stream_uses_async_protocol(self):
        from src.ai_brain import ClaudeProvider

        with patch("src.ai_brain.anthropic.AsyncAnthropic") as mock_cls:
            client = MagicMock()
            client.messages.stream = MagicMock(
                return_value=_FakeClaudeStream(["Hello", " ", "world"])
            )
            mock_cls.return_value = client
            provider = ClaudeProvider(api_key="fake", model="claude-sonnet-4")

            received: list[str] = []
            messages = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ]
            result = run(provider.generate_stream(messages, None, received.append))

        assert result == "Hello world"
        assert received == ["Hello", " ", "world"]

    def test_openai_stream_collects_deltas(self):
        from src.ai_brain import OpenAIProvider

        async def _fake_stream(*args, **kwargs):
            class _Delta:
                def __init__(self, content):
                    self.content = content

            class _Choice:
                def __init__(self, content):
                    self.delta = _Delta(content)

            class _Chunk:
                def __init__(self, content):
                    self.choices = [_Choice(content)]

            for piece in ["foo", "bar"]:
                yield _Chunk(piece)

        with patch("src.ai_brain.openai.AsyncOpenAI") as mock_cls:
            client = MagicMock()
            client.chat.completions.create = AsyncMock(return_value=_fake_stream())
            mock_cls.return_value = client
            provider = OpenAIProvider(api_key="fake", model="gpt-4o")

            received: list[str] = []
            result = run(
                provider.generate_stream([{"role": "user", "content": "hi"}], None, received.append)
            )

        assert result == "foobar"
        assert received == ["foo", "bar"]


# ---------------------------------------------------------------------------
# AIBrain construction + provider selection
# ---------------------------------------------------------------------------


class TestAIBrainConstruction:
    def test_brain_builds_openai_provider_by_default(self, config):
        from src.ai_brain import AIBrain, OpenAIProvider

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            assert isinstance(brain._provider, OpenAIProvider)

    def test_brain_builds_claude_provider(self, config):
        from src.ai_brain import AIBrain, ClaudeProvider

        config["ai"]["provider"] = "claude"
        with patch("src.ai_brain.anthropic.AsyncAnthropic"):
            brain = AIBrain(config)
            assert isinstance(brain._provider, ClaudeProvider)


# ---------------------------------------------------------------------------
# Transcript truncation
# ---------------------------------------------------------------------------


class TestTranscriptTruncation:
    def test_transcript_over_3000_words_is_truncated(self, config):
        from src.ai_brain import AIBrain

        long_transcript = " ".join(["word"] * 4000)

        captured_messages = []

        async def fake_generate(messages, image_b64=None):
            captured_messages.extend(messages)
            return "ok"

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            brain._provider.generate = fake_generate
            run(brain.get_suggestions(long_transcript))

        user_msg = next(m for m in captured_messages if m["role"] == "user")
        words_in_prompt = user_msg["content"].replace("TRANSCRIPT:\n", "").split()
        assert len(words_in_prompt) == 3000

    def test_short_transcript_not_truncated(self, config):
        from src.ai_brain import AIBrain

        short_transcript = "hello world"

        captured_messages = []

        async def fake_generate(messages, image_b64=None):
            captured_messages.extend(messages)
            return "ok"

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            brain._provider.generate = fake_generate
            run(brain.get_suggestions(short_transcript))

        user_msg = next(m for m in captured_messages if m["role"] == "user")
        assert "hello world" in user_msg["content"]


# ---------------------------------------------------------------------------
# Context loading
# ---------------------------------------------------------------------------


class TestContextLoading:
    def test_load_context_reads_file(self, config, tmp_path):
        from src.ai_brain import AIBrain

        ctx_file = tmp_path / "context.md"
        ctx_file.write_text("# SOP\nDo X then Y.")

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
        content = brain.load_context(str(ctx_file))
        assert "SOP" in content
        assert "Do X then Y." in content

    def test_load_context_truncates_at_4000_chars(self, config, tmp_path):
        from src.ai_brain import AIBrain

        ctx_file = tmp_path / "big_context.txt"
        ctx_file.write_text("x" * 5000)

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
        content = brain.load_context(str(ctx_file))
        assert len(content) == 4000

    def test_context_injected_into_system_message(self, config, tmp_path):
        from src.ai_brain import AIBrain

        ctx_file = tmp_path / "ctx.md"
        ctx_file.write_text("Important SOP notes here.")

        captured_messages = []

        async def fake_generate(messages, image_b64=None):
            captured_messages.extend(messages)
            return "ok"

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            brain._provider.generate = fake_generate
            context = brain.load_context(str(ctx_file))
            run(brain.get_suggestions("hello", context=context))

        system_msg = next(m for m in captured_messages if m["role"] == "system")
        assert "Important SOP notes here." in system_msg["content"]


# ---------------------------------------------------------------------------
# switch_provider
# ---------------------------------------------------------------------------


class TestSwitchProvider:
    def test_switch_to_claude(self, config):
        from src.ai_brain import AIBrain, ClaudeProvider

        with (
            patch("src.ai_brain.openai.AsyncOpenAI"),
            patch("src.ai_brain.anthropic.AsyncAnthropic"),
        ):
            brain = AIBrain(config)
            brain.switch_provider("claude")
            assert isinstance(brain._provider, ClaudeProvider)
            assert brain._config["ai"]["provider"] == "claude"

    def test_switch_back_to_openai(self, config):
        from src.ai_brain import AIBrain, OpenAIProvider

        config["ai"]["provider"] = "claude"
        with (
            patch("src.ai_brain.anthropic.AsyncAnthropic"),
            patch("src.ai_brain.openai.AsyncOpenAI"),
        ):
            brain = AIBrain(config)
            brain.switch_provider("openai")
            assert isinstance(brain._provider, OpenAIProvider)


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestErrorHandling:
    def test_api_failure_returns_error_string(self, config):
        from src.ai_brain import AIBrain

        async def failing_generate(messages, image_b64=None):
            raise RuntimeError("connection refused")

        with (
            patch("src.ai_brain.openai.AsyncOpenAI"),
            patch("src.ai_brain.asyncio.sleep", new_callable=AsyncMock),
        ):
            brain = AIBrain(config)
            brain._provider.generate = failing_generate
            result = run(brain.get_suggestions("hello"))

        assert result.startswith("[AI Error:")
        assert "openai" in result

    def test_error_string_contains_provider_name(self, config):
        from src.ai_brain import AIBrain

        async def failing_generate(messages, image_b64=None):
            raise Exception("timeout")

        config["ai"]["provider"] = "claude"
        with (
            patch("src.ai_brain.anthropic.AsyncAnthropic"),
            patch("src.ai_brain.asyncio.sleep", new_callable=AsyncMock),
        ):
            brain = AIBrain(config)
            brain._provider.generate = failing_generate
            result = run(brain.get_suggestions("hello"))

        assert "claude" in result

    def test_successful_call_returns_provider_text(self, config):
        from src.ai_brain import AIBrain

        async def good_generate(messages, image_b64=None):
            return "- Point 1\n- Point 2"

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            brain._provider.generate = good_generate
            result = run(brain.get_suggestions("discuss the Q3 results"))

        assert "Point 1" in result
        assert "Point 2" in result

    def test_auth_error_fails_fast_without_retry(self, config):
        import openai as openai_mod

        from src.ai_brain import AIBrain

        calls = {"n": 0}

        async def auth_failing_generate(messages, image_b64=None):
            calls["n"] += 1
            # openai's AuthenticationError requires response/body; build minimally.
            raise openai_mod.AuthenticationError(
                "invalid key", response=MagicMock(status_code=401), body=None
            )

        sleep_mock = AsyncMock()
        with (
            patch("src.ai_brain.openai.AsyncOpenAI"),
            patch("src.ai_brain.asyncio.sleep", sleep_mock),
        ):
            brain = AIBrain(config)
            brain._provider.generate = auth_failing_generate
            result = run(brain.get_suggestions("hello"))

        assert result.startswith("[AI Error:")
        assert calls["n"] == 1  # no retry attempted
        sleep_mock.assert_not_called()  # never entered the retry backoff


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------


class TestSystemPrompt:
    def test_system_prompt_in_messages(self, config):
        from src.ai_brain import AIBrain

        captured_messages = []

        async def fake_generate(messages, image_b64=None):
            captured_messages.extend(messages)
            return "ok"

        with patch("src.ai_brain.openai.AsyncOpenAI"):
            brain = AIBrain(config)
            brain._provider.generate = fake_generate
            run(brain.get_suggestions("test transcript"))

        system_msg = next(m for m in captured_messages if m["role"] == "system")
        assert "co-pilot" in system_msg["content"]
