"""Мягкий контекст анонимного профиля для `/search/ai` (Фаза 7A).

Правила:
* в промпт уходит только «Институт №X, N курс» — без номера группы;
* приоритет чанков поднимается бонусом (0.03 за институт, 0.02 за курс) —
  жёсткого отсечения «чужих» материалов нет, порог релевантности остаётся;
* никаких персональных данных: в `anon_profiles` их и нет.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def load_student_profile(
    db: AsyncSession, token_hash: str | None
) -> dict | None:
    """Профиль по sha256-cookie или None, если он пуст."""
    if not token_hash:
        return None
    row = (
        await db.execute(
            text(
                """
                SELECT p.institute_id, p.course, p.group_id,
                       i.number AS institute_number
                FROM anon_profiles p
                LEFT JOIN institutes i ON i.id = p.institute_id
                WHERE p.user_token_hash = :h
                """
            ),
            {"h": token_hash},
        )
    ).mappings().first()
    if row is None:
        return None
    profile = {
        "institute_id": row["institute_id"],
        "course": row["course"],
        "group_id": row["group_id"],
        "institute_number": row["institute_number"],
    }
    if all(value is None for value in profile.values()):
        return None
    return profile


def profile_context_line(profile: dict | None) -> str | None:
    """Безопасная строка для системного промпта (без группы)."""
    if not profile:
        return None
    parts: list[str] = []
    if profile.get("institute_number"):
        parts.append(f"Институт №{profile['institute_number']}")
    if profile.get("course"):
        parts.append(f"{profile['course']} курс")
    return ", ".join(parts) or None


def profile_cache_suffix(profile: dict | None) -> str:
    """Суффикс ключа кэша: ответ зависит от профиля (институт/курс)."""
    if not profile:
        return ""
    return f":pi{profile.get('institute_id') or 0}:pc{profile.get('course') or 0}"


async def material_context(
    db: AsyncSession, material_ids: list[int]
) -> dict[int, tuple[int | None, int | None]]:
    """`material_id → (эффективный институт, курс)` одним запросом."""
    if not material_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT m.id,
                       COALESCE(m.institute_id, d.institute_id) AS institute_id,
                       m.course
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                LEFT JOIN departments d ON d.id = s.department_id
                WHERE m.id = ANY(CAST(:ids AS integer[]))
                """
            ),
            {"ids": material_ids},
        )
    ).mappings().all()
    return {int(row["id"]): (row["institute_id"], row["course"]) for row in rows}
