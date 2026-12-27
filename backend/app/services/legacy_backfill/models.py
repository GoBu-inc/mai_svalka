"""Модели, SQL-константы, классификатор и загрузка кандидатов `legacy` PDF."""
from __future__ import annotations

import gc
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Sequence
from urllib.parse import urlsplit

from mai_common.privacy_core import is_official_domain
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from ...config import settings
from .. import binary_sanitizer
from .privacy_facade import is_anonymous_material_compat

PdfCategory = Literal["official", "student"]

STREAM_CHUNK_BYTES = 64 * 1024
TEMPFILE_THRESHOLD_BYTES = binary_sanitizer.TEMPFILE_THRESHOLD_BYTES
PREVIEW_MAX_PAGES = binary_sanitizer.PREVIEW_MAX_PAGES

_STUDENT_UPLOADER_KINDS = frozenset({"web", "bot"})
_STUDENT_ADAPTERS = frozenset({"telethon", "github_mai"})
_GITHUB_HOSTS = frozenset({"raw.githubusercontent.com", "github.com", "www.github.com"})
_SYNC_ENGINE: Engine | None = None

_DUP_HASH_SQL = text("SELECT id, material_id FROM material_files WHERE file_hash = :h AND id <> :fid LIMIT 1")
_LOCK_FILE_SQL = text(
    "SELECT id, storage_key, legacy_storage_key, sanitization_status, preview_pages "
    "FROM material_files WHERE id = :fid FOR UPDATE"
)
_UPDATE_OFFICIAL_SQL = text(
    "UPDATE material_files SET sanitization_status = 'skipped_official', sanitized_at = now(), "
    "sanitization_note = :note, original_ext = COALESCE(NULLIF(original_ext, ''), 'pdf'), "
    "preview_status = :prev_st, preview_pages = :prev_pages WHERE id = :fid"
)
_UPDATE_STUDENT_SQL = text(
    "UPDATE material_files SET legacy_storage_key = COALESCE(legacy_storage_key, storage_key), "
    "storage_key = :clean_key, raw_storage_key = NULL, size = :clean_size, mime_type = 'application/pdf', "
    "file_hash = :clean_sha, original_sha256 = COALESCE(original_sha256, :old_sha), original_ext = 'pdf', "
    "sanitization_status = 'clean', sanitized_at = now(), sanitization_note = :note, "
    "preview_status = :prev_st, preview_pages = :prev_pages WHERE id = :fid"
)
_ROLLBACK_CLEAN_SQL = text(
    "UPDATE material_files SET storage_key = :lk, legacy_storage_key = NULL, raw_storage_key = NULL, "
    "size = :sz, file_hash = :fh, sanitization_status = 'legacy', sanitized_at = NULL, "
    "sanitization_note = 'rolled_back_b1', preview_status = 'none', preview_pages = 0 WHERE id = :fid"
)
_ROLLBACK_OFFICIAL_SQL = text(
    "UPDATE material_files SET sanitization_status = 'legacy', sanitized_at = NULL, "
    "sanitization_note = 'rolled_back_b1', preview_status = 'none', preview_pages = 0 WHERE id = :fid"
)


@dataclass(slots=True)
class LegacyPdfCandidate:
    """Кандидат `material_files` со статусом `sanitization_status = 'legacy'` (PDF)."""

    file_id: int
    material_id: int
    title: str
    filename: str
    storage_key: str
    size: int
    mime_type: str
    file_hash: str | None
    original_sha256: str | None
    original_ext: str | None
    sanitization_status: str
    preview_status: str
    preview_pages: int
    moderation_status: str
    uploader_kind: str | None
    tags: tuple[str, ...]
    source_kind: str
    page_count: int | None
    adapter_name: str | None
    source_url: str | None
    category: PdfCategory
    owner_login: str = ""
    repo_name: str = ""


@dataclass(slots=True)
class BackfillItemResult:
    """Результат обработки одного `legacy` PDF."""

    file_id: int
    material_id: int
    category: str
    status: str
    sanitization_status: str
    preview_status: str
    preview_pages: int = 0
    reason: str = ""
    residual_pii: list[str] = field(default_factory=list)
    redactions_count: int = 0
    pages_count: int | None = None
    duplicate_of: int | None = None
    old_storage_key: str = ""
    new_storage_key: str = ""
    size_before: int = 0
    size_after: int = 0
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RollbackItemResult:
    """Результат отката обработанного `legacy` PDF обратно в `legacy`."""

    file_id: int
    material_id: int
    status: str
    previous_status: str = ""
    restored_storage_key: str = ""
    deleted_keys: list[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _res(c: LegacyPdfCandidate, status: str, t0: float, **kw: Any) -> BackfillItemResult:
    base: dict[str, Any] = dict(
        file_id=c.file_id, material_id=c.material_id, category=c.category, status=status,
        sanitization_status="legacy", preview_status=c.preview_status, preview_pages=c.preview_pages,
        old_storage_key=c.storage_key, new_storage_key=c.storage_key,
        size_before=c.size, size_after=c.size, duration_ms=int((time.monotonic() - t0) * 1000),
    )
    base.update(kw)
    return BackfillItemResult(**base)


def sync_db_url() -> str:
    """Возвращает psycopg2 URL (предпочитает `DATABASE_DIRECT_URL`, если задан)."""
    raw = str(getattr(settings, "database_direct_url", "") or settings.database_url or "")
    return (
        raw.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def get_sync_engine(engine: Engine | None = None) -> Engine:
    """Возвращает синхронный SQLAlchemy Engine для CLI/сервиса бэкфилла."""
    global _SYNC_ENGINE
    if engine is not None:
        return engine
    if _SYNC_ENGINE is None:
        _SYNC_ENGINE = create_engine(
            sync_db_url(), future=True, pool_pre_ping=True,
            pool_size=2, max_overflow=2, pool_recycle=1800,
            connect_args={"options": "-c statement_timeout=30000"},
        )
    return _SYNC_ENGINE


def dispose_sync_engine() -> None:
    """Закрывает пул синхронного SQLAlchemy Engine (для чистого выхода spawn-воркеров)."""
    global _SYNC_ENGINE
    if _SYNC_ENGINE is not None:
        try:
            _SYNC_ENGINE.dispose()
        finally:
            _SYNC_ENGINE = None


def parse_github_owner_repo(url: str | None) -> tuple[str, str]:
    """Извлекает `(owner, repo)` из `raw.githubusercontent.com` / `github.com` URL."""
    raw = str(url or "").strip()
    if not raw:
        return "", ""
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    if (parsed.hostname or "").lower() not in _GITHUB_HOSTS:
        return "", ""
    parts = [p for p in parsed.path.split("/") if p]
    return (parts[0], parts[1]) if len(parts) >= 2 else ("", "")


def classify_legacy_pdf(
    *, tags: Sequence[str] | None, uploader_kind: str | None,
    adapter_name: str | None = None, source_url: str | None = None,
) -> PdfCategory:
    """Классифицирует `legacy` PDF на `official` vs `student` (fail-safe к 152-ФЗ)."""
    if (
        is_anonymous_material_compat(list(tags or ()))
        or str(uploader_kind or "").strip().lower() in _STUDENT_UPLOADER_KINDS
        or str(adapter_name or "").strip().lower() in _STUDENT_ADAPTERS
    ):
        return "student"
    raw_url = str(source_url or "").strip()
    if raw_url:
        host = (urlsplit(raw_url if "://" in raw_url else f"https://{raw_url}").hostname or "").strip().lower()
        if not host or not is_official_domain(host):
            return "student"
    return "official"


def is_pdf_magic(head: bytes) -> bool:
    """Проверяет сигнатуру `%PDF-` в начале файла (допуская BOM/пробелы)."""
    return bool(head) and head[:1024].lstrip(b"\xef\xbb\xbf \t\r\n\x00").startswith(b"%PDF-")


def is_pdf_candidate_meta(
    *, mime_type: str | None, original_ext: str | None, filename: str | None, storage_key: str | None
) -> bool:
    """Проверяет метаданные `material_files` на принадлежность к PDF."""
    return (
        str(mime_type or "").strip().lower().startswith("application/pdf")
        or str(original_ext or "").strip().lower().lstrip(".") == "pdf"
        or str(filename or "").strip().lower().endswith(".pdf")
        or str(storage_key or "").strip().lower().endswith(".pdf")
    )


def release_pdf_memory() -> None:
    """Сбрасывает кэш MuPDF (`store_shrink(100)`) и запускает GC после каждого файла."""
    for mod_name in ("pymupdf", "fitz"):
        mod = sys.modules.get(mod_name)
        shrink = getattr(getattr(mod, "TOOLS", None), "store_shrink", None) if mod else None
        if callable(shrink):
            try:
                shrink(100)
            except Exception:  # noqa: BLE001
                pass
    gc.collect()


def select_canary_candidates(
    candidates: Sequence[LegacyPdfCandidate], *, max_official: int = 10, max_student: int = 10,
) -> list[LegacyPdfCandidate]:
    """Отбирает канареечную выборку: до `max_official` официальных + до `max_student` студенческих."""
    ordered = sorted(candidates, key=lambda c: (0 if c.moderation_status == "approved" else 1, c.file_id))
    official = [c for c in ordered if c.category == "official"][:max_official]
    student_all = [c for c in ordered if c.category == "student"]
    half = max(1, max_student // 2)
    picked, seen = [], set()
    for bucket, cap in (
        ([c for c in student_all if c.source_kind != "photo"], half),
        ([c for c in student_all if c.source_kind == "photo"], max_student - half),
        (student_all, max_student),
    ):
        added = 0
        for item in bucket:
            if len(picked) >= max_student or added >= cap:
                break
            if item.file_id not in seen:
                picked.append(item)
                seen.add(item.file_id)
                added += 1
    return official + picked[:max_student]


def load_legacy_pdf_candidates(
    engine: Engine, *, file_ids: Sequence[int] | None = None, material_ids: Sequence[int] | None = None,
) -> list[LegacyPdfCandidate]:
    """Загружает `material_files` со статусом `sanitization_status = 'legacy'` (PDF)."""
    clauses = [
        "mf.sanitization_status = 'legacy'",
        "(lower(coalesce(mf.mime_type,'')) LIKE 'application/pdf%' OR lower(coalesce(mf.original_ext,'')) = 'pdf' "
        "OR lower(coalesce(mf.filename,'')) LIKE '%.pdf' OR lower(coalesce(mf.storage_key,'')) LIKE '%.pdf')",
    ]
    params: dict[str, Any] = {}
    if file_ids:
        clauses.append("mf.id = ANY(:file_ids)")
        params["file_ids"] = [int(x) for x in file_ids]
    if material_ids:
        clauses.append("mf.material_id = ANY(:material_ids)")
        params["material_ids"] = [int(x) for x in material_ids]

    sql = text(
        "SELECT mf.id AS file_id, mf.material_id, m.title, mf.filename, mf.storage_key, mf.size, mf.mime_type, "
        "mf.file_hash, mf.original_sha256, mf.original_ext, mf.sanitization_status, mf.preview_status, "
        "mf.preview_pages, m.moderation_status, m.uploader_kind, m.tags, m.source_kind, m.page_count, "
        "siq.adapter_name, siq.url AS source_url FROM material_files mf JOIN materials m ON m.id = mf.material_id "
        "LEFT JOIN LATERAL (SELECT s.url, ws.adapter_name FROM scraped_items_queue s "
        "LEFT JOIN web_sources ws ON ws.id = s.source_id WHERE s.material_id = m.id ORDER BY s.id DESC LIMIT 1) siq ON true "
        f"WHERE {' AND '.join(clauses)} ORDER BY mf.id ASC"
    )
    items: list[LegacyPdfCandidate] = []
    with engine.connect() as conn:
        for r in conn.execute(sql, params).mappings():
            tags = tuple(str(t) for t in (r["tags"] or ()))
            adapter = str(r["adapter_name"]) if r["adapter_name"] else None
            src_url = str(r["source_url"]) if r["source_url"] else None
            owner, repo = parse_github_owner_repo(src_url)
            items.append(LegacyPdfCandidate(
                file_id=int(r["file_id"]), material_id=int(r["material_id"]), title=str(r["title"] or ""),
                filename=str(r["filename"] or ""), storage_key=str(r["storage_key"] or ""), size=int(r["size"] or 0),
                mime_type=str(r["mime_type"] or ""), file_hash=str(r["file_hash"]) if r["file_hash"] else None,
                original_sha256=str(r["original_sha256"]) if r["original_sha256"] else None,
                original_ext=str(r["original_ext"]) if r["original_ext"] else None,
                sanitization_status=str(r["sanitization_status"] or "legacy"),
                preview_status=str(r["preview_status"] or "none"), preview_pages=int(r["preview_pages"] or 0),
                moderation_status=str(r["moderation_status"] or "approved"),
                uploader_kind=str(r["uploader_kind"]) if r["uploader_kind"] else None,
                tags=tags, source_kind=str(r["source_kind"] or "digital"),
                page_count=int(r["page_count"]) if r["page_count"] is not None else None,
                adapter_name=adapter, source_url=src_url, owner_login=owner, repo_name=repo,
                category=classify_legacy_pdf(tags=tags, uploader_kind=r["uploader_kind"], adapter_name=adapter, source_url=src_url),
            ))
    return items
