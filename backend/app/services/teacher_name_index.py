"""Кэшируемый индекс ФИО преподавателей (`teachers`) с TTL 5 мин для защиты от замазки ПДн."""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import is_pgbouncer_enabled
from .privacy import REDACTED
from mai_common.privacy_core.names_dict import _FIRST_NAMES, _PATRONYMIC_RE
from mai_common.privacy_core.patterns import _OCR_INIT_CHAR, _STUDENT_CONTEXT_RE
from mai_common.privacy_core.scientists import _is_non_surname_word, _norm_ru

logger = logging.getLogger(__name__)

DEFAULT_TEACHER_INDEX_TTL_SEC = 300.0
_NEGATIVE_CACHE_TTL_SEC = 30.0

_WORD_RE = re.compile(r"^[А-ЯЁA-Z][а-яёa-z\-]{1,30}$")
_INIT_RE = re.compile(rf"^{_OCR_INIT_CHAR}\.(?:{_OCR_INIT_CHAR}\.?)?$")
_SINGLE_CHAR_RE = re.compile(rf"^{_OCR_INIT_CHAR}$")
_ACADEMIC_PREFIX_RE = re.compile(
    r"^(?:(?:ст\.?\s*преп\.?|старший\s+преподаватель|преподавател(?:ь|я|ю|ем|е)|преп\.?"
    r"|профессор|проф\.?|доцент|доц\.?|ассистент|асс\.?"
    r"|зав\.?\s*каф\.?|заведующий\s+кафедрой|научн?\.?\s*рук\.?"
    r"|к\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|д\.[а-яё\-]+\.(?:[а-яё\-]+\.)?н\.|Ph\.?D\.?)\s*[,;:]?\s*)+",
    re.IGNORECASE,
)

_LOCK = threading.RLock()
_CACHED_INDEX: TeacherNameIndex | None = None
_CACHED_EXPIRES_AT: float = 0.0
_SYNC_ENGINE: Engine | None = None


@dataclass(frozen=True)
class TeacherEntry:
    """Нормализованная запись преподавателя из справочника `teachers`."""

    surname: str
    first_name: str
    patronymic: str | None
    first_initial: str
    patronymic_initial: str | None


def _surname_lookup_forms(surname_norm: str) -> tuple[str, ...]:
    """Базовые и косвенные падежные ключи фамилии (`волков` → `волков`, `волкова`, ...)."""
    s = _norm_ru(surname_norm)
    if not s:
        return ()
    forms: set[str] = {s}
    if s.endswith(("ский", "цкий", "окий", "гий", "кий", "хой", "ой")):
        if len(s) > 3 and s.endswith(("ий", "ой")):
            stem = s[:-2]
            forms.update({stem + end for end in ("ий", "ой", "ого", "ому", "им", "ым", "ом", "ая", "ой", "ую")})
    elif s.endswith(("ая", "яя")):
        stem = s[:-2]
        forms.update({stem + end for end in ("ая", "ой", "ую", "ей")})
    elif s.endswith(("ов", "ев", "ин", "ын")):
        forms.update({s + end for end in ("", "а", "у", "ым", "ом", "е", "ой")})
    elif s.endswith(("ова", "ева", "ина", "ына")):
        stem = s[:-1]
        forms.update({stem + end for end in ("", "а", "ы", "е", "у", "ой")})
    elif s.endswith("ь"):
        stem = s[:-1]
        forms.update({stem + end for end in ("ь", "я", "ю", "ем", "е")})
    elif s.endswith("й"):
        stem = s[:-1]
        forms.update({stem + end for end in ("й", "я", "ю", "ем", "е")})
    elif s.endswith(("а", "я")):
        stem = s[:-1]
        forms.update({stem + end for end in ("а", "я", "ы", "и", "е", "у", "ю", "ой", "ей")})
    else:
        forms.update({s + end for end in ("", "а", "у", "ом", "ем", "е")})
    return tuple(forms)


def _parse_teacher_row(full_name: str, db_surname: str | None = None) -> TeacherEntry | None:
    raw = _ACADEMIC_PREFIX_RE.sub("", str(full_name or "").strip()).strip().rstrip(".")
    if not raw or len(raw) > 100:
        return None
    tokens = [tok.strip(".,;:") for tok in re.split(r"[\s,]+", raw) if tok.strip(".,;:")]
    if len(tokens) < 2:
        return None

    initials: list[str] = []
    words: list[str] = []
    for tok in raw.split():
        cleaned = tok.strip(".,;:")
        if not cleaned:
            continue
        if _INIT_RE.match(tok.strip(",;")) or _SINGLE_CHAR_RE.match(cleaned):
            initials.extend(ch for ch in cleaned if ch.isalpha())
            continue
        if _WORD_RE.match(cleaned):
            words.append(cleaned)
            continue
        return None

    if not words:
        return None

    surname_raw = words[0]
    if db_surname:
        db_s = _norm_ru(db_surname.strip())
        for w in words:
            if _norm_ru(w) == db_s:
                surname_raw = w
                break
    elif len(words) == 3 and not initials:
        w0_norm = _norm_ru(words[0])
        w1_norm = _norm_ru(words[1])
        if w0_norm in _FIRST_NAMES and _PATRONYMIC_RE.search(w1_norm):
            surname_raw = words[2]
    surname_norm = _norm_ru(surname_raw)
    if len(surname_norm) < 2 or _is_non_surname_word(surname_raw):
        return None

    if initials:
        first_name = _norm_ru(initials[0])
        patronymic = _norm_ru(initials[1]) if len(initials) > 1 else None
    else:
        other_words = [w for w in words if _norm_ru(w) != surname_norm]
        if not other_words:
            return None
        first_name = _norm_ru(other_words[0])
        patronymic = _norm_ru(other_words[1]) if len(other_words) > 1 else None

    if not first_name:
        return None
    return TeacherEntry(
        surname=surname_norm,
        first_name=first_name,
        patronymic=patronymic,
        first_initial=first_name[0],
        patronymic_initial=(patronymic[0] if patronymic else None),
    )


def _part_matches(cand: str | None, entry_part: str | None) -> bool:
    if not cand or not entry_part:
        return True
    if len(cand) == 1 or len(entry_part) == 1:
        return cand[0] == entry_part[0]
    return cand == entry_part


def _entry_matches(entry: TeacherEntry, first: str, patronymic: str | None) -> bool:
    if not _part_matches(first, entry.first_name):
        return False
    if patronymic and entry.patronymic:
        return _part_matches(patronymic, entry.patronymic)
    return True


class TeacherNameIndex:
    """Иммутабельный снимок ФИО преподавателей для O(1)-проверки в санитайзерах."""

    def __init__(self, entries_by_key: dict[str, tuple[TeacherEntry, ...]] | None = None) -> None:
        self._by_key: dict[str, tuple[TeacherEntry, ...]] = entries_by_key or {}

    @property
    def size(self) -> int:
        return len(self._by_key)

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, str | None]]) -> TeacherNameIndex:
        buckets: dict[str, list[TeacherEntry]] = {}
        seen: set[tuple[str, str, str | None]] = set()
        for full_name, surname in rows:
            entry = _parse_teacher_row(full_name, surname)
            if entry is None:
                continue
            dedup = (entry.surname, entry.first_name, entry.patronymic)
            if dedup in seen:
                continue
            seen.add(dedup)
            for key in _surname_lookup_forms(entry.surname):
                buckets.setdefault(key, []).append(entry)
        frozen = {k: tuple(v) for k, v in buckets.items()}
        return cls(frozen)

    @classmethod
    def from_names(cls, names: Iterable[str]) -> TeacherNameIndex:
        return cls.from_rows((name, None) for name in names)

    def is_protected_teacher(self, chunk: str, *, has_student_label: bool = False) -> bool:
        """True, если фрагмент — ФИО преподавателя из БД с совпадающим именем/инициалом.

        Одиночная фамилия без имени/инициалов и строки с явной студенческой меткой
        (`Студент:`, `Выполнил:`, `Разраб.`, `гр.`) НЕ защищаются.
        """
        raw = _ACADEMIC_PREFIX_RE.sub("", str(chunk or "").strip()).strip(".,;:()[]«»\"'")
        if not raw or len(raw) > 100 or REDACTED in raw:
            return False
        if has_student_label or _STUDENT_CONTEXT_RE.search(raw):
            return False

        initials: list[str] = []
        words: list[str] = []
        for tok in raw.split():
            cleaned = tok.strip(".,;:")
            if not cleaned:
                continue
            if _INIT_RE.match(tok.strip(",;")) or _SINGLE_CHAR_RE.match(cleaned):
                initials.extend(ch for ch in cleaned if ch.isalpha())
                continue
            if _WORD_RE.match(cleaned):
                words.append(cleaned)
                continue
            return False

        if not words:
            return False
        # Одиночная фамилия без имени/инициалов (напр. `Волков`) НЕ защищается.
        if len(words) == 1 and not initials:
            return False

        if initials:
            if len(words) != 1:
                return False
            s_key = _norm_ru(words[0])
            entries = self._by_key.get(s_key)
            if not entries:
                return False
            f_init = _norm_ru(initials[0])
            p_init = _norm_ru(initials[1]) if len(initials) > 1 else None
            return any(_entry_matches(e, f_init, p_init) for e in entries)

        # 2 слова (`Волков Сергей` или `Сергей Волков`) или 3 слова (`Волков Сергей Николаевич` / `Сергей Николаевич Волков`)
        if len(words) == 2:
            w0, w1 = _norm_ru(words[0]), _norm_ru(words[1])
            for s_key, first_tok in ((w0, w1), (w1, w0)):
                for entry in self._by_key.get(s_key, ()):
                    if _entry_matches(entry, first_tok, None):
                        return True
            return False

        if len(words) == 3:
            w0, w1, w2 = _norm_ru(words[0]), _norm_ru(words[1]), _norm_ru(words[2])
            # Фамилия Имя Отчество
            for entry in self._by_key.get(w0, ()):
                if _entry_matches(entry, w1, w2):
                    return True
            # Имя Отчество Фамилия
            for entry in self._by_key.get(w2, ()):
                if _entry_matches(entry, w0, w1):
                    return True
            return False

        return False


def _get_sync_engine() -> Engine:
    global _SYNC_ENGINE
    if _SYNC_ENGINE is None:
        sync_url = settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        connect_args: dict[str, object] = {"connect_timeout": 1}
        if not is_pgbouncer_enabled(sync_url):
            connect_args["options"] = "-c statement_timeout=5000"
        _SYNC_ENGINE = create_engine(
            sync_url,
            pool_pre_ping=True,
            pool_size=1,
            max_overflow=1,
            pool_recycle=1800,
            connect_args=connect_args,
        )
    return _SYNC_ENGINE


def _in_running_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def set_cached_teacher_name_index(index: TeacherNameIndex, *, ttl_sec: float = DEFAULT_TEACHER_INDEX_TTL_SEC) -> None:
    """Явно устанавливает кэш снимка (используется тестами и async-загрузчиком)."""
    global _CACHED_INDEX, _CACHED_EXPIRES_AT
    with _LOCK:
        _CACHED_INDEX = index
        _CACHED_EXPIRES_AT = time.monotonic() + max(1.0, float(ttl_sec))


def invalidate_teacher_name_index_cache() -> None:
    """Сбрасывает TTL-кэш `TeacherNameIndex`."""
    global _CACHED_INDEX, _CACHED_EXPIRES_AT
    with _LOCK:
        _CACHED_INDEX = None
        _CACHED_EXPIRES_AT = 0.0


def get_teacher_name_index(
    *,
    engine: Engine | None = None,
    force_refresh: bool = False,
    ttl_sec: float = DEFAULT_TEACHER_INDEX_TTL_SEC,
) -> TeacherNameIndex:
    """Возвращает закэшированный `TeacherNameIndex` (TTL 5 мин).

    Коротко читает таблицу `teachers` синхронным соединением вне долгих транзакций;
    из активного asyncio event loop не блокирует поток при холодном кэше.
    """
    global _CACHED_INDEX, _CACHED_EXPIRES_AT
    now = time.monotonic()
    with _LOCK:
        if not force_refresh and _CACHED_INDEX is not None and now < _CACHED_EXPIRES_AT:
            return _CACHED_INDEX
        stale = _CACHED_INDEX

    if _in_running_event_loop() and engine is None:
        return stale if stale is not None else TeacherNameIndex()

    try:
        eng = engine if engine is not None else _get_sync_engine()
        with eng.connect() as conn:
            rows = conn.execute(text("SELECT full_name, surname FROM teachers")).all()
        idx = TeacherNameIndex.from_rows((str(r[0] or ""), r[1]) for r in rows)
        set_cached_teacher_name_index(idx, ttl_sec=ttl_sec)
        return idx
    except Exception as exc:  # noqa: BLE001
        logger.debug("teacher_name_index: не удалось загрузить teachers (%s)", exc)
        fallback = stale if stale is not None else TeacherNameIndex()
        set_cached_teacher_name_index(fallback, ttl_sec=_NEGATIVE_CACHE_TTL_SEC)
        return fallback


async def load_teacher_name_index_async(
    db: AsyncSession,
    *,
    ttl_sec: float = DEFAULT_TEACHER_INDEX_TTL_SEC,
) -> TeacherNameIndex:
    """Короткая async-загрузка `TeacherNameIndex` без удержания сессии во время IO."""
    rows = (await db.execute(text("SELECT full_name, surname FROM teachers"))).all()
    idx = TeacherNameIndex.from_rows((str(r[0] or ""), r[1]) for r in rows)
    set_cached_teacher_name_index(idx, ttl_sec=ttl_sec)
    return idx


__all__ = [
    "DEFAULT_TEACHER_INDEX_TTL_SEC",
    "TeacherEntry",
    "TeacherNameIndex",
    "get_teacher_name_index",
    "invalidate_teacher_name_index_cache",
    "load_teacher_name_index_async",
    "set_cached_teacher_name_index",
]
