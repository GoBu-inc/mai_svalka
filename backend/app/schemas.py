from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from .services.text_safety import NulSafeModel

PositiveInt32 = Annotated[int, Field(ge=1, le=2_147_483_647)]
NonNegInt32 = Annotated[int, Field(ge=0, le=2_147_483_647)]
PageInt32 = Annotated[int, Field(ge=1, le=100_000)]

#: Разделы форума — совпадают с `FORUM_CATEGORIES` в `frontend/src/lib/labels.ts`.
FORUM_CATEGORIES: tuple[str, ...] = ("free", "teachers", "solutions", "specific_people")

#: Верхняя граница текста поста/первого сообщения (Фаза 24, аудит P1-4):
#: без неё аноним мог отправить мегабайтный текст в БД форума.
POST_MAX_CHARS = 5000
#: Верхняя граница заголовка ветки — совпадает с `varchar(300)` в БД.
THREAD_TITLE_MAX_CHARS = 300


class MaterialFileOut(BaseModel):
    id: int
    filename: str
    size: int
    mime_type: str
    url: str
    # W2-02a (Проект A.1 §3 / B2): человекочитаемое имя, расширение и статус WebP-превью.
    # Внутренние `raw_storage_key` и `sanitization_note` наружу не отдаются.
    download_filename: str | None = None
    ext: str | None = None
    sanitization_status: str = "clean"
    preview_status: str = "none"
    preview_pages: int = 0
    telegram_file_id: str | None = None
    variant_label: str | None = None
    sort_order: int = 0
    code_language: str | None = None


class MaterialOut(BaseModel):
    id: int
    title: str
    # Поля могут быть NULL в БД (материал без описания/дисциплины/института/типа):
    # без `| None` Pydantic-валидация отдавала 500 на `GET /materials/{id}` (P3-3).
    description: str | None = None
    discipline: str | None = None
    institute: str | None = None
    course: int | None = None
    semester: int | None = None
    teacher: str | None = None
    type: str | None = None
    tags: list[str]
    score: int
    views: int
    downloads: int
    created_at: datetime
    # Привязка к дереву знаний (None у старых записей, загруженных только с текстом).
    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None
    # Статус индексации: ready|processing|failed + честная причина/пометка.
    status: str = "ready"
    error_message: str | None = None
    # W2-03 (Архитектурный проект 1, A.1): структурные поля вместо `[Фото]`/`[Vision:]`.
    source_kind: str = "digital"
    page_count: int | None = None
    title_source: str = "legacy"
    vision_summary: str | None = None
    chunk_count: int = 0
    indexing_notice_code: str | None = None
    indexing_notice: str | None = None
    source_url: str | None = None
    updated_at: datetime | None = None
    user_vote: int = 0
    files: list[MaterialFileOut] = []


class StatsOut(BaseModel):
    """Публичная сводка счётчиков стенда (`GET /stats`).

    Цифры на главной и в дереве берутся только отсюда — никакого хардкода,
    значения всегда 1-в-1 совпадают с PostgreSQL.
    """

    materials: int = 0
    teachers: int = 0
    teachers_with_profile: int = 0
    institutes: int = 0
    articles: int = 0


class MaterialListOut(BaseModel):
    id: int
    title: str
    description: str | None = None
    teacher: str = ""
    # Дисциплина может быть NULL в БД (материал без предмета) — не 500 на /search.
    discipline: str | None = None
    type: str
    tags: list[str]
    score: int
    created_at: datetime
    # Поля для карточек ленты/каталога (Фаза 4 UI).
    institute: str = ""
    course: int | None = None
    downloads: int = 0
    status: str = "ready"
    # Число чанков RAG: 0 у `ready`-материала = без текстового слоя (L-7, W2-03).
    chunk_count: int = 0
    source_kind: str = "digital"
    page_count: int | None = None
    indexing_notice_code: str | None = None
    files_count: int = 1
    is_folder: bool = False
    primary_ext: str | None = None
    code_language: str | None = None
    semester: int | None = None
    format_badges: list[str] = Field(default_factory=list)


class MaterialPageOut(BaseModel):
    """Пагинированный каталог материалов (`GET /materials`)."""

    items: list[MaterialListOut] = []
    total: int = 0
    page: int = 1
    page_size: int = 20


class VoteIn(NulSafeModel):
    value: Literal[-1, 0, 1]


class VoteOut(BaseModel):
    material_id: int
    score: int
    user_vote: int


class SearchResponse(BaseModel):
    items: list[MaterialListOut]
    total: int
    page: int
    page_size: int
    message: str | None = None


class PostCreate(NulSafeModel):
    content: str = Field(..., min_length=1, max_length=POST_MAX_CHARS)


class PostOut(BaseModel):
    id: int
    content: str
    created_at: datetime
    # Пакет C: `pending` — сообщение скрыто до проверки админом.
    moderation_status: str = "approved"


class ThreadCreate(NulSafeModel):
    title: str = Field(..., min_length=1, max_length=THREAD_TITLE_MAX_CHARS)
    # Whitelist разделов форума: неизвестная категория → 422 (аудит P1-4).
    category: Literal["free", "teachers", "solutions", "specific_people"] = "free"
    first_post: str = Field(
        "", max_length=POST_MAX_CHARS, description="Текст первого сообщения"
    )


class ThreadOut(BaseModel):
    id: int
    title: str
    category: str
    created_at: datetime
    updated_at: datetime
    posts: list[PostOut] = []
    posts_count: int = 0
    last_post_at: datetime | None = None
    # Пакет C: `pending` — ветка скрыта до проверки админом.
    moderation_status: str = "approved"
