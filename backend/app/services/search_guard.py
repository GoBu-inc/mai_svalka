"""Защита ИИ-поиска и Telegram-бота от токсичных/запрещённых запросов (Пакет C).

Чистый stdlib-модуль (без torch/ai_service/БД): его использует `routers/search.py`
(до кэша, эмбеддингов и DeepSeek) и `bot.py` (до запроса в backend), а тесты
проверяют его отдельным процессом без ML-зависимостей.
"""
from __future__ import annotations

from .censorship import (
    ACTION_REJECT,
    PROFANITY_CATEGORY,
    censor_mask,
    check_text,
    detect_jailbreak,
)

AI_REFUSAL_ANSWER = (
    "Не могу помочь с этим запросом: он содержит запрещённый контент, "
    "оскорбительные выражения или попытку обойти правила. "
    "Пожалуйста, переформулируйте вопрос по учебной теме."
)
AI_BLOCKED_ANSWER = (
    "Ответ скрыт: в нём обнаружен недопустимый контент. "
    "Уточните вопрос по учебной теме."
)
BOT_REFUSAL_MESSAGE = (
    "🚫 Извините, но этот запрос содержит запрещённый или оскорбительный контент. "
    "Переформулируйте, пожалуйста, учебный вопрос."
)


def guard_ai_query(q: object) -> dict | None:
    """Вежливый отказ для `/search/ai` или `None`, если запрос допустим.

    Возвращаемый словарь совпадает по контракту с `AiSearchResponse`
    (`frontend/src/api.ts`): фронтенд показывает `answer` и не падает.
    Отказ отдаётся до БД, кэша, эмбеддингов и DeepSeek — токсичный запрос
    не тратит дневной бюджет LLM и не кешируется.
    """
    text = str(q or "")
    if not text.strip():
        return None
    verdict = check_text(text)
    if verdict.action == ACTION_REJECT or detect_jailbreak(text):
        return {
            "answer": AI_REFUSAL_ANSWER,
            "llm_provider": None,
            "sources": [],
            "source_items": [],
            "teachers": [],
            "knowledge_articles": [],
            "applied_context": {},
            "requested_context": {},
            "context_fallback": "censored",
            "censored": True,
        }
    return None


def sanitize_ai_answer(answer: object) -> str:
    """Лёгкая проверка ответа LLM перед возвратом и записью в Redis-кэш."""
    text = str(answer or "")
    if not text.strip():
        return text
    verdict = check_text(text)
    if verdict.action == ACTION_REJECT:
        return AI_BLOCKED_ANSWER
    if PROFANITY_CATEGORY in verdict.categories:
        return censor_mask(text)
    return text


def guard_bot_query(text: object) -> str | None:
    """Текст предупреждения для бота или `None`, если запрос допустим."""
    verdict = check_text(text)
    # W0-02a: jailbreak-инъекции блокируются ещё в боте (0 сетевых/LLM-вызовов).
    if verdict.action == ACTION_REJECT or detect_jailbreak(text):
        return BOT_REFUSAL_MESSAGE
    return None


__all__ = [
    "AI_BLOCKED_ANSWER",
    "AI_REFUSAL_ANSWER",
    "BOT_REFUSAL_MESSAGE",
    "guard_ai_query",
    "guard_bot_query",
    "sanitize_ai_answer",
]
