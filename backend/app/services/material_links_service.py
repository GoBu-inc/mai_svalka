"""Привязка материалов к дереву знаний и кэш справочников (вынесено из `materials_service.py`)."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from .subject_alias_cache import (
    get_alias_map,
    invalidate_subject_alias_cache,
    resolve_subject_redirect,
)
from .subject_normalizer import normalize_alias_key
from .subject_resolution import SubjectResolutionService
from .teacher_context import nickname_forms, surname_stems


@dataclass(slots=True)
class ResolvedLinks:
    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None
    institute: str = ""
    discipline: str = ""
    teacher: str = ""

@dataclass(slots=True)
class _DirectoryCache:
    institutes_by_number: dict[int, int]
    institutes_by_name: dict[str, int | None]
    institute_names: dict[int, str]
    subjects_by_key: dict[str, int | None]
    subject_names: dict[int, str]
    teachers_by_key: dict[str, int | None]
    teacher_names: dict[int, str]

_CACHE: _DirectoryCache | None = None
_CACHE_LOCK = asyncio.Lock()
_CACHE_BUILT_AT = 0.0
_CACHE_TTL = 60.0
_PK_TABLES = frozenset({"institutes", "subjects", "teachers"})
_INSTITUTE_NUMBER_RE = re.compile(r"(\d{1,2})")
_AUTHOR_SPLIT_RE = re.compile(r"[,;/]+|\s+(?:и|and)\s+", re.IGNORECASE)

def parse_institute_number(value: str | None) -> int | None:
    match = _INSTITUTE_NUMBER_RE.search(str(value or ""))
    number = int(match.group(1)) if match else 0
    return number if 1 <= number <= 14 else None

def normalize_lookup_key(value: str | None) -> str:
    text_value = re.sub(r"[^а-яa-z0-9\- ]", " ", str(value or "").strip().lower().replace("ё", "е"))
    return re.sub(r"\s+", " ", text_value).strip()

def split_authors(value: str | None) -> list[str]:
    raw = str(value or "").strip()
    return [p for p in (part.strip(" .;:") for part in _AUTHOR_SPLIT_RE.split(raw)) if p] if raw else []

def _register(mapping: dict[str, int | None], key: str, value: int) -> None:
    if key:
        mapping[key] = value if key not in mapping else (value if mapping[key] == value else None)


async def _load_directory_cache(db: AsyncSession) -> _DirectoryCache:
    institutes = (await db.execute(text("SELECT id, number, name, short_name FROM institutes"))).all()
    subjects = (await db.execute(text("SELECT id, canonical_name FROM subjects"))).all()
    teachers = (await db.execute(text("SELECT id, full_name, surname, normalized_name, aliases FROM teachers"))).all()
    alias_map = await get_alias_map(db)

    inst_by_name: dict[str, int | None] = {}
    inst_names: dict[int, str] = {}
    for r in institutes:
        inst_names[r.id] = r.name
        _register(inst_by_name, normalize_lookup_key(r.name), r.id)
        if r.short_name:
            _register(inst_by_name, normalize_lookup_key(r.short_name), r.id)

    subj_by_key: dict[str, int | None] = {}
    subj_names: dict[int, str] = {}
    for r in subjects:
        subj_names[r.id] = r.canonical_name
        _register(subj_by_key, normalize_lookup_key(r.canonical_name), r.id)
        _register(subj_by_key, normalize_alias_key(r.canonical_name), r.id)
    for alias_norm, entry in alias_map.items():
        if entry.subject_id != 24:
            _register(subj_by_key, alias_norm, entry.subject_id)
            if entry.alias:
                _register(subj_by_key, normalize_lookup_key(entry.alias), entry.subject_id)

    tch_by_key: dict[str, int | None] = {}
    tch_names: dict[int, str] = {}
    for r in teachers:
        tch_names[r.id] = r.full_name
        for raw_k in (r.full_name, r.normalized_name, r.surname):
            _register(tch_by_key, normalize_lookup_key(raw_k), r.id)
        for alias in r.aliases or []:
            for form in nickname_forms(str(alias)):
                _register(tch_by_key, form, r.id)
            _register(tch_by_key, normalize_lookup_key(alias), r.id)

    return _DirectoryCache(
        institutes_by_number={r.number: r.id for r in institutes},
        institutes_by_name=inst_by_name, institute_names=inst_names,
        subjects_by_key=subj_by_key, subject_names=subj_names,
        teachers_by_key=tch_by_key, teacher_names=tch_names,
    )


async def get_directory_cache(db: AsyncSession) -> _DirectoryCache:
    global _CACHE, _CACHE_BUILT_AT
    if _CACHE is not None and (time.monotonic() - _CACHE_BUILT_AT) < _CACHE_TTL:
        return _CACHE
    async with _CACHE_LOCK:
        if _CACHE is not None and (time.monotonic() - _CACHE_BUILT_AT) < _CACHE_TTL:
            return _CACHE
        _CACHE = await _load_directory_cache(db)
        _CACHE_BUILT_AT = time.monotonic()
        return _CACHE

def reset_directory_cache() -> None:
    global _CACHE, _CACHE_BUILT_AT
    _CACHE, _CACHE_BUILT_AT = None, 0.0
    invalidate_subject_alias_cache()

async def _primary_key_exists(db: AsyncSession, table: str, pk: int) -> bool:
    if table not in _PK_TABLES:
        return False
    return (await db.execute(text(f"SELECT 1 FROM {table} WHERE id = :pk"), {"pk": pk})).first() is not None


def _author_initials(value: str) -> str:
    tokens = [t for t in re.split(r"[\s.]+", str(value or "").strip()) if t]
    return re.sub(r"[^а-яa-z]", "", "".join(tokens[1:]).lower())[:2] if len(tokens) >= 2 else ""


def _initials_compatible(author_initials: str, teacher_full_name: str) -> bool:
    if not author_initials:
        return True
    tokens = [t for t in re.split(r"\s+", str(teacher_full_name or "").strip()) if t]
    return True if len(tokens) < 2 else (tokens[1][0].lower() == author_initials[0])


def _match_single_author(cache: _DirectoryCache, value: str) -> int | None:
    key = normalize_lookup_key(value)
    if not key:
        return None
    if (cand := cache.teachers_by_key.get(key)):
        return cand
    initials, first = _author_initials(value), key.split(" ", 1)[0]
    for probe in (first, *surname_stems(first)):
        cand = cache.teachers_by_key.get(probe)
        if cand and _initials_compatible(initials, cache.teacher_names.get(cand, "")):
            return cand
    return None


def match_teacher_id(cache: _DirectoryCache, value: str, *, allow_first: bool | None = None) -> int | None:
    if allow_first is None:
        allow_first = settings.auto_link_first_author
    found: list[int] = []
    for author in split_authors(value):
        if (tid := _match_single_author(cache, author)) is not None and tid not in found:
            found.append(tid)
    return found[0] if (len(found) == 1 or (allow_first and found)) else None


class MaterialLinksService:
    """ООП-сервис привязки материалов к институтам, предметам и преподавателям."""

    @staticmethod
    async def resolve_links(
        db: AsyncSession, *, institute_id: int | None = None, subject_id: int | None = None,
        teacher_id: int | None = None, institute: str = "", discipline: str = "", teacher: str = "",
        course: int | None = None, semester: int | None = None, material_id: int | None = None,
    ) -> ResolvedLinks:
        cache = await get_directory_cache(db)
        links = ResolvedLinks(institute=institute or "", discipline=discipline or "", teacher=teacher or "")

        inst_id = institute_id
        if inst_id is not None and inst_id not in cache.institute_names:
            inst_id = inst_id if await _primary_key_exists(db, "institutes", inst_id) else None
        if inst_id is None and links.institute.strip():
            num = parse_institute_number(links.institute)
            inst_id = (cache.institutes_by_number.get(num) if num is not None else None) or cache.institutes_by_name.get(
                normalize_lookup_key(links.institute)
            )
        links.institute_id = inst_id
        if inst_id is not None and not links.institute.strip():
            links.institute = cache.institute_names.get(inst_id, "")

        subj_id = subject_id
        if subj_id is not None and subj_id not in cache.subject_names:
            resolved_redir = await resolve_subject_redirect(db, int(subj_id))
            subj_id = resolved_redir if resolved_redir is not None else subj_id
        if subj_id is not None and subj_id not in cache.subject_names:
            subj_id = subj_id if await _primary_key_exists(db, "subjects", subj_id) else None
        if subj_id is None and links.discipline.strip():
            resolved = await SubjectResolutionService.resolve_async(
                db,
                links.discipline,
                institute_id=inst_id,
                semester=semester,
                course=course,
                source_kind="ingest",
                sample_material_id=material_id,
            )
            subj_id = resolved.subject_id
            if resolved.canonical_name:
                links.discipline = resolved.canonical_name
        links.subject_id = subj_id
        if subj_id is not None and not links.discipline.strip():
            links.discipline = cache.subject_names.get(subj_id, "")

        tch_id = teacher_id
        if tch_id is not None and tch_id not in cache.teacher_names:
            tch_id = tch_id if await _primary_key_exists(db, "teachers", tch_id) else None
        if tch_id is None and links.teacher.strip():
            tch_id = match_teacher_id(cache, links.teacher)
        links.teacher_id = tch_id
        if tch_id is not None and not links.teacher.strip():
            links.teacher = cache.teacher_names.get(tch_id, "")
        return links


resolve_material_links = MaterialLinksService.resolve_links


__all__ = [
    "MaterialLinksService", "ResolvedLinks", "get_directory_cache", "match_teacher_id",
    "normalize_lookup_key", "parse_institute_number", "reset_directory_cache",
    "resolve_material_links", "split_authors",
]
