"""Модели и pure-хелперы контекста RAG v2 (`ai_search`)."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..extractors import strip_chunk_header

ANON_COOKIE = "anon_token"

NO_CONFIDENT_CONTEXT_ANSWER = (
    "В материалах библиотеки пока нет достоверной информации по этому запросу. "
    "Попробуйте переформулировать вопрос или снять часть фильтров."
)


def _teachers_payload(dossiers: list[dict]) -> list[dict]:
    return [
        {
            "id": t["id"],
            "full_name": t["full_name"],
            "aliases": t.get("aliases", []),
            "department_code": t.get("department_code"),
        }
        for t in dossiers
    ]


def _sources_payload(rows: list) -> tuple[list[str], list[dict]]:
    sources: list[str] = []
    source_items: list[dict] = []
    seen_titles: set[str] = set()
    seen_ids: set[int] = set()
    for row in rows:
        title = row.title
        if title and title not in seen_titles:
            seen_titles.add(title)
            sources.append(title)
        material_id = getattr(row, "material_id", None)
        if material_id is not None and int(material_id) not in seen_ids:
            seen_ids.add(int(material_id))
            source_items.append(
                {
                    "id": int(material_id),
                    "title": title,
                    "index": len(source_items) + 1,
                }
            )
    return sources, source_items


@dataclass(slots=True)
class ChunkRow:
    """Снапшот строки чанка вне активной сессии БД."""

    material_id: int
    title: str
    content: str
    score: float
    chunk_id: int | None = None
    page_number: int | None = None
    section_heading: str | None = None


@dataclass(slots=True)
class RagPreparedContext:
    """Готовый контекст RAG v2 (все сессии БД уже закрыты)."""

    teachers_ctx: list[dict]
    articles: list[dict]
    accepted_rows: list[tuple[ChunkRow, float]]
    top_rows: list[ChunkRow]
    sources: list[str]
    source_items: list[dict]
    context_chunks: list[str]
    max_source_index: int
    teacher_ctx: str
    applied_context: dict
    requested_context: dict
    context_fallback: str
    no_confident_context: bool = False
    reranked_rows: list[tuple[ChunkRow, float]] = field(default_factory=list)
    best_rerank_score: float | None = None


def _chunk_meta_suffix(row: ChunkRow) -> str:
    parts: list[str] = []
    if row.page_number is not None and int(row.page_number) >= 1:
        parts.append(f"стр. {int(row.page_number)}")
    if row.section_heading and str(row.section_heading).strip():
        parts.append(f"раздел: {str(row.section_heading).strip()}")
    return f" ({', '.join(parts)})" if parts else ""


def format_chunk_for_rerank(row: ChunkRow) -> str:
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip()
    if title:
        return f"Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()
    return clean_body


def format_chunk_for_llm(index: int, row: ChunkRow) -> str:
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip() or "Учебный материал"
    return f"[{int(index)}] Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()


def _select_top_rows(
    accepted_rows: list[tuple[ChunkRow, float]],
    *,
    max_chunks: int,
    max_chars: int,
    max_per_material: int,
) -> list[ChunkRow]:
    selected: list[ChunkRow] = []
    per_material: dict[int, int] = {}
    used_chars = 0
    chunk_limit = max(1, int(max_chunks))
    char_budget = max(200, int(max_chars))
    mat_limit = max(1, int(max_per_material))

    for row, _score in accepted_rows:
        if len(selected) >= chunk_limit:
            break
        if per_material.get(row.material_id, 0) >= mat_limit:
            continue
        clean_len = len(strip_chunk_header(row.content)) + len(str(row.title or "")) + 32
        if selected and (used_chars + clean_len) > char_budget:
            continue
        selected.append(row)
        per_material[row.material_id] = per_material.get(row.material_id, 0) + 1
        used_chars += clean_len
    return selected


def _build_no_confident_payload(ctx: RagPreparedContext) -> dict:
    return {
        "answer": NO_CONFIDENT_CONTEXT_ANSWER,
        "sources": [],
        "source_items": [],
        "teachers": _teachers_payload(ctx.teachers_ctx),
        "knowledge_articles": [
            {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
        ],
        "applied_context": ctx.applied_context,
        "requested_context": ctx.requested_context,
        "context_fallback": "no_confident_context",
        "llm_provider": None,
        "citations_valid": [],
        "citations_stripped": [],
    }


def _chunk_cache_key(row: ChunkRow) -> tuple:
    if row.chunk_id is not None:
        return ("id", int(row.chunk_id))
    return ("mc", int(row.material_id), row.content)
