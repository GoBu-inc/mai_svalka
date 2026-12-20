"""Пакет G: лёгкие OpenGraph-превью ссылок для мессенджеров.

Краулеры превью (TelegramBot, WhatsApp, vkShare, Discordbot, Twitterbot,
facebookexternalhit, Slackbot) приходят сюда по маршрутизации `deploy/Caddyfile`
вместо SPA и получают минимальный HTML с `<title>` и `<meta property="og:*">`.

Правила безопасности:
* все динамические строки экранируются `html.escape(..., quote=True)`;
* материалы/ветки отдаются только `approved` — `pending`/`rejected` и
  несуществующие id получают нейтральный общий шаблон (название карантинной
  записи не утекает);
* контакты/ПДн (e-mail, телефоны, личные ссылки) вырезаются `mask_contacts`,
  e-mail в `og:description` не попадает никогда;
* `og:url` строится от `PUBLIC_WEB_URL` или от `Host` запроса (Caddy), в коде
  нет зашитого `localhost`.
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..config import settings
from ..db import get_db
from ..models import Material, Thread
from ..models_knowledge import Department, Institute, Teacher, TeacherReview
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


# --- Утилиты -----------------------------------------------------------------


def _esc(value: object) -> str:
    """HTML-экранирование любой динамической строки (включая `<>&\"'`)."""
    return html.escape(str(value if value is not None else ""), quote=True)


def _clip(value: object, limit: int) -> str:
    """Однострочный текст: схлопнуть пробелы и обрезать по границе слова."""
    text = " ".join(str(value if value is not None else "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return f"{cut}…"


def _clean(value: object, limit: int) -> str:
    """Текст для превью: ПДн/контакты/мат/Vision-маркеры → очистка, затем обрезка."""
    return _clip(sanitize_og_text(value), limit)


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return True
    return not host or host in _LOCAL_HOSTS


def _public_base_url(request: Request) -> str:
    """База для `og:url`: `PUBLIC_WEB_URL`, иначе `Host` запроса (Caddy)."""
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


async def _catalog_stats(db: AsyncSession) -> tuple[int, int]:
    """Счётчики для общего превью: approved-материалы и преподаватели."""
    materials = (
        await db.execute(
            select(func.count())
            .select_from(Material)
            .where(Material.moderation_status == "approved")
        )
    ).scalar_one()
    teachers = (await db.execute(select(func.count()).select_from(Teacher))).scalar_one()
    return int(materials or 0), int(teachers or 0)


def _neutral(request: Request, path: str) -> HTMLResponse:
    """Нейтральный общий шаблон для `pending`/`rejected`/несуществующих id."""
    return _render_page(
        request=request,
        title=DEFAULT_TITLE,
        description=NEUTRAL_DESCRIPTION,
        path=path,
        og_type="website",
    )


# --- Роуты -------------------------------------------------------------------


@router.get("/default", response_class=HTMLResponse, summary="Общее OG-превью сайта")
async def og_default(request: Request, db: AsyncSession = Depends(get_db)) -> HTMLResponse:
    materials, teachers = await _catalog_stats(db)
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


@router.get("/m/{material_id}", response_class=HTMLResponse, summary="OG-превью материала")
async def og_material(
    material_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    path = f"/m/{material_id}"
    material = (
        await db.execute(
            select(Material).where(
                Material.id == material_id,
                Material.moderation_status == "approved",
            )
        )
    ).scalar_one_or_none()
    if material is None:
        # Карантин/отклонённые/несуществующие — нейтральный шаблон без названия.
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
    summary="OG-превью преподавателя",
)
async def og_teacher(
    teacher_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    path = f"/teachers/{teacher_id}"
    row = (
        await db.execute(
            select(Teacher, Department, Institute.number)
            .outerjoin(Department, Teacher.department_id == Department.id)
            .outerjoin(Institute, Department.institute_id == Institute.id)
            .where(Teacher.id == teacher_id)
        )
    ).first()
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

    # Предметы: только строки, без контактов/мата; не больше трёх в превью.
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

    # W1-03 (P3-05): количество отзывов и средний рейтинг — строго по `approved`.
    review_stats = (
        await db.execute(
            select(func.count(TeacherReview.id), func.avg(TeacherReview.rating)).where(
                TeacherReview.teacher_id == teacher_id,
                TeacherReview.moderation_status == "approved",
            )
        )
    ).one()
    reviews_count = int(review_stats[0] or 0)
    avg_rating = review_stats[1]
    if avg_rating is not None:
        parts.append(f"рейтинг {float(avg_rating):.1f}/5")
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


@router.get("/forum/{thread_id}", response_class=HTMLResponse, summary="OG-превью ветки форума")
async def og_forum(
    thread_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> HTMLResponse:
    path = f"/forum/{thread_id}"
    thread = (
        await db.execute(
            select(Thread)
            .where(Thread.id == thread_id, Thread.moderation_status == "approved")
            .options(selectinload(Thread.posts))
        )
    ).scalar_one_or_none()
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



