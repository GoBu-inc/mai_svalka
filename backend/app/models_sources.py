"""ORM-модели источников скрапера, очереди и статей (вынесены из `models_knowledge.py`)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class WebSource(Base):
    """Реестр источников для парсера (сайты и Telegram-каналы)."""

    __tablename__ = "web_sources"
    __table_args__ = (
        Index("ix_sources_type", "source_type"),
        Index("ix_sources_due", "is_active", "last_crawled_at"),
        # Один и тот же Telegram-чат нельзя завести дважды (после resolve username -> id).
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
    crawl_interval_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="168"
    )
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    allowed_domains: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    config_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    last_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    chat_ref: Mapped[str | None] = mapped_column(String(300), nullable=True)
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    display_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    tg_username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tg_topic_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    default_subject_id: Mapped[int | None] = mapped_column(
        ForeignKey("subjects.id", ondelete="SET NULL"), nullable=True
    )
    last_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    history_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="100"
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    etag: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_new_item_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    empty_runs_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    consecutive_dns_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    frozen_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    runs: Mapped[list["CrawlRun"]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class CrawlRun(Base):
    """Журнал запусков обхода источника."""

    __tablename__ = "crawl_runs"
    __table_args__ = (Index("ix_runs_source_started", "source_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="schedule"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="running"
    )
    pages_scanned: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    pages_changed: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    items_created: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    items_skipped: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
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
    last_crawled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ScrapedItem(Base):
    """Очередь найденных материалов: карантин / автопубликация."""

    __tablename__ = "scraped_items_queue"
    __table_args__ = (
        Index("ix_queue_source", "source_id"),
        Index("ix_queue_file_unique_id", "file_unique_id"),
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
    item_kind: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="material"
    )
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    file_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_md5: Mapped[str | None] = mapped_column(String(32), nullable=True)
    file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    payload_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    ai_classification: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ai_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    moderation_status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="pending"
    )
    moderation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    material_id: Mapped[int | None] = mapped_column(
        ForeignKey("materials.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TelegramMessage(Base):
    """Идемпотентность сообщений Telegram: (chat_id, message_id) обрабатывается один раз."""

    __tablename__ = "telegram_messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_tg_message"),
        Index("ix_tg_messages_source", "source_id", "message_id"),
        Index("ix_tg_messages_file_unique_id", "file_unique_id"),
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
    message_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    queue_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("scraped_items_queue.id", ondelete="SET NULL"), nullable=True
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DiscoveredSource(Base):
    """Единая очередь находок источников (Пакет D): кандидат -> approve/reject."""

    __tablename__ = "discovered_sources"
    __table_args__ = (
        Index("ix_discovered_status_score", "status", "score"),
        Index("ix_discovered_created_at", "created_at"),
        Index("ix_discovered_type", "source_type"),
        CheckConstraint(
            "source_type IN ('telegram', 'github', 'gitlab', 'website', 'cloud_folder')",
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
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="candidate"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decided_by: Mapped[str | None] = mapped_column(String(100), nullable=True)


class KnowledgeArticle(Base):
    """Полезные текстовые статьи/гайды о МАИ (не смешиваются с отзывами)."""

    __tablename__ = "knowledge_articles"
    __table_args__ = (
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
    category: Mapped[str] = mapped_column(
        String(40), nullable=False, server_default="other"
    )
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    search_tsv = mapped_column(TSVECTOR, nullable=True)
    published_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TrackedRepository(Base):
    """Реестр отслеживаемых GitHub/GitLab репозиториев и их прогресса обхода."""

    __tablename__ = "tracked_repositories"
    __table_args__ = (
        CheckConstraint("provider IN ('github', 'gitlab')", name="ck_tracked_repos_provider"),
        Index("ix_tracked_repos_source_id", "source_id"),
        Index("uq_tracked_repos_provider_name", "provider", text("lower(full_name)"), unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    html_url: Mapped[str] = mapped_column(String(600), nullable=False)
    default_branch: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    files_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_ingested: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    pending_files_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    institute_number: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    is_seed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TgDialogCandidate(Base):
    """Кандидаты групповых Telegram-чатов/каналов и топиков для импорта в источники."""

    __tablename__ = "tg_dialog_candidates"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('channel', 'megagroup', 'group')",
            name="ck_tg_dialog_candidates_kind",
        ),
        Index("ix_tg_dialog_candidates_source_id", "source_id"),
        Index("uq_tg_dialog_chat_topic", "tg_chat_id", "topic_id", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tg_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    topic_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    tg_username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    participants_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_forum: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sources.id", ondelete="SET NULL"), nullable=True
    )
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TgMediaRetry(Base):
    """Очередь отложенного добора медиа Telegram после таймаута/разрыва (M3)."""

    __tablename__ = "tg_media_retries"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_tg_media_retries_chat_msg"),
        CheckConstraint("status IN ('pending', 'done', 'dead')", name="ck_tg_media_retries_status"),
        Index("ix_tg_media_retries_source_id", "source_id"),
        Index("ix_tg_media_retries_due", "status", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sources.id", ondelete="CASCADE"), nullable=True
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    next_retry_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


__all__ = [
    "CrawlRun",
    "CrawledPage",
    "DiscoveredSource",
    "KnowledgeArticle",
    "ScrapedItem",
    "TelegramMessage",
    "TgDialogCandidate",
    "TgMediaRetry",
    "TrackedRepository",
    "WebSource",
]
