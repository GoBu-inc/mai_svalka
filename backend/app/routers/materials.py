"""Материалы: каталог, карточка, скачивание файлов, переиндексация.

Изменения относительно исходной версии (доводка перед Фазой 4 UI):
* появился `GET /materials` — каталог с фильтрами и пагинацией (раньше был только POST);
* `status`/`error_message` отдаются наружу — UI видит `failed`/`processing`;
* скачивание собирает RFC 6266-заголовок (`filename*` + ASCII-фолбэк) и считает
  `downloads`;
* `PATCH`/`reprocess` закрыты `require_admin` (раньше править мог кто угодно);
* переиндексация ставит в очередь любой поддерживаемый формат, а не только PDF.
"""
import asyncio
import hashlib
import logging
import re
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import Float, Integer, column, func, or_, select, text, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.background import BackgroundTask

from .. import storage
from ..auth import COOKIE as ANON_COOKIE
from ..config import settings
from ..db import SessionLocal, get_db
from ..deps import is_admin_token, require_admin
from ..models import Material, MaterialFile
from ..redis_client import AsyncRedisProxy
from ..schemas import MaterialFileOut, MaterialListOut, MaterialOut, MaterialPageOut
from ..services.text_safety import NulSafeModel
from ..services import extractors
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.downloads import build_public_download_filename, content_disposition
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.material_types import normalize_material_type
from ..services.materials_service import (
    create_material_record,
    normalize_course,
    normalize_semester,
    resolve_material_links,
)
from ..services.outbox import stage_index_material
from ..worker_relay import drain_outbox_best_effort
from ..services.privacy import (
    is_anonymous_material,
    public_tags,
    sanitize_filename,
)
from ..services.public_sanitize import (
    format_indexing_notice,
    resolve_public_material_error,
    sanitize_public_error_message,
    sanitize_vision_summary,
)
from ..services.query_expansion import expand_search_query
from ..services.rate_limit import client_ip
from ..services.search_guard import guard_search_query
from ..services.tg_identity import hash_token

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/materials", tags=["materials"])

#: Размер чанка при отдаче файла из MinIO клиенту.
DOWNLOAD_CHUNK_BYTES = 64 * 1024

#: Дедупликация просмотров материала (M-9): Redis-ключ с TTL на IP+cookie (общий пул).
_view_redis = AsyncRedisProxy()

STATUSES = ("processing", "ready", "failed")
#: Единственный MIME, который отдаём `inline` (PDF читается в браузере).
INLINE_MIME = "application/pdf"

# Студенческие сокращения → основы слов для русского FTS.
# «методичка» в базе не встречается, а «Методические указания…» — да: без
# расширения запроса `plainto_tsquery('russian', 'методичка')` не находит ничего.
QUERY_SYNONYMS: dict[str, str] = {
    "методичк": "методическ",
    "методич": "методическ",
    "лаба": "лабораторн",
    "лабы": "лабораторн",
    "лабе": "лабораторн",
    "лабу": "лабораторн",
    "лаб": "лабораторн",
    "лабораторк": "лабораторн",
    "курсач": "курсов",
    "курсовик": "курсов",
    "курсов": "курсов",
    "домашк": "домашн",
    "домашн": "домашн",
    "дз": "домашн",
    "лекц": "лекци",
    "лекция": "лекци",
    "лекции": "лекци",
    "шпор": "билет",
    "билеты": "билет",
}


def _expand_query_terms(raw: str) -> list[str]:
    """Дополнительные основы для FTS: «методичка» → «методическ», «лаба» → «лабораторн»."""
    words = re.findall(r"[а-яёa-z0-9]+", raw.lower().replace("ё", "е"))
    extra: list[str] = []
    for word in words:
        for stem, token in QUERY_SYNONYMS.items():
            if word.startswith(stem) and token not in extra:
                extra.append(token)
    return extra


class MaterialUpdate(NulSafeModel):
    title: str | None = None
    description: str | None = None
    discipline: str | None = None
    institute: str | None = None
    course: int | None = None
    semester: int | None = None
    teacher: str | None = None
    type: str | None = None
    # Явная привязка к дереву знаний (альтернатива текстовым полям).
    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None


def _to_list(m: Material, chunk_count: int | None = None) -> MaterialListOut:
    resolved_chunks = int(getattr(m, "chunk_count", 0) or 0) if chunk_count is None else int(chunk_count or 0)
    return MaterialListOut(
        id=m.id,
        title=m.title,
        teacher=m.teacher or "",
        discipline=m.discipline or "",
        institute=m.institute or "",
        type=m.type,
        tags=public_tags(m.tags or []),
        score=m.score or 0,
        downloads=m.downloads or 0,
        status=m.status or "ready",
        course=m.course,
        created_at=m.created_at,
        chunk_count=resolved_chunks,
        source_kind=getattr(m, "source_kind", None) or "digital",
        page_count=getattr(m, "page_count", None),
        indexing_notice_code=getattr(m, "indexing_notice_code", None),
    )


async def _chunk_counts(db: AsyncSession, material_ids: list[int]) -> dict[int, int]:
    """Один запрос: `material_id → число чанков` (для бейджа «Скан без текста»)."""
    if not material_ids:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT material_id, count(*) FROM document_chunks "
                "WHERE material_id = ANY(:ids) GROUP BY material_id"
            ),
            {"ids": material_ids},
        )
    ).all()
    return {int(mid): int(count) for mid, count in rows}


async def _increment_downloads(material_id: int) -> None:
    """M-8: +1 к `downloads` ПОСЛЕ того, как файл полностью отдан клиенту.

    W1-03 (B-4.4): сырой SQL не триггерит `onupdate=func.now()` на `materials.updated_at`.
    """
    try:
        async with SessionLocal() as session:
            await session.execute(
                text("UPDATE materials SET downloads = downloads + 1 WHERE id = :id"),
                {"id": material_id},
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — счётчик не должен ломать скачивание
        logger.warning("materials: не удалось увеличить downloads для %s: %s", material_id, exc)


async def _should_count_view(mid: int, request: Request) -> bool:
    """M-9: один просмотр на IP+cookie за `VIEW_DEDUP_SECONDS` (Redis NX + TTL).

    Redis недоступен → считаем просмотр (лучше завысить, чем потерять счётчик).
    """
    token = request.cookies.get("anon_token") or ""
    ident = f"{client_ip(request) or ''}|{token[:24]}"
    key = f"mv:{mid}:{hashlib.sha256(ident.encode()).hexdigest()[:16]}"
    try:
        created = await _view_redis.set(
            key, "1", ex=max(1, int(settings.view_dedup_seconds)), nx=True
        )
        return bool(created)
    except Exception as exc:  # noqa: BLE001
        logger.debug("materials: Redis view-dedup недоступен для %s: %s", mid, exc)
        return True


#: Статусы санитайзера, при которых публичное скачивание и превью строго запрещены (fail-closed).
_BLOCKED_SANITIZATION_STATUSES = frozenset({"pending", "failed", "manual_review"})
#: Статусы санитайзера, разрешённые для публичной отдачи WebP-превью.
_ALLOWED_PREVIEW_SANITIZATION_STATUSES = frozenset({"clean", "skipped_official", "legacy"})


def _build_materials_relevance_order(
    *,
    q_text: str,
    fts_query: str | None = None,
    plain_text: str | None = None,
    matched_subject_id: int | None = None,
    canon_lower: str | None = None,
    scope_subq=None,
):
    """Строит SQL-выражение релевантности для `GET /materials?sort=relevance` (W3-03 / P1-18).

    При совпадении с предметом/заголовком даётся сильный буст; при наличии
    `scope_subq` применимость добавляется мягким аддитивным бонусом без потери `total`.
    """
    q_lower = str(q_text or "").strip().lower()
    params: dict[str, object] = {
        "rel_q_lower": q_lower,
        "rel_q_pat": contains_pattern(q_lower),
    }
    terms: list[str] = [
        "CASE WHEN lower(coalesce(materials.title, '')) = :rel_q_lower THEN 10.0 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.title, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 3.0 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.discipline, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
        "CASE WHEN lower(coalesce(materials.teacher, '')) LIKE :rel_q_pat ESCAPE '\\' THEN 3.5 ELSE 0.0 END",
        "2.5 * similarity(lower(coalesce(materials.title, '')), :rel_q_lower)",
    ]
    if matched_subject_id is not None:
        terms.append("CASE WHEN materials.subject_id = :rel_sid THEN 5.0 ELSE 0.0 END")
        params["rel_sid"] = int(matched_subject_id)
    canon_clean = str(canon_lower or "").strip().lower()
    if canon_clean and canon_clean != q_lower:
        params["rel_canon_lower"] = canon_clean
        params["rel_canon_pat"] = contains_pattern(canon_clean)
        terms.extend(
            [
                "CASE WHEN lower(coalesce(materials.title, '')) = :rel_canon_lower THEN 9.0 ELSE 0.0 END",
                "CASE WHEN lower(coalesce(materials.title, '')) LIKE :rel_canon_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
                "CASE WHEN lower(coalesce(materials.discipline, '')) LIKE :rel_canon_pat ESCAPE '\\' THEN 2.5 ELSE 0.0 END",
                "1.5 * similarity(lower(coalesce(materials.title, '')), :rel_canon_lower)",
            ]
        )
    if fts_query:
        params["rel_fts_q"] = fts_query
        terms.extend(
            [
                "CASE WHEN to_tsvector('russian', coalesce(materials.title, '')) @@ to_tsquery('russian', :rel_fts_q) THEN 3.5 ELSE 0.0 END",
                "CASE WHEN to_tsvector('russian', coalesce(materials.discipline, '')) @@ to_tsquery('russian', :rel_fts_q) THEN 2.0 ELSE 0.0 END",
                "4.0 * ts_rank_cd(materials.search_tsv, to_tsquery('russian', :rel_fts_q), 32)",
                "0.25 * LEAST(ts_rank_cd(materials.search_tsv, to_tsquery('russian', :rel_fts_q)), 10.0)",
            ]
        )
    plain_clean = str(plain_text or "").strip()
    if plain_clean:
        params["rel_plain_q"] = plain_clean
        terms.extend(
            [
                "CASE WHEN to_tsvector('russian', coalesce(materials.title, '')) @@ plainto_tsquery('russian', :rel_plain_q) THEN 2.0 ELSE 0.0 END",
                "2.0 * ts_rank_cd(materials.search_tsv, plainto_tsquery('russian', :rel_plain_q), 32)",
            ]
        )
    sql_expr = "(" + " + ".join(terms) + ")"
    if scope_subq is not None:
        # Алиас подзапроса применимости в list_materials — `_ms`.
        sql_expr = (
            f"({sql_expr} + "
            "CASE _ms.rank_tier WHEN 1 THEN 1.2 WHEN 2 THEN 0.8 WHEN 3 THEN 0.4 ELSE 0.0 END + "
            "COALESCE(_ms.relevance_score, 0.0) * 0.3)"
        )
    return text(f"{sql_expr} DESC").bindparams(**params)


def _to_out(m: Material, *, user_vote: int = 0) -> MaterialOut:
    anonymous = is_anonymous_material(m.tags)
    files_out: list[MaterialFileOut] = []
    for f in m.files:
        dl_name, ext = build_public_download_filename(m, f)
        if anonymous:
            public_name = dl_name
            public_url = f"/api/materials/files/{f.id}/download"
        else:
            public_name = sanitize_filename(f.filename) if f.filename else dl_name
            if not public_name or public_name.startswith("Учебный_материал"):
                public_name = f.filename or dl_name
            public_url = f"/api/materials/download/{f.storage_key}"
        files_out.append(
            MaterialFileOut(
                id=f.id,
                filename=public_name,
                size=f.size,
                mime_type=f.mime_type,
                url=public_url,
                download_filename=dl_name,
                ext=ext,
                preview_status=str(getattr(f, "preview_status", None) or "none"),
                preview_pages=int(getattr(f, "preview_pages", None) or 0),
            )
        )
    notice_code = getattr(m, "indexing_notice_code", None)
    notice_text = format_indexing_notice(notice_code)
    public_error = resolve_public_material_error(
        status=m.status, indexing_notice_code=notice_code
    )
    return MaterialOut(
        id=m.id, title=m.title, description=m.description,
        discipline=m.discipline, institute=m.institute,
        course=m.course, semester=m.semester, teacher=m.teacher,
        type=m.type, tags=public_tags(m.tags), score=m.score, views=m.views,
        downloads=m.downloads, created_at=m.created_at,
        institute_id=m.institute_id, subject_id=m.subject_id, teacher_id=m.teacher_id,
        status=m.status or "ready",
        error_message=public_error,
        source_kind=getattr(m, "source_kind", None) or "digital",
        page_count=getattr(m, "page_count", None),
        title_source=getattr(m, "title_source", None) or "legacy",
        vision_summary=sanitize_vision_summary(getattr(m, "vision_summary", None)),
        chunk_count=int(getattr(m, "chunk_count", 0) or 0),
        indexing_notice_code=notice_code,
        indexing_notice=notice_text,
        updated_at=m.updated_at,
        user_vote=int(user_vote),
        files=files_out,
    )

@router.post(
    "",
    response_model=MaterialOut,
    status_code=201,
    dependencies=[Depends(require_admin)],
    summary="Админская загрузка материала (публичная загрузка — только /ugc/materials)",
)
async def create_material(
    title: str = Form(..., min_length=1, max_length=200),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    semester: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    tags: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """Загрузка материала напрямую — **только админ** (`X-Admin-Token`).

    Фаза 24 (Б1, аудит P0-1): раньше это был публичный легаси-роут, и любой
    анонимный клиент мог создать материал сразу `approved`, минуя все 5 слоёв
    UGC-защиты (`ingest_ugc`: magic bytes/бомбы, EXIF, dHash-дедуп, ПДн-санитайзер,
    карантин `pending`). Фронтенд и бот этот роут не используют (там
    `/ugc/materials` и `/internal/ugc/materials`), поэтому он закрыт `require_admin`
    (без токена — 403), лимит файлов и `title ≤ 200` сохранены.
    """
    max_files = max(1, int(settings.max_upload_files))
    if len(files or []) > max_files:
        raise HTTPException(
            status_code=400,
            detail=f"За одну загрузку можно приложить не больше {max_files} файлов",
        )

    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    limit_bytes = max(1, settings.max_upload_mb) * 1024 * 1024
    total_limit = max(1, settings.max_upload_request_mb) * 1024 * 1024

    payload: list[tuple[str, bytes, str]] = []
    total_bytes = 0
    for f in files or []:
        # H-4: потоковое чтение блоками с лимитом на файл (без `await f.read()`
        # целиком) и суммарным лимитом на запрос.
        buffer = bytearray()
        while True:
            chunk = await f.read(1024 * 1024)
            if not chunk:
                break
            buffer.extend(chunk)
            if len(buffer) > limit_bytes:
                raise HTTPException(
                    413,
                    f"Файл {f.filename or 'file.bin'} больше {settings.max_upload_mb} МБ",
                )
        total_bytes += len(buffer)
        if total_bytes > total_limit:
            raise HTTPException(
                413,
                f"Суммарный размер файлов больше {settings.max_upload_request_mb} МБ",
            )
        payload.append(
            (
                f.filename or "file.bin",
                bytes(buffer),
                f.content_type or "application/octet-stream",
            )
        )

    saved = await create_material_record(
        db,
        title=title,
        description=description,
        discipline=discipline,
        institute=institute,
        course=normalize_course(course),
        semester=normalize_semester(semester),
        teacher=teacher,
        type_=type,
        tags=tag_list,
        uploader_hash=None,
        files=payload,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        uploader_kind="admin",
        title_source="manual",
    )

    result = await db.execute(
        select(Material).where(Material.id == saved.material_id).options(selectinload(Material.files))
    )
    return _to_out(result.scalar_one())


@router.get("", response_model=MaterialPageOut, summary="Каталог материалов (фильтры + пагинация)")
async def list_materials(
    q: str | None = Query(default=None, max_length=200, description="поиск по названию/описанию/автору"),
    status: str | None = Query(default=None, description="ready|processing|failed"),
    type: str | None = Query(default=None, description="lecture|lab|test|exam|report|homework|coursework|other"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    no_subject: bool = Query(
        default=False,
        description="только материалы института без предмета (subject_id IS NULL)",
    ),
    teacher_id: int | None = Query(default=None, ge=1),
    group_id: int | None = Query(default=None, ge=1),
    scope_mode: str = Query(
        default="applicable",
        pattern="^(applicable|origin_only|shared_only)$",
        description="applicable|origin_only|shared_only",
    ),
    include_all_institutes: bool = Query(
        default=False,
        description="включить материалы Уровня 4 (general_mai)",
    ),
    course: int | None = Query(default=None, ge=1, le=6),
    sort: Literal["relevance", "created_at", "score", "downloads"] | None = Query(
        default=None,
        description="Сортировка: relevance|created_at|score|downloads",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    include_pending: bool = Query(
        default=False, description="показать карантин (только с X-Admin-Token)"
    ),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    """Лента/каталог для UI: единственный эндпоинт материалов с `total/page/page_size`.

    По умолчанию отдаются только `moderation_status='approved'`: студенческие
    загрузки в карантине не видны публично. Админ с токеном может запросить
    `include_pending=true`.
    """
    if q and guard_search_query(q) is not None:
        return MaterialPageOut(items=[], total=0, page=page, page_size=page_size)

    has_q = bool(q and q.strip())
    effective_sort = sort or ("relevance" if has_q else "created_at")

    stmt = select(Material)
    if not (include_pending and is_admin_token(x_admin_token)):
        stmt = stmt.where(Material.moderation_status == "approved")

    if status:
        if status not in STATUSES:
            raise HTTPException(400, f"Unknown status: {status}")
        stmt = stmt.where(Material.status == status)
    if type:
        normalized = normalize_material_type(type)
        if normalized is None:
            raise HTTPException(400, f"Unknown material type: {type}")
        stmt = stmt.where(Material.type == normalized)
    is_admin_pending = bool(include_pending and is_admin_token(x_admin_token))
    scope_subq = None
    if institute_id is not None:
        from app.services.material_scope import (
            build_institute_material_ids_sql,
            is_applicability_scope_enabled,
        )

        if is_applicability_scope_enabled() and not is_admin_pending:
            scope_sql = build_institute_material_ids_sql(
                scope_mode=scope_mode,  # type: ignore[arg-type]
                include_all_institutes=include_all_institutes,
                group_id=group_id,
            )
            params_scope: dict = {"scope_inst_id": institute_id}
            if group_id is not None and scope_mode == "applicable":
                params_scope["scope_group_id"] = group_id
            scope_subq = (
                text(scope_sql)
                .columns(
                    column("material_id", Integer),
                    column("rank_tier", Integer),
                    column("relevance_score", Float),
                )
                .bindparams(**params_scope)
                .subquery("_ms")
            )
            stmt = stmt.join(scope_subq, Material.id == scope_subq.c.material_id)
        else:
            stmt = stmt.where(Material.institute_id == institute_id)
    elif group_id is not None and not is_admin_pending:
        from app.services.material_scope import (
            build_group_only_material_ids_sql,
            is_applicability_scope_enabled,
        )

        if is_applicability_scope_enabled():
            g_sql = build_group_only_material_ids_sql()
            scope_subq = (
                text(g_sql)
                .columns(
                    column("material_id", Integer),
                    column("rank_tier", Integer),
                    column("relevance_score", Float),
                )
                .bindparams(scope_group_id=group_id)
                .subquery("_ms")
            )
            stmt = stmt.join(scope_subq, Material.id == scope_subq.c.material_id)
    if subject_id is not None:
        from app.services.subject_alias_cache import resolve_subject_redirect

        subject_id = await resolve_subject_redirect(db, subject_id)
        stmt = stmt.where(Material.subject_id == subject_id)
    if no_subject:
        # Карточка «Без предмета (N)» в дереве знаний (P1-3).
        stmt = stmt.where(Material.subject_id.is_(None))
    if teacher_id is not None:
        stmt = stmt.where(Material.teacher_id == teacher_id)
    if course is not None:
        stmt = stmt.where(Material.course == course)

    rel_q_text: str | None = None
    rel_fts_query: str | None = None
    rel_plain_text: str | None = None
    rel_matched_subject_id: int | None = None
    rel_canon_lower: str | None = None

    if has_q:
        from app.services.subject_alias_cache import resolve_subject_query

        raw = q.strip()
        norm_res = await resolve_subject_query(db, raw, trgm_threshold=0.62)
        if norm_res.is_pure_subject and norm_res.subject_id is not None and norm_res.canonical_name:
            # Канонический запрос для эквивалентности «матан» == «матанализ» == «математический анализ».
            # W3-01 (P1-13): UNION-кандидаты вместо OR — планировщик выбирает GIN/trgm индексы.
            canon_pattern = contains_pattern(norm_res.canonical_name)
            canon_terms = list(dict.fromkeys(norm_res.fts_terms))
            safe_canon_terms = [t for t in canon_terms if re.fullmatch(r"[a-zа-я0-9]+", t)]
            canon_branches = [
                select(Material.id).where(Material.subject_id == norm_res.subject_id),
                select(Material.id).where(Material.title.ilike(canon_pattern, escape=LIKE_ESCAPE)),
                select(Material.id).where(Material.discipline.ilike(canon_pattern, escape=LIKE_ESCAPE)),
            ]
            canon_fts: str | None = None
            if safe_canon_terms:
                canon_fts = " & ".join(safe_canon_terms)
                canon_branches.append(
                    select(Material.id).where(
                        text("search_tsv @@ to_tsquery('russian', :fts_q)").bindparams(fts_q=canon_fts)
                    )
                )
            q_candidates = union(*canon_branches).subquery("q_candidates")
            stmt = stmt.where(Material.id.in_(select(q_candidates.c.id)))

            # Канонические параметры ранжирования гарантируют 1:1 порядок для синонимов.
            rel_q_text = norm_res.canonical_name
            rel_plain_text = norm_res.canonical_name
            rel_fts_query = canon_fts
            rel_matched_subject_id = norm_res.subject_id
            rel_canon_lower = norm_res.canonical_name.lower()
        else:
            # P2-5: `%` и `_` экранируются, иначе `q=%` возвращал всю базу.
            # W3-01 (P1-13): UNION-кандидаты вместо OR — планировщик выбирает GIN/trgm индексы.
            pattern = contains_pattern(raw)
            words = re.findall(r"[а-яёa-z0-9]+", raw.lower().replace("ё", "е"))[:8]
            q_branches = [
                select(Material.id).where(Material.title.ilike(pattern, escape=LIKE_ESCAPE)),
                select(Material.id).where(Material.teacher.ilike(pattern, escape=LIKE_ESCAPE)),
                select(Material.id).where(Material.discipline.ilike(pattern, escape=LIKE_ESCAPE)),
            ]
            if norm_res.subject_id is not None:
                q_branches.append(
                    select(Material.id).where(Material.subject_id == norm_res.subject_id)
                )
            # Русский FTS с расширением студенческих сокращений и синонимов предметов.
            fts_terms = [
                t
                for t in dict.fromkeys(
                    words + _expand_query_terms(raw) + list(norm_res.fts_terms)
                )
                if re.fullmatch(r"[a-zа-я0-9]+", t)
            ][:10]
            if fts_terms:
                fts_query = " | ".join(fts_terms)
                q_branches.append(
                    select(Material.id).where(
                        text("search_tsv @@ to_tsquery('russian', :fts_q)").bindparams(
                            fts_q=fts_query
                        )
                    )
                )
            q_candidates = union(*q_branches).subquery("q_candidates")
            stmt = stmt.where(Material.id.in_(select(q_candidates.c.id)))

            expanded = expand_search_query(raw, pre_resolved=norm_res)
            rank_fts_terms = [
                t
                for t in dict.fromkeys(list(fts_terms) + list(expanded.fts_terms))
                if re.fullmatch(r"[a-zа-я0-9]+", t)
            ][:10]
            rel_q_text = raw
            rel_plain_text = raw
            rel_fts_query = " | ".join(rank_fts_terms) if rank_fts_terms else None
            rel_matched_subject_id = norm_res.subject_id
            rel_canon_lower = norm_res.canonical_name.lower() if norm_res.canonical_name else None

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()

    if effective_sort == "relevance":
        if has_q and rel_q_text:
            rel_order = _build_materials_relevance_order(
                q_text=rel_q_text,
                fts_query=rel_fts_query,
                plain_text=rel_plain_text,
                matched_subject_id=rel_matched_subject_id,
                canon_lower=rel_canon_lower,
                scope_subq=scope_subq,
            )
            order_clauses = (
                rel_order,
                Material.score.desc(),
                Material.downloads.desc(),
                Material.created_at.desc(),
                Material.id.desc(),
            )
        elif scope_subq is not None:
            order_clauses = (
                scope_subq.c.rank_tier.asc(),
                scope_subq.c.relevance_score.desc(),
                Material.score.desc(),
                Material.downloads.desc(),
                Material.created_at.desc(),
                Material.id.desc(),
            )
        else:
            order_clauses = (
                Material.score.desc(),
                Material.downloads.desc(),
                Material.created_at.desc(),
                Material.id.desc(),
            )
    elif effective_sort == "score":
        order_clauses = (
            Material.score.desc(),
            Material.downloads.desc(),
            Material.created_at.desc(),
            Material.id.desc(),
        )
    elif effective_sort == "downloads":
        order_clauses = (
            Material.downloads.desc(),
            Material.score.desc(),
            Material.created_at.desc(),
            Material.id.desc(),
        )
    else:
        order_clauses = (
            Material.created_at.desc(),
            Material.id.desc(),
        )

    rows = (
        await db.execute(
            stmt.order_by(*order_clauses)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return MaterialPageOut(
        items=[_to_list(m) for m in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


@router.patch("/{mid}", response_model=MaterialOut, dependencies=[Depends(require_admin)])
async def update_material(
    mid: int,
    data: MaterialUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Ручная правка карточки. Раньше была без авторизации — правил кто угодно."""
    m = await db.get(Material, mid)
    if not m:
        raise HTTPException(404, "Material not found")

    update_data = data.model_dump(exclude_unset=True)
    if "course" in update_data:
        update_data["course"] = normalize_course(update_data["course"])
    if "semester" in update_data:
        update_data["semester"] = normalize_semester(update_data["semester"])
    for key, value in update_data.items():
        setattr(m, key, value)
    if "title" in update_data:
        m.title_source = "manual"

    # Если менялись поля дерева — пересчитываем привязку (ID ↔ канонический текст).
    tree_fields = {"institute", "discipline", "teacher", "institute_id", "subject_id", "teacher_id"}
    if tree_fields & set(update_data):
        links = await resolve_material_links(
            db,
            institute_id=m.institute_id,
            subject_id=m.subject_id,
            teacher_id=m.teacher_id,
            institute=m.institute or "",
            discipline=m.discipline or "",
            teacher=m.teacher or "",
        )
        m.institute_id, m.subject_id, m.teacher_id = (
            links.institute_id,
            links.subject_id,
            links.teacher_id,
        )
        m.institute, m.discipline, m.teacher = links.institute, links.discipline, links.teacher

    # W2-03: `search_tsv` автоматически пересчитывает триггер `trg_materials_sync_search_tsv`
    # с сохранением `teacher`, `vision_summary` и `content_text`.
    await db.commit()
    await bump_ai_cache_epoch()

    result = await db.execute(
        select(Material).where(Material.id == mid).options(selectinload(Material.files))
    )
    return _to_out(result.scalar_one())


# --- Скачивание файла: MinIO читаем в рабочем потоке (аудит P2-4) ------------


def _release_minio_response(response) -> None:
    """Закрывает HTTP-ответ MinIO и возвращает соединение в пул (идемпотентно)."""
    try:
        response.close()
    finally:
        try:
            response.release_conn()
        except Exception:  # noqa: BLE001 — пул уже мог освободить соединение
            pass


async def _open_minio_object(key: str):
    """Открывает объект MinIO в рабочем потоке.

    Фаза 24 (аудит P2-4): `storage.client().get_object(...)` — синхронный
    urllib3-вызов. В async-ручке он блокировал event loop (один медленный
    MinIO-стрим останавливал все запросы backend), поэтому уводим в поток.
    """
    return await asyncio.to_thread(
        lambda: storage.client().get_object(settings.minio_bucket, key)
    )


async def _iter_minio_stream(
    response,
    chunk_size: int = DOWNLOAD_CHUNK_BYTES,
    first_chunk: bytes | None = None,
):
    """Асинхронный генератор чанков из MinIO; читает в потоке, закрывает в finally.

    `finally` выполняется и при штатном EOF, и при исключении в чтении, и при
    обрыве соединения клиентом (Starlette закрывает генератор → `GeneratorExit`).
    """
    try:
        if first_chunk:
            yield first_chunk
        while True:
            chunk = await asyncio.to_thread(response.read, chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            await asyncio.to_thread(_release_minio_response, response)
        except BaseException:  # noqa: BLE001 — отмена/ошибка потока: закрываем синхронно
            _release_minio_response(response)


async def _serve_file_download(
    file_record: MaterialFile,
    material: Material,
    *,
    inline: bool,
    download: bool,
    x_admin_token: str | None,
    db: AsyncSession,
):
    """Общая логика скачивания файла: fail-closed карантин + RFC 6266 + nosniff."""
    is_admin = is_admin_token(x_admin_token)
    storage_key = str(file_record.storage_key or "")
    sanitization_status = str(getattr(file_record, "sanitization_status", "legacy") or "legacy")

    # Карантин/отклонённые материалы и неочищенные raw-файлы: строгий 404 наружу.
    if not is_admin:
        if (material.moderation_status or "approved") != "approved":
            raise HTTPException(404, "File not found")
        if storage_key.startswith("quarantine-raw/") or sanitization_status in _BLOCKED_SANITIZATION_STATUSES:
            raise HTTPException(404, "File not found")

    # W0-04 (B-0.2): копируем нужные скаляры и закрываем сессию БД ДО открытия
    # MinIO-потока и возврата `StreamingResponse`.
    material_id = int(file_record.material_id)
    mime_raw = str(file_record.mime_type or "").strip()
    display_name, ext = build_public_download_filename(material, file_record)
    await db.close()

    try:
        response = await _open_minio_object(storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("materials: объект %r недоступен в MinIO: %s", storage_key, exc)
        raise HTTPException(404, "File not found in storage") from exc

    # W0-03 (P1-28): по умолчанию любой файл отдаётся как `attachment` + `nosniff`.
    # `inline` разрешён только при явном `?inline=1` и только для настоящего PDF.
    mime_lower = mime_raw.lower()
    is_pdf = mime_lower.startswith(INLINE_MIME)
    first_chunk: bytes | None = None
    if inline and not download and not is_pdf and ext == "pdf":
        try:
            first_chunk = await asyncio.to_thread(response.read, DOWNLOAD_CHUNK_BYTES)
        except Exception as exc:  # noqa: BLE001
            logger.warning("materials: сбой чтения заголовка PDF %r из MinIO: %s", storage_key, exc)
            await asyncio.to_thread(_release_minio_response, response)
            raise HTTPException(404, "File not found in storage") from exc
        is_pdf = bool(first_chunk and first_chunk.lstrip().startswith(b"%PDF-"))
    serve_inline = bool(inline and not download and is_pdf)
    headers = {
        "Content-Disposition": content_disposition(display_name, inline=serve_inline),
        "X-Content-Type-Options": "nosniff",
    }
    media_type = INLINE_MIME if serve_inline else (mime_raw or "application/octet-stream")
    try:
        content_length = response.headers.get("Content-Length")
    except Exception:  # noqa: BLE001 — у некоторых ответов нет headers
        content_length = None
    if content_length:
        headers["Content-Length"] = str(content_length)

    return StreamingResponse(
        _iter_minio_stream(response, first_chunk=first_chunk),
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(_increment_downloads, material_id),
    )


@router.get("/files/{file_id}/download", summary="Скачивание файла по ID (без утечки storage_key)")
async def download_file_by_id(
    file_id: int,
    inline: bool = Query(default=False, description="True — отдать PDF inline для просмотра в браузере"),
    download: bool = Query(default=False, description="True — отдать как вложение (attachment)"),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.id == file_id)
        )
    ).first()
    if not row:
        raise HTTPException(404, "File not found")
    file_record, material = row
    return await _serve_file_download(
        file_record,
        material,
        inline=inline,
        download=download,
        x_admin_token=x_admin_token,
        db=db,
    )


@router.get("/download/{key:path}", summary="Скачивание файла материала")
async def download_file(
    key: str,
    inline: bool = Query(default=False, description="True — отдать PDF inline для просмотра в браузере"),
    download: bool = Query(default=False, description="True — отдать как вложение (attachment)"),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    """Совместимый маршрут скачивания по `storage_key`."""
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.storage_key == key)
        )
    ).first()

    if not row:
        raise HTTPException(404, "File not found")

    file_record, material = row
    return await _serve_file_download(
        file_record,
        material,
        inline=inline,
        download=download,
        x_admin_token=x_admin_token,
        db=db,
    )


@router.get("/{mid}/files/{fid}/preview/{page}", summary="WebP-превью страницы очищенного файла")
async def get_file_preview(
    mid: int,
    fid: int,
    page: int,
    db: AsyncSession = Depends(get_db),
):
    if page < 1:
        raise HTTPException(404, "Preview not found")
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.id == fid, MaterialFile.material_id == mid)
        )
    ).first()
    if not row:
        raise HTTPException(404, "Preview not found")
    file_record, material = row
    if (material.moderation_status or "approved") != "approved":
        raise HTTPException(404, "Preview not found")
    storage_key = str(file_record.storage_key or "")
    sanitization_status = str(getattr(file_record, "sanitization_status", "legacy") or "legacy")
    preview_status = str(getattr(file_record, "preview_status", "none") or "none")
    preview_pages = int(getattr(file_record, "preview_pages", 0) or 0)
    if (
        storage_key.startswith("quarantine-raw/")
        or sanitization_status not in _ALLOWED_PREVIEW_SANITIZATION_STATUSES
        or preview_status != "ready"
        or page > preview_pages
    ):
        raise HTTPException(404, "Preview not found")

    preview_key = f"preview/{fid}/p{page}.webp"
    await db.close()
    try:
        response = await _open_minio_object(preview_key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("materials: превью %r недоступно в MinIO: %s", preview_key, exc)
        raise HTTPException(404, "Preview not found") from exc

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "public, max-age=86400",
    }
    try:
        content_length = response.headers.get("Content-Length")
    except Exception:  # noqa: BLE001
        content_length = None
    if content_length:
        headers["Content-Length"] = str(content_length)
    return StreamingResponse(
        _iter_minio_stream(response),
        media_type="image/webp",
        headers=headers,
    )


@router.get("/{mid}", response_model=MaterialOut)
async def get_material(
    mid: int,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    m = (await db.execute(
        select(Material).where(Material.id == mid).options(selectinload(Material.files))
    )).scalar_one_or_none()
    if not m:
        raise HTTPException(404)
    # Карантин/отклонённые материалы публично не открываются (404, а не 403:
    # не подтверждаем существование записи).
    if (m.moderation_status or "approved") != "approved" and not is_admin_token(x_admin_token):
        raise HTTPException(404)

    # Читаем голос текущего анонимного пользователя без создания строки в anonymous_users.
    user_vote = 0
    raw_cookie = request.cookies.get(ANON_COOKIE)
    if raw_cookie:
        vote_val = (
            await db.execute(
                text("SELECT value FROM votes WHERE material_id = :mid AND token_hash = :th"),
                {"mid": mid, "th": hash_token(raw_cookie)},
            )
        ).scalar_one_or_none()
        user_vote = int(vote_val) if vote_val is not None else 0

    # Ответ собираем ДО инкремента просмотров: ORM-UPDATE помечает `updated_at`
    # устаревшим (onupdate=func.now()), а ленивая догрузка атрибута в AsyncSession
    # падает с `MissingGreenlet` — из-за этого `/materials/{id}` отдавал 500.
    payload = _to_out(m, user_vote=user_vote)

    # M-9: просмотр учитываем один раз за окно (`VIEW_DEDUP_SECONDS`) на IP+cookie,
    # чтобы перезагрузки страницы не накручивали `views`.
    counted = await _should_count_view(mid, request)
    if counted:
        # W1-03 (B-4.4): сырой SQL не меняет `materials.updated_at` и не сбрасывает кэш `/search/ai`.
        await db.execute(
            text("UPDATE materials SET views = views + 1 WHERE id = :id"),
            {"id": mid},
        )
        await db.commit()
        payload.views += 1
    return payload


@router.post("/{mid}/reprocess", dependencies=[Depends(require_admin)])
async def reprocess_material(mid: int, db: AsyncSession = Depends(get_db)):
    """Переиндексация: PDF/DOCX/TXT/MD (и `.doc` → честная пометка без чанков).

    Статус `processing` ставится только если хотя бы один файл реально попал в
    очередь — раньше для `.doc`/`.docx` материал навсегда оставался в `processing`.
    """
    m = await db.get(Material, mid)
    if not m:
        raise HTTPException(404, "Material not found")

    files = (await db.execute(
        select(MaterialFile).where(MaterialFile.material_id == mid).order_by(MaterialFile.id)
    )).scalars().all()
    if not files:
        raise HTTPException(400, "No files found for this material")

    indexable_files = []
    for f in files:
        kind = await asyncio.to_thread(extractors.detect_kind, f.filename, f.mime_type)
        if kind not in extractors.INDEXABLE_KINDS and getattr(f, "original_ext", None):
            ext_hint = f"file.{str(f.original_ext).lstrip('.')}"
            kind = await asyncio.to_thread(extractors.detect_kind, ext_hint, f.mime_type)
        if kind not in extractors.INDEXABLE_KINDS and f.storage_key:
            # W2-02a: fallback по magic bytes первых 4 КБ объекта из MinIO.
            def _sniff_minio(skey: str) -> str | None:
                resp = None
                try:
                    resp = storage.client().get_object(settings.minio_bucket, skey, offset=0, length=4096)
                    head = resp.read()
                    return extractors.sniff_kind(head)
                except Exception:  # noqa: BLE001
                    return None
                finally:
                    if resp is not None:
                        _release_minio_response(resp)

            sniffed = await asyncio.to_thread(_sniff_minio, str(f.storage_key))
            if sniffed:
                kind = sniffed
        if kind in extractors.INDEXABLE_KINDS:
            indexable_files.append(f)
    if not indexable_files:
        raise HTTPException(
            400, "Нет файлов, поддерживаемых для индексации (.pdf/.docx/.pptx/.xlsx/.ipynb/.tex/.txt/.doc)"
        )

    # W1-04 (B-2.1/B-2.2): статус `processing` и события `outbox_events` фиксируются
    # одной транзакцией; недоступность Redis не теряет задачу и не даёт 503.
    m.status = "processing"
    m.error_message = None
    m.indexing_notice_code = None
    queued: list[str] = []
    for f in indexable_files:
        await stage_index_material(
            db,
            material_id=int(m.id),
            storage_key=str(f.storage_key),
            queue="bulk",
        )
        queued.append(f.filename)
    await db.commit()
    await bump_ai_cache_epoch()
    await drain_outbox_best_effort()

    return {
        "status": "ok",
        "queued": queued,
        "message": f"Reprocessing started for {len(queued)} file(s)",
    }

