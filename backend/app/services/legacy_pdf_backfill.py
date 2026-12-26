"""Мягкий неразрушающий бэкфилл исторических `legacy` PDF (Трек B.1).

Переиспользуемая логика обработки одного `legacy` PDF:
* классификация `official` (официальные домены МАИ) vs `student` (TG/GitHub/UGC/неофициальные);
* официальные PDF -> `skipped_official` + WebP-превью `preview/{fid}/p1..3.webp`, `storage_key` не меняется;
* студенческие PDF -> `BinarySanitizer` -> `clean/...` + WebP-превью + `legacy_storage_key` (14 дн.),
  защита от коллизии `file_hash`; при ошибке/`residual_pii`/`manual_review` файл остаётся в `legacy`
  без пропажи с сайта и без превью на неочищенном файле;
* 0 вызовов DeepSeek, 0 вызовов `ml-service`, 0 переиндексации чанков, 0 импортов `torch`.
"""
from __future__ import annotations

import gc, hashlib, logging, sys, tempfile, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Sequence
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from .. import storage
from ..config import settings
from ..worker_relay import drain_outbox_sync_best_effort
from . import binary_sanitizer
from .outbox import stage_delete_minio_object_sync
from .privacy import is_anonymous_material
from mai_common.privacy_core import is_official_domain

logger = logging.getLogger(__name__)
PdfCategory = Literal["official", "student"]

STREAM_CHUNK_BYTES = 64 * 1024
TEMPFILE_THRESHOLD_BYTES = binary_sanitizer.TEMPFILE_THRESHOLD_BYTES
PREVIEW_MAX_PAGES = binary_sanitizer.PREVIEW_MAX_PAGES

_STUDENT_UPLOADER_KINDS = frozenset({"web", "bot"})
_STUDENT_ADAPTERS = frozenset({"telethon", "github_mai"})
_GITHUB_HOSTS = frozenset({"raw.githubusercontent.com", "github.com", "www.github.com"})
_SYNC_ENGINE: Engine | None = None

_DUP_HASH_SQL = text("SELECT id, material_id FROM material_files WHERE file_hash = :h AND id <> :fid LIMIT 1")
_LOCK_FILE_SQL = text("SELECT id, storage_key, legacy_storage_key, sanitization_status, preview_pages FROM material_files WHERE id = :fid FOR UPDATE")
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
        is_anonymous_material(list(tags or ()))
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


def _stream_minio_pdf(
    storage_key: str, *, expected_size: int = 0
) -> tuple[bytes | None, str | None, bytes, str, int]:
    """Потоково читает объект MinIO; при размере > 10 МБ пишет в `NamedTemporaryFile`."""
    resp = storage.client().get_object(settings.minio_bucket, storage_key)
    hasher, head, mem_buf = hashlib.sha256(), bytearray(), bytearray()
    total_size, tmp_path, tmp_fh = 0, None, None
    try:
        if expected_size > TEMPFILE_THRESHOLD_BYTES:
            tmp_fh = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            tmp_path = tmp_fh.name
        while chunk := resp.read(STREAM_CHUNK_BYTES):
            hasher.update(chunk)
            total_size += len(chunk)
            if len(head) < 1024:
                head.extend(chunk[: 1024 - len(head)])
            if tmp_fh is None and (len(mem_buf) + len(chunk)) > TEMPFILE_THRESHOLD_BYTES:
                tmp_fh = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                tmp_path = tmp_fh.name
                if mem_buf:
                    tmp_fh.write(mem_buf)
                    mem_buf.clear()
            (tmp_fh.write(chunk) if tmp_fh is not None else mem_buf.extend(chunk))
    except Exception:
        if tmp_fh is not None:
            tmp_fh.close()
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
        raise
    finally:
        if tmp_fh is not None:
            tmp_fh.close()
        resp.close()
        resp.release_conn()
    raw_bytes = None if tmp_path is not None else bytes(mem_buf)
    mem_buf.clear()
    return raw_bytes, tmp_path, bytes(head), hasher.hexdigest(), total_size


def _stream_minio_stats(storage_key: str) -> tuple[str, int, bytes]:
    """Потоково вычисляет `(sha256, size, head)` объекта MinIO без загрузки файла в RAM."""
    resp = storage.client().get_object(settings.minio_bucket, storage_key)
    hasher, head, total_size = hashlib.sha256(), bytearray(), 0
    try:
        while chunk := resp.read(STREAM_CHUNK_BYTES):
            hasher.update(chunk)
            total_size += len(chunk)
            if len(head) < 1024:
                head.extend(chunk[: 1024 - len(head)])
    finally:
        resp.close()
        resp.release_conn()
    return hasher.hexdigest(), total_size, bytes(head)


def _cleanup_uploaded_keys(keys: Sequence[str]) -> None:
    for key in keys:
        try:
            storage.remove(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("b1_backfill: compensate remove(%r) failed: %s", key, exc)


def _upload_previews(file_id: int, previews: Sequence[bytes]) -> tuple[str, int, list[str]]:
    if not previews:
        return "failed", 0, []
    uploaded: list[str] = []
    try:
        for idx, webp_bytes in enumerate(previews, start=1):
            p_key = f"preview/{int(file_id)}/p{idx}.webp"
            storage.upload(p_key, webp_bytes, "image/webp")
            uploaded.append(p_key)
        return "ready", len(previews), uploaded
    except Exception as exc:  # noqa: BLE001
        logger.warning("b1_backfill: ошибка загрузки превью fid=%s: %s", file_id, exc)
        _cleanup_uploaded_keys(uploaded)
        return "failed", 0, []


def _lock_legacy_row(conn: Connection, file_id: int) -> tuple[bool, str]:
    locked = conn.execute(_LOCK_FILE_SQL, {"fid": file_id}).mappings().first()
    if locked is None:
        return False, "missing"
    cur_st = str(locked["sanitization_status"])
    return cur_st == "legacy", cur_st


def _process_official_pdf(
    c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
    tmp_path: str | None, head: bytes, t0: float,
) -> BackfillItemResult:
    uploaded: list[str] = []
    if not is_pdf_magic(head):
        preview_status, preview_pages, san_note = "unsupported", 0, "not_pdf_magic"
        result_status, reason = "skipped_official_unsupported", "not_pdf_magic"
    else:
        previews = binary_sanitizer.generate_webp_previews(
            raw_bytes or b"", "pdf", max_pages=PREVIEW_MAX_PAGES, source_path=tmp_path
        )
        preview_status, preview_pages, uploaded = _upload_previews(c.file_id, previews)
        del previews
        san_note = None if preview_status == "ready" else "preview_failed"
        result_status = "skipped_official" if preview_status == "ready" else "skipped_official_preview_failed"
        reason = "" if preview_status == "ready" else "preview_generation_failed"

    try:
        with engine.begin() as conn:
            is_leg, cur_st = _lock_legacy_row(conn, c.file_id)
            if not is_leg:
                _cleanup_uploaded_keys(uploaded)
                return _res(c, "already_processed", t0, sanitization_status=cur_st)
            conn.execute(
                _UPDATE_OFFICIAL_SQL,
                {"note": san_note, "prev_st": preview_status, "prev_pages": preview_pages, "fid": c.file_id},
            )
    except Exception:
        _cleanup_uploaded_keys(uploaded)
        raise

    return _res(
        c, result_status, t0, sanitization_status="skipped_official",
        preview_status=preview_status, preview_pages=preview_pages, reason=reason,
    )


def _dup_res(c: LegacyPdfCandidate, dup: Any, red_cnt: int, pages: int | None, t0: float) -> BackfillItemResult:
    return _res(
        c, "duplicate_clean_hash", t0, reason=f"duplicate_file_id={dup['id']}",
        redactions_count=red_cnt, pages_count=pages, duplicate_of=int(dup["material_id"]),
    )


def _process_student_pdf(
    c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
    tmp_path: str | None, head: bytes, raw_sha256: str, t0: float,
) -> BackfillItemResult:
    if not is_pdf_magic(head):
        return _res(c, "not_pdf_magic", t0, reason="not_pdf_magic")

    src_bytes = raw_bytes if raw_bytes is not None else Path(str(tmp_path)).read_bytes()
    res = binary_sanitizer.BinarySanitizer.sanitize(
        src_bytes, filename=c.filename or f"material_{c.material_id}_{c.file_id}.pdf",
        mime_type="application/pdf", original_ext="pdf", title=c.title,
        anonymous=True, official_source=False, owner_login=c.owner_login, repo_name=c.repo_name,
    )
    del src_bytes
    if not res.ok or res.status != "clean" or res.clean_bytes is None:
        return _res(
            c, f"sanitizer_{res.status or 'failed'}", t0,
            reason=str(res.note or "sanitize_failed")[:240], residual_pii=list(res.residual_pii or ()),
            redactions_count=int(res.redactions_count or 0), pages_count=res.pages_count,
        )

    clean_bytes = res.clean_bytes
    res.clean_bytes = None
    clean_sha256, clean_size = hashlib.sha256(clean_bytes).hexdigest(), len(clean_bytes)
    old_sha256, red_cnt = (c.file_hash or raw_sha256), int(res.redactions_count or 0)
    with engine.connect() as conn:
        dup = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
    if dup is not None:
        del clean_bytes
        return _dup_res(c, dup, red_cnt, res.pages_count, t0)

    clean_key = f"clean/{uuid.uuid4().hex}/material_{c.material_id}_{c.file_id}.pdf"
    uploaded, clean_tmp = [], None
    try:
        storage.upload(clean_key, clean_bytes, "application/pdf")
        uploaded.append(clean_key)
        if clean_size > TEMPFILE_THRESHOLD_BYTES:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tf.write(clean_bytes)
                clean_tmp = tf.name
            del clean_bytes
            previews = binary_sanitizer.generate_webp_previews(b"", "pdf", max_pages=PREVIEW_MAX_PAGES, source_path=clean_tmp)
        else:
            previews = binary_sanitizer.generate_webp_previews(clean_bytes, "pdf", max_pages=PREVIEW_MAX_PAGES)
            del clean_bytes
        preview_status, preview_pages, prev_keys = _upload_previews(c.file_id, previews)
        del previews
        uploaded.extend(prev_keys)
    except Exception:
        _cleanup_uploaded_keys(uploaded)
        raise
    finally:
        if clean_tmp:
            Path(clean_tmp).unlink(missing_ok=True)

    note_parts = [f"b1:{res.note or 'clean'}"] + ([f"red={red_cnt}"] if red_cnt else [])
    if preview_status != "ready":
        note_parts.append("preview_failed")
    san_note = ";".join(note_parts)[:240]

    try:
        with engine.begin() as conn:
            is_leg, cur_st = _lock_legacy_row(conn, c.file_id)
            if not is_leg:
                _cleanup_uploaded_keys(uploaded)
                return _res(c, "already_processed", t0, sanitization_status=cur_st)
            dup_locked = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
            if dup_locked is not None:
                _cleanup_uploaded_keys(uploaded)
                return _dup_res(c, dup_locked, red_cnt, res.pages_count, t0)
            conn.execute(
                _UPDATE_STUDENT_SQL,
                {
                    "clean_key": clean_key, "clean_size": clean_size, "clean_sha": clean_sha256,
                    "old_sha": old_sha256, "note": san_note, "prev_st": preview_status,
                    "prev_pages": preview_pages, "fid": c.file_id,
                },
            )
    except IntegrityError:
        _cleanup_uploaded_keys(uploaded)
        with engine.connect() as conn:
            dup_race = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
        if dup_race is not None:
            return _dup_res(c, dup_race, red_cnt, res.pages_count, t0)
        raise
    except Exception:
        _cleanup_uploaded_keys(uploaded)
        raise

    return _res(
        c, "clean" if preview_status == "ready" else "clean_preview_failed", t0, sanitization_status="clean",
        preview_status=preview_status, preview_pages=preview_pages,
        reason="" if preview_status == "ready" else "preview_generation_failed",
        redactions_count=red_cnt, pages_count=res.pages_count, new_storage_key=clean_key, size_after=clean_size,
    )


def process_legacy_pdf(candidate: LegacyPdfCandidate, *, engine: Engine | None = None) -> BackfillItemResult:
    """Обрабатывает один `legacy` PDF (official или student) с изоляцией ошибок и очисткой RAM."""
    db_engine = get_sync_engine(engine)
    t0 = time.monotonic()
    raw_bytes: bytes | None = None
    tmp_path: str | None = None
    try:
        try:
            raw_bytes, tmp_path, head, raw_sha256, _sz = _stream_minio_pdf(
                candidate.storage_key, expected_size=candidate.size
            )
        except Exception as exc:  # noqa: BLE001
            return _res(candidate, "minio_missing", t0, reason=f"{type(exc).__name__}: {exc}"[:200])
        if candidate.category == "official":
            return _process_official_pdf(
                candidate, engine=db_engine, raw_bytes=raw_bytes, tmp_path=tmp_path, head=head, t0=t0
            )
        return _process_student_pdf(
            candidate, engine=db_engine, raw_bytes=raw_bytes, tmp_path=tmp_path,
            head=head, raw_sha256=raw_sha256, t0=t0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("b1_backfill: unexpected error fid=%s mid=%s: %s", candidate.file_id, candidate.material_id, exc)
        return _res(candidate, "error", t0, reason=f"{type(exc).__name__}: {exc}"[:200])
    finally:
        raw_bytes = None
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
        release_pdf_memory()


def rollback_legacy_pdf(file_id: int, *, engine: Engine | None = None) -> RollbackItemResult:
    """Откатывает обработанный B.1 файл в `legacy` с Outbox-удалением `clean/` и `preview/*`."""
    db_engine = get_sync_engine(engine)
    fid = int(file_id)
    with db_engine.connect() as conn:
        row = conn.execute(
            text("SELECT id, material_id, storage_key, legacy_storage_key, sanitization_status FROM material_files WHERE id = :fid"),
            {"fid": fid},
        ).mappings().first()
    if row is None:
        return RollbackItemResult(file_id=fid, material_id=0, status="not_found")
    mid, prev_san, legacy_key = int(row["material_id"]), str(row["sanitization_status"] or ""), str(row["legacy_storage_key"] or "")
    is_clean, is_official = (prev_san == "clean" and bool(legacy_key)), (prev_san == "skipped_official")
    if not (is_clean or is_official):
        return RollbackItemResult(file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san, note="no_legacy_backup_or_not_processed")

    legacy_sha, legacy_size = "", 0
    if is_clean:
        try:
            legacy_sha, legacy_size, legacy_head = _stream_minio_stats(legacy_key)
        except Exception as exc:  # noqa: BLE001
            return RollbackItemResult(file_id=fid, material_id=mid, status="legacy_object_missing", previous_status=prev_san, note=f"{type(exc).__name__}: {exc}"[:200])
        if not is_pdf_magic(legacy_head):
            return RollbackItemResult(file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san, note="legacy_backup_not_pdf")

    deleted_keys: list[str] = []
    with db_engine.begin() as conn:
        locked = conn.execute(_LOCK_FILE_SQL, {"fid": fid}).mappings().first()
        if locked is None or str(locked["sanitization_status"]) != prev_san:
            return RollbackItemResult(file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san)
        deleted_keys.extend(f"preview/{fid}/p{p}.webp" for p in range(1, int(locked["preview_pages"] or 0) + 1))
        if is_clean:
            restored_key = str(locked["legacy_storage_key"] or "")
            if not restored_key or restored_key != legacy_key:
                return RollbackItemResult(file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san)
            old_clean = str(locked["storage_key"] or "")
            if old_clean and old_clean != restored_key:
                deleted_keys.append(old_clean)
            dup = conn.execute(_DUP_HASH_SQL, {"h": legacy_sha, "fid": fid}).fetchone()
            conn.execute(_ROLLBACK_CLEAN_SQL, {"lk": restored_key, "sz": legacy_size, "fh": (None if dup else legacy_sha), "fid": fid})
        else:
            restored_key = str(locked["storage_key"] or "")
            conn.execute(_ROLLBACK_OFFICIAL_SQL, {"fid": fid})
        for d_key in deleted_keys:
            stage_delete_minio_object_sync(conn, storage_key=d_key, material_id=mid, reason="b1_legacy_pdf_rollback")

    drain_outbox_sync_best_effort(limit=max(20, len(deleted_keys) + 2), engine=db_engine)
    return RollbackItemResult(file_id=fid, material_id=mid, status="rolled_back", previous_status=prev_san, restored_storage_key=restored_key, deleted_keys=deleted_keys)


__all__ = [
    "BackfillItemResult", "LegacyPdfCandidate", "PREVIEW_MAX_PAGES", "PdfCategory",
    "RollbackItemResult", "TEMPFILE_THRESHOLD_BYTES", "classify_legacy_pdf",
    "dispose_sync_engine", "get_sync_engine", "is_pdf_candidate_meta", "is_pdf_magic",
    "load_legacy_pdf_candidates", "parse_github_owner_repo", "process_legacy_pdf",
    "release_pdf_memory", "rollback_legacy_pdf", "select_canary_candidates", "sync_db_url",
]
