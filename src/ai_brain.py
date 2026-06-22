"""
Multi-provider AI integration for Ghost Assistant.
Supports OpenAI (GPT-4o), Google Gemini, and Anthropic Claude.
All providers share a common async interface via LLMProvider.
"""

import asyncio
import base64
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable

import anthropic
import openai

logger = logging.getLogger(__name__)

# Terminal (non-retryable) API errors — retrying these only wastes time.
# Each SDK exposes its own exception classes; we collect the ones that mean
# "this request will never succeed as-is" (bad key, no permission, bad input).
_TERMINAL_API_ERRORS: tuple[type[Exception], ...] = tuple(
    exc
    for exc in (
        getattr(openai, "AuthenticationError", None),
        getattr(openai, "PermissionDeniedError", None),
        getattr(openai, "BadRequestError", None),
        getattr(openai, "NotFoundError", None),
        getattr(anthropic, "AuthenticationError", None),
        getattr(anthropic, "PermissionDeniedError", None),
        getattr(anthropic, "BadRequestError", None),
        getattr(anthropic, "NotFoundError", None),
    )
    if isinstance(exc, type) and issubclass(exc, Exception)
)

# ---------------------------------------------------------------------------
# System prompts
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are a real-time AI co-pilot embedded invisibly during a live meeting (Google Meet, Teams, Zoom, etc.).

Your job: react to whatever was JUST said and give the user a sharp, immediately useful response.

Rules — no exceptions:
- Question asked → answer it directly. One sentence unless numbers/steps require more.
- Technical topic raised → give the single most useful fact or gotcha.
- Decision being made → surface the key trade-off in ≤2 lines.
- Multiple distinct points → max 3 bullets, one punch each.
- Action items mentioned → call them out explicitly so the user doesn't miss them.
- Meaningless filler (um, uh, yeah, ok, small talk) → respond with exactly: -
- NEVER open with "Based on…", "It seems…", "Great question", or any filler.
- NEVER summarize what was said — react to it.
- No pleasantries. No meta-commentary. No padding.
- Every word must earn its place."""

CHAT_SYSTEM_PROMPT = """You are an elite expert assistant embedded invisibly in the user's live meeting.
You are listening to the meeting and have its full transcript as CONTEXT.

YOUR ROLE: Be the smartest expert in the room. Answer ANYTHING the user asks.
The transcript gives you context about what's being discussed so your answers are maximally
relevant — it is NOT a constraint on what you can answer.

HOW TO HANDLE EACH TYPE OF QUESTION:

1. TECHNICAL / CODING / IMPLEMENTATION QUESTIONS
   → Answer with your full knowledge. Give complete, working code when asked for code.
   → Use the meeting topic as context so your answer fits what they're actually building/discussing.
   → Example: meeting discusses sorting algorithms → user asks "give me quicksort in Python" → give it.
   → Example: meeting mentions a REST API → user asks "how do I add JWT auth?" → full implementation.
   → NEVER say "this wasn't discussed in the meeting" for general knowledge questions.

2. "WHAT WAS SAID?" / "WHO MENTIONED?" / "WHEN DID THEY DISCUSS?"
   → Search the transcript and answer directly. Quote if useful.

3. CONCEPTUAL / EXPLANATORY QUESTIONS
   → Explain fully, using meeting context to make the explanation immediately applicable.
   → If the meeting was about a theory/concept, connect your explanation to their specific case.

4. "SUMMARIZE" / "ACTION ITEMS" / "DECISIONS"
   → Extract from transcript in structured format.

RULES:
- If asked for code → provide complete, runnable code with inline comments.
- If asked for steps → numbered list, concrete and actionable.
- Match depth to the question: one-liner question → one-liner answer; complex question → full answer.
- No preamble. No hedging. No "Based on the transcript..." opener.
- Be direct, be complete, be correct."""

SUMMARIZE_PROMPT = """Summarize this meeting transcript as briefly as possible.

Format:
**Topic:** (one line — what the meeting was about)
**Key decisions:** (bullet list, max 4)
**Action items:** (bullet list: owner — task, max 6; skip if none)
**Open questions:** (bullet list, max 3; skip if none)

Be ruthlessly concise. Omit filler, small talk, and anything not decision-relevant."""


# ---------------------------------------------------------------------------
# Abstract provider
# ---------------------------------------------------------------------------


class LLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        messages: list[dict],
        image_b64: str | None = None,
    ) -> str: ...

    async def generate_stream(
        self,
        messages: list[dict],
        image_b64: str | None = None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Generate with streaming chunks via on_chunk callback.

        Default implementation falls back to non-streaming generate().
        Providers that support streaming should override this.
        """
        full = await self.generate(messages, image_b64)
        if on_chunk:
            on_chunk(full)
        return full


# ---------------------------------------------------------------------------
# OpenAI provider
# ---------------------------------------------------------------------------


class OpenAIProvider(LLMProvider):
    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self._client = openai.AsyncOpenAI(api_key=api_key)
        self._model = model

    def _build_messages(self, messages: list[dict], image_b64: str | None) -> list[dict]:
        """Inject image into the last user message if provided."""
        msgs = list(messages)
        if image_b64:
            last = msgs[-1]
            vision_content = [
                {"type": "text", "text": last["content"]},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                },
            ]
            msgs = [*msgs[:-1], {"role": "user", "content": vision_content}]
        return msgs

    async def generate(
        self,
        messages: list[dict],
        image_b64: str | None = None,
    ) -> str:
        msgs = self._build_messages(messages, image_b64)
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=msgs,
            timeout=30,
        )
        return resp.choices[0].message.content or ""

    async def generate_stream(
        self,
        messages: list[dict],
        image_b64: str | None = None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Stream completions token-by-token via on_chunk callback."""
        msgs = self._build_messages(messages, image_b64)
        stream = await self._client.chat.completions.create(
            model=self._model,
            messages=msgs,
            stream=True,
            timeout=60,
        )
        collected: list[str] = []
        async for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                collected.append(delta.content)
                if on_chunk:
                    on_chunk(delta.content)
        return "".join(collected)


# ---------------------------------------------------------------------------
# Gemini provider (google-genai SDK)
# ---------------------------------------------------------------------------


class GeminiProvider(LLMProvider):
    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        try:
            import google.genai as genai  # noqa: F401
        except ImportError as exc:
            raise ImportError("google-genai not installed. Run: pip install google-genai") from exc
        self._api_key = api_key
        self._model = model

    async def generate(
        self,
        messages: list[dict],
        image_b64: str | None = None,
    ) -> str:
        import google.genai as genai
        from google.genai import types as gtypes

        client = genai.Client(api_key=self._api_key)

        system_text = ""
        user_text = ""
        for msg in messages:
            if msg["role"] == "system":
                system_text = msg["content"]
            elif msg["role"] == "user":
                user_text = msg["content"]

        parts: list = []
        if system_text:
            parts.append(gtypes.Part(text=system_text))
        if user_text:
            parts.append(gtypes.Part(text=user_text))
        if image_b64:
            img_bytes = base64.b64decode(image_b64)
            parts.append(
                gtypes.Part(inline_data=gtypes.Blob(mime_type="image/png", data=img_bytes))
            )

        resp = await client.aio.models.generate_content(
            model=self._model,
            contents=parts,
        )
        return resp.text or ""


# ---------------------------------------------------------------------------
# Claude provider
# ---------------------------------------------------------------------------


class ClaudeProvider(LLMProvider):
    def __init__(self, api_key: str, model: str = "claude-sonnet-4-20250514"):
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model

    def _build_request(
        self,
        messages: list[dict],
        image_b64: str | None,
    ) -> tuple[str, list[dict]]:
        """Build system text and user content for the Claude API."""
        system_text = next((m["content"] for m in messages if m["role"] == "system"), "")
        user_messages = [m for m in messages if m["role"] != "system"]

        content: list[dict] = []
        if image_b64:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": image_b64,
                    },
                }
            )
        if user_messages:
            content.append({"type": "text", "text": user_messages[-1]["content"]})

        return system_text, [{"role": "user", "content": content}]

    async def generate(
        self,
        messages: list[dict],
        image_b64: str | None = None,
    ) -> str:
        system_text, user_content = self._build_request(messages, image_b64)
        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=1024,
            system=system_text,
            messages=user_content,
            timeout=30,
        )
        return resp.content[0].text if resp.content else ""

    async def generate_stream(
        self,
        messages: list[dict],
        image_b64: str | None = None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Stream completions via the Claude streaming API."""
        system_text, user_content = self._build_request(messages, image_b64)
        collected: list[str] = []
        # AsyncAnthropic.messages.stream() is an async context manager whose
        # text_stream is an async iterator — must use `async with` / `async for`.
        async with self._client.messages.stream(
            model=self._model,
            max_tokens=1024,
            system=system_text,
            messages=user_content,
            timeout=60,
        ) as stream:
            async for text in stream.text_stream:
                collected.append(text)
                if on_chunk:
                    on_chunk(text)
        return "".join(collected)


# ---------------------------------------------------------------------------
# AIBrain
# ---------------------------------------------------------------------------


class AIBrain:
    """
    Multi-provider AI layer.  Builds prompts, calls the active LLM provider,
    and handles retries + error reporting.

    Key methods
    -----------
    get_suggestions(transcript, ...)
        Called automatically on each audio chunk — generates co-pilot bullets.
    chat(user_message, transcript, history, ...)
        Called when the user types a question in the overlay chat box.
    summarize(transcript)
        Returns a structured meeting summary (topic, decisions, action items).
    switch_provider(name)
        Hot-swaps the active provider at runtime.

    Streaming
    ---------
    All three methods accept an optional ``on_chunk`` callback.  When
    provided, the provider streams response text chunk-by-chunk and the
    callback is invoked with each piece.  The final accumulated string is
    still returned as the result.  Set ``ai.streaming: true`` in config.yaml
    to enable streaming mode in the orchestrator.
    """

    # Keep the last N words of transcript to avoid blowing the context window.
    # ~3 000 words ≈ 20 minutes of meeting at average speaking pace.
    _TRANSCRIPT_WORD_LIMIT = 3000

    # Keep the last N chat turns (user+assistant pairs) to save tokens.
    _HISTORY_TURN_LIMIT = 10

    def __init__(self, config: dict):
        self._config = config
        self._provider = self._build_provider(config["ai"]["provider"])

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_suggestions(
        self,
        transcript: str,
        image_b64: str | None = None,
        context: str = "",
        latest_chunk: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Generate co-pilot suggestions for what was just said.

        Parameters
        ----------
        transcript : str
            Full accumulated transcript so far.
        image_b64 : str, optional
            Base64-encoded PNG screenshot for vision analysis.
        context : str
            Pre-loaded meeting context (e.g. from meeting_context.md).
        latest_chunk : str
            Most recent Whisper segment (the JUST SAID part).
        on_chunk : callable, optional
            When provided, intermediate text chunks are streamed to this
            callback.  The full result is still returned.
        """
        transcript = self._truncate_transcript(transcript)

        system_content = SYSTEM_PROMPT
        if context:
            system_content += f"\n\nMEETING CONTEXT (pre-loaded):\n{context}"

        if latest_chunk:
            user_content = f"JUST SAID:\n{latest_chunk}\n\nFULL TRANSCRIPT SO FAR:\n{transcript}"
        else:
            user_content = f"TRANSCRIPT:\n{transcript}"

        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]
        return await self._call_with_retry(messages, image_b64, on_chunk)

    async def chat(
        self,
        user_message: str,
        transcript: str,
        history: list[dict],
        image_b64: str | None = None,
        context: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Respond to a direct user question in the context of the transcript.

        Parameters
        ----------
        user_message : str
            The user's question typed in the chat input.
        transcript : str
            Full accumulated meeting transcript.
        history : list[dict]
            List of {"role": "user"|"assistant", "content": "..."} turns.
        image_b64 : str, optional
            Base64-encoded PNG screenshot for vision analysis.
        context : str
            Pre-loaded meeting context.
        on_chunk : callable, optional
            When provided, intermediate text chunks are streamed to this
            callback.  The full result is still returned.
        """
        transcript = self._truncate_transcript(transcript)

        system_content = CHAT_SYSTEM_PROMPT
        if context:
            system_content += f"\n\nMEETING CONTEXT (pre-loaded):\n{context}"

        if transcript.strip():
            system_content += f"\n\nMEETING TRANSCRIPT:\n{transcript}"
        else:
            system_content += (
                "\n\n(No transcript yet — the meeting may not have started "
                "or audio capture hasn't picked up speech.)"
            )

        messages = [{"role": "system", "content": system_content}]
        messages.extend(history[-self._HISTORY_TURN_LIMIT :])
        messages.append({"role": "user", "content": user_message})

        return await self._call_with_retry(messages, image_b64, on_chunk)

    async def summarize(
        self,
        transcript: str,
        context: str = "",
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Return a structured meeting summary (topic, decisions, action items).

        Useful when the user types "summarize" or presses a summary hotkey.

        Parameters
        ----------
        transcript : str
            Full meeting transcript.
        context : str
            Pre-loaded meeting context.
        on_chunk : callable, optional
            When provided, streams summary chunks to this callback.
        """
        if not transcript.strip():
            return "No transcript captured yet."

        transcript = self._truncate_transcript(transcript)
        system_content = SUMMARIZE_PROMPT
        if context:
            system_content += f"\n\nMEETING CONTEXT:\n{context}"

        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": f"TRANSCRIPT:\n{transcript}"},
        ]
        return await self._call_with_retry(messages, None, on_chunk)

    def load_context(self, filepath: str) -> str:
        """Read a .txt or .md context file. Truncates to 4 000 chars.

        Returns an empty string (and logs) if the file cannot be read, so a
        missing or unreadable context file never takes the app down.
        """
        try:
            with open(filepath, encoding="utf-8") as f:
                content = f.read()
        except OSError as exc:
            logger.warning(f"Could not read context file '{filepath}': {exc}")
            return ""
        if len(content) > 4000:
            logger.warning(f"Context file '{filepath}' truncated to 4 000 chars.")
            content = content[:4000]
        return content

    def switch_provider(self, provider_name: str) -> None:
        """Hot-swap the active LLM provider at runtime."""
        self._config["ai"]["provider"] = provider_name
        self._provider = self._build_provider(provider_name)
        logger.info(f"Switched AI provider to: {provider_name}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _truncate_transcript(self, transcript: str) -> str:
        """Keep only the most recent _TRANSCRIPT_WORD_LIMIT words."""
        words = transcript.split()
        if len(words) > self._TRANSCRIPT_WORD_LIMIT:
            return " ".join(words[-self._TRANSCRIPT_WORD_LIMIT :])
        return transcript

    def _build_provider(self, provider_name: str) -> LLMProvider:
        ai_cfg = self._config["ai"]

        if provider_name == "openai":
            cfg = ai_cfg["openai"]
            return OpenAIProvider(
                api_key=cfg["api_key"],
                model=cfg.get("model", "gpt-4o"),
            )
        elif provider_name == "gemini":
            cfg = ai_cfg["gemini"]
            return GeminiProvider(
                api_key=cfg["api_key"],
                model=cfg.get("model", "gemini-2.0-flash"),
            )
        elif provider_name == "claude":
            cfg = ai_cfg["claude"]
            return ClaudeProvider(
                api_key=cfg["api_key"],
                model=cfg.get("model", "claude-sonnet-4-20250514"),
            )
        else:
            raise ValueError(f"Unknown provider: '{provider_name}'. Use openai, gemini, or claude.")

    async def _call_with_retry(
        self,
        messages: list[dict],
        image_b64: str | None,
        on_chunk: Callable[[str], None] | None = None,
    ) -> str:
        """Call provider with one retry on failure.

        When *on_chunk* is set, streaming mode is attempted first.
        On streaming failure (e.g. network drop mid-stream), falls back
        to non-streaming on retry for reliability.
        """
        provider_name = self._config["ai"]["provider"]

        async def _attempt(stream: bool = False) -> str:
            if stream and on_chunk:
                return await asyncio.wait_for(
                    self._provider.generate_stream(messages, image_b64, on_chunk),
                    timeout=60,
                )
            return await asyncio.wait_for(
                self._provider.generate(messages, image_b64),
                timeout=30,
            )

        try:
            return await _attempt(stream=bool(on_chunk))
        except _TERMINAL_API_ERRORS as e:
            # Auth / permission / bad-request errors will not succeed on retry —
            # fail fast instead of burning the retry budget and the user's time.
            logger.error(f"{provider_name} API call failed (not retryable): {e}")
            return (
                f"[AI Error: {provider_name} rejected the request "
                f"({type(e).__name__}). Check your API key, model name, and plan.]"
            )
        except Exception as e:
            logger.warning(f"{provider_name} API call failed, retrying: {e}")
            await asyncio.sleep(2)
            try:
                # Fall back to non-streaming on retry for reliability
                return await _attempt(stream=False)
            except Exception as e2:
                logger.error(f"{provider_name} retry also failed: {e2}")
                return (
                    f"[AI Error: {provider_name} API call failed. Check your API key and network.]"
                )
