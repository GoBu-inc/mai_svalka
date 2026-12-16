"""Пакет F1: автоматическая модерация форума (без вечного `pending`).

Политика вместо ручного клика админа:

* мат / 18+ / казино / наркотики / угрозы / фишинг → **422** до записи в БД
  (4 контура цензуры, `censorship.check_parts`);
* безопасные учебные/справочные домены (`censorship.SAFE_LINK_DOMAINS`:
  `mai.ru`, `github.com`, `disk.yandex.ru`, `wikipedia.org`, `habr.com` …) —
  пост публикуется сразу (`approved`);
* сокращатели ссылок (`bit.ly`, `tinyurl.com`, `clck.ru` …), реферальные
  ссылки и инвайты — **422** с понятным сообщением пользователю;
* прочие неизвестные внешние ссылки — быстрая автоматическая проверка:
  цензура + эвристики спама/рекламы + при наличии текстового бюджета
  короткий AI-чек «учебное обсуждение или спам/реклама?»; безопасное — сразу
  `approved`, спам — сразу **422**.

Модуль синхронный (вызывается из async-ручки через `asyncio.to_thread`).
"""
from __future__ import annotations

import json
import re
from typing import Any

from . import censorship as censor

SHORTENER_MESSAGE = (
    "Ссылки через сокращатели (bit.ly, tinyurl, clck.ru и т.п.) на форуме запрещены — "
    "укажите полный адрес."
)
SPAM_MESSAGE = (
    "Текст отклонён: реклама, реферальные ссылки, инвайты или спам на форуме "
    "не публикуются."
)

_SPAM_HINTS = (
    "купить", "заработ", "подработ", "казино", "ставк", "промокод", "скидк",
    "подпис", "розыгрыш", "крипт", "инвестиц", "займ", "кредит", "знакомств",
    "порно", "18+", "букмекер", "мелбет", "1xbet", "взлом", "чит", "бесплатн",
)

_AI_SYSTEM = (
    "Ты — модератор студенческого форума МАИ. Определи, это учебное обсуждение "
    "или спам/реклама? Ответь строго JSON: {\"verdict\": \"ok\"|\"spam\", "
    "\"reason\": \"кратко до 100 символов\"}."
)


class ForumRejected(Exception):
    """Автоматический отказ форума (HTTP 422), в БД ничего не пишется."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def spam_heuristics(text: str) -> str:
    """Дешёвые эвристики спама/рекламы (без сети и LLM)."""
    body = str(text or "").lower()
    if not body.strip():
        return ""
    hits = [word for word in _SPAM_HINTS if word in body]
    if hits:
        return f"spam_hints:{','.join(hits[:3])}"
    urls = re.findall(r"(?:https?://|www\.)\S+", body)
    if len(urls) >= 3 and len(body) < 180:
        return "link_spam_ratio"
    return ""


def _parse_ai_verdict(raw: Any) -> str | None:
    payload: Any = None
    if isinstance(raw, dict):
        payload = raw
    else:
        try:
            payload = json.loads(str(raw or ""))
        except ValueError:
            match = re.search(r"\{.*\}", str(raw or ""), re.S)
            if match:
                try:
                    payload = json.loads(match.group(0))
                except ValueError:
                    payload = None
    if not isinstance(payload, dict):
        return None
    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict in {"ok", "spam"}:
        return verdict
    return None


def ai_link_check(text: str) -> str | None:
    """Короткий AI-чек ссылок: `"ok"` | `"spam"` | `None` (бюджет/сбой)."""
    try:
        from ..llm_client import LLMUnavailable, chat_sync
    except Exception:  # noqa: BLE001
        return None
    try:
        raw = chat_sync(
            [
                {"role": "system", "content": _AI_SYSTEM},
                {"role": "user", "content": str(text or "")[:1200]},
            ],
            temperature=0.0,
            json_mode=True,
            providers=["deepseek"],
        )
    except LLMUnavailable:
        return None
    except Exception:  # noqa: BLE001
        return None
    return _parse_ai_verdict(raw)


def forum_decide(*parts: str, use_ai: bool = True) -> tuple[str, str]:
    """Авто-вердикт форума: `("approved", "")` либо `ForumRejected` (422).

    Никогда не возвращает `pending`: пост либо публикуется сразу, либо
    отклоняется с понятным сообщением (в БД не попадает).
    """
    text = "\n".join(str(part or "") for part in parts if part)
    verdict = censor.check_parts(*parts)
    if verdict.action == censor.ACTION_REJECT:
        raise ForumRejected(censor.REJECT_MESSAGE, "censorship_reject")
    # Политика ссылок работает и для «чистого» текста: спам-хинты рядом с
    # внешней ссылкой («купить … https://shop…») — это реклама, а не обсуждение.
    links = censor.classify_links(text)
    if links["hard"]:
        raise ForumRejected(censor.REJECT_MESSAGE, f"hard_link:{','.join(links['hard'])}")
    has_external = bool(links["safe"] or links["unknown"])
    if verdict.action == censor.ACTION_ALLOW:
        if has_external:
            spam = spam_heuristics(text)
            if spam:
                raise ForumRejected(SPAM_MESSAGE, spam)
        return "approved", ""
    # `pending` от цензуры = только подозрительные ссылки → политика ссылок.
    if links["shorteners"]:
        raise ForumRejected(SHORTENER_MESSAGE, f"shortener:{','.join(links['shorteners'])}")
    if links["referral"]:
        raise ForumRejected(SPAM_MESSAGE, f"referral:{','.join(links['referral'])}")
    if not links["unknown"]:
        return "approved", ""
    spam = spam_heuristics(text)
    if spam:
        raise ForumRejected(SPAM_MESSAGE, spam)
    if use_ai:
        verdict_ai = ai_link_check(text)
        if verdict_ai == "spam":
            raise ForumRejected(SPAM_MESSAGE, "ai_spam")
    return "approved", ""


__all__ = [
    "ForumRejected",
    "SHORTENER_MESSAGE",
    "SPAM_MESSAGE",
    "ai_link_check",
    "forum_decide",
    "spam_heuristics",
]
