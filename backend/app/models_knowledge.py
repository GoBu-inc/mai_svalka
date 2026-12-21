"""ORM-модели подсистемы сбора знаний МАИ (scraper) и досье преподавателей.

Регистрируются в Base.metadata через import в app/models.py — это необходимо Alembic.
Источник истины по фактической схеме — соответствующая миграция Alembic.
"""
from datetime import date, datetime
from decimal import Decimal

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Institute(Base):
    """Институт МАИ (номер 1..12 + ПИШ №14)."""

    __tablename__ = "institutes"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(SmallInteger, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    short_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # Фаза 7A: И12 больше нет в расписании МАИ (is_active_schedule=false),
    # Институт №14 — «Передовая инженерная школа» (kind='school').
    is_active_schedule: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'institute'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    departments: Mapped[list["Department"]] = relationship(back_populates="institute")


class Department(Base):
    """Кафедра МАИ (код вида 304, 806, И-11)."""

    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    institute: Mapped[Institute | None] = relationship(back_populates="departments")
    teachers: Mapped[list["Teacher"]] = relationship(back_populates="department")


class Subject(Base):
    """Канонический предмет + алиасы (матан / матанализ / математический анализ)."""

    __tablename__ = "subjects"
    __table_args__ = (
        CheckConstraint(
            "scope_kind IN ('unknown', 'narrow_dept', 'multi_institute', 'university_core')",
            name="ck_subjects_scope_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scope_kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="unknown", server_default=text("'unknown'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Teacher(Base):
    """Досье преподавателя."""

    __tablename__ = "teachers"
    __table_args__ = (
        UniqueConstraint("normalized_name", "department_id", name="uq_teachers_norm_dept"),
        Index(
            "uq_teachers_norm_nodept",
            "normalized_name",
            unique=True,
            postgresql_where=text("department_id IS NULL"),
        ),
        Index(
            "ix_teachers_normalized_pattern",
            "normalized_name",
            postgresql_ops={"normalized_name": "varchar_pattern_ops"},
        ),
        Index(
            "ix_teachers_subjects_gin",
            "subjects_json",
            postgresql_using="gin",
            postgresql_ops={"subjects_json": "jsonb_path_ops"},
        ),
        Index(
            "ix_teachers_full_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
        Index(
            "uq_teachers_schedule_guid",
            "schedule_guid",
            unique=True,
            postgresql_where=text("schedule_guid IS NOT NULL"),
        ),
        Index(
            "ix_teachers_department_id",
            "department_id",
            postgresql_where=text("department_id IS NOT NULL"),
        ),
        CheckConstraint("length(surname) >= 2", name="ck_teachers_surname_len"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Нормализованная фамилия (lower, ё→е) — для индексного поиска в /search/ai.
    surname: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True
    )
    academic_degree: Mapped[str | None] = mapped_column(String(200), nullable=True)
    official_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    # Фаза 7A: UUID из расписания МАИ (`ppc.php?guid=…`) — точный ключ стыковки
    # преподавателя с парами. Backfill из `official_url` делает миграция.
    schedule_guid: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    subjects_json: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # Студенческие прозвища в нижнем регистре («чеча»): источник — ИИ-профилировщик
    # и ручная правка через PATCH /teachers/{id}. Используются O(1)-индексом /search/ai.
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    bio_raw: Mapped[str | None] = mapped_column(Text, nullable=True)

    teaching_style: Mapped[str | None] = mapped_column(String(60), nullable=True)
    strictness_score: Mapped[Decimal | None] = mapped_column(Numeric(3, 1), nullable=True)
    requirements_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    exam_tips: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_assistant_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)

    reviews_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    reviews_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    profile_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    department: Mapped[Department | None] = relationship(back_populates="teachers")
    reviews: Mapped[list["TeacherReview"]] = relationship(
        back_populates="teacher", cascade="all, delete-orphan"
    )


class TeacherReview(Base):
    """Сырой отзыв о преподавателе с внешнего источника."""

    __tablename__ = "teacher_reviews"
    __table_args__ = (
        Index("ix_reviews_teacher_date", "teacher_id", text("review_date DESC")),
        Index(
            "ix_reviews_approved_teacher_date",
            "teacher_id",
            text("review_date DESC"),
            postgresql_where=text("moderation_status = 'approved'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    teacher_id: Mapped[int] = mapped_column(
        ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sources.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(3, 1), nullable=True)
    review_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    review_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Пакет C: `rejected` = скрытый отзыв (жёсткий блок/спам), публичная выдача
    # `GET /teachers/{id}` и досье фильтруют только `approved`.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    teacher: Mapped[Teacher] = relationship(back_populates="reviews")


class WebSource(Base):
    """Реестр источников для парсера (сайты и Telegram-каналы)."""

    __tablename__ = "web_sources"
    __table_args__ = (
        Index("ix_sources_type", "source_type"),
        Index("ix_sources_due", "is_active", "last_crawled_at"),
        # Один и тот же Telegram-чат нельзя завести дважды (после resolve username → id).
        Index(
            "uq_sources_tg_chat",
            "tg_chat_id",
            unique=True,
            postgresql_where=text("tg_chat_id IS NOT NULL"),
        ),
        Index(
            "ix_web_sources_default_institute_id",
            "default_institute_id",
            postgresql_where=text("default_institute_id IS NOT NULL"),
        ),
        Index(
            "ix_web_sources_default_subject_id",
            "default_subject_id",
            postgresql_where=text("default_subject_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    base_url: Mapped[str] = mapped_column(String(600), nullable=False)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    adapter_name: Mapped[str] = mapped_column(String(60), nullable=False)
    crawl_interval_hours: Mapped[int] = mapped_column(Integer, nullable=False, server_default="168")
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    allowed_domains: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    config_json: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Ручной запуск из API без брокера: scheduler видит метку и запускает источник.
    run_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # --- Фаза 3: Telegram-источник (source_type='telegram') ---
    # `@username`, ссылка t.me/... или numeric chat_id в виде строки.
    chat_ref: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Резолвнутый numeric id (уникален, защищает от дублей @username/ссылка).
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Приоритетные подсказки дерева знаний для всех материалов канала.
    default_institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    default_subject_id: Mapped[int | None] = mapped_column(
        ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True
    )
    # Курсор прочитанного: id последнего обработанного сообщения.
    last_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    history_limit: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # --- Пакет D: условные запросы (ETag/Last-Modified) и адаптивная частота опроса ---
    etag: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_new_item_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    empty_runs_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    runs: Mapped[list["CrawlRun"]] = relationship(back_populates="source", cascade="all, delete-orphan")


class CrawlRun(Base):
    """Журнал запусков обхода источника."""

    __tablename__ = "crawl_runs"
    __table_args__ = (Index("ix_runs_source_started", "source_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(String(20), nullable=False, server_default="schedule")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="running")
    pages_scanned: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    pages_changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_created: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped[WebSource] = relationship(back_populates="runs")


class CrawledPage(Base):
    """Трекинг обойдённых URL: инкрементальность по content_hash."""

    __tablename__ = "crawled_pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(String(1000), nullable=False, unique=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(100), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_crawled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScrapedItem(Base):
    """Очередь найденных материалов: карантин / автопубликация."""

    __tablename__ = "scraped_items_queue"
    __table_args__ = (
        Index("ix_queue_status", "moderation_status", "created_at"),
        Index("ix_queue_source", "source_id"),
        # Фаза 3: бот выбирает только pending-карточки Telegram, которые ещё не отправлял.
        Index(
            "ix_queue_pending_notified",
            "moderation_status",
            "created_at",
            postgresql_where=text("moderation_status = 'pending'"),
        ),
        Index(
            "uq_queue_sha",
            "file_sha256",
            unique=True,
            postgresql_where=text("file_sha256 IS NOT NULL"),
        ),
        Index(
            "ix_queue_material_id",
            "material_id",
            postgresql_where=text("material_id IS NOT NULL"),
        ),
        Index(
            "ix_queue_run_id",
            "run_id",
            postgresql_where=text("run_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("crawl_runs.id", ondelete="SET NULL"), nullable=True
    )
    item_kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="material")
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_md5: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Пакет D: Telegram `file_unique_id` — дедуп медиа ДО `GetFileRequest`.
    file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    ai_classification: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ai_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    moderation_status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="pending"
    )
    moderation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    material_id: Mapped[int | None] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Фаза 3: когда бот отправил карточку в TG_ADMIN_CHAT_ID (анти-спам при бэкфилле).
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TelegramMessage(Base):
    """Идемпотентность сообщений Telegram: (chat_id, message_id) обрабатывается один раз.

    Также аудит: почему сообщение пропущено (видео/стикер/размер/дубль) и в какую
    строку очереди модерации оно попало.
    """

    __tablename__ = "telegram_messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_tg_message"),
        Index("ix_tg_messages_source", "source_id", "message_id"),
        Index(
            "ix_tg_messages_queue_item_id",
            "queue_item_id",
            postgresql_where=text("queue_item_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    grouped_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    message_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # document|album|cloud|text|other
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # queued|duplicate|skipped|rejected|ingested|failed
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Пакет D: Telegram `file_unique_id` (аудит дедупа до скачивания).
    file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    queue_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("scraped_items_queue.id", ondelete="SET NULL"), nullable=True
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DiscoveredSource(Base):
    """Единая очередь находок источников (Пакет D): кандидат → approve/reject.

    `rejected` — постоянный чёрный список: скрапер больше не предлагает этот
    `identifier`. `approved` — источник зарегистрирован в рабочем списке сбора.
    """

    __tablename__ = "discovered_sources"
    __table_args__ = (
        Index("ix_discovered_status_score", "status", "score"),
        Index("ix_discovered_created_at", "created_at"),
        Index("ix_discovered_type", "source_type"),
        CheckConstraint(
            "source_type IN ('telegram', 'github', 'website', 'cloud_folder')",
            name="ck_discovered_source_type",
        ),
        CheckConstraint(
            "status IN ('candidate', 'approved', 'rejected')", name="ck_discovered_status"
        ),
        CheckConstraint("score >= 0 AND score <= 100", name="ck_discovered_score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    identifier: Mapped[str] = mapped_column(String(600), nullable=False, unique=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    discovered_from: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    preview_meta: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="candidate")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(100), nullable=True)


class KnowledgeArticle(Base):
    """Полезные текстовые статьи/гайды о МАИ (не смешиваются с отзывами)."""

    __tablename__ = "knowledge_articles"
    __table_args__ = (
        Index("ix_articles_tsv", "search_tsv", postgresql_using="gin"),
        Index("ix_articles_category", "category"),
        Index(
            "ix_knowledge_articles_source_id",
            "source_id",
            postgresql_where=text("source_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sources.id", ondelete="SET NULL"), nullable=True
    )
    url: Mapped[str] = mapped_column(String(1000), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, server_default="other")
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    search_tsv = mapped_column(TSVECTOR, nullable=True)
    published_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# --- Фаза 7A: структура расписания МАИ ---------------------------------------


class StudyGroup(Base):
    """Учебная группа из расписания МАИ (`М8О-101БВ-26`).

    `level` — нормализованная ступень (`Б`, `БВ`, `С`, `СВ`, `М`, `А`),
    `raw_suffix` — исходный буквенный суффикс (`БВк`, `Аапки`, …),
    `form` — `О` (очная) / `В` (вечерняя), `track_key` — ключ преемственности
    курсов одного потока (`8-01-БВ`): по нему материалы привязываются к потоку.
    """

    __tablename__ = "study_groups"
    __table_args__ = (
        Index("ix_study_groups_institute_course", "institute_id", "course"),
        Index("ix_study_groups_track_key", "track_key"),
        Index(
            "ix_study_groups_program_id",
            "program_id",
            postgresql_where=text("program_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    program_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_programs.id", ondelete="SET NULL"), nullable=True
    )
    course: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    group_no: Mapped[str] = mapped_column(String(10), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_suffix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    form: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enrollment_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    track_key: Mapped[str] = mapped_column(String(40), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class GroupSubjectTeacher(Base):
    """Агрегированная связь «группа ↔ предмет ↔ преподаватель» с типами занятий."""

    __tablename__ = "group_subject_teachers"
    __table_args__ = (
        Index("ix_gst_subject_teacher", "subject_id", "teacher_id"),
        Index(
            "uq_gst_group_subject_teacher",
            "group_id",
            "subject_id",
            text("COALESCE(teacher_id, 0)"),
            unique=True,
        ),
        Index(
            "ix_gst_teacher_id",
            "teacher_id",
            postgresql_where=text("teacher_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("study_groups.id", ondelete="CASCADE"), nullable=False
    )
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )
    lesson_types: Mapped[list[str]] = mapped_column(
        ARRAY(Text()), nullable=False, server_default=text("'{}'::text[]")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AnonProfile(Base):
    """Анонимный профиль студента (cookie `anon_token` → sha256)."""

    __tablename__ = "anon_profiles"
    __table_args__ = (
        Index("ix_anon_profiles_group", "group_id"),
        Index(
            "ix_anon_profiles_institute_id",
            "institute_id",
            postgresql_where=text("institute_id IS NOT NULL"),
        ),
    )

    user_token_hash: Mapped[str] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="CASCADE"), primary_key=True
    )
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_groups.id", ondelete="SET NULL"), nullable=True
    )
    course: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AnonFavorite(Base):
    """Избранное анонимного пользователя: группа/предмет/преподаватель/материал."""

    __tablename__ = "anon_favorites"
    __table_args__ = (
        UniqueConstraint("user_token_hash", "entity_type", "entity_id", name="uq_anon_favorites"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_token_hash: Mapped[str] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="CASCADE"), nullable=False
    )
    # group | subject | teacher | material
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )





class StudyProgram(Base):
    """Образовательная программа МАИ из `sveden/education/obrazovanie_5` (Фаза 7D-1).

    Справочник метаданных и прямых ссылок на PDF (`EP_*`, `Annotations_*`,
    `Description_*`, `EGr_*`). Сами PDF не скачиваются — это карта документов.
    """

    __tablename__ = "study_programs"
    __table_args__ = (
        UniqueConstraint("code", "name", "level", "form", name="uq_study_programs_key"),
        Index("ix_study_programs_level", "level"),
        Index("ix_study_programs_institute", "institute_id"),
        Index("ix_study_programs_department", "department_id"),
        CheckConstraint(
            "sync_status IN ('pending', 'parsed', 'partial', 'no_docs', 'error')",
            name="ck_study_programs_sync_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(400), nullable=False)
    level: Mapped[str] = mapped_column(String(120), nullable=False)
    form: Mapped[str] = mapped_column(String(60), nullable=False)
    description_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    curriculum_urls: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    annotations_urls: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    schedule_graph_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True
    )
    program_embedding = mapped_column(HALFVEC(1024), nullable=True)
    sync_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MaterialApplicability(Base):
    """Реляционная таблица применимости материалов M:N (W2-01 / M1, Проект C.1 §1.2)."""

    __tablename__ = "material_applicability"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('group', 'program', 'department', 'institute', 'general_mai')",
            name="ck_mat_app_scope_type",
        ),
        CheckConstraint(
            "match_kind IN ('exact_teacher', 'same_department', 'same_program', "
            "'cross_institute_similar', 'general_mai')",
            name="ck_mat_app_match_kind",
        ),
        CheckConstraint(
            "relevance_score >= 0.0 AND relevance_score <= 1.0",
            name="ck_mat_app_relevance_score",
        ),
        CheckConstraint(
            "source IN ('origin', 'gst_rule', 'program_bge', 'manual_admin')",
            name="ck_mat_app_source",
        ),
        CheckConstraint(
            "(scope_type = 'institute'   AND institute_id  IS NOT NULL AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR "
            "(scope_type = 'department'  AND department_id IS NOT NULL AND institute_id  IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR "
            "(scope_type = 'program'     AND program_id    IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND group_id IS NULL) OR "
            "(scope_type = 'group'       AND group_id      IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND program_id IS NULL) OR "
            "(scope_type = 'general_mai' AND institute_id  IS NULL     AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL)",
            name="ck_mat_app_scope_target",
        ),
        Index(
            "uq_mat_app_target_kind",
            "material_id",
            "scope_type",
            "institute_id",
            "department_id",
            "program_id",
            "group_id",
            "match_kind",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_mat_app_inst_score",
            "institute_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'institute'"),
        ),
        Index(
            "ix_mat_app_dept_score",
            "department_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'department'"),
        ),
        Index(
            "ix_mat_app_prog_score",
            "program_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'program'"),
        ),
        Index(
            "ix_mat_app_group_score",
            "group_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'group'"),
        ),
        Index(
            "ix_mat_app_general",
            "material_id",
            text("relevance_score DESC"),
            postgresql_where=text("scope_type = 'general_mai'"),
        ),
        Index("ix_mat_app_source", "source", "material_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), nullable=False
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="CASCADE"), nullable=True
    )
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="CASCADE"), nullable=True
    )
    program_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_programs.id", ondelete="CASCADE"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_groups.id", ondelete="CASCADE"), nullable=True
    )
    match_kind: Mapped[str] = mapped_column(String(28), nullable=False)
    relevance_score: Mapped[float] = mapped_column(REAL, nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StudyProgramSubject(Base):
    """Матрица «Программа ↔ Дисциплина» + вектор аннотации РП (W2-01 / M1, Проект C.1 §2.1)."""

    __tablename__ = "study_program_subjects"
    __table_args__ = (
        CheckConstraint(
            "source_kind IN ('annotation_pdf', 'ep_pdf', 'gst_inferred')",
            name="ck_sps_source_kind",
        ),
        Index("ix_sps_subject_id", "subject_id"),
        Index(
            "ix_sps_embed_hnsw",
            "annotation_embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"annotation_embedding": "halfvec_cosine_ops"},
            postgresql_where=text("annotation_embedding IS NOT NULL"),
        ),
    )

    program_id: Mapped[int] = mapped_column(
        ForeignKey("study_programs.id", ondelete="CASCADE"), primary_key=True
    )
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    annotation_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    annotation_embedding = mapped_column(HALFVEC(1024), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    source_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    is_core_general: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SubjectAlias(Base):
    """Нормализованный реестр синонимов, сленга и опечаток предметов (W2-01 / M2)."""

    __tablename__ = "subject_aliases"
    __table_args__ = (
        CheckConstraint(
            "alias_type IN ('slang', 'abbr', 'official_variant', 'typo')",
            name="ck_subject_aliases_type",
        ),
        CheckConstraint(
            "priority BETWEEN 0 AND 1000",
            name="ck_subject_aliases_priority",
        ),
        Index("uq_subject_aliases_norm", "alias_norm", unique=True),
        Index(
            "ix_subject_aliases_norm_trgm",
            "alias_norm",
            postgresql_using="gin",
            postgresql_ops={"alias_norm": "gin_trgm_ops"},
        ),
        Index("ix_subject_aliases_subject_id", "subject_id", text("priority DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_norm: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_type: Mapped[str] = mapped_column(String(20), nullable=False)
    priority: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=100, server_default=text("100")
    )
    created_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="seed", server_default=text("'seed'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SubjectRedirect(Base):
    """Редиректы слитых дублей `subjects` (W2-01 / M2)."""

    __tablename__ = "subject_redirects"
    __table_args__ = (Index("ix_subject_redirects_canonical", "canonical_subject_id"),)

    old_subject_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    old_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    merged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SubjectTeacher(Base):
    """Лёгкая проекция «предмет ↔ преподаватель» из GST (W2-01 / M3)."""

    __tablename__ = "subject_teachers"
    __table_args__ = (Index("ix_subject_teachers_teacher_id", "teacher_id"),)

    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    teacher_id: Mapped[int] = mapped_column(
        ForeignKey("teachers.id", ondelete="CASCADE"), primary_key=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


