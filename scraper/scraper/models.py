"""SQLAlchemy Core-описания таблиц, с которыми работает scraper.

Полные ORM-модели есть в backend (app/models_knowledge.py); здесь — только нужные
колонки как единый контракт для INSERT ... ON CONFLICT.
Parity-тест (tests/test_schema_parity.py) проверяет, что колонки существуют в БД.
"""
from sqlalchemy import (
    BigInteger,
    Boolean,
    CHAR,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, TSVECTOR, UUID
from sqlalchemy.types import UserDefinedType


class HalfVec(UserDefinedType):
    """Лёгкий Core-тип `halfvec(N)` без зависимости от `pgvector`/ML (W2-01)."""

    cache_ok = True

    def __init__(self, dim: int = 1024) -> None:
        self.dim = int(dim)

    def get_col_spec(self, **_kw) -> str:
        return f"halfvec({self.dim})"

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
    # W2-01 (M1): unknown | narrow_dept | multi_institute | university_core
    Column("scope_kind", String(20), nullable=False),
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
    Column("display_title", String(300)),
    Column("tg_username", String(100)),
    Column("tg_topic_id", Integer),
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
    # M3: авто-заморозка NXDOMAIN доменов.
    Column("consecutive_dns_failures", Integer, nullable=False),
    Column("frozen_reason", String(64)),
    Column("frozen_at", DateTime(timezone=True)),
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
    Column("size", Integer),
    Column("file_hash", String(64)),
    # W2-02a (Проект B2): оригинальные форматы, санитизация и WebP-превью.
    Column("original_sha256", String(64)),
    Column("original_ext", String(16)),
    Column("raw_storage_key", String(300)),
    Column("legacy_storage_key", String(300)),
    Column("sanitization_status", String(24)),
    Column("sanitized_at", DateTime(timezone=True)),
    Column("sanitization_note", Text),
    Column("preview_status", String(16)),
    Column("preview_pages", SmallInteger),
    # M3: варианты, исходное имя файла и язык кода.
    Column("original_filename", String(300)),
    Column("variant_label", String(120)),
    Column("sort_order", Integer, nullable=False),
    Column("code_language", String(32)),
    # M4: lease-колонки обработки, X-Ray метаданные санитайзера и исходное расширение.
    Column("processing_lease_until", DateTime(timezone=True)),
    Column("processing_lease_token", String(64)),
    Column("sanitization_meta", JSONB, nullable=False),
    Column("redactions_count", Integer, nullable=False),
    Column("source_ext", String(16)),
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
    Column("course", Integer),
    Column("semester", Integer),
    Column("teacher", String(200)),
    # lecture|lab|test|exam|report|homework|coursework|other
    Column("type", String(30)),
    Column("institute_id", Integer),
    Column("subject_id", Integer),
    Column("teacher_id", Integer),
    # W2-01 (M1, Проект C.1): происхождение (origin) и центроид эмбеддингов.
    Column("origin_institute_id", Integer),
    Column("origin_department_id", Integer),
    Column("origin_teacher_id", Integer),
    Column("origin_group_code", String(40)),
    Column("centroid_embedding", HalfVec(1024)),
    # Фаза 7A: ключ потока/профиля (`8-01-БВ`).
    Column("track_key", String(40)),
    # Фаза 18: автохил (миграция c7d2e9f4a1b8) — попытки и качество разметки.
    Column("heal_retry_count", Integer),
    Column("markup_quality", String(16)),
    # W2-03 (миграция c2d3e4f5a607): нейминг, Vision и честный chunk_count.
    Column("source_kind", String(20)),
    Column("page_count", Integer),
    Column("title_source", String(20)),
    Column("vision_summary", Text),
    Column("vision_meta", JSONB),
    Column("chunk_count", Integer),
    Column("indexing_notice_code", String(32)),
    Column("source_url", String(1000)),
    # M3: raw_title и склейка вариантов в карточку-папку.
    Column("raw_title", String(500)),
    Column("series_key", String(160)),
    Column("is_folder", Boolean, nullable=False),
    Column("files_count", Integer, nullable=False),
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
    # W2-01 (M1): связь учебной группы с образовательной программой.
    Column("program_id", Integer),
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

# W2-01 (M1–M3, chunks_file_id_and_meta): Core-контракт для test_schema_parity.py.
study_programs = Table(
    "study_programs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("code", String(20), nullable=False),
    Column("name", String(400), nullable=False),
    Column("level", String(120), nullable=False),
    Column("form", String(60), nullable=False),
    Column("description_url", String(600)),
    Column("curriculum_urls", JSONB, nullable=False),
    Column("annotations_urls", JSONB, nullable=False),
    Column("schedule_graph_url", String(600)),
    Column("institute_id", Integer),
    Column("department_id", Integer),
    Column("program_embedding", HalfVec(1024)),
    Column("sync_status", String(16), nullable=False),
    Column("synced_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True)),
)

material_applicability = Table(
    "material_applicability",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("material_id", Integer, nullable=False),
    Column("scope_type", String(16), nullable=False),
    Column("institute_id", Integer),
    Column("department_id", Integer),
    Column("program_id", Integer),
    Column("group_id", Integer),
    Column("match_kind", String(28), nullable=False),
    Column("relevance_score", REAL, nullable=False),
    Column("source", String(24), nullable=False),
    Column("computed_at", DateTime(timezone=True), nullable=False),
)

study_program_subjects = Table(
    "study_program_subjects",
    metadata,
    Column("program_id", Integer, primary_key=True),
    Column("subject_id", Integer, primary_key=True),
    Column("annotation_excerpt", Text),
    Column("annotation_embedding", HalfVec(1024)),
    Column("source_kind", String(16), nullable=False),
    Column("source_url", String(600)),
    Column("source_sha256", CHAR(64)),
    Column("is_core_general", Boolean, nullable=False),
    Column("semesters", ARRAY(SmallInteger), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

subject_aliases = Table(
    "subject_aliases",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("subject_id", Integer, nullable=False),
    Column("alias", String(255), nullable=False),
    Column("alias_norm", String(255), nullable=False),
    Column("alias_type", String(20), nullable=False),
    Column("priority", SmallInteger, nullable=False),
    Column("created_by", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

subject_redirects = Table(
    "subject_redirects",
    metadata,
    Column("old_subject_id", Integer, primary_key=True),
    Column("canonical_subject_id", Integer, nullable=False),
    Column("old_name", String(255)),
    Column("merged_at", DateTime(timezone=True), nullable=False),
)

subject_teachers = Table(
    "subject_teachers",
    metadata,
    Column("subject_id", Integer, primary_key=True),
    Column("teacher_id", Integer, primary_key=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

document_chunks = Table(
    "document_chunks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("material_id", Integer, nullable=False),
    Column("file_id", Integer),
    Column("chunk_index", Integer, nullable=False),
    Column("page_number", Integer),
    Column("section_heading", Text),
    Column("content", Text, nullable=False),
    Column("search_tsv", TSVECTOR),
)

# W5-03 (P2-09 / B-6.3): паритет 7 band-индексов dHash с backend/app/models.py.
material_phashes = Table(
    "material_phashes",
    metadata,
    Column("material_id", Integer, primary_key=True),
    Column("phash", String(16), nullable=False),
    Column("b0", SmallInteger, nullable=False),
    Column("b1", SmallInteger, nullable=False),
    Column("b2", SmallInteger, nullable=False),
    Column("b3", SmallInteger, nullable=False),
    Column("b4", SmallInteger, nullable=False),
    Column("b5", SmallInteger, nullable=False),
    Column("b6", SmallInteger, nullable=False),
    Column("created_at", DateTime(timezone=True)),
)

# M4: паритет per-file dHash с backend/app/models_ops.py.
material_file_phashes = Table(
    "material_file_phashes",
    metadata,
    Column("file_id", Integer, primary_key=True),
    Column("material_id", Integer, nullable=False),
    Column("phash", String(16), nullable=False),
    Column("b0", SmallInteger, nullable=False),
    Column("b1", SmallInteger, nullable=False),
    Column("b2", SmallInteger, nullable=False),
    Column("b3", SmallInteger, nullable=False),
    Column("b4", SmallInteger, nullable=False),
    Column("b5", SmallInteger, nullable=False),
    Column("b6", SmallInteger, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

# Трек B.4: паритет реестра хешей заблокированных материалов с backend/app/models.py.
takedown_hashes = Table(
    "takedown_hashes",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("sha256", String(64)),
    Column("dhash", String(16)),
    Column("reason", Text, nullable=False),
    Column("source_report_id", Integer),
    Column("source_material_id", Integer),
    Column("original_filename", String(255)),
    Column("added_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

tracked_repositories = Table(
    "tracked_repositories",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer, nullable=False),
    Column("provider", String(16), nullable=False),
    Column("full_name", String(255), nullable=False),
    Column("html_url", String(600), nullable=False),
    Column("default_branch", String(100)),
    Column("last_commit_sha", String(64)),
    Column("etag", String(300)),
    Column("last_status", String(24)),
    Column("last_error", Text),
    Column("files_total", Integer, nullable=False),
    Column("files_ingested", Integer, nullable=False),
    Column("pending_files_count", Integer, nullable=False),
    Column("institute_number", SmallInteger),
    Column("is_seed", Boolean, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("last_crawled_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

tg_dialog_candidates = Table(
    "tg_dialog_candidates",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("tg_chat_id", BigInteger, nullable=False),
    Column("topic_id", Integer, nullable=False),
    Column("title", String(300), nullable=False),
    Column("topic_title", String(300)),
    Column("kind", String(20), nullable=False),
    Column("tg_username", String(100)),
    Column("participants_count", Integer, nullable=False),
    Column("is_forum", Boolean, nullable=False),
    Column("is_enabled", Boolean, nullable=False),
    Column("source_id", Integer),
    Column("synced_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

unmapped_subject_candidates = Table(
    "unmapped_subject_candidates",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("raw_name", String(200), nullable=False),
    Column("norm_key", String(200), nullable=False),
    Column("source_kind", String(32), nullable=False),
    Column("sample_material_id", Integer),
    Column("occurrences", Integer, nullable=False),
    Column("suggested_subject_id", Integer),
    Column("status", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

tg_media_retries = Table(
    "tg_media_retries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer),
    Column("chat_id", BigInteger, nullable=False),
    Column("message_id", BigInteger, nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("next_retry_at", DateTime(timezone=True), nullable=False),
    Column("last_error", String(300)),
    Column("status", String(20), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
