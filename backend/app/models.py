from datetime import datetime
from sqlalchemy import (
    BigInteger, String, Text, Integer, Boolean, DateTime, ForeignKey, UniqueConstraint, Index, CheckConstraint, func, text
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship
from pgvector.sqlalchemy import Vector
from .db import Base

class AnonymousUser(Base):
    __tablename__ = "anonymous_users"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reputation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

class Material(Base):
    __tablename__ = "materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    discipline: Mapped[str] = mapped_column(String(200), default="", index=True)
    institute: Mapped[str] = mapped_column(String(200), default="")
    course: Mapped[int | None] = mapped_column(Integer, nullable=True)
    semester: Mapped[int | None] = mapped_column(Integer, nullable=True)
    teacher: Mapped[str] = mapped_column(String(200), default="")
    # lecture|lab|test|exam|report|homework|coursework|other
    type: Mapped[str] = mapped_column(String(30), default="other", index=True)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)

    # --- Привязка к дереву знаний (nullable: старые загрузки только с текстом) ---
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    subject_id: Mapped[int | None] = mapped_column(
        ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True
    )
    teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )
    # Фаза 7A: ключ потока/профиля (`8-01-БВ`) — задел под привязку материалов к группе.
    track_key: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)

    uploader_hash: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("anonymous_users.token_hash"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="ready")  # ready|processing|failed
    # --- Карантинная модерация UGC (миграция f2b7c9d1a4e6) -------------------
    # `pending` — студенческая загрузка ждёт решения админа (не видна в каталоге,
    # поиске и ИИ); `approved` — опубликован; `rejected` — отклонён (файлы
    # удалены из MinIO, запись сохранена для аудита). Материалы парсера и все
    # исторические записи получают `approved` через server_default.
    moderation_status: Mapped[str] = mapped_column(String(20), default="approved")
    moderation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    moderated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Кто загрузил: `web` | `bot` | `scraper` (NULL у исторических записей).
    uploader_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # --- Фаза 18: двухуровневый инкрементальный автохил ----------------------
    #: Сколько раз материал уже попадал в быстрый автохил (максимум 3 попытки).
    heal_retry_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, server_default="0"
    )
    #: Признак качества разметки: `clean` | `dirty` | `unknown`.
    markup_quality: Mapped[str] = mapped_column(
        String(16), default="unknown", nullable=False, server_default="unknown"
    )
    # Причина последней неудачи индексации / честная пометка («формат .doc не
    # индексируется»). NULL у успешно проиндексированных материалов.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # content_vector = mapped_column(Vector(384), nullable=True)
    search_tsv = mapped_column(TSVECTOR, nullable=True)

    views: Mapped[int] = mapped_column(Integer, default=0)
    downloads: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[int] = mapped_column(Integer, default=0)  # сумма голосов

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    files: Mapped[list["MaterialFile"]] = relationship(back_populates="material", cascade="all, delete-orphan")

        # В классе Material оставляем только этот индекс:
    __table_args__ = (
        Index("ix_materials_search_tsv", "search_tsv", postgresql_using="gin"),
        # Составные индексы дерева знаний (миграция b7d1f4c2a9e3):
        # вкладки карточки преподавателя + список материалов вкладки.
        Index("ix_materials_teacher_subject_type", "teacher_id", "subject_id", "type"),
        # преподаватели предмета.
        Index("ix_materials_subject_teacher", "subject_id", "teacher_id"),
        # предметы института.
        Index("ix_materials_institute_subject", "institute_id", "subject_id"),
        # Лента материалов и фильтр по статусу (миграция d9a4c1b7e2f5).
        Index("ix_materials_status", "status"),
        CheckConstraint(
            "status IN ('processing', 'ready', 'failed')", name="ck_materials_status"
        ),
        # Карантин UGC (миграция f2b7c9d1a4e6): выборка модерации + публичный каталог.
        Index("ix_materials_moderation", "moderation_status", "created_at"),
        CheckConstraint(
            "moderation_status IN ('pending', 'approved', 'rejected')",
            name="ck_materials_moderation_status",
        ),
        # Фаза 18: автохил — не больше 3 попыток, качество разметки из словаря.
        CheckConstraint(
            "heal_retry_count >= 0 AND heal_retry_count <= 3",
            name="ck_materials_heal_retry",
        ),
        CheckConstraint(
            "markup_quality IN ('clean', 'dirty', 'unknown')",
            name="ck_materials_markup_quality",
        ),
        Index("ix_materials_autoheal", "markup_quality", "heal_retry_count"),
        # Строку про ix_materials_vector удаляем!
    )

class MaterialFile(Base):
    __tablename__ = "material_files"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    storage_key: Mapped[str] = mapped_column(String(300), unique=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    mime_type: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    material: Mapped[Material] = relationship(back_populates="files")
    file_hash = mapped_column(String(64), unique=True, nullable=True)

class Vote(Base):
    __tablename__ = "votes"
    token_hash: Mapped[str] = mapped_column(ForeignKey("anonymous_users.token_hash"), primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False)  # -1 or +1
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class Thread(Base):
    __tablename__ = "threads"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    # Категории: teachers | specific_people | solutions | free
    category: Mapped[str] = mapped_column(String(50), default="free", index=True)
    # Пакет C: pending|approved|rejected — публичная выдача только approved.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved", index=True
    )
    
    author_hash: Mapped[str | None] = mapped_column(ForeignKey("anonymous_users.token_hash"), nullable=True)
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    posts: Mapped[list["Post"]] = relationship(back_populates="thread", cascade="all, delete-orphan")

class Post(Base):
    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Пакет C: pending|approved|rejected — публичная выдача только approved.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved", index=True
    )
    
    author_hash: Mapped[str | None] = mapped_column(ForeignKey("anonymous_users.token_hash"), nullable=True)
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    thread: Mapped[Thread] = relationship(back_populates="posts")

class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), index=True)
    
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding = mapped_column(Vector(1024), nullable=True)  
    
    # НОВАЯ КОЛОНКА: для полнотекстового поиска
    search_tsv = mapped_column(TSVECTOR, nullable=True)

    __table_args__ = (
        Index("ix_chunks_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
        # НОВЫЙ ИНДЕКС: для быстрого FTS
        Index("ix_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        # Пакет E / W1-04 (P2-07): отражение существующего функционального индекса из e9a4b6c2f1d3.
        Index(
            "uq_document_chunks_material_content_md5",
            "material_id",
            func.md5(content),
            unique=True,
        ),
    )


class OutboxEvent(Base):
    """Transactional Outbox для надёжной доставки задач Celery и удалений MinIO (W1-04 / B-2.1)."""

    __tablename__ = "outbox_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    payload = mapped_column(JSONB, nullable=False)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('index_material', 'delete_minio_object')",
            name="ck_outbox_events_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'claimed', 'done', 'dead')",
            name="ck_outbox_events_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_events_attempts"),
        Index(
            "ix_outbox_events_active_due",
            "status",
            "available_at",
            "id",
            postgresql_where=text("status IN ('pending', 'claimed')"),
        ),
        Index(
            "uq_outbox_events_active_dedup",
            "dedup_key",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'claimed') AND dedup_key IS NOT NULL"
            ),
        ),
    )


class MaterialPhash(Base):
    """Перцептивный отпечаток фото-материала (64-битный dHash в hex).

    Зачем: `sha256` не ловит пережатое в Telegram фото, а dHash ловит (порог
    Хэмминга 6). Хранится в БД (а не в JSON `scraper`), потому что backend и
    scraper живут в разных контейнерах и общих томов у них нет.
    """

    __tablename__ = "material_phashes"
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), primary_key=True
    )
    #: 16 hex-символов (64 бита). Строка, а не BIGINT: значение не должно
    #: зависеть от знаковости bigint в PostgreSQL.
    phash: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UploadPref(Base):
    """«Больше не спрашивать»: сохранённые институт/группа/предмет автора.

    `owner_key` — стабильный идентификатор владельца без ПДн:
    `web:<sha256 cookie>` для сайта и `tg:<sha256 tg_user_id>` для бота.
    """

    __tablename__ = "upload_prefs"
    owner_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_groups.id", ondelete="SET NULL"), nullable=True
    )
    subject_id: Mapped[int | None] = mapped_column(
        ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True
    )
    #: Не задавать вопросы при следующей загрузке.
    skip_prompts: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserReport(Base):
    """Жалоба на материал или баг-репорт (Фаза 16).

    Безопасный приём: никаких ПДн (`reporter_key` — хэш cookie/IP),
    авто-триаж хранит в `auto_action_log` и новые, и **старые** значения,
    чтобы карантин/маскировку можно было откатить из админки или бота.
    """

    __tablename__ = "user_reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    #: `material_report` | `bug_report`
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    material_id: Mapped[int | None] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL"), nullable=True
    )
    #: trash|wrong_meta|pii|duplicate|broken_file|ui_bug|search_bug|upload_bug|other
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    page_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: viewport, user_agent, console_errors (без ПДн, ограничен по размеру).
    client_meta = mapped_column(JSONB, nullable=True)
    #: Ключ скриншота в MinIO (`reports/...`), EXIF уже вычищен.
    attachment_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    #: Анонимный хэш cookie/IP (сырые значения не храним).
    reporter_key: Mapped[str] = mapped_column(String(80), nullable=False)
    #: open|auto_fixed|auto_quarantined|resolved|dismissed
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Что изменила система (включая старые значения для отката карантина).
    auto_action_log = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_user_reports_status_kind_created", "status", "kind", "created_at"),
        Index("ix_user_reports_material_reporter", "material_id", "reporter_key"),
        CheckConstraint(
            "kind IN ('material_report', 'bug_report')", name="ck_user_reports_kind"
        ),
        CheckConstraint(
            "status IN ('open', 'auto_fixed', 'auto_quarantined', 'resolved', 'dismissed')",
            name="ck_user_reports_status",
        ),
    )


# Регистрация моделей подсистемы сбора знаний (scraper) в Base.metadata.
# Нужно для alembic env.py (`from app import models`) и autogenerate.
from . import models_knowledge  # noqa: E402,F401