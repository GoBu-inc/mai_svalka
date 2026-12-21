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
        scope AS (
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

#: Хвост гибридного запроса: сначала лёгкие `id` + ранг (≤40 строк), и только
#: потом тяжёлые поля (`content`, `title`) подтягиваются по `id` (Фаза 24, P2-5).
#: `candidates` уже отфильтрован по `moderation_status='approved'`, повторный
#: JOIN `materials` в финальной части — страховка от рассинхрона.
_CHUNK_SQL_TAIL = """
        candidates AS (
            SELECT COALESCE(v.id, t.id) AS id,
                   (COALESCE(1.0 / (60 + v.rank), 0.0)
                    + COALESCE(1.0 / (60 + t.rank), 0.0)) AS score
            FROM vector_matches v
            FULL OUTER JOIN text_matches t ON t.id = v.id
            ORDER BY score DESC
            LIMIT 20
        )
        SELECT m.id AS material_id, m.title, c.content, cand.score AS score
        FROM candidates cand
        JOIN document_chunks c ON c.id = cand.id
        JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'
        ORDER BY score DESC
        LIMIT 20
        """


_CHUNK_SQL_WITH_SCOPE = (
    "WITH"
    + _SCOPE_CTE
    + """
        vector_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (
                       ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
                   ) AS rank
            FROM document_chunks c
            WHERE c.embedding IS NOT NULL
              AND c.material_id IN (SELECT id FROM scope)
            ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))
            LIMIT 20
        ),
        text_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (
                       ORDER BY ts_rank(c.search_tsv, websearch_to_tsquery('russian', :fts_q)) DESC
                   ) AS rank
            FROM document_chunks c
            WHERE c.search_tsv @@ websearch_to_tsquery('russian', :fts_q)
              AND c.material_id IN (SELECT id FROM scope)
            LIMIT 20
        ),
"""
    + _CHUNK_SQL_TAIL
)


#: Фаза 24 (аудит P1-6): карантин (`pending`/`rejected`) отфильтрован ВНУТРИ
#: обоих CTE. Раньше `LIMIT 20` выбирался по всей `document_chunks`, и чанки
#: карантина (например, 243 pending-фото) вытесняли публичные материалы из
#: кандидатного пула — финальный JOIN их отбрасывал, но пул уже был занят.
_CHUNK_SQL_NO_SCOPE = (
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
            LIMIT 20
        ),
        text_matches AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (
                       ORDER BY ts_rank(c.search_tsv, websearch_to_tsquery('russian', :fts_q)) DESC
                   ) AS rank
            FROM document_chunks c
            JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'
            WHERE c.search_tsv @@ websearch_to_tsquery('russian', :fts_q)
            LIMIT 20
        ),
"""
    + _CHUNK_SQL_TAIL
)


def build_chunk_search_sql(filters: SearchFilters | None = None) -> tuple[str, dict]:
    """Возвращает (SQL, параметры фильтров) для гибридного поиска чанков (RRF).

    `:vec` и `:fts_q` подставляет вызывающая сторона. Для пустых фильтров
    используется исходный запрос без CTE `scope` — поведение `/search/ai`
    без явных тегов не меняется.
    """
    applied = filters or SearchFilters()
    if applied.is_empty:
        return _CHUNK_SQL_NO_SCOPE, {}

    params: dict[str, object] = {
        "institute_id": applied.institute_id,
        "subject_id": applied.subject_id,
        "teacher_id": applied.teacher_id,
        "material_type": applied.material_type,
    }
    return _CHUNK_SQL_WITH_SCOPE, params
