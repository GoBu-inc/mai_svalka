"""Фильтры и поисковые запросы для глобального поиска TG-каналов МАИ."""
from __future__ import annotations

import re
from typing import Iterable

#: Пул поисковых запросов (ротация: за суточный тик уходит 4–6 штук).
TG_DISCOVERY_QUERIES: tuple[str, ...] = (
    "МАИ конспекты",
    "МАИ лабы",
    "лабы МАИ",
    "чертежи МАИ",
    "инжграф",
    "физика МАИ",
    "термех",
    "сопромат",
    "МАИ экзамены",
    "МАИ учебные",
    "МАИ лекции",
    "МАИ билеты",
    "М3О МАИ",
    "М8О МАИ",
    "М4О МАИ",
    "М6О МАИ",
    "институт МАИ материалы",
    "И1 МАИ",
    "И2 МАИ",
    "И3 МАИ",
    "И4 МАИ",
    "И5 МАИ",
    "И6 МАИ",
    "И7 МАИ",
    "И8 МАИ",
    "И9 МАИ",
    "И10 МАИ",
    "И11 МАИ",
    "И12 МАИ",
    "И14 МАИ",
)

#: Жёсткий чёрный список тематик (подстроки в нижнем регистре).
_TG_BLACKLIST_PHRASES: tuple[str, ...] = (
    "знакомств",
    "подслушано",
    "курсовые на заказ",
    "помощь студентам за деньги",
    "дипломы на заказ",
    "18+",
    "маинчик",
)
#: Короткие/подвижные слова — как префикс.
_TG_BLACKLIST_PREFIXES: tuple[str, ...] = (
    "анонк",
    "мем",
    "спорт",
    "молодежк",
    "профком",
    "новост",
    "барахолк",
    "ваканс",
    "крипт",
    "ставк",
    "казино",
)
_TG_BLACKLIST_WORD_RE = re.compile(
    r"(?<![а-яa-z])(ваканси[яи]|подработк\w*|знакомств\w*)(?![а-яa-z])",
    re.IGNORECASE,
)
#: Учебный контекст: «работа» рядом с этими словами — не «работа/вакансии».
_EDU_WORK_CONTEXT_RE = re.compile(
    r"лабораторн|курсов|контрольн|практическ|самостоятельн|научн|расчетн|расчётн|"
    r"домашн|дипломн|выпускн|семестров",
    re.IGNORECASE,
)

#: Маркеры принадлежности к МАИ (сильные).
_MAI_STRONG_RE = re.compile(
    r"(?<![a-zа-яё])маи(?![a-zа-яё])|(?<![a-z])mai(?![a-z])|"
    r"(?<![a-z0-9])[мm](?:1[0-24]|[1-9])\s*[оo0](?![a-z0-9])|"
    r"московск\w*\s+авиационн|moscow\s*aviation\s*institute",
    re.IGNORECASE,
)
#: Учебные маркеры (лекции, лабы, билеты, экзамены, конспекты, семинары, методички).
_TG_EDU_RE = re.compile(
    r"лекц|лаборатор|\bлаб[аы]?\b|билет|экзамен|конспект|семинар|методичк|"
    r"шпаргал|курсов|зач[её]т|контрольн|пособ|учебн|задани|решенн|"
    r"lecture|exam|notes|seminar",
    re.IGNORECASE,
)


class TgChannelFilter:
    """Строгий фильтр публичных Telegram-каналов для учебной разведки МАИ."""

    @staticmethod
    def blacklist_hit(text: str) -> str:
        """Первое «мусорное» слово в тексте (пустая строка — чисто)."""
        lowered = str(text or "").lower().replace("ё", "е")
        if not lowered.strip():
            return ""
        for phrase in _TG_BLACKLIST_PHRASES:
            if phrase in lowered:
                return phrase
        for prefix in _TG_BLACKLIST_PREFIXES:
            if prefix in lowered:
                return prefix
        for match in _TG_BLACKLIST_WORD_RE.finditer(lowered):
            word = match.group(0)
            if word.startswith("работ"):
                window = lowered[max(0, match.start() - 24) : match.end() + 12]
                if _EDU_WORK_CONTEXT_RE.search(window):
                    continue
            return word
        return ""

    @staticmethod
    def has_mai_marker(text: str) -> bool:
        return bool(_MAI_STRONG_RE.search(str(text or "")))

    @staticmethod
    def has_edu_marker(text: str) -> bool:
        return bool(_TG_EDU_RE.search(str(text or "")))

    @classmethod
    def check(
        cls,
        *,
        title: str,
        username: str,
        about: str = "",
        post_texts: Iterable[str] | None = None,
        document_names: Iterable[str] | None = None,
    ) -> tuple[bool, str]:
        """Строгий фильтр TG-канала: `(ok, reason)`."""
        handle = str(username or "").strip().lstrip("@").lower()
        if not handle:
            return False, "no_username"
        if handle.endswith("bot") or handle in {"bot", "channel"}:
            return False, "bot_or_service"
        texts = [str(item or "") for item in (post_texts or ()) if str(item or "").strip()]
        docs = [str(item or "") for item in (document_names or ()) if str(item or "").strip()]
        haystack = " ".join([str(title or ""), str(about or ""), *texts, *docs]).strip()
        if not haystack:
            return False, "empty"
        noise = cls.blacklist_hit(" ".join([str(title or ""), str(about or ""), *texts[:3]]))
        if noise:
            return False, f"blacklist:{noise}"
        from ..tg.signals import edu_marker_hits, is_edu_document

        files = sum(1 for name in docs if is_edu_document(name))
        edu_markers = edu_marker_hits(haystack)
        has_files = bool(docs) and files >= 1
        if not cls.has_mai_marker(haystack):
            return False, "no_mai_markers"
        if not (has_files or edu_markers >= 2 or cls.has_edu_marker(haystack)):
            return False, "no_edu_markers"
        return True, "ok"


def blacklist_hit(text: str) -> str:
    return TgChannelFilter.blacklist_hit(text)


def has_mai_marker(text: str) -> bool:
    return TgChannelFilter.has_mai_marker(text)


def has_edu_marker(text: str) -> bool:
    return TgChannelFilter.has_edu_marker(text)


def strict_tg_channel_filter(
    *,
    title: str,
    username: str,
    about: str = "",
    post_texts: Iterable[str] | None = None,
    document_names: Iterable[str] | None = None,
) -> tuple[bool, str]:
    return TgChannelFilter.check(
        title=title,
        username=username,
        about=about,
        post_texts=post_texts,
        document_names=document_names,
    )
