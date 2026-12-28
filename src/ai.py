"""
GLM client via OpenRouter's OpenAI-compatible API.

This is the "brain" of the autopilot: given the goal and the conversation
history with the target bot, it produces the next message to send. GLM-5.3
always runs with reasoning enabled, so we keep ``max_tokens`` modest and rely
on the caller to cap the visible text length.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from openai import OpenAI, APIError, APITimeoutError, RateLimitError

logger = logging.getLogger("tg_ai.ai")


class GLMClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        timeout: int = 45,
        max_retries: int = 2,
        max_response_tokens: int = 500,
        max_response_chars: int = 1800,
        app_name: str = "tg-ai-autopilot",
    ) -> None:
        self.model = model
        self.max_response_tokens = max_response_tokens
        self.max_response_chars = max_response_chars
        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            default_headers={
                "HTTP-Referer": "https://github.com/Endl3ss-dev/AI",
                "X-Title": app_name,
            },
        )

    def _complete(self, messages: List[dict], max_tokens: Optional[int]) -> str:
        last_err: Optional[Exception] = None
        # The SDK already retries, but we add a small safety loop for
        # timeouts / rate limits that we want to surface clearly.
        for attempt in range(2):
            try:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=0.7,
                )
                content = resp.choices[0].message.content or ""
                return content.strip()
            except (APITimeoutError, RateLimitError) as exc:
                last_err = exc
                logger.warning("GLM request transient error (attempt %d): %s", attempt, exc)
                continue
            except APIError as exc:
                last_err = exc
                logger.error("GLM API error: %s", exc)
                raise
        raise RuntimeError(f"GLM request failed after retries: {last_err}")

    def respond(self, messages: List[dict]) -> str:
        """Generic chat completion. Returns the assistant text (may be empty)."""
        text = self._complete(messages, max_tokens=self.max_response_tokens)
        if self.max_response_chars and len(text) > self.max_response_chars:
            text = text[: self.max_response_chars].rstrip() + "…"
        return text

    def next_message(self, goal: str, history_text: str, target: str) -> str:
        """Produce the next message to send to the target bot.

        Returns the literal string ``<<DONE>>`` when the goal is achieved or
        there is nothing useful left to say.
        """
        system = (
            f"You are the conversational brain operating a Telegram user's account "
            f"to talk to the bot @{target} on their behalf.\n"
            f"\nGOAL:\n{goal}\n"
            f"\nRULES:\n"
            f"- Produce ONLY the next message to send to the bot. Be concise and natural.\n"
            f"- Stay focused on the goal; do not mention you are an AI unless asked.\n"
            f"- Use plain text. Avoid markdown code fences.\n"
            f"- If the goal is achieved, or you have nothing useful to add, reply with exactly: <<DONE>>\n"
        )
        user = (
            f"Conversation so far (you = the human user, bot = @{target}):\n"
            f"{history_text or '(no messages yet)'}\n\n"
            f"What do you send to @{target} next?"
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        return self.respond(messages)

    def summarize(self, history_text: str, target: str) -> str:
        """Summarize a finished session for the user (control channel)."""
        messages = [
            {
                "role": "system",
                "content": (
                    f"Summarize the conversation the user just had with the bot "
                    f"@{target}. 2-4 bullet points, plain text, no preamble."
                ),
            },
            {"role": "user", "content": history_text or "(empty)"},
        ]
        # Use a higher token budget for the summary.
        out = self._complete(messages, max_tokens=400)
        return out
