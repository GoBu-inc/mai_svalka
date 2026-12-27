"""Pydantic-схемы подсистемы сбора знаний МАИ (справочники, досье, парсер)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .schemas import PositiveInt32
from .schemas_sources import (  # noqa: F401
    AddRepoOut,
    DiscoveredPageOut,
    DiscoveredSourceOut,
    RepoRunOut,
    RepoSyncInternalIn,
    RepoSyncInternalItem,
    TgDialogCandidateOut,
    TgDialogDisableIn,
    TgDialogDisableOut,
    TgDialogEnableIn,
    TgDialogEnableOut,
    TgDialogInternalItem,
    TgDialogListOut,
    TgDialogsInternalSyncIn,
    TrackedRepoListOut,
    TrackedRepoUpdateIn,
    TrackedRepositoryOut,
)
from .services.text_safety import NulSafeModel


# --- Справочники ---

class InstituteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    number: int
    name: str
    short_name: str | None = None


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    institute_id: int | None = None
    institute_number: int | None = None


class SubjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    department_id: int | None = None


class TeacherDirectoryOut(BaseModel):
    """Лёгкая запись для выпадающих списков (все преподаватели А–Я, без досье)."""

    id: int
    full_name: str
    department_code: str | None = None
    institute_id: int | None = None
    institute_number: int | None = None


class TeacherDirectoryPageOut(BaseModel):
    items: list[TeacherDirectoryOut] = Field(default_factory=list)
    total: int = 0


# --- Досье преподавателей ---

class TeacherBriefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    surname: str
    # Студенческие прозвища в нижнем регистре («чеча»).
    aliases: list[str] = Field(default_factory=list)
    department_id: int | None = None
    department_code: str | None = None
    # Номер института кафедры — бейдж «Институт №3» в каталоге /teachers.
    institute_number: int | None = None
    academic_degree: str | None = None
    teaching_style: str | None = None
    strictness_score: float | None = None
    reviews_count: int = 0
    avg_rating: float | None = None
    has_profile: bool = False


class TeacherReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_url: str
    raw_text: str
    rating: Decimal | None = None
    review_date: date | None = None
    created_at: datetime | None = None


class TeacherReviewCreateIn(NulSafeModel):
    """Новый отзыв о преподавателе (Пакет F2: из бота, проходит цензуру/ПДн)."""

    rating: int = Field(ge=1, le=5)
    text: str = Field(min_length=5, max_length=2000)


class TeacherDetailOut(TeacherBriefOut):
    official_url: str | None = None
    subjects_json: list[str] = Field(default_factory=list)
    bio_raw: str | None = None
    requirements_summary: str | None = None
    exam_tips: str | None = None
    # `ai_assistant_instructions` намеренно НЕ отдаётся: это внутренняя инструкция
    # для промпта LLM (аудит 11.12.2026, P1-5). Поле осталось только в `TeacherUpdateIn`.
    profile_updated_at: datetime | None = None
    reviews: list[TeacherReviewOut] = Field(default_factory=list)
    materials: list[dict] = Field(default_factory=list)


class TeacherUpdateIn(NulSafeModel):
    department_id: PositiveInt32 | None = None
    academic_degree: str | None = Field(default=None, max_length=200)
    teaching_style: str | None = Field(default=None, max_length=200)
    strictness_score: float | None = Field(default=None, ge=1, le=5)
    requirements_summary: str | None = Field(default=None, max_length=4000)
    exam_tips: str | None = Field(default=None, max_length=4000)
    ai_assistant_instructions: str | None = Field(default=None, max_length=4000)
    # Студенческие прозвища: нормализуются на стороне API (lower, ё→е, стоп-слова).
    aliases: list[str] | None = None


class TeacherListOut(BaseModel):
    items: list[TeacherBriefOut]
    total: int
    page: int
    page_size: int


# --- Парсер ---

class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    base_url: str
    source_type: str
    adapter_name: str
    crawl_interval_hours: int
    max_pages: int
    allowed_domains: list[str] = Field(default_factory=list)
    config_json: dict = Field(default_factory=dict)
    is_active: bool
    last_crawled_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    run_requested_at: datetime | None = None
    created_at: datetime | None = None
    # --- Фаза 3: Telegram-источник ---
    chat_ref: str | None = None
    tg_chat_id: int | None = None
    default_institute_id: int | None = None
    default_subject_id: int | None = None
    last_message_id: int | None = None
    history_limit: int | None = None
    last_sync_at: datetime | None = None
    # --- Фаза F.3: Центр источников ---
    display_title: str | None = None
    tg_username: str | None = None
    tg_topic_id: int | None = None
    tg_link: str | None = None
    items_collected: int = 0
    materials_published: int = 0


class SourceCreateIn(NulSafeModel):
    name: str = Field(..., min_length=2, max_length=200)
    base_url: str = Field(..., min_length=5, max_length=600)
    source_type: Literal[
        "official_mai", "department", "teacher_reviews", "edu_archive", "wiki_guide", "telegram"
    ]
    adapter_name: Literal["universal", "mai_official", "teacher_reviews", "telethon"] = "universal"
    crawl_interval_hours: int = Field(default=168, ge=1, le=24 * 365)
    max_pages: int = Field(default=50, ge=1, le=5000)
    allowed_domains: list[str] = Field(default_factory=list)
    config_json: dict = Field(default_factory=dict)
    is_active: bool = True
    chat_ref: str | None = Field(default=None, max_length=300)
    default_institute_id: PositiveInt32 | None = None
    default_subject_id: PositiveInt32 | None = None
    history_limit: int = Field(default=100, ge=1, le=5000)


class SourceUpdateIn(NulSafeModel):
    name: str | None = Field(default=None, max_length=200)
    base_url: str | None = Field(default=None, max_length=600)
    source_type: str | None = Field(default=None, max_length=60)
    adapter_name: str | None = Field(default=None, max_length=60)
    crawl_interval_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    max_pages: int | None = Field(default=None, ge=1, le=5000)
    allowed_domains: list[str] | None = None
    config_json: dict | None = None
    is_active: bool | None = None
    chat_ref: str | None = Field(default=None, max_length=300)
    default_institute_id: PositiveInt32 | None = None
    default_subject_id: PositiveInt32 | None = None
    history_limit: int | None = Field(default=None, ge=1, le=5000)


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    trigger: str
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    pages_scanned: int
    pages_changed: int
    items_created: int
    items_skipped: int
    error_summary: str | None = None


class QueueItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    run_id: int | None = None
    item_kind: str
    url: str
    file_url: str | None = None
    filename: str | None = None
    mime_type: str | None = None
    file_size: int | None = None
    title: str | None = None
    ai_classification: dict | None = None
    ai_confidence: float | None = None
    moderation_status: str
    moderation_note: str | None = None
    payload_json: dict | None = None
    material_id: int | None = None
    reviewed_at: datetime | None = None
    # Фаза 3: отправлена ли карточка в TG_ADMIN_CHAT_ID (анти-спам).
    notified_at: datetime | None = None
    created_at: datetime | None = None
    # Заполняются join-ом с web_sources.
    source_name: str | None = None
    source_type: str | None = None


class ModerationDecisionIn(NulSafeModel):
    note: str | None = Field(default=None, max_length=2000)


# --- Пакет D: единая очередь находок `discovered_sources` ---------------------

class DiscoveredSourceIn(NulSafeModel):
    """Кандидат в источники (создаётся скрапером или вручную)."""

    source_type: Literal["telegram", "github", "gitlab", "website", "cloud_folder"]
    identifier: str = Field(..., min_length=2, max_length=600)
    title: str | None = Field(default=None, max_length=300)
    url: str | None = Field(default=None, max_length=1000)
    discovered_from: str | None = Field(default=None, max_length=1000)
    preview_meta: dict = Field(default_factory=dict)
    score: int = Field(default=50, ge=0, le=100)


class DiscoveredApproveOut(BaseModel):
    """Результат approve: карточка + факт регистрации источника."""

    source: DiscoveredSourceOut
    registered: dict = Field(default_factory=dict)


class DiscoverySummaryOut(BaseModel):
    """Короткая сводка для тихого дайджеста админ-бота."""

    new_candidates: int = 0
    total_candidates: int = 0
    #: Пакет F1: авто-решения автопилота за окно `hours` (тихая сводка).
    auto_approved: int = 0
    auto_rejected: int = 0
    hours: int = 24


class ModerationResolveIn(ModerationDecisionIn):
    """Решение модератора из бота: approve/reject + необязательные уточнения."""

    decision: Literal["approve", "reject"]
    subject_id: PositiveInt32 | None = None
    teacher_id: PositiveInt32 | None = None
    institute_id: PositiveInt32 | None = None
    discipline: str | None = Field(default=None, max_length=200)
    teacher: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=300)
    # Тип материала в терминах дерева знаний (lecture/lab/test/exam/report/homework/coursework/other).
    material_type: str | None = Field(default=None, max_length=30)


# --- Дерево знаний: Институт → Предмет → Преподаватель → Категории материалов ---

class InstituteNodeOut(BaseModel):
    id: int
    number: int
    name: str
    short_name: str | None = None
    departments_count: int = 0
    subjects_count: int = 0
    teachers_count: int = 0
    materials_count: int = 0
    origin_materials_count: int = 0
    shared_materials_count: int = 0


class SubjectNodeOut(BaseModel):
    id: int
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    department_id: int | None = None
    # Код кафедры предмета — бейдж «Каф. 307» на карточке предмета в дереве.
    department_code: str | None = None
    # Преподаватели по материалам предмета (у всех материалов teacher_id = NULL → 0).
    teachers_count: int = 0
    # Преподаватели кафедры предмета — честный счётчик для карточки уровня 2.
    department_teachers_count: int = 0
    materials_count: int = 0


class TeacherNodeOut(BaseModel):
    id: int
    full_name: str
    surname: str
    aliases: list[str] = Field(default_factory=list)
    department_id: int | None = None
    department_code: str | None = None
    # Номер института — для хлебных крошек «Институт №3 → 307 → Иванов И.И.».
    institute_number: int | None = None
    teaching_style: str | None = None
    strictness_score: float | None = None
    reviews_count: int = 0
    materials_count: int = 0
    # Готово ли ИИ-досье (статус «ИИ-досье готово» в карточке преподавателя).
    has_profile: bool = False


class MaterialTabOut(BaseModel):
    """Вкладка материалов: только непустые категории (`count > 0`)."""

    type: str
    label: str
    count: int


class TeacherMaterialOut(BaseModel):
    id: int
    title: str
    type: str
    type_label: str
    discipline: str = ""
    course: int | None = None
    semester: int | None = None
    score: int = 0
    downloads: int = 0
    created_at: datetime | None = None


class TeacherMaterialsOut(BaseModel):
    items: list[TeacherMaterialOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    tabs: list[MaterialTabOut] = Field(default_factory=list)


class TeacherCardOut(BaseModel):
    id: int
    full_name: str
    surname: str
    aliases: list[str] = Field(default_factory=list)
    department_id: int | None = None
    department_code: str | None = None
    department_name: str | None = None
    # Предметы кафедры + дисциплины материалов преподавателя (чипсы под шапкой).
    subjects: list[str] = Field(default_factory=list)
    institute_id: int | None = None
    institute_number: int | None = None
    academic_degree: str | None = None
    official_url: str | None = None
    teaching_style: str | None = None
    strictness_score: float | None = None
    requirements_summary: str | None = None
    exam_tips: str | None = None
    # Без `ai_assistant_instructions`: внутренняя инструкция промпта не публикуется.
    reviews_count: int = 0
    reviews: list[TeacherReviewOut] = Field(default_factory=list)
    tabs: list[MaterialTabOut] = Field(default_factory=list)
    materials_total: int = 0
    subject_id: int | None = None
    # Когда ИИ-профилировщик последний раз обновлял досье (кикер «AI DOSSIER»).
    profile_updated_at: datetime | None = None
