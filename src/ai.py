"""
GLM client via OpenRouter's OpenAI-compatible API.

GLM-5.3 on OpenRouter always runs with reasoning enabled, so ``max_tokens``
stays modest and the visible reply is clamped to a short chat message.
"""
from __future__ import annotations

import logging
from typing import List, Optional, Sequence, Tuple

from openai import OpenAI, APIError, APITimeoutError, RateLimitError

from chatrules import clamp_reply

logger = logging.getLogger("tg_ai.ai")

DONE = "<<DONE>>"


def _chat_system_prompt(goal: str, interests: str, max_chars: int, target: str) -> str:
    return f"""Ты переписываешься в анонимном чате Telegram (бот @{target}) с незнакомцем. Пишешь с телефона, как обычный человек.

ЦЕЛЬ ОБЩЕНИЯ: {goal}
ОБЩИЕ ИНТЕРЕСЫ ИЗ ЧАТА: {interests or "не указаны"}

КАК ПИСАТЬ:
- Коротко: обычно одна фраза, максимум две. Не больше {max_chars} символов.
- Никаких простыней, списков, markdown, кавычек и гирлянд эмодзи. Эмодзи изредка и только к месту.
- Разговорный стиль, без официоза. Допустимы строчные буквы, но без перебора.
- Не звучи как ассистент: никаких «Чем могу помочь?», «Конечно!», «Как ИИ...».
- Один вопрос за раз. Не повторяйся разными словами.
- Примеры тона (НЕ копируй дословно, придумывай под контекст): на «привет» поздороваться в ответ; на «как дела» коротко ответить и спросить в ответ; на «что ищешь тут?» по-человечески сказать, что хочется пообщаться; на «в какие игры играешь?» назвать одну-две реальные игры, опираясь на интересы, и не всегда одно и то же.
- Не соглашайся на встречи, фото, видеозвонки, деньги, переход в другие мессенджеры. Не давай личных данных: адрес, телефон, соцсети, полное имя.
- Если собеседник грубит, спамит или пишет бессмыслицу, коротко отреагируй или напиши {DONE}.
- Если тебя прямо и всерьёз спрашивают, не бот ли ты и не ИИ ли, не отрицай этого. Ответь честно и коротко.
- Если разговор естественно подошёл к концу, можно написать {DONE}.

Верни ТОЛЬКО текст следующего сообщения собеседнику (или {DONE}). Без префиксов вроде «Ответ:»."""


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

    def _call(self, messages: List[dict], max_tokens: Optional[int]) -> str:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=0.9,
        )
        return (resp.choices[0].message.content or "").strip()

    def _complete(self, messages: List[dict], max_tokens: Optional[int]) -> str:
        last_err: Optional[Exception] = None
        content = ""
        for attempt in range(2):
            try:
                content = self._call(messages, max_tokens)
                break
            except (APITimeoutError, RateLimitError) as exc:
                last_err = exc
                logger.warning("GLM transient error (attempt %d): %s", attempt, exc)
                continue
            except APIError as exc:
                logger.error("GLM API error: %s", exc)
                raise
        else:
            raise RuntimeError(f"GLM request failed after retries: {last_err}")

        # GLM-5.3 reasoning is always on and counts against max_tokens. If the
        # visible reply came back empty, retry once with a larger budget.
        if not content and max_tokens:
            bigger = max(max_tokens * 4, 2048)
            logger.warning(
                "GLM вернул пустой ответ при max_tokens=%s, повтор с %s",
                max_tokens,
                bigger,
            )
            content = self._call(messages, bigger)
        return content

    def respond(self, messages: List[dict]) -> str:
        """Generic chat completion, used by the Bot API mode."""
        text = self._complete(messages, max_tokens=self.max_response_tokens)
        if self.max_response_chars and len(text) > self.max_response_chars:
            text = text[: self.max_response_chars].rstrip() + "…"
        return text

    def chat_reply(
        self,
        *,
        history: Sequence[Tuple[str, str]],
        goal: str,
        interests: str,
        max_chars: int,
        target: str,
    ) -> str:
        """Next message for the anonymous chat, or ``<<DONE>>``.

        ``history`` is ``(role, text)`` pairs where role is ``"me"`` (ours) or
        ``"partner"``. The result is clamped to ``max_chars``.
        """
        messages: List[dict] = [
            {"role": "system", "content": _chat_system_prompt(goal, interests, max_chars, target)}
        ]
        for role, text in history:
            messages.append(
                {"role": "assistant" if role == "me" else "user", "content": text}
            )
        messages.append(
            {"role": "user", "content": "Напиши следующее сообщение собеседнику."}
        )
        raw = self._complete(messages, max_tokens=self.max_response_tokens)
        if not raw:
            return ""
        if DONE in raw.replace(" ", ""):
            return DONE
        return clamp_reply(raw, max_chars)
