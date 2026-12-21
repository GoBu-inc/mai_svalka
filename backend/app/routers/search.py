import asyncio
import inspect
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import case, func, or_, select, text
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
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.material_types import normalize_material_type
from ..services.privacy import public_tags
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


def _sources_payload(rows: list) -> tuple[list[str], list[dict]]:
    """Упорядоченная дедупликация источников: `sources` (названия) + `source_items` (id).

    Раньше `sources = list({...})` отдавал случайный порядок, а id материала
    вообще не было — плашки источников нельзя было сделать ссылками на `/m/:id`.
    """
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
            source_items.append({"id": int(material_id), "title": title})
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
    score_expr = 0

    if discipline:
        # P2-5: спецсимволы LIKE экранируем — `q=%` не должен вернуть всю базу.
        cond = Material.discipline.ilike(contains_pattern(discipline), escape=LIKE_ESCAPE)
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)
    if teacher:
        cond = Material.teacher.ilike(contains_pattern(teacher), escape=LIKE_ESCAPE)
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)
    if institute:
        cond = Material.institute.ilike(contains_pattern(institute), escape=LIKE_ESCAPE)
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)
    if course:
        cond = Material.course == course
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)
    if semester:
        cond = Material.semester == semester
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)
    if normalized_type:
        cond = Material.type == normalized_type
        filter_conditions.append(cond)
        score_expr += case((cond, 1), else_=0)

    fallback_message = None

    if filter_conditions:
        stmt = stmt.where(or_(*filter_conditions))
        stmt = stmt.add_columns(score_expr.label("match_score"))
        stmt = stmt.order_by(text("match_score DESC"), Material.created_at.desc())
        fallback_message = "Показаны наиболее подходящие варианты (не по всем фильтрам есть точное совпадение)."
    else:
        if search_query:
            stmt = stmt.order_by(text("ts_rank(search_tsv, to_tsquery('russian', :q)) DESC").bindparams(q=search_query))
        else:
            stmt = stmt.order_by(Material.created_at.desc())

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
            fallback_message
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
        resolve_subject_query,
        resolve_subject_query_sync_cached,
        resolve_subject_redirect,
    )
    from app.services.subject_normalizer import SHORT_ACADEMIC_TERMS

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
        # Короткая сессия БД №1 (W0-04, P0-03): досье преподавателей, статьи и alias_map.
        # Открывается только на cache-miss; все результаты — простые словари/списки.
        teachers_ctx: list[dict] = []
        articles: list[dict] = []
        resolved_norm = norm_res
        async with _open_search_db(request) as db:
            if resolved_norm is None or resolved_norm.match_kind == "none":
                try:
                    resolved_norm = await resolve_subject_query(db, q, trgm_threshold=0.62)
                except Exception as e:
                    logger.warning("search/ai: резолв синонимов недоступен: %s", e)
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

        # Вне БД (Этап 1): при точном/токенном локальном совпадении предмета (W2-04, C.2 §2.3)
        # ПРОПУСКАЕМ отдельный LLM-вызов `extract_search_keywords(q)` (-1 вызов, -1..5 с).
        if resolved_norm is not None and resolved_norm.skip_llm_keywords and resolved_norm.fts_terms:
            search_keywords = " ".join(resolved_norm.fts_terms)
        else:
            search_keywords = await ai_service.extract_search_keywords(q)
        query_vector = await run_ml_inference(ai_service.get_embedding, search_keywords)

        # 2. ОЧИСТКА ОТ СТОП-СЛОВ (с сохранением коротких учебных терминов: БД, ОС, ДЗ, ЛР, C++…)
        STOP_WORDS = {"что", "такое", "как", "где", "когда", "почему", "зачем", "это", "в", "на", "и", "с", "по", "для", "из", "от", "до", "не", "ни", "но", "или", "а", "же", "бы", "ли", "то", "так", "вы", "мы", "они", "она", "оно"}
        words = re.findall(r'c\+\+|c#|\.net|[а-яА-ЯёЁa-zA-Z0-9]+', search_keywords.lower().replace("ё", "е"))
        fts_words = [
            w for w in words
            if w not in STOP_WORDS and (len(w) > 2 or w in SHORT_ACADEMIC_TERMS)
        ]
        if not fts_words:
            fts_words = [w for w in words if len(w) > 2 or w in SHORT_ACADEMIC_TERMS]

        fts_query = " OR ".join(fts_words) if fts_words else "ничего"

        # Короткая сессия БД №2 (W0-04, P0-03): лестница поиска чанков + мета профиля.
        rows: list[_ChunkRow] = []
        material_meta: dict[int, tuple[int | None, int | None]] = {}
        applied = requested
        context_fallback = "none" if requested.is_empty else "global"
        async with _open_search_db(request) as db:
            # W3-01 (B-4.3): точный обход partial HNSW halfvec(1024) с фильтрацией по scope.
            await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
            await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            for level_filters, level_name in filter_levels(requested):
                sql_text, sql_params = build_chunk_search_sql(level_filters)
                attempt = await db.execute(
                    text(sql_text), {**sql_params, "vec": str(query_vector), "fts_q": fts_query}
                )
                attempt_rows = attempt.all()
                if attempt_rows:
                    rows = [
                        _ChunkRow(
                            material_id=int(r.material_id),
                            title=str(r.title or ""),
                            content=str(r.content or ""),
                            score=float(r.score or 0.0),
                        )
                        for r in attempt_rows
                    ]
                    applied = level_filters
                    context_fallback = level_name
                    break
            if student_profile and rows:
                material_meta = await material_context(db, [r.material_id for r in rows])

        if context_fallback != ("none" if requested.is_empty else "global"):
            logger.debug("search/ai: фильтры дерева %s → ступень %s", requested.key(), context_fallback)

        applied_context = applied.as_dict()
        requested_context = requested.as_dict()

        # Заглушка только если пусты ВСЕ источники: чанки, досье преподавателей и статьи.
        if not rows and not teachers_ctx and not articles:
            return {
                "answer": "В базе нет информации по этому запросу.",
                "sources": [],
                "source_items": [],
                "teachers": _teachers_payload(teachers_ctx),
                "knowledge_articles": [
                    {"id": a["id"], "title": a["title"], "url": a["url"]} for a in articles
                ],
                "applied_context": applied_context,
                "requested_context": requested_context,
                "context_fallback": context_fallback,
                # LLM не вызывался — провайдера нет.
                "llm_provider": None,
            }

        # Вне БД (Этап 2): реранкер (PyTorch в пуле потоков) и генерация ответа (LLM).
        top_rows: list[_ChunkRow] = []
        accepted_rows: list[tuple[_ChunkRow, float]] = []
        if rows:
            pairs = [[q, r.content] for r in rows]
            rerank_scores = await run_ml_inference(_predict_rerank, pairs)
            reranked_rows = sorted(zip(rows, rerank_scores), key=lambda x: x[1], reverse=True)

            # Мягкий буст профиля: +0.03 за «свой» институт, +0.02 за «свой» курс.
            # Порог релевантности ниже считается по исходному score — «чужие»
            # материалы не отсекаются, просто идут после своих.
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

            # Порог релевантности: без него на вопрос без совпадений в документах
            # («Кто такой светлый джедай?») в источники попадал случайный PDF по физике.
            threshold = float(settings.ai_rerank_min_score)
            accepted_rows = [
                (row, float(score)) for row, score in reranked_rows if float(score) >= threshold
            ]
            dropped = len(reranked_rows) - len(accepted_rows)
            if dropped:
                logger.debug("search/ai: реранк отбросил %d чанков ниже порога %.3f", dropped, threshold)

            # Берем ТОП-3 релевантных (исправлен баг, раньше было 5)
            top_rows = [row for row, _score in accepted_rows[:3]]
            logger.debug("search/ai: реранкер отобрал %d кусков из %d кандидатов", len(top_rows), len(rows))
        else:
            # Чанков нет, но есть досье/статьи: отвечаем по ним, без реранкера.
            logger.debug("search/ai: чанков в библиотеке нет — отвечаем по досье и статьям")

        # 5. Формируем контекст и отправляем в LLM (DeepSeek)
        context_chunks = [
            f"Источник: {r.title}\nТекст фрагмента:\n{r.content}"
            for r in top_rows
        ]

        for article in articles:
            context_chunks.append(f"Источник (статья): {article['title']}\n{article['snippet']}")

        teacher_ctx = build_teacher_context(teachers_ctx)
        answer = await ai_service.ask_llm(
            q,
            context_chunks,
            extra_instructions=teacher_ctx or None,
            student_context=profile_context_line(student_profile),
        )
        # Пакет C: выходная проверка ответа LLM перед возвратом и записью в кэш.
        answer = sanitize_ai_answer(answer)
        sources, source_items = _sources_payload(top_rows)

        result = {
            "answer": answer,
            # Какой провайдер реально ответил в ЭТОМ запросе (contextvars — без гонки
            # между параллельными /search/ai): "deepseek" | None.
            "llm_provider": provider_used(),
            "sources": sources,
            # Аддитивно: те же источники, но с id материала → кликабельные ссылки на /m/:id.
            "source_items": source_items,
            "teachers": _teachers_payload(teachers_ctx),
            "knowledge_articles": [
                {"id": a["id"], "title": a["title"], "url": a["url"]} for a in articles
            ],
            "applied_context": applied_context,
            "requested_context": requested_context,
            "context_fallback": context_fallback,
            # Служебный блок с сырыми чанками — только для отладки (AI_DEBUG_CONTEXT).
            "debug_context": [
                {
                    "rerank_score": round(float(score), 4),
                    "text": r.content[:300]
                } for r, score in accepted_rows[:3]
            ] if settings.ai_debug_context else []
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
