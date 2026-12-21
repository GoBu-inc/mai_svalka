"""Поиск преподавателей по фамилии и прозвищу в вопросе пользователя.

Ключевая идея: O(1)-поиск по in-memory индексу `_SURNAME_INDEX`, в который
заранее положены и падежные основы фамилий, и все падежные формы студенческих
прозвищ (`teachers.aliases`, например «чеча» → чеча/чечи/чече/чечу/чечей/чечой).
Никаких `LIKE '%...%'` и Seq Scan на каждый запрос /search/ai.

Многословные прозвища («светлый джедай») в `_SURNAME_INDEX` не попадают:
`normalize_token()` вырезает пробел, и ключом становилось бы «светлыйджедай»,
которого в вопросе никогда нет (реальный баг Фазы 4.1: на вопрос
«Кто такой светлый джедай?» Афонин А.А. не находился). Для них есть отдельный
список `_ALIAS_PHRASES`: ключи слов + преподаватель, а в вопросе сравниваются
окна из 2–3 слов позиционно.

Важно: `nickname_forms()` вызывается ТОЛЬКО при сборке индекса. На этапе
`detect_teachers()` для слов вопроса считается лишь `{tok} ∪ surname_stems(tok)`,
поэтому произвольные слова не порождают ложных срабатываний.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .query_expansion import SHORT_ACADEMIC_TERMS

# Окончания русских фамилий/прилагательных: даём 2 уровня снятия.
SURNAME_SUFFIXES = (
    "овыми", "евыми", "иными", "овым", "евым", "иным", "овой", "евой", "иной",
    "ого", "ому", "ыми", "ими", "ову", "ова", "ове", "овы", "еву", "ева", "еве", "евы",
    "ину", "ина", "ине", "ины", "ыну", "ына", "скому", "ского", "ским", "ском",
    "ской", "ская", "ских", "ский", "ым", "им", "ом", "ем", "ой", "ая", "ый", "ий",
    "ые", "ых", "их", "ую", "юю", "ов", "ев", "ин", "ын", "у", "а", "я", "е", "ы", "и", "о",
)
MIN_STEM_LEN = 4
_TOKENS_RE = re.compile(r"[а-яёa-z\-]{3,}")

# Прозвища-пустышки: не индексируем, иначе «дед» ловил бы всех подряд.
NICKNAME_STOPWORDS = frozenset(
    {
        "препод", "преподаватель", "препода", "преподша", "учитель", "училка",
        "дед", "деды", "старик", "мужик", "мужики", "дядька", "женщина", "бабка",
        "бабушка", "тетя", "парень", "чел", "муж", "шеф", "товарищ", "гражданин",
    }
)
# Падежные окончания прозвищ (склонение как у существительного 1-го склонения).
_NICK_ADD_FOR_A = ("а", "и", "е", "у", "ы", "ей", "ой", "ою")
_NICK_ADD_FOR_YA = ("я", "и", "е", "ю", "ей", "ой", "ою")
_NICK_ADD_FOR_CONS = ("а", "у", "ом", "ем", "е", "ы", "и")
_MIN_NICKNAME_LEN = 3
_MAX_NICKNAME_LEN = 30
_MIN_GENERATED_BASE = 4  # короче — генерируем только точную форму


def normalize_token(value: str) -> str:
    value = value.lower().replace("ё", "е").strip()
    return re.sub(r"[^а-яa-z\-]", "", value)


def surname_stems(surname: str) -> set[str]:
    """Основы фамилии для падежного поиска: «чечиковым» → «чечиков» → «чечек»."""
    surname = normalize_token(surname)
    if len(surname) < 2:
        return set()
    stems: set[str] = {surname} if len(surname) >= 3 else set()
    frontier = [surname]
    for _ in range(2):
        nxt: list[str] = []
        for word in frontier:
            for suffix in SURNAME_SUFFIXES:
                if word.endswith(suffix) and len(word) > len(suffix):
                    base = word[: -len(suffix)]
                    if len(base) >= MIN_STEM_LEN and base not in stems:
                        stems.add(base)
                        nxt.append(base)
        frontier = nxt
    return stems


def nickname_forms(nickname: str) -> set[str]:
    """Падежные формы студенческого прозвища для индекса (НЕ для слов вопроса).

    «чеча» → {чеча, чечи, чече, чечу, чечы, чечей, чечой, чечою}.
    Короткие основы (< 4 символов) не размножаем: только точная форма,
    стоп-слова («дед», «препод»…) не индексируем вообще.
    """
    base = normalize_token(nickname)
    if not (_MIN_NICKNAME_LEN <= len(base) <= _MAX_NICKNAME_LEN):
        return set()
    if base in NICKNAME_STOPWORDS:
        return set()
    if len(base) < _MIN_GENERATED_BASE:
        return {base}
    if base.endswith("а"):
        return {base[: -1] + ending for ending in _NICK_ADD_FOR_A} | {base}
    if base.endswith("я"):
        return {base[: -1] + ending for ending in _NICK_ADD_FOR_YA} | {base}
    if base.endswith("й"):
        # «джедай» → джедая/джедаю/джедаем/джедае/джедаи (а не «джедайя»).
        stem = base[:-1]
        return {base} | {stem + ending for ending in ("я", "ю", "ем", "е", "и")}
    if base[-1] in "оеыиуюэ":
        # несклоняемые прозвища («шевченко», «гули»)
        return {base}
    return {base + ending for ending in _NICK_ADD_FOR_CONS} | {base}


def normalize_aliases(values, *, limit: int = 10) -> list[str]:
    """Нормализует алиасы из API/LLM: lower, ё→е, пунктуация, стоп-слова, dedupe.

    Одна и та же политика, что в `scraper/scraper/ai/schemas.py` (там своя копия —
    scraper не может импортировать backend по правилу изоляции от ML).
    """
    if values is None:
        return []
    if isinstance(values, str):
        raw = re.split(r"[,;\n]+", values)
    elif isinstance(values, (list, tuple, set)):
        raw = [str(item) for item in values]
    else:
        raw = [str(values)]

    result: list[str] = []
    for item in raw:
        text_value = str(item).strip().lower().replace("ё", "е")
        text_value = re.sub(r"[^а-яa-z\- ]", "", text_value)
        text_value = re.sub(r"\s+", " ", text_value).strip(" -")
        if not (_MIN_NICKNAME_LEN <= len(text_value) <= _MAX_NICKNAME_LEN):
            continue
        if text_value in NICKNAME_STOPWORDS or text_value.isdigit():
            continue
        if text_value not in result:
            result.append(text_value)
        if len(result) >= limit:
            break
    return result


@dataclass(slots=True)
class TeacherBrief:
    id: int
    full_name: str
    surname: str
    department_id: int | None
    reviews_count: int
    has_profile: bool
    aliases: list[str]


# --- Фразовые (многословные) прозвища ---------------------------------------
# «светлый джедай» нельзя положить в `_SURNAME_INDEX`: `normalize_token()`
# вырезает пробел, и ключом стало бы «светлыйджедай», которого в вопросе нет.
# Поэтому фразы храним отдельным списком (ключи слов → преподаватель) и
# сравниваем окна из 2–3 слов вопроса позиционно.
_MIN_PHRASE_WORD_LEN = 3
_MAX_PHRASE_WORDS = 3
_MAX_ALIAS_PHRASES = 300


def alias_words(alias: str) -> list[str]:
    """«Светлый джедай» → ['светлый', 'джедай'] (lower, ё→е, без пунктуации)."""
    parts = re.split(r"[\s\-–—]+", str(alias).lower().replace("ё", "е"))
    words = [normalize_token(part) for part in parts]
    return [word for word in words if word]


def phrase_word_keys(word: str) -> frozenset[str]:
    """Ключи одного слова фразы: само слово + падежные формы прозвища + основы фамилии.

    Вызывается ТОЛЬКО при сборке индекса (как и `nickname_forms()`), поэтому
    генерация форм не даёт ложных срабатываний на произвольных словах вопроса.
    """
    return frozenset({word} | nickname_forms(word) | surname_stems(word))


# Индекс: падежная основа фамилии / падежная форма прозвища → преподаватели.
_SURNAME_INDEX: dict[str, list[TeacherBrief]] = {}
# Фразовые прозвища: (ключи каждого слова, преподаватель).
_ALIAS_PHRASES: list[tuple[tuple[frozenset[str], ...], TeacherBrief]] = []
_INDEX_VERSION: str = ""
_INDEX_BUILT_AT: float = 0.0
_INDEX_TTL = 60.0
_INDEX_LOCK = asyncio.Lock()


async def dossier_version(db: AsyncSession) -> str:
    """Версия досье: используется и для индекса, и для ключа кэша /search/ai."""
    row = (
        await db.execute(
            text(
                "SELECT count(*) AS cnt, coalesce(max(updated_at), 'epoch'::timestamptz) AS ts "
                "FROM teachers"
            )
        )
    ).one()
    return f"{row.cnt}:{int(row.ts.timestamp())}"


async def _ensure_index(db: AsyncSession) -> None:
    """Пересобирает `_SURNAME_INDEX` / `_ALIAS_PHRASES` при смене версии досье (раз в TTL).

    Под `asyncio.Lock` (без параллельных пересборок) и с атомарной подменой
    ссылки: читатели всегда видят консистентный снапшот, `clear()` не нужен.
    """
    global _SURNAME_INDEX, _ALIAS_PHRASES, _INDEX_VERSION, _INDEX_BUILT_AT

    version = await dossier_version(db)
    if version == _INDEX_VERSION and (time.monotonic() - _INDEX_BUILT_AT) < _INDEX_TTL:
        return

    async with _INDEX_LOCK:
        # Повторная проверка: пока ждали лок, индекс мог собрать другой корутин.
        version = await dossier_version(db)
        if version == _INDEX_VERSION and (time.monotonic() - _INDEX_BUILT_AT) < _INDEX_TTL:
            return

        rows = (
            await db.execute(
                text(
                    "SELECT id, full_name, surname, department_id, reviews_count, "
                    "profile_updated_at, aliases FROM teachers"
                )
            )
        ).all()

        index: dict[str, list[TeacherBrief]] = {}
        phrases: list[tuple[tuple[frozenset[str], ...], TeacherBrief]] = []
        for row in rows:
            aliases = normalize_aliases(row.aliases)
            brief = TeacherBrief(
                id=row.id,
                full_name=row.full_name,
                surname=row.surname,
                department_id=row.department_id,
                reviews_count=row.reviews_count or 0,
                has_profile=row.profile_updated_at is not None,
                aliases=aliases,
            )
            keys = surname_stems(row.surname) or {normalize_token(row.surname)}
            for alias in aliases:
                words = alias_words(alias)
                # «светлый джедай» → отдельный список фраз, а не «склеенный» ключ.
                if len(words) >= 2:
                    if len(phrases) < _MAX_ALIAS_PHRASES and all(
                        len(word) >= _MIN_PHRASE_WORD_LEN for word in words
                    ):
                        phrases.append(
                            (tuple(phrase_word_keys(word) for word in words), brief)
                        )
                    continue
                # Прозвища индексируются со всеми падежными формами (только при сборке).
                keys |= nickname_forms(alias)
            for key in keys:
                index.setdefault(key, []).append(brief)

        _SURNAME_INDEX = index  # атомарная подмена ссылки
        _ALIAS_PHRASES = phrases
        _INDEX_VERSION = version
        _INDEX_BUILT_AT = time.monotonic()


async def detect_teachers(db: AsyncSession, question: str, limit: int = 2) -> list[TeacherBrief]:
    """Находит преподавателей, упомянутых в вопросе (нижний регистр + падежи).

    По слову вопроса берём только `{tok} ∪ surname_stems(tok)`: все падежи
    прозвищ уже лежат ключами индекса, поэтому генерировать формы «на лету»
    не нужно (и нельзя — это источник ложных срабатываний).

    Дополнительно проверяются окна из 2–3 слов для многословных прозвищ:
    «Кто такой светлый джедай?» → `светлый джедай`, «что спрашивает светлого
    джедая» → `светлого джедая` (падежи слов фразы).
    """
    await _ensure_index(db)

    hits: dict[int, TeacherBrief] = {}
    word_keys: list[tuple[str, frozenset[str]]] = []
    for token in _TOKENS_RE.findall(question.lower()):
        normalized = normalize_token(token)
        if not normalized:
            continue
        keys = frozenset({normalized} | surname_stems(normalized))
        word_keys.append((normalized, keys))
        for key in keys:
            for brief in _SURNAME_INDEX.get(key, ()):
                hits.setdefault(brief.id, brief)

    # Фразовые прозвища: позиционное сравнение окон вопроса.
    for phrase_keys, brief in _ALIAS_PHRASES:
        size = len(phrase_keys)
        if size > _MAX_PHRASE_WORDS or size > len(word_keys):
            continue
        for start in range(len(word_keys) - size + 1):
            window = word_keys[start : start + size]
            if all(
                keys & expected
                for (_, keys), expected in zip(window, phrase_keys)
            ):
                hits.setdefault(brief.id, brief)
                break

    if not hits:
        return []

    ranked = sorted(
        hits.values(),
        key=lambda b: (b.has_profile, b.reviews_count),
        reverse=True,
    )
    return ranked[:limit]



async def get_articles_for(db: AsyncSession, question: str, limit: int = 2) -> list[dict]:
    """Релевантные текстовые статьи (правила пересдач, гайды) через FTS."""
    tokens = re.findall(r"c\+\+|c#|\.net|[а-яёa-z0-9\-]+", question.lower().replace("ё", "е"))
    words = [w for w in tokens if len(w) > 3 or w in SHORT_ACADEMIC_TERMS]
    if not words:
        return []
    fts_query = " OR ".join(words)
    rows = (
        await db.execute(
            text(
                """
                SELECT id, title, url, left(content_md, 1500) AS snippet
                FROM knowledge_articles
                WHERE search_tsv @@ websearch_to_tsquery('russian', :q)
                ORDER BY ts_rank(search_tsv, websearch_to_tsquery('russian', :q)) DESC
                LIMIT :lim
                """
            ),
            {"q": fts_query, "lim": limit},
        )
    ).all()
    return [{"id": r.id, "title": r.title, "url": r.url, "snippet": r.snippet} for r in rows]


_DOSSIER_SELECT = """
    SELECT t.id, t.full_name, t.teaching_style, t.strictness_score,
           t.requirements_summary, t.exam_tips, t.ai_assistant_instructions,
           t.academic_degree, t.aliases, d.code AS department_code
    FROM teachers t
    LEFT JOIN departments d ON d.id = t.department_id
"""


def _row_to_dossier(row) -> dict:
    return {
        "id": row.id,
        "full_name": row.full_name,
        "department_code": row.department_code,
        "academic_degree": row.academic_degree,
        "aliases": list(row.aliases or []),
        "teaching_style": row.teaching_style,
        "strictness_score": float(row.strictness_score) if row.strictness_score else None,
        "requirements_summary": row.requirements_summary,
        "exam_tips": row.exam_tips,
        "ai_assistant_instructions": row.ai_assistant_instructions,
    }


async def load_dossiers(db: AsyncSession, briefs: list[TeacherBrief]) -> list[dict]:
    """Догружает полные досье только для найденных преподавателей (≤ limit строк)."""
    if not briefs:
        return []
    ids = [b.id for b in briefs]
    rows = (
        await db.execute(
            text(_DOSSIER_SELECT + " WHERE t.id = ANY(:ids)"),
            {"ids": ids},
        )
    ).all()

    by_id = {r.id: r for r in rows}
    result = []
    for brief in briefs:
        row = by_id.get(brief.id)
        if not row:
            continue
        result.append(_row_to_dossier(row))
    return result


async def load_dossier_by_pk(db: AsyncSession, teacher_id: int) -> dict | None:
    """Досье по PK — приоритетный путь, когда `teacher_id` передан явно."""
    row = (
        await db.execute(text(_DOSSIER_SELECT + " WHERE t.id = :tid"), {"tid": teacher_id})
    ).first()
    return _row_to_dossier(row) if row else None



def build_teacher_context(dossiers: list[dict]) -> str:
    """Формирует блок системного промпта. Только данные из БД, без пользовательского ввода."""
    if not dossiers:
        return ""
    blocks: list[str] = []
    for d in dossiers:
        lines = [f"ДОСЬЕ ПРЕПОДАВАТЕЛЯ: {d['full_name']}"]
        meta = []
        if d.get("department_code"):
            meta.append(f"кафедра {d['department_code']}")
        if d.get("academic_degree"):
            meta.append(d["academic_degree"])
        if d.get("teaching_style"):
            style = d["teaching_style"]
            if d.get("strictness_score"):
                style += f" (строгость {d['strictness_score']:.1f}/5)"
            meta.append(f"стиль: {style}")
        if meta:
            lines.append(", ".join(meta))
        if d.get("aliases"):
            lines.append("Студенты называют: " + ", ".join(str(a) for a in d["aliases"][:5]))
        if d.get("requirements_summary"):
            lines.append(f"Требования: {d['requirements_summary']}")
        if d.get("exam_tips"):
            lines.append(f"Как сдавать: {d['exam_tips']}")
        if d.get("ai_assistant_instructions"):
            lines.append(f"Инструкции ассистенту:\n{d['ai_assistant_instructions']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)[:2400]

