"""Пакет G: лёгкие OpenGraph-превью ссылок для мессенджеров."""
from __future__ import annotations

import html
import re
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..repositories import og_repo
from ..schemas import PositiveInt32
from ..services.material_types import type_label
from ..services.public_sanitize import sanitize_og_text

router = APIRouter(prefix="/og", tags=["og"])

SITE_NAME = "STUDENT DUMP"
DEFAULT_TITLE = "STUDENT DUMP — база знаний студентов МАИ"
DEFAULT_DESCRIPTION = (
    "Учебные материалы, методички и конспекты студентов МАИ: библиотека, "
    "дерево институтов, досье преподавателей, форум и ИИ-поиск."
)
NEUTRAL_DESCRIPTION = (
    "Материал недоступен или ещё не прошёл модерацию. Откройте библиотеку "
    "STUDENT DUMP, чтобы найти конспекты и методички МАИ."
)

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,255}$")
_CACHE_HEADERS = {"Cache-Control": "public, max-age=300"}


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value if value is not None else "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return f"{cut}…"


def _clean(value: object, limit: int) -> str:
    return _clip(sanitize_og_text(value), limit)


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return True
    return not host or host in _LOCAL_HOSTS


def _public_base_url(request: Request) -> str:
    configured = str(getattr(settings, "public_web_url", "") or "").strip().rstrip("/")
    if configured and not _is_local_url(configured):
        return configured
    host = str(request.headers.get("host") or "").strip()
    if host and _HOST_RE.match(host):
        proto = str(request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if proto not in ("http", "https"):
            scheme = str(getattr(request.url, "scheme", "") or "").lower()
            proto = scheme if scheme in ("http", "https") else "https"
        return f"{proto}://{host}"
    return configured


def _render_page(
    *,
    request: Request,
    title: str,
    description: str,
    path: str,
    og_type: str = "website",
    with_image: bool = False,
) -> HTMLResponse:
    base = _public_base_url(request)
    url = f"{base}{path}" if base else path
    image_line = ""
    if with_image and base:
        image_url = f"{base}/su57-hero.png"
        image_line = (
            f'<meta property="og:image" content="{_esc(image_url)}">\n'
            f'<meta name="twitter:image" content="{_esc(image_url)}">\n'
        )
    document = (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title)}</title>\n"
        f'<meta name="description" content="{_esc(description)}">\n'
        f'<meta property="og:site_name" content="{_esc(SITE_NAME)}">\n'
        '<meta property="og:locale" content="ru_RU">\n'
        f'<meta property="og:type" content="{_esc(og_type)}">\n'
        f'<meta property="og:title" content="{_esc(title)}">\n'
        f'<meta property="og:description" content="{_esc(description)}">\n'
        f'<meta property="og:url" content="{_esc(url)}">\n'
        f"{image_line}"
        '<meta name="twitter:card" content="summary">\n'
        f'<meta name="twitter:title" content="{_esc(title)}">\n'
        f'<meta name="twitter:description" content="{_esc(description)}">\n'
        "</head>\n"
        "<body>\n"
        f"<h1>{_esc(title)}</h1>\n"
        f"<p>{_esc(description)}</p>\n"
        "</body>\n"
        "</html>\n"
    )
    return HTMLResponse(document, headers=_CACHE_HEADERS)


def _neutral(request: Request, path: str) -> HTMLResponse:
    return _render_page(
        request=request,
        title=DEFAULT_TITLE,
        description=NEUTRAL_DESCRIPTION,
        path=path,
        og_type="website",
    )


@router.get(
    "/default",
    response_class=HTMLResponse,
    response_model=None,
    summary="Общее OG-превью сайта",
)
async def og_default(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    materials, teachers = await og_repo.get_catalog_stats(db)
    description = (
        f"База знаний студентов МАИ: {materials} учебных материалов и {teachers} "
        "преподавателей — конспекты, методички, форум и ИИ-поиск."
        if materials or teachers
        else DEFAULT_DESCRIPTION
    )
    return _render_page(
        request=request,
        title=DEFAULT_TITLE,
        description=_clean(description, 240),
        path="/",
        og_type="website",
        with_image=True,
    )


@router.get(
    "/m/{material_id}",
    response_class=HTMLResponse,
    response_model=None,
    summary="OG-превью материала",
)
async def og_material(
    request: Request,
    material_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    path = f"/m/{material_id}"
    material = await og_repo.get_approved_material(db, material_id)
    if material is None:
        return _neutral(request, path)

    parts: list[str] = []
    discipline = _clean(material.discipline, 80)
    if discipline:
        parts.append(discipline)
    institute = _clean(material.institute, 80)
    if institute:
        parts.append(institute)
    parts.append(_clean(type_label(material.type), 40))
    description = " · ".join(part for part in parts if part)
    summary = _clean(material.description, 160)
    if summary:
        description = f"{description} — {summary}" if description else summary
    title = f"{_clean(material.title, 140)} — STUDENT DUMP"
    return _render_page(
        request=request,
        title=title,
        description=description or DEFAULT_DESCRIPTION,
        path=path,
        og_type="article",
    )


@router.get(
    "/teachers/{teacher_id}",
    response_class=HTMLResponse,
    response_model=None,
    summary="OG-превью преподавателя",
)
async def og_teacher(
    request: Request,
    teacher_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    path = f"/teachers/{teacher_id}"
    row = await og_repo.get_teacher_with_department(db, teacher_id)
    if row is None:
        return _neutral(request, path)
    teacher, department, institute_number = row

    parts: list[str] = []
    if institute_number:
        parts.append(f"Институт №{int(institute_number)}")
    if department is not None:
        if department.code:
            parts.append(f"Кафедра {_clean(department.code, 20)}")
        if department.name:
            parts.append(_clean(department.name, 90))

    subjects = [
        _clean(value, 60)
        for value in (teacher.subjects_json or [])
        if isinstance(value, str) and value.strip()
    ]
    subjects = [
        subject
        for subject in subjects
        if subject and subject not in ("[***]", "[скрыто]")
    ][:3]
    if subjects:
        parts.append("Предметы: " + ", ".join(subjects))

    reviews_count, avg_rating = await og_repo.get_teacher_review_stats(db, teacher_id)
    if avg_rating is not None:
        parts.append(f"рейтинг {avg_rating:.1f}/5")
    if reviews_count:
        parts.append(f"отзывов: {reviews_count}")
    if teacher.teaching_style:
        parts.append(f"стиль: {_clean(teacher.teaching_style, 40)}")

    title = f"{_clean(teacher.full_name, 120)} — преподаватель МАИ"
    description = " · ".join(part for part in parts if part) or "Досье преподавателя МАИ"
    return _render_page(
        request=request,
        title=title,
        description=description,
        path=path,
        og_type="profile",
    )


@router.get(
    "/forum/{thread_id}",
    response_class=HTMLResponse,
    response_model=None,
    summary="OG-превью ветки форума",
)
async def og_forum(
    request: Request,
    thread_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    path = f"/forum/{thread_id}"
    thread = await og_repo.get_approved_thread_with_posts(db, thread_id)
    if thread is None:
        return _neutral(request, path)

    approved_posts = sorted(
        (
            post
            for post in thread.posts
            if (post.moderation_status or "approved") == "approved"
        ),
        key=lambda post: (post.created_at is not None, post.created_at, post.id),
    )
    parts: list[str] = []
    if approved_posts:
        first_text = _clean(approved_posts[0].content, 160)
        if first_text:
            parts.append(f"«{first_text}»")
    parts.append(f"ответов: {len(approved_posts)}")
    if thread.category:
        parts.append(f"раздел: {_clean(thread.category, 30)}")

    title = f"{_clean(thread.title, 140)} — форум STUDENT DUMP"
    return _render_page(
        request=request,
        title=title,
        description=" · ".join(part for part in parts if part) or DEFAULT_DESCRIPTION,
        path=path,
        og_type="article",
    )
