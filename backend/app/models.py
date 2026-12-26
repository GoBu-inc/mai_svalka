from datetime import datetime
from sqlalchemy import (
    BigInteger, String, Text, Integer, SmallInteger, Boolean, DateTime, ForeignKey, UniqueConstraint, Index, CheckConstraint, func, text
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship
from pgvector.sqlalchemy import HALFVEC, Vector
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
    # --- W2-01 (M1, Проект C.1): паспорт фактического происхождения (origin) ---
    origin_institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    origin_department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True
    )
    origin_teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )
    origin_group_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    centroid_embedding = mapped_column(HALFVEC(1024), nullable=True)
    # Фаза 7A: ключ потока/профиля (`8-01-БВ`) — задел под привязку материалов к группе.
    track_key: Mapped[str | None] = mapped_column(String(40), nullable=True)

    uploader_hash: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("anonymous_users.token_hash", ondelete="SET NULL"),
        nullable=True,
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
    # W2-03 (Архитектурный проект 1, A.1): структурные поля происхождения, нейминга,
    # Vision и честного счётчика чанков (вместо записи тегов в title и [Vision:] в error_message).
    source_kind: Mapped[str] = mapped_column(
        String(20), default="digital", nullable=False, server_default="digital"
    )
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title_source: Mapped[str] = mapped_column(
        String(20), default="legacy", nullable=False, server_default="legacy"
    )
    vision_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    vision_meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    chunk_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, server_default="0"
    )
    indexing_notice_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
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
        # W2-01 (M1, M3, P1-12): валидация диапазонов, origin-индексы и FK uploader_hash.
        CheckConstraint(
            "course IS NULL OR (course BETWEEN 1 AND 6)", name="ck_materials_course"
        ),
        CheckConstraint(
            "semester IS NULL OR (semester BETWEEN 1 AND 12)", name="ck_materials_semester"
        ),
        CheckConstraint("views >= 0", name="ck_materials_views_nonneg"),
        CheckConstraint("downloads >= 0", name="ck_materials_downloads_nonneg"),
        # W2-03 (P1-15, P2-13): ограничения новых полей нейминга, Vision и chunk_count.
        CheckConstraint(
            "source_kind IN ('digital','photo','scan','handwritten','slides','archive')",
            name="ck_materials_source_kind",
        ),
        CheckConstraint(
            "page_count IS NULL OR page_count > 0",
            name="ck_materials_page_count_pos",
        ),
        CheckConstraint(
            "title_source IN ('manual','vision','llm','heuristic','filename','legacy')",
            name="ck_materials_title_source",
        ),
        CheckConstraint(
            "chunk_count >= 0",
            name="ck_materials_chunk_count_nonneg",
        ),
        CheckConstraint(
            "indexing_notice_code IS NULL OR indexing_notice_code IN ("
            "'ocr_empty','ocr_partial_5p','unsupported_format','doc_legacy','processing_failed'"
            ")",
            name="ck_materials_indexing_notice_code",
        ),
        Index(
            "ix_materials_origin_department_id",
            "origin_department_id",
            postgresql_where=text("origin_department_id IS NOT NULL"),
        ),
        Index(
            "ix_materials_origin_teacher_id",
            "origin_teacher_id",
            postgresql_where=text("origin_teacher_id IS NOT NULL"),
        ),
        Index(
            "ix_materials_origin_inst_subj",
            "origin_institute_id",
            "subject_id",
            postgresql_where=text("moderation_status = 'approved'"),
        ),
        Index(
            "ix_materials_uploader_hash",
            "uploader_hash",
            postgresql_where=text("uploader_hash IS NOT NULL"),
        ),
        # W3-01a (P1-13): горячие частичные и trgm-индексы каталога.
        Index(
            "ix_materials_approved_created",
            text("created_at DESC"),
            text("id DESC"),
            postgresql_where=text("moderation_status = 'approved'"),
        ),
        Index(
            "ix_materials_approved_inst_subj_created",
            "institute_id",
            "subject_id",
            text("created_at DESC"),
            text("id DESC"),
            postgresql_where=text("moderation_status = 'approved'"),
        ),
        Index(
            "ix_materials_discipline_trgm",
            "discipline",
            postgresql_using="gin",
            postgresql_ops={"discipline": "gin_trgm_ops"},
        ),
        # Строку про ix_materials_vector удаляем!
    )

class MaterialFile(Base):
    __tablename__ = "material_files"
    __table_args__ = (
        CheckConstraint("size >= 0", name="ck_material_files_size_nonneg"),
        CheckConstraint(
            "sanitization_status IN ("
            "'pending', 'clean', 'failed', 'manual_review', 'skipped_official', 'legacy'"
            ")",
            name="ck_material_files_sanitization_status",
        ),
        CheckConstraint(
            "preview_status IN ('none', 'pending', 'ready', 'failed', 'unsupported')",
            name="ck_material_files_preview_status",
        ),
        CheckConstraint(
            "preview_pages >= 0", name="ck_material_files_preview_pages_nonneg"
        ),
        Index(
            "ix_material_files_original_sha256",
            "original_sha256",
            postgresql_where=text("original_sha256 IS NOT NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    storage_key: Mapped[str] = mapped_column(String(300), unique=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    mime_type: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    material: Mapped[Material] = relationship(back_populates="files")
    file_hash = mapped_column(String(64), unique=True, nullable=True)
    # W2-02a (Проект B2): оригинальные форматы, карантин санитайзера и WebP-превью.
    original_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    original_ext: Mapped[str | None] = mapped_column(String(16), nullable=True)
    raw_storage_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    legacy_storage_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    sanitization_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default=text("'pending'")
    )
    sanitized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sanitization_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    preview_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none", server_default=text("'none'")
    )
    preview_pages: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )

class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (Index("ix_votes_material_id", "material_id"),)
    token_hash: Mapped[str] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="CASCADE"), primary_key=True
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False)  # -1 or +1
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class Thread(Base):
    __tablename__ = "threads"
    __table_args__ = (
        Index(
            "ix_threads_author_hash",
            "author_hash",
            postgresql_where=text("author_hash IS NOT NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    # Категории: teachers | specific_people | solutions | free
    category: Mapped[str] = mapped_column(String(50), default="free", index=True)
    # Пакет C: pending|approved|rejected — публичная выдача только approved.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved", index=True
    )
    
    author_hash: Mapped[str | None] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="SET NULL"), nullable=True
    )
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    posts: Mapped[list["Post"]] = relationship(back_populates="thread", cascade="all, delete-orphan")

class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (
        Index(
            "ix_posts_author_hash",
            "author_hash",
            postgresql_where=text("author_hash IS NOT NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[int] = mapped_column(ForeignKey("threads.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Пакет C: pending|approved|rejected — публичная выдача только approved.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved", index=True
    )
    
    author_hash: Mapped[str | None] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="SET NULL"), nullable=True
    )
    
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    thread: Mapped[Thread] = relationship(back_populates="posts")

class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), index=True)
    # W2-01 (P1-07, B-2.3, B-4.2): привязка к конкретному файлу и метаданные чанка.
    file_id: Mapped[int | None] = mapped_column(
        ForeignKey("material_files.id", ondelete="CASCADE"), nullable=True
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_heading: Mapped[str | None] = mapped_column(Text, nullable=True)
    
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding = mapped_column(Vector(1024), nullable=True)  
    
    # НОВАЯ КОЛОНКА: для полнотекстового поиска
    search_tsv = mapped_column(TSVECTOR, nullable=True)

    __table_args__ = (
        CheckConstraint("chunk_index >= 0", name="ck_document_chunks_chunk_index_nonneg"),
        CheckConstraint(
            "page_number IS NULL OR page_number >= 1",
            name="ck_document_chunks_page_number_pos",
        ),
        # W3-01 (B-4.3): partial HNSW halfvec(1024) вместо float32 ix_chunks_embedding.
        Index(
            "ix_chunks_embedding_hv",
            text("(embedding::halfvec(1024)) halfvec_cosine_ops"),
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 128},
            postgresql_where=text("embedding IS NOT NULL"),
        ),
        Index(
            "ix_chunks_material_with_embed",
            "material_id",
            postgresql_where=text("embedding IS NOT NULL"),
        ),
        # НОВЫЙ ИНДЕКС: для быстрого FTS
        Index("ix_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        # Пакет E / W1-04 (P2-07): отражение существующего функционального индекса из e9a4b6c2f1d3.
        Index(
            "uq_document_chunks_material_content_md5",
            "material_id",
            func.md5(content),
            unique=True,
        ),
        Index(
            "ix_chunks_file_chunk",
            "file_id",
            "chunk_index",
            postgresql_where=text("file_id IS NOT NULL"),
        ),
        Index("ix_chunks_material_file", "material_id", "file_id"),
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
    __table_args__ = (
        Index("ix_material_phashes_b0", "b0"),
        Index("ix_material_phashes_b1", "b1"),
        Index("ix_material_phashes_b2", "b2"),
        Index("ix_material_phashes_b3", "b3"),
        Index("ix_material_phashes_b4", "b4"),
        Index("ix_material_phashes_b5", "b5"),
        Index("ix_material_phashes_b6", "b6"),
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), primary_key=True
    )
    #: 16 hex-символов (64 бита). Строка, а не BIGINT: значение не должно
    #: зависеть от знаковости bigint в PostgreSQL.
    phash: Mapped[str] = mapped_column(String(16), nullable=False)
    # W5-03 (P2-09 / B-6.3): 7 полос dHash (6×9 бит + 1×10 бит) для O(1)-поиска Hamming <= 6.
    b0: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b1: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b2: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b3: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b4: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b5: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    b6: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UploadPref(Base):
    """«Больше не спрашивать»: сохранённые институт/группа/предмет автора.

    `owner_key` — стабильный идентификатор владельца без ПДн:
    `web:<sha256 cookie>` для сайта и `tg:<sha256 tg_user_id>` для бота.
    """

    __tablename__ = "upload_prefs"
    __table_args__ = (
        Index(
            "ix_upload_prefs_group_id",
            "group_id",
            postgresql_where=text("group_id IS NOT NULL"),
        ),
        Index(
            "ix_upload_prefs_institute_id",
            "institute_id",
            postgresql_where=text("institute_id IS NOT NULL"),
        ),
        Index(
            "ix_upload_prefs_subject_id",
            "subject_id",
            postgresql_where=text("subject_id IS NOT NULL"),
        ),
    )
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


class TakedownHash(Base):
    """Реестр хешей заблокированных материалов (правообладатели / DMCA / 152-ФЗ)."""

    __tablename__ = "takedown_hashes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dhash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source_report_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_reports.id", ondelete="SET NULL"), nullable=True
    )
    #: Без FK намеренно, чтобы запись переживала hard-delete материала.
    source_material_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    added_by: Mapped[str] = mapped_column(
        String(128), nullable=False, default="admin", server_default=text("'admin'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("sha256 IS NOT NULL OR dhash IS NOT NULL", name="ck_takedown_hashes_hash_present"),
        CheckConstraint("sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'", name="ck_takedown_hashes_sha256_hex"),
        CheckConstraint("dhash IS NULL OR dhash ~ '^[0-9a-f]{16}$'", name="ck_takedown_hashes_dhash_hex"),
        Index("uq_takedown_hashes_sha256", "sha256", unique=True, postgresql_where=text("sha256 IS NOT NULL")),
        Index("uq_takedown_hashes_dhash_only", "dhash", unique=True, postgresql_where=text("sha256 IS NULL AND dhash IS NOT NULL")),
        Index("ix_takedown_hashes_dhash", "dhash", postgresql_where=text("dhash IS NOT NULL")),
        Index("ix_takedown_hashes_source_report_id", "source_report_id", postgresql_where=text("source_report_id IS NOT NULL")),
        Index("ix_takedown_hashes_created_at", text("created_at DESC"), text("id DESC")),
    )


# Регистрация моделей подсистемы сбора знаний (scraper) в Base.metadata.
# Нужно для alembic env.py (`from app import models`) и autogenerate.
from . import models_knowledge  # noqa: E402,F401
from .models_knowledge import (  # noqa: E402,F401
    MaterialApplicability,
    StudyProgramSubject,
    SubjectAlias,
    SubjectRedirect,
    SubjectTeacher,
)