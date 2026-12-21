import asyncio
import inspect
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import ai_service
from ..config import settings
from ..db import SessionLocal, get_db
from ..llm_client import provider_used
from ..ml_embed import run_ml_inference
from ..models import Material
from ..redis_client import AsyncRedisProxy
from ..schemas import MaterialListOut, SearchResponse
from ..services.ai_cache import (
    AI_ANSWER_CACHE_VERSION,
    AI_ANSWER_TTL_SECONDS,
    build_ai_cache_key,
    get_cached_student_profile,
    get_content_versions,
    run_singleflight,
)
from ..services.chunk_filters import build_chunk_search_sql, build_search_filters, filter_levels
from ..services.citation_guard import validate_citations
from ..services.extractors import strip_chunk_header
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.material_types import normalize_material_type
from ..services.privacy import public_tags
from ..services.query_expansion import expand_search_query
from ..services.rate_limit import ai_rate_limiter, client_ip, search_rate_limiter
from ..services.search_guard import (
    guard_ai_query,
    guard_search_query,
    sanitize_ai_answer,
)
from ..services.student_profile import (
    load_student_profile,
    material_context,
    profile_cache_suffix,
    profile_context_line,
)
from ..services.teacher_context import (
    build_teacher_context,
    detect_teachers,
    dossier_version,
    get_articles_for,
    load_dossier_by_pk,
    load_dossiers,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/search", tags=["search"])

#: Имя анонимного cookie (`app/auth.py`): по нему считается лимит ИИ.
ANON_COOKIE = "anon_token"

# Общий loop-aware прокси Redis (пул управляется в `app/redis_client.py`).
redis_client = AsyncRedisProxy()


def _predict_rerank(pairs: list[list[str]]):
    """Вызов реранкера через фасад `ai_service` (совместим с тестовыми стабами)."""
    return ai_service.reranker_model.predict(pairs)

# Версия формата ответа `/search/ai` в ключе кэша: v6 (W1-03 / B-4.4) —
# отвязка от views/downloads, нормализация ключа, 0 SQL на cache-hit и singleflight.
# (`AI_ANSWER_CACHE_VERSION` импортируется из `services/ai_cache.py`, значение `"v6"`.)


async def materials_version(db: AsyncSession) -> str:
    """Лёгкая версия опубликованных готовых материалов для кэша `/search/ai`.

    Учитывает строго `status='ready' AND moderation_status='approved'` (P2-16):
    карантин `pending`/`rejected` не влияет на версию публичной библиотеки.
    """
    row = (
        await db.execute(
            text(
                "SELECT count(*) AS cnt, "
                "coalesce(max(updated_at), 'epoch'::timestamptz) AS ts "
                "FROM materials WHERE status = 'ready' AND moderation_status = 'approved'"
            )
        )
    ).one()
    return f"{row.cnt}:{int(row.ts.timestamp())}"

def _teachers_payload(dossiers: list[dict]) -> list[dict]:
    """Преподаватели в ответе ИИ: id/ФИО/прозвища + код кафедры (кликабельные чипсы)."""
    return [
        {
            "id": t["id"],
            "full_name": t["full_name"],
            "aliases": t.get("aliases", []),
            "department_code": t.get("department_code"),
        }
        for t in dossiers
    ]


#: Честный ответ жесткого Confidence Gate (W3-02 / B-0.4, 0 вызовов DeepSeek).
NO_CONFIDENT_CONTEXT_ANSWER = (
    "В материалах библиотеки пока нет достоверной информации по этому запросу. "
    "Попробуйте переформулировать вопрос или снять часть фильтров."
)


def _sources_payload(rows: list) -> tuple[list[str], list[dict]]:
    """Упорядоченная дедупликация источников: `sources` (названия) + `source_items` (id + index)."""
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


@router.get("", response_model=SearchResponse)
async def search(
    request: Request,
    q: str = Query("", max_length=1000, description="query string"),
    discipline: str | None = None,
    type: str | None = None,
    course: int | None = Query(default=None, ge=1, le=6),
    institute: str | None = None,
    semester: int | None = Query(default=None, ge=1, le=12),
    teacher: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    # Мягкий лимит (Фаза 24, аудит P1-4): обычному пользователю 120/мин хватает
    # с запасом, а скрипт-парсер/DoS упирается в 429 и не грузит БД.
    decision = await search_rate_limiter.check(ip=client_ip(request))
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Слишком много поисковых запросов. Подождите минуту и повторите.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    # W1-03 (P2-16): входная цензура поискового запроса ДО SQL (200 OK, 0 запросов к БД).
    refused = guard_search_query(q)
    if refused is not None:
        return SearchResponse(
            items=[],
            total=0,
            page=page,
            page_size=page_size,
            message=refused,
        )

    offset = (page - 1) * page_size
    stmt = select(Material)
    # Карантин UGC: `pending`/`rejected` не попадают в публичный поиск.
    stmt = stmt.where(Material.moderation_status == "approved")

    # Тип нормализуем: «ДЗ»/«лаба»/«Лекция» → homework/lab/lecture; мусор → 400.
    normalized_type = None
    if type:
        normalized_type = normalize_material_type(type)
        if normalized_type is None:
            raise HTTPException(400, f"Unknown material type: {type}")


    clean_q = ""
    search_query = ""
    stopword_only = False
    if q.strip():
        from app.services.subject_alias_cache import resolve_subject_query
        from app.services.subject_normalizer import SHORT_ACADEMIC_TERMS, normalize_query_tokens

        norm_res = await resolve_subject_query(db, q, trgm_threshold=0.62)
        if norm_res.is_pure_subject and norm_res.subject_id is not None and norm_res.fts_terms:
            words = list(norm_res.fts_terms)[:8]
            search_query = " & ".join([f"{word}:*" for word in words if re.match(r"^[a-zа-я0-9]+$", word)])
            subj_cond = Material.subject_id == norm_res.subject_id
            if search_query:
                stmt = stmt.where(
                    or_(
                        subj_cond,
                        text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query),
                    )
                )
            else:
                stmt = stmt.where(subj_cond)
            stopword_only = False
        else:
            tokens = normalize_query_tokens(q)
            # Для точных/обычных слов поддерживаем и короткие термины (бд, ос, дз, лр, c++).
            clean_words = [
                w for w in tokens if re.match(r"^[a-zа-я0-9]+$", w) and (len(w) > 1 or w in SHORT_ACADEMIC_TERMS)
            ]
            if not clean_words:
                clean_q = re.sub(r'[^\w\s]', '', q, flags=re.UNICODE)
                clean_words = [word for word in clean_q.split() if len(word) > 1]
            if not clean_words:
                # M-4: `q=@#$` — после очистки спецсимволов ничего не осталось.
                return SearchResponse(
                    items=[],
                    total=0,
                    page=page,
                    page_size=page_size,
                    message="Уточните запрос: нужны буквы или цифры (например, «физика»).",
                )
            search_query = " & ".join([f"{word}:*" for word in clean_words])
            if norm_res.subject_id is not None:
                stmt = stmt.where(
                    or_(
                        Material.subject_id == norm_res.subject_id,
                        text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query),
                    )
                )
            else:
                stmt = stmt.where(text("search_tsv @@ to_tsquery('russian', :q)").bindparams(q=search_query))
            stopword_only = all(len(word) <= 3 and word not in SHORT_ACADEMIC_TERMS for word in clean_words)

    filter_conditions = []

    if discipline:
        # P2-5: спецсимволы LIKE экранируем — `q=%` не должен вернуть всю базу.
        filter_conditions.append(
            Material.discipline.ilike(contains_pattern(discipline), escape=LIKE_ESCAPE)
        )
    if teacher:
        filter_conditions.append(
            Material.teacher.ilike(contains_pattern(teacher), escape=LIKE_ESCAPE)
        )
    if institute:
        filter_conditions.append(
            Material.institute.ilike(contains_pattern(institute), escape=LIKE_ESCAPE)
        )
    if course:
        filter_conditions.append(Material.course == course)
    if semester:
        filter_conditions.append(Material.semester == semester)
    if normalized_type:
        filter_conditions.append(Material.type == normalized_type)

    # W3-02 (B-4.5): строгое пересечение фильтров (`AND` вместо `OR`).
    if filter_conditions:
        stmt = stmt.where(and_(*filter_conditions))

    if search_query:
        stmt = stmt.order_by(
            text("ts_rank(search_tsv, to_tsquery('russian', :q)) DESC").bindparams(q=search_query),
            Material.created_at.desc(),
            Material.id.desc(),
        )
    else:
        stmt = stmt.order_by(Material.created_at.desc(), Material.id.desc())

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await db.execute(count_stmt)).scalar_one()

    stmt = stmt.offset(offset).limit(page_size)
    results = (await db.execute(stmt)).all()
    
    items = []
    for row in results:
        m = row[0]
        items.append(
            MaterialListOut(
                id=m.id, title=m.title, teacher=m.teacher or "",
                discipline=m.discipline, institute=m.institute or "",
                type=m.type, tags=public_tags(m.tags), score=m.score,
                course=m.course, downloads=m.downloads or 0,
                status=m.status or "ready", created_at=m.created_at,
                chunk_count=int(getattr(m, "chunk_count", 0) or 0),
                source_kind=getattr(m, "source_kind", None) or "digital",
                page_count=getattr(m, "page_count", None),
                indexing_notice_code=getattr(m, "indexing_notice_code", None),
            )
        )
    
    return SearchResponse(
        items=items, 
        total=total, 
        page=page, 
        page_size=page_size,
        message=(
            None
            if total > 0
            else (
                "Запрос слишком короткий или общий — уточните, например «физика»."
                if stopword_only
                else "Совсем ничего не найдено 😔"
            )
        )
    )

def _client_ip(request: Request) -> str | None:
    """IP клиента с учётом прокси (`X-Forwarded-For` от Vite/nginx)."""
    return client_ip(request)


@dataclass(slots=True)
class _ChunkRow:
    """Простой снапшот строки чанка вне активной сессии БД."""

    material_id: int
    title: str
    content: str
    score: float
    chunk_id: int | None = None
    page_number: int | None = None
    section_heading: str | None = None


@dataclass(slots=True)
class _RagPreparedContext:
    """Готовый контекст RAG v2 (все сессии БД уже закрыты)."""

    teachers_ctx: list[dict]
    articles: list[dict]
    accepted_rows: list[tuple[_ChunkRow, float]]
    top_rows: list[_ChunkRow]
    sources: list[str]
    source_items: list[dict]
    context_chunks: list[str]
    max_source_index: int
    teacher_ctx: str
    applied_context: dict
    requested_context: dict
    context_fallback: str
    no_confident_context: bool = False
    reranked_rows: list[tuple[_ChunkRow, float]] = field(default_factory=list)
    best_rerank_score: float | None = None


def _chunk_meta_suffix(row: _ChunkRow) -> str:
    parts: list[str] = []
    if row.page_number is not None and int(row.page_number) >= 1:
        parts.append(f"стр. {int(row.page_number)}")
    if row.section_heading and str(row.section_heading).strip():
        parts.append(f"раздел: {str(row.section_heading).strip()}")
    return f" ({', '.join(parts)})" if parts else ""


def format_chunk_for_rerank(row: _ChunkRow) -> str:
    """Убирает дублирующийся префикс шапки и добавляет заголовок ровно 1 раз."""
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip()
    if title:
        return f"Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()
    return clean_body


def format_chunk_for_llm(index: int, row: _ChunkRow) -> str:
    """Стандартизированный блок `[N] Документ: ...` без повторного заголовка внутри тела."""
    clean_body = strip_chunk_header(row.content)
    title = str(row.title or "").strip() or "Учебный материал"
    return f"[{int(index)}] Документ: {title}{_chunk_meta_suffix(row)}\n{clean_body}".strip()


def _select_top_rows(
    accepted_rows: list[tuple[_ChunkRow, float]],
    *,
    max_chunks: int,
    max_chars: int,
    max_per_material: int,
) -> list[_ChunkRow]:
    """Отбирает top-N чанков в рамках бюджета символов и лимита на один материал."""
    selected: list[_ChunkRow] = []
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


def _build_no_confident_payload(ctx: _RagPreparedContext) -> dict:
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


def _sse_event(event_name: str, payload: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@asynccontextmanager
async def _open_search_db(request: Request):
    """Открывает короткую сессию БД с поддержкой `app.dependency_overrides[get_db]`."""
    override = request.app.dependency_overrides.get(get_db)
    if override is None:
        async with SessionLocal() as session:
            yield session
        return
    if inspect.isasyncgenfunction(override):
        gen = override()
        try:
            yield await gen.__anext__()
        finally:
            await gen.aclose()
        return
    if inspect.isgeneratorfunction(override):
        gen = override()
        try:
            yield next(gen)
        finally:
            gen.close()
        return
    result = override()
    if inspect.isawaitable(result):
        result = await result
    yield result


@router.get("/ai")
async def ai_search(
    request: Request,
    q: str = Query(..., min_length=2, max_length=500, description="Ваш вопрос"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    teacher_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(
        default=None, description="lecture|lab|test|exam|report|homework|coursework|other"
    ),
):
    # Пакет C (Контур 4): цензура запроса ДО БД, кэша, эмбеддингов и DeepSeek.
    # Токсичный запрос/jailbreak → вежливый отказ (200, контракт AiSearchResponse),
    # лимит DeepSeek не тратится, ответ не кешируется.
    refused = guard_ai_query(q)
    if refused is not None:
        return refused

    # Лимиты платного провайдера — ДО кэша, эмбеддингов и любых вызовов LLM
    # (аудит 11.12.2026, P0-5: лимитов не было вовсе).
    anon_token = request.cookies.get(ANON_COOKIE)
    decision = await ai_rate_limiter.check(token=anon_token, ip=_client_ip(request))
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много запросов к ИИ. "
                "Лимит: 10 в час на пользователя, 60 в час на адрес, 300 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    # W2-04: прозрачный резолв устаревшего `subject_id` (после слияния дублей)
    # и локальная нормализация запроса через `subject_aliases` ДО кэша и LLM.
    from app.services.subject_alias_cache import (
        resolve_subject_query_sync_cached,
        resolve_subject_redirect,
    )

    if subject_id is not None:
        async with _open_search_db(request) as db:
            subject_id = await resolve_subject_redirect(db, subject_id)

    # Явные теги контекста: ветка дерева, в которой ищем (фундамент «Решить своё ДЗ здесь»).
    requested = build_search_filters(
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
    )
    if material_type and requested.material_type is None:
        raise HTTPException(status_code=400, detail=f"Unknown material type: {material_type}")

    # Быстрый check кэшированного `alias_map` (0 SQL, если прогрет).
    norm_res = resolve_subject_query_sync_cached(q)
    cache_q = q
    if norm_res is not None and norm_res.is_pure_subject and norm_res.canonical_name:
        cache_q = norm_res.canonical_name

    # W1-03 (B-4.4, P2-16): версии библиотеки/досье и лёгкий профиль читаются из Redis
    # (0 SQL при прогретых ключах и 0 обращений к БД/Redis, если cookie `anon_token` нет).
    async def _fetch_versions() -> tuple[str, str]:
        async with _open_search_db(request) as db:
            lib_ver = await materials_version(db)
            dos_ver = ""
            if settings.ai_teacher_context:
                try:
                    dos_ver = await dossier_version(db)
                except Exception as e:
                    logger.warning("search/ai: версия досье недоступна: %s", e)
            return lib_ver, dos_ver

    epoch_ver, library_ver, dossier_ver = await get_content_versions(
        fetch_db_versions=_fetch_versions,
        redis=redis_client,
        include_dossier=bool(settings.ai_teacher_context),
    )

    async def _fetch_profile(token_hash: str) -> dict | None:
        async with _open_search_db(request) as db:
            return await load_student_profile(db, token_hash)

    student_profile = await get_cached_student_profile(
        anon_token, fetch_profile=_fetch_profile, redis=redis_client
    )
    profile_suffix = profile_cache_suffix(student_profile) or ":p0"

    # 1. ПРОВЕРКА КЭША REDIS v6 ДО `detect_teachers` / `load_dossiers` / `get_articles_for`
    cache_key = build_ai_cache_key(
        cache_q,
        requested.key(),
        epoch=epoch_ver,
        library_ver=library_ver,
        dossier_ver=dossier_ver,
        profile_suffix=profile_suffix,
    )

    async def _read_cached_answer() -> dict | None:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                logger.debug("search/ai: ответ отдан из кэша для вопроса %r", q[:80])
                return json.loads(cached)
        except Exception as e:
            logger.warning("search/ai: ошибка Redis (чтение): %s", e)
        return None

    cached_result = await _read_cached_answer()
    if cached_result is not None:
        return cached_result

    async def _compute_answer() -> dict:
        ctx = await _retrieve_rag_context(
            request,
            q,
            requested,
            norm_res=norm_res,
            student_profile=student_profile,
        )
        if ctx.no_confident_context:
            return _build_no_confident_payload(ctx)

        answer = await ai_service.ask_llm(
            q,
            ctx.context_chunks,
            extra_instructions=ctx.teacher_ctx or None,
            student_context=profile_context_line(student_profile),
        )
        # Пакет C + W3-02: выходная проверка ответа LLM и валидация цитат `[N]` до кэша.
        answer = sanitize_ai_answer(answer)
        cit = validate_citations(answer, max_source_index=ctx.max_source_index)
        answer = cit.cleaned_answer

        result = {
            "answer": answer,
            # Какой провайдер реально ответил в ЭТОМ запросе (contextvars — без гонки
            # между параллельными /search/ai): "deepseek" | None.
            "llm_provider": provider_used(),
            "sources": ctx.sources,
            # Аддитивно: те же источники, но с id материала и номером цитаты → ссылки на /m/:id.
            "source_items": ctx.source_items,
            "citations_valid": list(cit.valid_indices),
            "citations_stripped": list(cit.invalid_indices),
            "teachers": _teachers_payload(ctx.teachers_ctx),
            "knowledge_articles": [
                {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
            ],
            "applied_context": ctx.applied_context,
            "requested_context": ctx.requested_context,
            "context_fallback": ctx.context_fallback,
            # Служебный блок с сырыми чанками — только для отладки (AI_DEBUG_CONTEXT).
            "debug_context": [
                {
                    "rerank_score": round(float(score), 4),
                    "text": strip_chunk_header(r.content)[:300],
                }
                for r, score in ctx.accepted_rows[: len(ctx.top_rows)]
            ]
            if settings.ai_debug_context
            else [],
        }

        # 6. СОХРАНЯЕМ В КЭШ НА 24 ЧАСА (86400 секунд)
        try:
            await redis_client.set(
                cache_key, json.dumps(result), ex=AI_ANSWER_TTL_SECONDS
            )
        except Exception as e:
            logger.warning("search/ai: ошибка Redis (запись): %s", e)

        return result

    return await run_singleflight(
        cache_key,
        _compute_answer,
        redis=redis_client,
        read_cache_fn=_read_cached_answer,
    )


def _chunk_cache_key(row: _ChunkRow) -> tuple:
    if row.chunk_id is not None:
        return ("id", int(row.chunk_id))
    return ("mc", int(row.material_id), row.content)


async def _retrieve_rag_context(
    request: Request,
    q: str,
    requested,
    *,
    norm_res,
    student_profile: dict | None,
) -> _RagPreparedContext:
    """Общий конвейер retrieval + умная лестница фолбэков + Confidence Gate (W3-02).

    Все сессии БД открываются на короткий SQL-участок и закрываются ДО любого
    ML-инференса (`USER-bge-m3`, `CrossEncoder`) и вызова LLM.
    """
    from app.services.subject_alias_cache import (
        get_cached_alias_map_if_fresh,
        resolve_subject_query,
    )

    # Короткая сессия БД №1: синонимы (если кэш не прогрет), досье преподавателей и статьи.
    teachers_ctx: list[dict] = []
    articles: list[dict] = []
    resolved_norm = norm_res
    alias_map = get_cached_alias_map_if_fresh()
    async with _open_search_db(request) as db:
        if resolved_norm is None or resolved_norm.match_kind == "none":
            try:
                resolved_norm = await resolve_subject_query(db, q, trgm_threshold=0.62)
            except Exception as e:
                logger.warning("search/ai: резолв синонимов недоступен: %s", e)
            alias_map = get_cached_alias_map_if_fresh() or alias_map
        if settings.ai_teacher_context:
            try:
                if requested.teacher_id is not None:
                    dossier = await load_dossier_by_pk(db, requested.teacher_id)
                    teachers_ctx = [dossier] if dossier else []
                else:
                    briefs = await detect_teachers(db, q)
                    teachers_ctx = await load_dossiers(db, briefs)
                articles = await get_articles_for(db, q)
            except Exception as e:
                logger.warning("search/ai: контекст знаний недоступен: %s", e)

    # Вне БД: быстрое детерминированное расширение (< 1 мс, 0 токенов DeepSeek).
    expanded = expand_search_query(q, alias_map or {}, pre_resolved=resolved_norm)
    threshold = float(settings.ai_rerank_min_score)

    # W3-04 (B-0.4): статьи knowledge_articles проходят тот же CrossEncoder-гейт,
    # чтобы случайные OR-совпадения не пробивали Confidence Gate на out-of-domain запросах.
    if articles:
        article_pairs = [
            [q, f"Статья: {str(a.get('title') or '').strip()}\n{str(a.get('snippet') or '').strip()}".strip()]
            for a in articles
        ]
        article_scores = await run_ml_inference(_predict_rerank, article_pairs)
        filtered_articles = [
            (a, float(sc))
            for a, sc in zip(articles, article_scores)
            if float(sc) >= threshold
        ]
        filtered_articles.sort(key=lambda item: item[1], reverse=True)
        articles = [a for a, _sc in filtered_articles]

    levels = filter_levels(requested)
    scored_cache: dict[tuple, float] = {}
    material_meta: dict[int, tuple[int | None, int | None]] = {}

    async def _run_ladder(vec_text: str, fts_q: str):
        query_vector = await run_ml_inference(ai_service.get_embedding, vec_text)
        best_applied = requested
        best_fallback = "none" if requested.is_empty else "global"
        best_accepted: list[tuple[_ChunkRow, float]] = []
        best_reranked: list[tuple[_ChunkRow, float]] = []
        last_reranked: list[tuple[_ChunkRow, float]] = []
        max_rerank_score: float | None = None

        for level_filters, level_name in levels:
            sql_text, sql_params = build_chunk_search_sql(level_filters)
            level_rows: list[_ChunkRow] = []
            # Короткая сессия БД для одной ступени лестницы — закрывается ДО CrossEncoder.
            async with _open_search_db(request) as db:
                await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
                await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
                attempt = await db.execute(
                    text(sql_text),
                    {**sql_params, "vec": str(query_vector), "fts_q": fts_q},
                )
                attempt_rows = attempt.all()
                if attempt_rows:
                    level_rows = [
                        _ChunkRow(
                            material_id=int(r.material_id),
                            title=str(getattr(r, "title", "") or ""),
                            content=str(getattr(r, "content", "") or ""),
                            score=float(getattr(r, "score", 0.0) or 0.0),
                            chunk_id=(
                                int(r.chunk_id)
                                if getattr(r, "chunk_id", None) is not None
                                else None
                            ),
                            page_number=(
                                int(r.page_number)
                                if getattr(r, "page_number", None) is not None
                                else None
                            ),
                            section_heading=(
                                str(r.section_heading)
                                if getattr(r, "section_heading", None)
                                else None
                            ),
                        )
                        for r in attempt_rows
                    ]
                    if student_profile:
                        missing_ids = [
                            row.material_id
                            for row in level_rows
                            if row.material_id not in material_meta
                        ]
                        if missing_ids:
                            fetched = await material_context(db, missing_ids)
                            material_meta.update(fetched)

            if not level_rows:
                continue

            # Вне БД: скорим только ещё не оценённые чанки (кэш `scored_cache` в рамках запроса).
            unscored_rows: list[_ChunkRow] = []
            unscored_keys: list[tuple] = []
            seen_unscored: set[tuple] = set()
            for row in level_rows:
                ck = _chunk_cache_key(row)
                if ck not in scored_cache and ck not in seen_unscored:
                    seen_unscored.add(ck)
                    unscored_rows.append(row)
                    unscored_keys.append(ck)

            if unscored_rows:
                pairs = [[q, format_chunk_for_rerank(r)] for r in unscored_rows]
                new_scores = await run_ml_inference(_predict_rerank, pairs)
                for ck, sc in zip(unscored_keys, new_scores):
                    scored_cache[ck] = float(sc)

            reranked_rows = sorted(
                ((row, scored_cache[_chunk_cache_key(row)]) for row in level_rows),
                key=lambda item: item[1],
                reverse=True,
            )

            # Мягкий буст профиля: +0.03 свой институт, +0.02 свой курс; порог — по исходному score.
            if student_profile:
                boosted = []
                for row, score in reranked_rows:
                    inst_id, course = material_meta.get(row.material_id, (None, None))
                    bonus = 0.0
                    if student_profile.get("institute_id") and inst_id == student_profile["institute_id"]:
                        bonus += 0.03
                    if student_profile.get("course") and course == student_profile["course"]:
                        bonus += 0.02
                    boosted.append((row, score, bonus))
                boosted.sort(key=lambda item: item[1] + item[2], reverse=True)
                reranked_rows = [(row, score) for row, score, _bonus in boosted]

            if reranked_rows:
                last_reranked = reranked_rows
                top_step_score = float(reranked_rows[0][1])
                max_rerank_score = (
                    top_step_score
                    if max_rerank_score is None
                    else max(max_rerank_score, top_step_score)
                )

            level_accepted = [
                (row, float(score))
                for row, score in reranked_rows
                if float(score) >= threshold
            ]
            if level_accepted:
                best_accepted = level_accepted
                best_reranked = reranked_rows
                best_applied = level_filters
                best_fallback = level_name
                break

            logger.debug(
                "search/ai: ступень %s дала %d чанков, но все ниже порога %.3f — расширяем",
                level_name,
                len(level_rows),
                threshold,
            )

        return (
            best_accepted,
            best_applied,
            best_fallback,
            (best_reranked or last_reranked),
            max_rerank_score,
        )

    accepted_rows, applied, context_fallback, reranked_candidates, best_rerank_score = (
        await _run_ladder(expanded.embedding_text, expanded.fts_query)
    )

    # Опциональный fallback на LLM-извлечение ключевых слов (по умолчанию ВЫКЛЮЧЕН).
    if not accepted_rows and settings.ai_llm_keyword_fallback:
        llm_kw = await ai_service.extract_search_keywords(q)
        llm_expanded = expand_search_query(llm_kw, alias_map or {})
        (
            accepted_rows,
            applied,
            context_fallback,
            reranked_candidates,
            best_rerank_score,
        ) = await _run_ladder(llm_kw, llm_expanded.fts_query)

    applied_context = applied.as_dict()
    requested_context = requested.as_dict()

    if context_fallback != ("none" if requested.is_empty else "global"):
        logger.debug("search/ai: фильтры дерева %s → ступень %s", requested.key(), context_fallback)

    # Жёсткий Confidence Gate (B-0.4): нет релевантных чанков, досье и статей → 0 вызовов LLM.
    if not accepted_rows and not teachers_ctx and not articles:
        return _RagPreparedContext(
            teachers_ctx=teachers_ctx,
            articles=articles,
            accepted_rows=[],
            top_rows=[],
            sources=[],
            source_items=[],
            context_chunks=[],
            max_source_index=0,
            teacher_ctx="",
            applied_context=applied_context,
            requested_context=requested_context,
            context_fallback="no_confident_context",
            no_confident_context=True,
            reranked_rows=reranked_candidates,
            best_rerank_score=best_rerank_score,
        )

    top_rows = _select_top_rows(
        accepted_rows,
        max_chunks=int(getattr(settings, "ai_rag_top_chunks", 6) or 6),
        max_chars=int(getattr(settings, "ai_rag_max_context_chars", 6000) or 6000),
        max_per_material=int(getattr(settings, "ai_rag_max_chunks_per_material", 3) or 3),
    )
    sources, source_items = _sources_payload(top_rows)
    index_by_material = {item["id"]: item["index"] for item in source_items}
    context_chunks = [
        format_chunk_for_llm(index_by_material.get(r.material_id, pos + 1), r)
        for pos, r in enumerate(top_rows)
    ]
    next_index = len(source_items)
    for article in articles:
        next_index += 1
        context_chunks.append(
            f"[{next_index}] Статья: {article['title']}\n{article['snippet']}"
        )

    return _RagPreparedContext(
        teachers_ctx=teachers_ctx,
        articles=articles,
        accepted_rows=accepted_rows,
        top_rows=top_rows,
        sources=sources,
        source_items=source_items,
        context_chunks=context_chunks,
        max_source_index=next_index,
        teacher_ctx=build_teacher_context(teachers_ctx),
        applied_context=applied_context,
        requested_context=requested_context,
        context_fallback=context_fallback,
        no_confident_context=False,
        reranked_rows=reranked_candidates,
        best_rerank_score=best_rerank_score,
    )


def _static_sse_response(payload: dict, *, cached: bool) -> StreamingResponse:
    meta = {
        "sources": payload.get("sources", []),
        "source_items": payload.get("source_items", []),
        "teachers": payload.get("teachers", []),
        "knowledge_articles": payload.get("knowledge_articles", []),
        "applied_context": payload.get("applied_context", {}),
        "requested_context": payload.get("requested_context", {}),
        "context_fallback": payload.get("context_fallback", "none"),
        "cached": cached,
    }
    answer = str(payload.get("answer") or "")
    done = {
        "answer": answer,
        "llm_provider": payload.get("llm_provider"),
        "citations_valid": list(payload.get("citations_valid", [])),
        "citations_stripped": list(payload.get("citations_stripped", [])),
    }

    async def _gen():
        yield _sse_event("meta", meta)
        if answer:
            yield _sse_event("delta", {"text": answer})
        yield _sse_event("done", done)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/ai/stream")
async def ai_search_stream(
    request: Request,
    q: str = Query(..., min_length=2, max_length=500, description="Ваш вопрос"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    teacher_id: int | None = Query(default=None, ge=1),
    material_type: str | None = Query(
        default=None, description="lecture|lab|test|exam|report|homework|coursework|other"
    ),
):
    """SSE-поток ответа ИИ-поиска: `meta` → `delta` → `done` (или `error`).

    Все сессии БД закрываются ДО создания `StreamingResponse` (инвариант W0-04).
    """
    refused = guard_ai_query(q)
    if refused is not None:
        return _static_sse_response(refused, cached=False)

    anon_token = request.cookies.get(ANON_COOKIE)
    decision = await ai_rate_limiter.check(token=anon_token, ip=_client_ip(request))
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много запросов к ИИ. "
                "Лимит: 10 в час на пользователя, 60 в час на адрес, 300 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    from app.services.subject_alias_cache import (
        resolve_subject_query_sync_cached,
        resolve_subject_redirect,
    )

    if subject_id is not None:
        async with _open_search_db(request) as db:
            subject_id = await resolve_subject_redirect(db, subject_id)

    requested = build_search_filters(
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        material_type=material_type,
    )
    if material_type and requested.material_type is None:
        raise HTTPException(status_code=400, detail=f"Unknown material type: {material_type}")

    norm_res = resolve_subject_query_sync_cached(q)
    cache_q = q
    if norm_res is not None and norm_res.is_pure_subject and norm_res.canonical_name:
        cache_q = norm_res.canonical_name

    async def _fetch_versions() -> tuple[str, str]:
        async with _open_search_db(request) as db:
            lib_ver = await materials_version(db)
            dos_ver = ""
            if settings.ai_teacher_context:
                try:
                    dos_ver = await dossier_version(db)
                except Exception as e:
                    logger.warning("search/ai/stream: версия досье недоступна: %s", e)
            return lib_ver, dos_ver

    epoch_ver, library_ver, dossier_ver = await get_content_versions(
        fetch_db_versions=_fetch_versions,
        redis=redis_client,
        include_dossier=bool(settings.ai_teacher_context),
    )

    async def _fetch_profile(token_hash: str) -> dict | None:
        async with _open_search_db(request) as db:
            return await load_student_profile(db, token_hash)

    student_profile = await get_cached_student_profile(
        anon_token, fetch_profile=_fetch_profile, redis=redis_client
    )
    profile_suffix = profile_cache_suffix(student_profile) or ":p0"
    cache_key = build_ai_cache_key(
        cache_q,
        requested.key(),
        epoch=epoch_ver,
        library_ver=library_ver,
        dossier_ver=dossier_ver,
        profile_suffix=profile_suffix,
    )

    try:
        cached_raw = await redis_client.get(cache_key)
        if cached_raw:
            return _static_sse_response(json.loads(cached_raw), cached=True)
    except Exception as e:
        logger.warning("search/ai/stream: ошибка Redis (чтение): %s", e)

    # Все короткие сессии БД выполняются и закрываются ЗДЕСЬ — ДО старта потока.
    ctx = await _retrieve_rag_context(
        request,
        q,
        requested,
        norm_res=norm_res,
        student_profile=student_profile,
    )
    if ctx.no_confident_context:
        return _static_sse_response(_build_no_confident_payload(ctx), cached=False)

    meta_payload = {
        "sources": ctx.sources,
        "source_items": ctx.source_items,
        "teachers": _teachers_payload(ctx.teachers_ctx),
        "knowledge_articles": [
            {"id": a["id"], "title": a["title"], "url": a["url"]} for a in ctx.articles
        ],
        "applied_context": ctx.applied_context,
        "requested_context": ctx.requested_context,
        "context_fallback": ctx.context_fallback,
        "cached": False,
    }
    student_ctx_line = profile_context_line(student_profile)

    async def _stream_gen():
        yield _sse_event("meta", meta_payload)
        parts: list[str] = []
        stream_fn = getattr(ai_service, "ask_llm_stream", None)
        try:
            if stream_fn is not None:
                async for piece in stream_fn(
                    q,
                    ctx.context_chunks,
                    extra_instructions=ctx.teacher_ctx or None,
                    student_context=student_ctx_line,
                ):
                    text_piece = str(piece or "")
                    if text_piece:
                        parts.append(text_piece)
                        yield _sse_event("delta", {"text": text_piece})
            else:
                full = await ai_service.ask_llm(
                    q,
                    ctx.context_chunks,
                    extra_instructions=ctx.teacher_ctx or None,
                    student_context=student_ctx_line,
                )
                text_piece = str(full or "")
                if text_piece:
                    parts.append(text_piece)
                    yield _sse_event("delta", {"text": text_piece})
        except Exception as exc:  # noqa: BLE001 — не утекаем стеками/секретами наружу
            logger.warning("search/ai/stream: ошибка генерации: %s", type(exc).__name__)
            yield _sse_event(
                "error",
                {"message": "Не удалось завершить генерацию ответа. Попробуйте повторить запрос."},
            )
            return

        raw_answer = sanitize_ai_answer("".join(parts))
        cit = validate_citations(raw_answer, max_source_index=ctx.max_source_index)
        final_answer = cit.cleaned_answer
        llm_prov = provider_used()

        cache_payload = {
            "answer": final_answer,
            "llm_provider": llm_prov,
            "sources": ctx.sources,
            "source_items": ctx.source_items,
            "citations_valid": list(cit.valid_indices),
            "citations_stripped": list(cit.invalid_indices),
            "teachers": meta_payload["teachers"],
            "knowledge_articles": meta_payload["knowledge_articles"],
            "applied_context": ctx.applied_context,
            "requested_context": ctx.requested_context,
            "context_fallback": ctx.context_fallback,
            "debug_context": [
                {
                    "rerank_score": round(float(score), 4),
                    "text": strip_chunk_header(r.content)[:300],
                }
                for r, score in ctx.accepted_rows[: len(ctx.top_rows)]
            ]
            if settings.ai_debug_context
            else [],
        }
        try:
            await redis_client.set(
                cache_key, json.dumps(cache_payload), ex=AI_ANSWER_TTL_SECONDS
            )
        except Exception as e:
            logger.warning("search/ai/stream: ошибка Redis (запись): %s", e)

        yield _sse_event(
            "done",
            {
                "answer": final_answer,
                "llm_provider": llm_prov,
                "citations_valid": list(cit.valid_indices),
                "citations_stripped": list(cit.invalid_indices),
            },
        )

    return StreamingResponse(
        _stream_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
