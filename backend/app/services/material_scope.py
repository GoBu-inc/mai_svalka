"""Единый источник счётчиков и 4-уровневой применимости материалов (W2-05, Проект C.3).

Заменяет расходившиеся CTE с `COALESCE(m.institute_id, d.institute_id)` в
`/tree`, `/structure` и прямой `Material.institute_id` в `/materials`.

Математический инвариант (для каждого института I ∈ {1..12, 14}):
  - `origin_materials_count`: `m.moderation_status = 'approved' AND m.origin_institute_id = I`
  - `shared_materials_count`: применимые материалы из `material_applicability`
    (`scope_type='institute'`, `match_kind IN APPLICABLE_SHARED_MATCH_KINDS`,
     `m.origin_institute_id IS DISTINCT FROM I`)
  - `materials_count = origin_materials_count + shared_materials_count`
  - `/tree/institutes[I].materials_count == /structure/institutes[I].materials_count == GET /materials?institute_id=I → total`
"""
from __future__ import annotations

from typing import Literal

from sqlalchemy import text

from ..config import settings

ScopeMode = Literal["applicable", "origin_only", "shared_only"]

#: Типы применимости Уровней 1–3, входящие в базовые счётчики `/tree`, `/structure` и `/materials`.
APPLICABLE_SHARED_MATCH_KINDS: tuple[str, ...] = (
    "exact_teacher",
    "same_department",
    "same_program",
    "cross_institute_similar",
)

#: SQL-список для безопасной подстановки в эталонные CTE.
APPLICABLE_SHARED_SQL_LIST = ", ".join(f"'{k}'" for k in APPLICABLE_SHARED_MATCH_KINDS)

#: Расширенный список (Уровень 4 — при `include_all_institutes=true`).
ALL_INSTITUTES_MATCH_KINDS: tuple[str, ...] = (
    *APPLICABLE_SHARED_MATCH_KINDS,
    "general_mai",
)
ALL_INSTITUTES_SQL_LIST = ", ".join(f"'{k}'" for k in ALL_INSTITUTES_MATCH_KINDS)

#: Эталонный CTE `scoped_materials` (material_id, institute_id, is_origin)
#: для `ENABLE_APPLICABILITY_SCOPE=true`. Без COALESCE из `subjects.department_id`!
SCOPED_MATERIALS_CTE = f"""
scoped_materials AS (
    SELECT
        m.origin_institute_id AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        true                  AS is_origin
    FROM materials m
    WHERE m.moderation_status = 'approved'
      AND m.origin_institute_id IS NOT NULL

    UNION ALL

    SELECT DISTINCT
        ma.institute_id       AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        false                 AS is_origin
    FROM material_applicability ma
    JOIN materials m ON m.id = ma.material_id
    WHERE m.moderation_status = 'approved'
      AND ma.scope_type = 'institute'
      AND ma.match_kind IN ({APPLICABLE_SHARED_SQL_LIST})
      AND (m.origin_institute_id IS NULL OR m.origin_institute_id <> ma.institute_id)
)
"""

#: Fallback CTE при `ENABLE_APPLICABILITY_SCOPE=false` (строго прямой `m.institute_id`).
LEGACY_SCOPED_MATERIALS_CTE = """
scoped_materials AS (
    SELECT
        m.institute_id        AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        true                  AS is_origin
    FROM materials m
    WHERE m.moderation_status = 'approved'
      AND m.institute_id IS NOT NULL
)
"""


def is_applicability_scope_enabled(override: bool | None = None) -> bool:
    if override is not None:
        return bool(override)
    return bool(getattr(settings, "enable_applicability_scope", True))


def get_scoped_materials_cte(
    *,
    enable_scope: bool | None = None,
    institute_param: str | None = None,
) -> str:
    """Возвращает CTE `scoped_materials` с учётом флага `ENABLE_APPLICABILITY_SCOPE`.

    Если задан `institute_param` (например, `":institute_id"`), фильтрация по институту
    проталкивается внутрь обеих ветвей `UNION ALL`, исключая скан всех 13 институтов.
    """
    enabled = is_applicability_scope_enabled(enable_scope)
    if not institute_param:
        return SCOPED_MATERIALS_CTE if enabled else LEGACY_SCOPED_MATERIALS_CTE

    if not enabled:
        return f"""
scoped_materials AS (
    SELECT
        m.institute_id        AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        true                  AS is_origin
    FROM materials m
    WHERE m.moderation_status = 'approved'
      AND m.institute_id = {institute_param}
)
"""

    return f"""
scoped_materials AS (
    SELECT
        m.origin_institute_id AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        true                  AS is_origin
    FROM materials m
    WHERE m.moderation_status = 'approved'
      AND m.origin_institute_id = {institute_param}

    UNION ALL

    SELECT DISTINCT
        ma.institute_id       AS institute_id,
        m.id                  AS material_id,
        m.subject_id          AS subject_id,
        m.teacher_id          AS teacher_id,
        false                 AS is_origin
    FROM material_applicability ma
    JOIN materials m ON m.id = ma.material_id
    WHERE m.moderation_status = 'approved'
      AND ma.scope_type = 'institute'
      AND ma.institute_id = {institute_param}
      AND ma.match_kind IN ({APPLICABLE_SHARED_SQL_LIST})
      AND (m.origin_institute_id IS NULL OR m.origin_institute_id <> ma.institute_id)
)
"""


def get_institute_counts_sql(*, enable_scope: bool | None = None) -> str:
    """Эталонный SQL счётчиков (`origin`, `shared`, `total`) по всем институтам."""
    cte = get_scoped_materials_cte(enable_scope=enable_scope)
    return f"""
WITH {cte},
counts AS (
    SELECT
        institute_id,
        count(DISTINCT material_id) FILTER (WHERE is_origin)     AS origin_materials_count,
        count(DISTINCT material_id) FILTER (WHERE NOT is_origin) AS shared_materials_count
    FROM scoped_materials
    GROUP BY institute_id
)
SELECT
    i.id,
    i.number,
    COALESCE(c.origin_materials_count, 0) AS origin_materials_count,
    COALESCE(c.shared_materials_count, 0) AS shared_materials_count,
    COALESCE(c.origin_materials_count, 0)
      + COALESCE(c.shared_materials_count, 0) AS materials_count
FROM institutes i
LEFT JOIN counts c ON c.institute_id = i.id
ORDER BY i.number
"""


def build_institute_material_ids_sql(
    *,
    scope_mode: ScopeMode = "applicable",
    include_all_institutes: bool = False,
    group_id: int | None = None,
    enable_scope: bool | None = None,
) -> str:
    """SQL выборки `(material_id, rank_tier, relevance_score)` для `GET /materials`.

    Использует строго те же `APPLICABLE_SHARED_MATCH_KINDS`, что и `get_institute_counts_sql`,
    гарантируя нулевое расхождение между `/tree`, `/structure` и `/materials`.
    """
    if not is_applicability_scope_enabled(enable_scope):
        if scope_mode == "shared_only":
            return "SELECT NULL::integer AS material_id, 9::integer AS rank_tier, 0.0::real AS relevance_score WHERE false"
        return (
            "SELECT m.id AS material_id, 2::integer AS rank_tier, 1.0::real AS relevance_score "
            "FROM materials m "
            "WHERE m.moderation_status = 'approved' AND m.institute_id = :scope_inst_id"
        )

    shared_kinds = ALL_INSTITUTES_SQL_LIST if include_all_institutes else APPLICABLE_SHARED_SQL_LIST
    branches: list[str] = []

    if scope_mode in ("applicable", "origin_only"):
        branches.append(
            """
            SELECT m.id AS material_id,
                   2::integer AS rank_tier,
                   1.0::real AS relevance_score
            FROM materials m
            WHERE m.moderation_status = 'approved'
              AND m.origin_institute_id = :scope_inst_id
            """
        )

    if scope_mode in ("applicable", "shared_only"):
        branches.append(
            f"""
            SELECT ma.material_id AS material_id,
                   CASE ma.match_kind
                       WHEN 'exact_teacher' THEN 1
                       WHEN 'same_program' THEN 2
                       WHEN 'same_department' THEN 2
                       WHEN 'cross_institute_similar' THEN 3
                       ELSE 4
                   END::integer AS rank_tier,
                   ma.relevance_score::real AS relevance_score
            FROM material_applicability ma
            JOIN materials m ON m.id = ma.material_id
            WHERE m.moderation_status = 'approved'
              AND ma.scope_type = 'institute'
              AND ma.institute_id = :scope_inst_id
              AND ma.match_kind IN ({shared_kinds})
              AND (m.origin_institute_id IS NULL OR m.origin_institute_id <> ma.institute_id)
            """
        )

    if group_id is not None and scope_mode == "applicable":
        branches.append(
            """
            SELECT ma.material_id AS material_id,
                   1::integer AS rank_tier,
                   ma.relevance_score::real AS relevance_score
            FROM material_applicability ma
            JOIN materials m ON m.id = ma.material_id
            WHERE m.moderation_status = 'approved'
              AND ma.scope_type = 'group'
              AND ma.group_id = :scope_group_id
              AND ma.match_kind = 'exact_teacher'
            """
        )

    union_sql = "\nUNION ALL\n".join(branches)
    return (
        f"SELECT DISTINCT ON (u.material_id) u.material_id, u.rank_tier, u.relevance_score "
        f"FROM ({union_sql}) u "
        f"ORDER BY u.material_id, u.rank_tier ASC, u.relevance_score DESC"
    )


def build_group_only_material_ids_sql() -> str:
    """SQL применимости только по `group_id` (когда `institute_id` не передан)."""
    return """
    SELECT DISTINCT ON (u.material_id) u.material_id, u.rank_tier, u.relevance_score
    FROM (
        SELECT ma.material_id, 1::integer AS rank_tier, ma.relevance_score::real AS relevance_score
        FROM material_applicability ma
        JOIN materials m ON m.id = ma.material_id
        WHERE m.moderation_status = 'approved'
          AND ma.scope_type = 'group'
          AND ma.group_id = :scope_group_id
        UNION ALL
        SELECT m.id AS material_id, 2::integer AS rank_tier, 1.0::real AS relevance_score
        FROM study_groups sg
        JOIN materials m ON m.origin_institute_id = sg.institute_id
        WHERE sg.id = :scope_group_id
          AND m.moderation_status = 'approved'
        UNION ALL
        SELECT ma.material_id,
               CASE ma.match_kind
                   WHEN 'exact_teacher' THEN 1
                   WHEN 'same_program' THEN 2
                   WHEN 'same_department' THEN 2
                   WHEN 'cross_institute_similar' THEN 3
                   ELSE 4
               END::integer AS rank_tier,
               ma.relevance_score::real AS relevance_score
        FROM study_groups sg
        JOIN material_applicability ma ON ma.scope_type = 'institute' AND ma.institute_id = sg.institute_id
        JOIN materials m ON m.id = ma.material_id
        WHERE sg.id = :scope_group_id
          AND m.moderation_status = 'approved'
          AND ma.match_kind IN ('exact_teacher', 'same_department', 'same_program', 'cross_institute_similar')
    ) u
    ORDER BY u.material_id, u.rank_tier ASC, u.relevance_score DESC
    """


async def fetch_scoped_institute_counts(db, *, enable_scope: bool | None = None) -> dict[int, dict[str, int]]:
    """Удобная async-обёртка для быстрой проверки тождества счётчиков."""
    rows = (
        await db.execute(text(get_institute_counts_sql(enable_scope=enable_scope)))
    ).mappings().all()
    return {
        int(r["id"]): {
            "number": int(r["number"]),
            "origin_materials_count": int(r["origin_materials_count"]),
            "shared_materials_count": int(r["shared_materials_count"]),
            "materials_count": int(r["materials_count"]),
        }
        for r in rows
    }


__all__ = [
    "ALL_INSTITUTES_MATCH_KINDS",
    "ALL_INSTITUTES_SQL_LIST",
    "APPLICABLE_SHARED_MATCH_KINDS",
    "APPLICABLE_SHARED_SQL_LIST",
    "LEGACY_SCOPED_MATERIALS_CTE",
    "SCOPED_MATERIALS_CTE",
    "ScopeMode",
    "build_group_only_material_ids_sql",
    "build_institute_material_ids_sql",
    "fetch_scoped_institute_counts",
    "get_institute_counts_sql",
    "get_scoped_materials_cte",
    "is_applicability_scope_enabled",
]
