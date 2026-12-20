"""SQLAlchemy Core-описания таблиц, с которыми работает scraper.

Полные ORM-модели есть в backend (app/models_knowledge.py); здесь — только нужные
колонки как единый контракт для INSERT ... ON CONFLICT.
Parity-тест (tests/test_schema_parity.py) проверяет, что колонки существуют в БД.
"""
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID

metadata = MetaData()

departments = Table(
    "departments",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("code", String(20)),
    Column("name", String(200)),
    Column("institute_id", Integer),
)

subjects = Table(
    "subjects",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("canonical_name", String(200)),
    Column("aliases", JSONB),
    Column("department_id", Integer),
)

teachers = Table(
    "teachers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("full_name", String(200)),
    Column("surname", String(100)),
    Column("normalized_name", String(200)),
    Column("department_id", Integer),
    Column("academic_degree", String(200)),
    Column("official_url", String(600)),
    # Фаза 7A: UUID из расписания (ppc.php?guid=…), ключ стыковки групп и пар.
    Column("schedule_guid", UUID(as_uuid=True)),
    Column("subjects_json", JSONB),
    Column("aliases", JSONB),
    Column("bio_raw", Text),
    Column("teaching_style", String(60)),
    Column("strictness_score", Numeric(3, 1)),
    Column("requirements_summary", Text),
    Column("exam_tips", Text),
    Column("ai_assistant_instructions", Text),
    Column("reviews_count", Integer),
    Column("reviews_hash", String(64)),
    Column("profile_updated_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

teacher_reviews = Table(
    "teacher_reviews",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("teacher_id", Integer),
    Column("source_id", Integer),
    Column("source_url", String(1000)),
    Column("raw_text", Text),
    Column("rating", Numeric(3, 1)),
    Column("review_date", Date),
    Column("review_hash", String(64)),
    # Пакет C: approved|pending|rejected (rejected = скрыт цензурой).
    Column("moderation_status", String(16)),
    Column("created_at", DateTime(timezone=True)),
)

web_sources = Table(
    "web_sources",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(200)),
    Column("base_url", String(600)),
    Column("source_type", String(30)),
    Column("adapter_name", String(60)),
    Column("crawl_interval_hours", Integer),
    Column("max_pages", Integer),
    Column("allowed_domains", JSONB),
    Column("config_json", JSONB),
    Column("is_active", Boolean),
    Column("last_crawled_at", DateTime(timezone=True)),
    Column("last_status", String(20)),
    Column("last_error", Text),
    Column("run_requested_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
    # --- Фаза 3: Telegram-источник (миграция telegram_sources_and_moderation) ---
    Column("chat_ref", String(300)),
    Column("tg_chat_id", BigInteger),
    Column("default_institute_id", Integer),
    Column("default_subject_id", Integer),
    Column("last_message_id", BigInteger),
    Column("history_limit", Integer),
    Column("last_sync_at", DateTime(timezone=True)),
    # --- Пакет D: условные запросы и адаптивная частота опроса ---
    Column("etag", String(300)),
    Column("last_modified", String(100)),
    Column("last_new_item_at", DateTime(timezone=True)),
    Column("empty_runs_count", Integer),
)

crawl_runs = Table(
    "crawl_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("trigger", String(20)),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(20)),
    Column("pages_scanned", Integer),
    Column("pages_changed", Integer),
    Column("items_created", Integer),
    Column("items_skipped", Integer),
    Column("error_summary", Text),
)

crawled_pages = Table(
    "crawled_pages",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("url", String(1000)),
    Column("title", String(300)),
    Column("content_hash", String(64)),
    Column("etag", String(300)),
    Column("last_modified", String(100)),
    Column("http_status", Integer),
    Column("last_crawled_at", DateTime(timezone=True)),
)

scraped_items_queue = Table(
    "scraped_items_queue",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("run_id", Integer),
    Column("item_kind", String(20)),
    Column("url", String(1000)),
    Column("file_url", String(1000)),
    Column("filename", String(300)),
    Column("mime_type", String(120)),
    Column("file_size", Integer),
    Column("file_sha256", String(64)),
    Column("file_md5", String(32)),
    # Пакет D: Telegram `file_unique_id` — дедуп медиа ДО скачивания.
    Column("file_unique_id", String(128)),
    Column("title", String(300)),
    Column("payload_json", JSONB),
    Column("ai_classification", JSONB),
    Column("ai_confidence", Numeric(4, 3)),
    Column("moderation_status", String(20)),
    Column("moderation_note", Text),
    Column("material_id", Integer),
    Column("reviewed_at", DateTime(timezone=True)),
    # Фаза 3: когда бот отправил карточку в админ-чат (анти-спам при бэкфилле).
    Column("notified_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

# Фаза 3: идемпотентность сообщений Telegram — один и тот же пост из 3 чатов
# не должен превращаться в 3 карточки модерации.
telegram_messages = Table(
    "telegram_messages",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("chat_id", BigInteger),
    Column("message_id", BigInteger),
    Column("grouped_id", BigInteger),
    Column("message_date", DateTime(timezone=True)),
    # document|album|cloud|text|other
    Column("kind", String(20)),
    # queued|duplicate|skipped|rejected|ingested|failed
    Column("status", String(20)),
    Column("reason", String(200)),
    Column("file_sha256", String(64)),
    Column("file_size", Integer),
    # Пакет D: `file_unique_id` для аудита дедупа до скачивания.
    Column("file_unique_id", String(128)),
    Column("queue_item_id", Integer),
    Column("processed_at", DateTime(timezone=True)),
)

# Пакет D: единая очередь находок источников (`candidate|approved|rejected`).
discovered_sources = Table(
    "discovered_sources",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_type", String(20), nullable=False),
    Column("identifier", String(600), nullable=False),
    Column("title", String(300)),
    Column("url", String(1000)),
    Column("discovered_from", String(1000)),
    Column("preview_meta", JSONB, nullable=False),
    Column("score", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True)),
    Column("decided_at", DateTime(timezone=True)),
    Column("decided_by", String(100)),
)

knowledge_articles = Table(
    "knowledge_articles",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("url", String(1000)),
    Column("title", String(300)),
    Column("category", String(40)),
    Column("content_md", Text),
    Column("content_hash", String(64)),
    Column("search_tsv", TSVECTOR),
    Column("published_at", Date),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

material_files = Table(
    "material_files",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("material_id", Integer),
    Column("file_hash", String(64)),
)

# Библиотека материалов: только колонки, нужные scraper (parity с реальной схемой БД).
# institute_id/subject_id/teacher_id — nullable FK на дерево знаний (миграция b7d1f4c2a9e3).
materials = Table(
    "materials",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("title", String(300)),
    Column("discipline", String(200)),
    Column("institute", String(200)),
    Column("teacher", String(200)),
    # lecture|lab|test|exam|report|homework|coursework|other
    Column("type", String(30)),
    Column("institute_id", Integer),
    Column("subject_id", Integer),
    Column("teacher_id", Integer),
    # Фаза 7A: ключ потока/профиля (`8-01-БВ`).
    Column("track_key", String(40)),
    # Фаза 18: автохил (миграция c7d2e9f4a1b8) — попытки и качество разметки.
    Column("heal_retry_count", Integer),
    Column("markup_quality", String(16)),
)

# --- Фаза 7A: структура расписания МАИ ---------------------------------------
# Полные ORM-модели — в backend/app/models_knowledge.py; здесь только контракт
# для INSERT ... ON CONFLICT (parity-тест проверяет наличие колонок в БД).
study_groups = Table(
    "study_groups",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("code", String(40)),
    Column("institute_id", Integer),
    Column("course", Integer),
    Column("group_no", String(10)),
    Column("level", String(16)),
    Column("raw_suffix", String(16)),
    Column("form", String(16)),
    Column("enrollment_year", Integer),
    Column("track_key", String(40)),
    Column("is_active", Boolean),
    Column("created_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

group_subject_teachers = Table(
    "group_subject_teachers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("group_id", Integer),
    Column("subject_id", Integer),
    Column("teacher_id", Integer),
    Column("lesson_types", ARRAY(Text)),
    Column("updated_at", DateTime(timezone=True)),
)

# W1-04 (B-2.1): Transactional Outbox (parity с миграцией f3a8c1d7e2b9).
outbox_events = Table(
    "outbox_events",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("event_type", String(40), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("dedup_key", String(160)),
    Column("status", String(16), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("claimed_at", DateTime(timezone=True)),
    Column("locked_by", String(120)),
    Column("last_error", Text),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
