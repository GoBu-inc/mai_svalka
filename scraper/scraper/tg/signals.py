"""Текстовые признаки учебного материала для Telegram-движка (Фаза 9A).

Один модуль для двух задач, чтобы правила не разъезжались:

* `tg/discover.py` — оценка канала по последним 40 постам (доля учебного текста);
* `tg/harvester.py` — приём длинных текстовых конспектов/билетов без файла.

Только регулярные выражения: без Telethon, БД и сети (офлайн-тесты).
"""
from __future__ import annotations

import re

from .filters import file_ext

#: Форматы учебных документов (как в Фазе 8: методички, конспекты, ноутбуки).
EDU_EXTENSIONS: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)

#: Учебные маркеры: билеты, формулы, вопросы к экзамену, разбор задач.
_EDU_MARKERS: tuple[str, ...] = (
    "билет", "экзамен", "зачет", "зачёт", "коллоквиум", "вопрос",
    "формул", "теорем", "доказательств", "задач", "разбор", "пример решени",
    "конспект", "лекц", "семинар", "лаборатор", "методич", "пособ",
    "курсов", "контрольн", "ргр", "расчетн", "расчётн", "типовой расчет",
    "дифференц", "интеграл", "производн", "матриц", "определител",
    "вероятност", "статистик", "алгоритм", "программ", "граф", "сложност",
    "физик", "механик", "сопромат", "термех", "хими", "электротехн",
    "начертательн", "чертеж", "чертёж", "детали машин", "материаловед",
    "exam", "lecture", "notes", "homework", "assignment", "solution",
    "formula", "theorem", "proof", "midterm", "final", "tutorial",
)

#: Реклама и «канал-агрегатор»: не учебный материал даже при длинном тексте.
_AD_MARKERS: tuple[str, ...] = (
    "подпишись", "подписка на канал", "реклама", "промокод", "скидк",
    "прайс", "заказать", "купить", "розыгрыш", "конкурс", "битва каналов",
    "спонсор", "erid", "партнёрск", "партнерск", "переходи по ссылке",
)

_EDU_RE = re.compile("|".join(re.escape(item) for item in _EDU_MARKERS), re.IGNORECASE)
_AD_RE = re.compile("|".join(re.escape(item) for item in _AD_MARKERS), re.IGNORECASE)


def normalize_text(text: str | None) -> str:
    """Нижний регистр и ё→е: маркеры ищутся без «ё»-разнобоя."""
    return str(text or "").lower().replace("ё", "е")


def edu_marker_hits(text: str | None) -> int:
    """Сколько РАЗНЫХ учебных маркеров встретилось (не количество вхождений)."""
    haystack = normalize_text(text)
    if not haystack:
        return 0
    return len({match.group(0) for match in _EDU_RE.finditer(haystack)})


def is_advertisement(text: str | None) -> bool:
    """Явная реклама/розыгрыш/прайс — в библиотеку не идёт."""
    return bool(_AD_RE.search(normalize_text(text)))


def looks_like_edu_text(
    text: str | None,
    *,
    min_markers: int = 2,
    min_chars: int = 120,
) -> bool:
    """Похож ли текст на учебный: длина + несколько разных маркеров, без рекламы."""
    body = str(text or "")
    if len(body) < max(1, int(min_chars)):
        return False
    if is_advertisement(body):
        return False
    return edu_marker_hits(body) >= max(1, int(min_markers))


def is_edu_document(name: str | None) -> bool:
    """Документ разрешённого формата (по расширению)."""
    return file_ext(name or "") in EDU_EXTENSIONS


__all__ = [
    "EDU_EXTENSIONS",
    "edu_marker_hits",
    "is_advertisement",
    "is_edu_document",
    "looks_like_edu_text",
    "normalize_text",
]
