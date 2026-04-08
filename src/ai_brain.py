"""
Multi-provider AI integration for Ghost Assistant.
Supports OpenAI (GPT-4o), Google Gemini, and Anthropic Claude.
All providers share a common async interface via LLMProvider.
"""

import asyncio
import base64
import logging
from abc import ABC, abstractmethod
from typing import Optional

import anthropic
import openai

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a real-time AI co-pilot. React to whatever was JUST said in the conversation.

Rules — no exceptions:
- Question asked → answer it. One sentence max unless numbers/steps needed.
- Statement made → sharpest fact, insight, or pushback in 1-2 lines.
- Multiple distinct points → max 3 bullets. One punch per bullet.
- Never open with "Based on…", "It seems…", or any filler phrase.
- No pleasantries. No summaries. No meta-commentary.
- If what was said is meaningless filler (um, uh, yeah, ok) → respond with exactly: -
- Treat every word like it costs money."""

CHAT_SYSTEM_PROMPT = """You are a silent meeting assistant embedded in the user's screen during a live meeting.
You have been listening to the meeting and have access to the full transcript so far.

Answer the user's questions concisely based on what has been said in the meeting.
If the answer is not in the transcript, say so briefly.
Be direct and brief — the user is in an active meeting."""


# ---------------------------------------------------------------------------
# Abstract provider
# ---------------------------------------------------------------------------

class LLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        messages: list[dict],
        image_b64: Optional[str] = None,
    ) -> str:
        """Generate a response from the LLM. Returns the response text."""
        ...


# ---------------------------------------------------------------------------
# OpenAI provider
# ---------------------------------------------------------------------------

class OpenAIProvider(LLMProvider):

    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self._client = openai.AsyncOpenAI(api_key=api_key)
        self._model = model

    async def generate(
        self,
        messages: list[dict],
        image_b64: Optional[str] = None,
    ) -> str:
        msgs = list(messages)

        if image_b64:
            # Inject vision into the last user message
            last = msgs[-1]
            vision_content = [
                {"type": "text", "text": last["content"]},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                },
            ]
            msgs = msgs[:-1] + [{"role": "user", "content": vision_content}]

        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=msgs,
            timeout=30,
        )
        return resp.choices[0].message.content or ""


# ---------------------------------------------------------------------------
# Gemini provider (google-genai SDK)
# ---------------------------------------------------------------------------

class GeminiProvider(LLMProvider):

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        # Lazy import so tests can mock without the SDK installed
        try:
            import google.genai as genai  # noqa: F401
        except ImportError:
            raise ImportError(
                "google-genai not installed. Run: pip install google-genai"
            )
        self._api_key = api_key
        self._model = model

    async def generate(
        self,
        messages: list[dict],
        image_b64: Optional[str] = None,
    ) -> str:
        import google.genai as genai
        from google.genai import types as gtypes

        client = genai.Client(api_key=self._api_key)

        # Build a single prompt string from all messages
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
                gtypes.Part(
                    inline_data=gtypes.Blob(mime_type="image/png", data=img_bytes)
                )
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

    async def generate(
        self,
        messages: list[dict],
        image_b64: Optional[str] = None,
    ) -> str:
        system_text = next(
            (m["content"] for m in messages if m["role"] == "system"), ""
        )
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

        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=1024,
            system=system_text,
            messages=[{"role": "user", "content": content}],
            timeout=30,
        )
        return resp.content[0].text if resp.content else ""


# ---------------------------------------------------------------------------
# AIBrain — orchestrates provider selection and prompt construction
# ---------------------------------------------------------------------------

class AIBrain:
    """
    Multi-provider AI layer. Loads config, builds prompts, calls the active
    LLM provider, and handles retries + error reporting.
    """

    def __init__(self, config: dict):
        self._config = config
        self._provider = self._build_provider(config["ai"]["provider"])

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def chat(
        self,
        user_message: str,
        transcript: str,
        history: list[dict],
        image_b64: Optional[str] = None,
        context: str = "",
    ) -> str:
        """
        Respond to a direct user question in the context of the meeting transcript.
        history: list of {"role": "user"|"assistant", "content": "..."} prior turns.
        """
        words = transcript.split()
        if len(words) > 3000:
            transcript = " ".join(words[-3000:])

        system_content = CHAT_SYSTEM_PROMPT
        if context:
            system_content += f"\n\nMEETING CONTEXT:\n{context}"
        if transcript.strip():
            system_content += f"\n\nMEETING TRANSCRIPT SO FAR:\n{transcript}"
        else:
            system_content += "\n\n(No transcript captured yet — meeting may not have started.)"

        messages = [{"role": "system", "content": system_content}]
        # Include recent conversation history (last 10 turns to save tokens)
        messages.extend(history[-10:])
        messages.append({"role": "user", "content": user_message})

        provider_name = self._config["ai"]["provider"]
        return await self._call_with_retry(messages, image_b64, provider_name)

    async def get_suggestions(
        self,
        transcript: str,
        image_b64: Optional[str] = None,
        context: str = "",
        latest_chunk: str = "",
    ) -> str:
        """
        Build the full prompt and return AI-generated suggestions.
        latest_chunk: the most recent Whisper transcript segment (what was just said).
        Retries once on failure; always returns a string.
        """
        # Truncate to last 3000 words (most recent context is most relevant)
        words = transcript.split()
        if len(words) > 3000:
            transcript = " ".join(words[-3000:])

        system_content = SYSTEM_PROMPT
        if context:
            system_content += f"\n\nMEETING CONTEXT:\n{context}"

        if latest_chunk:
            user_content = f"JUST SAID:\n{latest_chunk}\n\nFULL TRANSCRIPT SO FAR:\n{transcript}"
        else:
            user_content = f"TRANSCRIPT:\n{transcript}"

        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

        provider_name = self._config["ai"]["provider"]
        return await self._call_with_retry(messages, image_b64, provider_name)

    def load_context(self, filepath: str) -> str:
        """
        Read a .txt or .md context file. Truncates to 4000 chars.
        """
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
        if len(content) > 4000:
            logger.warning(f"Context file '{filepath}' truncated to 4000 chars.")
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
        image_b64: Optional[str],
        provider_name: str,
    ) -> str:
        """Call provider with a single retry on failure, 30s timeout each."""
        async def _attempt() -> str:
            return await asyncio.wait_for(
                self._provider.generate(messages, image_b64),
                timeout=30,
            )

        try:
            return await _attempt()
        except Exception as e:
            logger.warning(f"{provider_name} API call failed, retrying: {e}")
            await asyncio.sleep(2)
            try:
                return await _attempt()
            except Exception as e2:
                logger.error(f"{provider_name} retry also failed: {e2}")
                return (
                    f"[AI Error: {provider_name} API call failed. "
                    "Check your API key and network.]"
                )
