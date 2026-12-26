"""Явные фильтры контекста дерева знаний для `GET /search/ai`.

Архитектурная граница (W1-02 / P3-02): чистый stdlib/SQL-модуль без `torch`,
`ai_service`, `ml_embed`, `ml_rerank` и `aiogram`. Используется роутером
`routers/search.py` и изолированно проверяется тестом `tests/test_chunk_filters.py`
без загрузки PyTorch в RAM.

Идея:
1. Клиент может передать явную ветку дерева (`institute_id/subject_id/teacher_id/
   material_type`) — это фундамент под кнопку «Решить своё ДЗ здесь».
2. Поиск чанков сначала идёт строго в этой ветке, а если там пусто — аккуратно
   расширяется по детерминированной лестнице (`filter_levels`), чтобы студент
   не получил пустой ответ.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .material_types import normalize_material_type

# Имена ступеней фолбэка (попадают в ответ как `context_fallback`).
FALLBACK_NONE = "none"
FALLBACK_WITHOUT_TYPE = "without_type"
FALLBACK_WITHOUT_INSTITUTE = "without_institute"
FALLBACK_TEACHER_ONLY = "teacher_only"
FALLBACK_SUBJECT_ONLY = "subject_only"
FALLBACK_GLOBAL = "global"


@dataclass(frozen=True, slots=True)
class SearchFilters:
    """Ветка дерева, в которой ищем чанки. Все поля опциональны."""

    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None
    material_type: str | None = None

    @property
    def is_empty(self) -> bool:
        return (
            self.institute_id is None
            and self.subject_id is None
            and self.teacher_id is None
            and self.material_type is None
        )

    def as_dict(self) -> dict[str, int | str | None]:
        """Аддитивное поле ответа `applied_context` / `requested_context`."""
        return {
            "institute_id": self.institute_id,
            "subject_id": self.subject_id,
            "teacher_id": self.teacher_id,
            "material_type": self.material_type,
        }

    def key(self) -> str:
        """Компактный ключ для дедупликации уровней и Redis-кэша."""
        return (
            f"i{self.institute_id or 'x'}"
            f":s{self.subject_id or 'x'}"
            f":t{self.teacher_id or 'x'}"
            f":mt{self.material_type or 'x'}"
        )


def build_search_filters(
    *,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
    material_type: str | None = None,
) -> SearchFilters:
    """Собирает фильтры из query-параметров, нормализуя тип материала."""
    return SearchFilters(
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=normalize_material_type(material_type),
    )


def filter_levels(requested: SearchFilters) -> list[tuple[SearchFilters, str]]:
    """Лестница расширения контекста: от самой узкой ветки до всего корпуса.

    Порядок: `none` (full) → `without_type` → `without_institute` →
    `teacher_only` → `subject_only` → `global`. Одинаковые уровни
    дедуплицируются (например, если институт не был передан).
    """
    levels: list[tuple[SearchFilters, str]] = []
    seen: set[str] = set()

    def add(filters: SearchFilters, level: str) -> None:
        key = filters.key()
        if key in seen:
            return
        seen.add(key)
        levels.append((filters, level))

    if requested.is_empty:
        add(requested, FALLBACK_NONE)
        return levels

    add(requested, FALLBACK_NONE)

    without_type = replace(requested, material_type=None)
    add(without_type, FALLBACK_WITHOUT_TYPE)

    without_institute = replace(without_type, institute_id=None)
    add(without_institute, FALLBACK_WITHOUT_INSTITUTE)

    if requested.teacher_id is not None:
        add(SearchFilters(teacher_id=requested.teacher_id), FALLBACK_TEACHER_ONLY)

    if requested.subject_id is not None:
        add(SearchFilters(subject_id=requested.subject_id), FALLBACK_SUBJECT_ONLY)

    add(SearchFilters(), FALLBACK_GLOBAL)
    return levels


# --- SQL --------------------------------------------------------------------

_SCOPE_CTE = """
        scope AS MATERIALIZED (
            SELECT m.id
            FROM materials m
            WHERE m.moderation_status = 'approved'
              AND (
                  CAST(:institute_id AS integer) IS NULL
                  OR m.origin_institute_id = CAST(:institute_id AS integer)
                  OR EXISTS (
                      SELECT 1
                      FROM material_applicability ma
                      WHERE ma.material_id = m.id
                        AND ma.scope_type = 'institute'
                        AND ma.institute_id = CAST(:institute_id AS integer)
                        AND ma.match_kind IN (
                            'exact_teacher',
                            'same_department',
                            'same_program',
                            'cross_institute_similar',
                            'general_mai'
                        )
                  )
              )
              AND (CAST(:subject_id AS integer) IS NULL
                   OR m.subject_id = CAST(:subject_id AS integer))
              AND (CAST(:teacher_id AS integer) IS NULL
                   OR m.teacher_id = CAST(:teacher_id AS integer))
              AND (CAST(:material_type AS varchar) IS NULL
                   OR m.type = CAST(:material_type AS varchar))
        ),
"""

_SCOPE_CTE_LEGACY = """
        scope AS MATERIALIZED (
            SELECT id
            FROM materials
            WHERE moderation_status = 'approved'
              AND (CAST(:institute_id AS integer) IS NULL
                   OR institute_id = CAST(:institute_id AS integer))
              AND (CAST(:subject_id AS integer) IS NULL
                   OR subject_id = CAST(:subject_id AS integer))
              AND (CAST(:teacher_id AS integer) IS NULL
                   OR teacher_id = CAST(:teacher_id AS integer))
              AND (CAST(:material_type AS varchar) IS NULL
                   OR type = CAST(:material_type AS varchar))
        ),
"""

# Окно кандидатов перед реранкером (A.1b: настраивается через AI_RERANK_CANDIDATES, 10..60).
DEFAULT_CANDIDATE_LIMIT = 24
RRF_POOL_MIN_LIMIT = 40
MIN_CANDIDATE_LIMIT = 10
MAX_CANDIDATE_LIMIT = 60

#: Хвост гибридного запроса (W3-02 / B-4.1, B-4.2): сначала лёгкие `id` + ранг
#: (≤80 строк), затем тяжёлые `content`, `title` и структурные метаданные чанка.
_CHUNK_SQL_TAIL_TPL = """
        candidates AS (
            SELECT COALESCE(v.id, t.id) AS id,
                   (COALESCE(1.0 / (60 + v.rank), 0.0)
                    + COALESCE(1.0 / (60 + t.rank), 0.0)) AS score
            FROM vector_matches v
            FULL OUTER JOIN text_matches t ON t.id = v.id
            ORDER BY score DESC
            LIMIT {cand_limit}
        )
        SELECT c.id AS chunk_id,
               m.id AS material_id,
               m.title,
               c.content,
               c.page_number,
               c.section_heading,
               cand.score AS score
        FROM candidates cand
        JOIN document_chunks c ON c.id = cand.id
        JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'
        ORDER BY score DESC
        LIMIT {cand_limit}
        """


_CHUNK_SQL_WITH_SCOPE_BODY_TPL = (
    """
        vector_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (
                       ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
                   ) AS rank
            FROM document_chunks c
            WHERE c.embedding IS NOT NULL
              AND EXISTS (SELECT 1 FROM scope s WHERE s.id = c.material_id)
            ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
            LIMIT {pool_limit}
        ),
        text_matches AS (
            SELECT tp.id,
                   ROW_NUMBER() OVER (
                       ORDER BY ts_rank(tp.search_tsv, websearch_to_tsquery('russian', :fts_q)) DESC
                   ) AS rank
            FROM (
                SELECT c.id, c.search_tsv
                FROM scope s
                JOIN document_chunks c ON c.material_id = s.id
                WHERE c.search_tsv @@ websearch_to_tsquery('russian', :fts_q)
                LIMIT 200
            ) tp
            LIMIT {pool_limit}
        ),
"""
    + _CHUNK_SQL_TAIL_TPL
)

_CHUNK_SQL_WITH_SCOPE_TPL = "WITH" + _SCOPE_CTE + _CHUNK_SQL_WITH_SCOPE_BODY_TPL
_CHUNK_SQL_WITH_SCOPE_LEGACY_TPL = "WITH" + _SCOPE_CTE_LEGACY + _CHUNK_SQL_WITH_SCOPE_BODY_TPL


#: Фаза 24 (аудит P1-6): карантин (`pending`/`rejected`) отфильтрован ВНУТРИ
#: обоих CTE. В W3-02 окно расширено с 20 до 40 кандидатов; в A.1b параметризовано.
_CHUNK_SQL_NO_SCOPE_TPL = (
    """
        WITH vector_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (
                       ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
                   ) AS rank
            FROM document_chunks c
            JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'
            WHERE c.embedding IS NOT NULL
            ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
            LIMIT {pool_limit}
        ),
        text_matches AS (
            SELECT tp.id,
                   ROW_NUMBER() OVER (
                       ORDER BY ts_rank(tp.search_tsv, websearch_to_tsquery('russian', :fts_q)) DESC
                   ) AS rank
            FROM (
                SELECT c.id, c.search_tsv
                FROM document_chunks c
                JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'
                WHERE c.search_tsv @@ websearch_to_tsquery('russian', :fts_q)
                LIMIT 200
            ) tp
            LIMIT {pool_limit}
        ),
"""
    + _CHUNK_SQL_TAIL_TPL
)

#: Совместимость со статическими SQL-проверками (test_hardening_b1).
_CHUNK_SQL_NO_SCOPE = _CHUNK_SQL_NO_SCOPE_TPL.format(
    pool_limit=RRF_POOL_MIN_LIMIT, cand_limit=RRF_POOL_MIN_LIMIT
)
_CHUNK_SQL_WITH_SCOPE = _CHUNK_SQL_WITH_SCOPE_TPL.format(
    pool_limit=RRF_POOL_MIN_LIMIT, cand_limit=RRF_POOL_MIN_LIMIT
)


def _use_applicability_scope(override: bool | None) -> bool:
    if override is not None:
        return bool(override)
    try:
        from ..config import settings

        return bool(getattr(settings, "enable_applicability_scope", True))
    except Exception:  # noqa: BLE001 — автономные тесты без env
        return True


def normalize_candidate_limit(limit: int | None = None) -> int:
    """Валидирует число RRF-кандидатов перед реранкером (`10..60`)."""
    if limit is None:
        try:
            from ..config import settings

            raw = int(getattr(settings, "ai_rerank_candidates", DEFAULT_CANDIDATE_LIMIT))
        except Exception:  # noqa: BLE001 — автономные тесты без env
            raw = DEFAULT_CANDIDATE_LIMIT
    else:
        raw = int(limit)
    if raw < MIN_CANDIDATE_LIMIT or raw > MAX_CANDIDATE_LIMIT:
        raise ValueError(
            f"candidate_limit должен быть в диапазоне {MIN_CANDIDATE_LIMIT}..{MAX_CANDIDATE_LIMIT}, "
            f"получено {raw}"
        )
    return raw


def build_chunk_search_sql(
    filters: SearchFilters | None = None,
    *,
    enable_applicability_scope: bool | None = None,
    candidate_limit: int | None = None,
) -> tuple[str, dict]:
    """Возвращает (SQL, параметры фильтров) для гибридного поиска чанков (RRF).

    `:vec` и `:fts_q` подставляет вызывающая сторона. Для пустых фильтров
    используется запрос без CTE `scope`. При `enable_applicability_scope=True`
    фильтр `institute_id` охватывает `origin_institute_id` и применимые курсы
    из `material_applicability` (`C.3 §1`).
    """
    cand_limit = normalize_candidate_limit(candidate_limit)
    pool_limit = max(RRF_POOL_MIN_LIMIT, cand_limit)
    applied = filters or SearchFilters()
    if applied.is_empty:
        return (
            _CHUNK_SQL_NO_SCOPE_TPL.format(pool_limit=pool_limit, cand_limit=cand_limit),
            {},
        )

    params: dict[str, object] = {
        "institute_id": applied.institute_id,
        "subject_id": applied.subject_id,
        "teacher_id": applied.teacher_id,
        "material_type": applied.material_type,
    }
    tpl = (
        _CHUNK_SQL_WITH_SCOPE_TPL
        if _use_applicability_scope(enable_applicability_scope)
        else _CHUNK_SQL_WITH_SCOPE_LEGACY_TPL
    )
    return tpl.format(pool_limit=pool_limit, cand_limit=cand_limit), params
