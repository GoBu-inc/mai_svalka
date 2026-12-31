"""Хелперы безопасной распаковки `.zip` и ингеста извлечённых файлов (M4C)."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any, Callable

from .archive_unpack import UnpackedEntry, UnpackResult, unpack_zip

_CODE_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".c": "c",
    ".h": "c",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".sql": "sql",
    ".m": "matlab",
    ".sh": "bash",
}

_EXT_MIME_MAP: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ipynb": "application/x-ipynb+json",
    ".tex": "application/x-tex",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".doc": "application/msword",
    ".djvu": "image/vnd.djvu",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".py": "text/x-python",
    ".cpp": "text/x-c++",
    ".c": "text/x-c",
    ".h": "text/x-c",
    ".hpp": "text/x-c++",
    ".java": "text/x-java-source",
    ".js": "text/javascript",
    ".jsx": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/typescript",
    ".go": "text/x-go",
    ".rs": "text/x-rust",
    ".kt": "text/x-kotlin",
    ".cs": "text/x-csharp",
    ".sql": "text/x-sql",
    ".sh": "application/x-sh",
    ".m": "text/plain",
}


def code_lang_for_ext(ext: str) -> str | None:
    return _CODE_LANGUAGE_MAP.get(str(ext or "").lower())


def mime_for_ext(ext: str) -> str:
    return _EXT_MIME_MAP.get(str(ext or "").lower(), "application/octet-stream")


def zip_series_key(archive_sha256: str) -> str:
    digest = str(archive_sha256 or "").strip().lower()
    if not digest:
        digest = hashlib.sha256(b"empty-zip").hexdigest()
    return f"zip:{digest[:16]}"


def safe_unpack_zip(source: bytes | bytearray | Path | Any) -> UnpackResult:
    if hasattr(source, "seek"):
        try:
            source.seek(0)
        except Exception:  # noqa: BLE001
            pass
    return unpack_zip(source)


def _decode_plain_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def extract_entry_preview(
    entry: UnpackedEntry,
    *,
    read_doc_fn: Callable[[bytes, str], str] | None = None,
) -> str:
    if entry.is_code or entry.ext in {".md", ".txt", ".tex"}:
        return _decode_plain_bytes(entry.data)
    if callable(read_doc_fn):
        try:
            return str(read_doc_fn(entry.data, entry.ext) or "")
        except Exception:  # noqa: BLE001
            return ""
    return ""


def ingest_crawler_zip(
    ctx: Any,
    cr: Any,
    downloaded: Any,
    candidate: Any,
    page: Any,
    page_markdown: str,
) -> int:
    """Распаковывает `.zip` из веб-краулера и ингестит файлы с общим `series_key`."""
    from ..adapters.github_scoring import infer_material_type, read_source_text
    from ..pipeline.materials import ingest_file

    res = safe_unpack_zip(downloaded.tmp)
    if not res.ok:
        ctx.stats.items_skipped += 1
        return 0

    series_key = zip_series_key(downloaded.sha256)
    ingested_count = 0
    settings = ctx.settings
    base_title = cr.privacy.sanitize_title(
        candidate.anchor_text or Path(downloaded.filename).stem
    ) or "Учебный архив"

    for entry in res.entries:
        if ctx.deadline is not None:
            import time

            if time.monotonic() >= ctx.deadline:
                ctx.stats.budget_yield = True
                break
        if ctx.ingested >= settings.max_ingest_per_run:
            break

        sha256 = hashlib.sha256(entry.data).hexdigest()
        md5 = hashlib.md5(entry.data).hexdigest()
        if cr.repository.find_existing_file(sha256, md5) or cr.repository.find_queue_by_sha(sha256):
            ctx.stats.items_skipped += 1
            continue

        preview = extract_entry_preview(entry, read_doc_fn=read_source_text)
        verdict = cr.censorship.check_parts(entry.rel_path, preview[:50000])
        if cr.censor_gate.is_hard_or_profanity(verdict):
            ctx.stats.items_skipped += 1
            continue

        clean_preview = (
            cr.privacy.sanitize_code_text(preview, strict=True)
            if entry.is_code
            else cr.privacy.sanitize_text(preview, strict=True, body_mode=True)
        )
        mime = mime_for_ext(entry.ext)
        classification = cr.classify_material(
            ctx.ai,
            settings,
            ctx.matcher,
            url=downloaded.url,
            page_title=getattr(page, "title", ""),
            anchor_text=f"{base_title} {entry.filename}",
            filename=entry.filename,
            mime=mime,
            size_bytes=entry.size,
            page_markdown="\n".join(p for p in (page_markdown[:1500], clean_preview[:2500]) if p),
        )
        if not classification.get("is_educational"):
            ctx.stats.items_skipped += 1
            continue

        db_type = str(classification.get("db_type") or infer_material_type(entry.rel_path, base_title))
        title_value = str(classification.get("clean_title") or base_title)
        filename_value = entry.filename
        description_value = f"Автоматически собрано: {candidate.page_url}"
        if ctx.anonymize_student:
            title_value = cr.privacy.sanitize_title(title_value) or base_title
            filename_value = cr.privacy.sanitize_filename(filename_value)
            description_value = cr.privacy.neutral_description()
        title_value, description_value = cr.material_naming.clean_material_fields(
            title=title_value,
            description=description_value,
            discipline=str(classification.get("canonical_subject") or ""),
            material_type=db_type,
            filename=filename_value,
            course=classification.get("course"),
        )
        variant_label = (
            cr.privacy.sanitize_filename(entry.rel_path)
            if ctx.anonymize_student
            else entry.rel_path
        )[:120]

        has_spam = cr.censor_gate.has_spam_links(verdict)
        if has_spam:
            classification["auto_approve"] = False
            classification["censored_pending"] = "spam_links"
        moderation_status = "pending" if (has_spam or not classification.get("auto_approve")) else "approved"
        moderation_note = (
            "censored:spam_links (требуется проверка)"
            if has_spam
            else ("zip unpacked auto-approve" if moderation_status == "approved" else "zip unpacked pending")
        )

        item_id = cr.repository.insert_queue_item(
            {
                "source_id": ctx.source_id,
                "run_id": ctx.run_id,
                "item_kind": "material",
                "url": candidate.page_url[:1000],
                "file_url": f"{downloaded.url}#{entry.rel_path}"[:1000],
                "filename": filename_value[:300],
                "mime_type": mime[:120],
                "file_size": entry.size,
                "file_sha256": sha256,
                "file_md5": md5,
                "title": title_value[:300],
                "payload_json": {
                    "page_url": candidate.page_url,
                    "archive_url": downloaded.url,
                    "rel_path": entry.rel_path,
                    "series_key": series_key,
                    "material_type": classification.get("material_type") or db_type,
                },
                "ai_classification": classification,
                "ai_confidence": float(classification.get("confidence") or 0.5),
                "moderation_status": moderation_status,
                "moderation_note": moderation_note,
            }
        )
        if item_id is None:
            ctx.stats.items_skipped += 1
            continue
        ctx.stats.items_created += 1
        if moderation_status != "approved":
            continue

        payload_bytes = (
            clean_preview.encode("utf-8")
            if entry.is_code and ctx.anonymize_student
            else entry.data
        )
        payload_sha = hashlib.sha256(payload_bytes).hexdigest()
        inst = f"Институт №{classification['institute_number']}" if classification.get("institute_number") else ""
        result = ingest_file(
            settings,
            fileobj=io.BytesIO(payload_bytes),
            filename=filename_value,
            mime=mime,
            title=title_value,
            description=description_value,
            discipline=str(classification.get("canonical_subject") or ""),
            institute=inst,
            course=classification.get("course"),
            teacher=str(classification.get("teacher_name") or ""),
            db_type=db_type,
            source_url=downloaded.url[:1000],
            sha256=payload_sha,
            institute_id=ctx.resolve_institute_id(classification),
            subject_id=ctx.subject_map.get(str(classification.get("canonical_subject") or "")),
            is_anonymous_source=ctx.anonymize_student,
            original_sha256=sha256,
            quarantine_raw=True,
            series_key=series_key,
            variant_label=variant_label,
            code_language=code_lang_for_ext(entry.ext),
        )
        if result and result.get("material_id"):
            cr.repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested (zip)")
            ctx.ingested += 1
            ingested_count += 1
        elif cr.censor_gate.is_censored_result(result):
            reason = str((result or {}).get("reason") or "censored")[:500]
            ctx.stats.items_skipped += 1
            try:
                cr.repository.set_moderation_status(int(item_id), "rejected", reason)
            except AttributeError:
                cr.repository.mark_item_ingested(int(item_id), None, reason)
        else:
            ctx.stats.ingest_failures += 1
            cr.repository.mark_item_ingested(int(item_id), None, "ingest failed")

    return ingested_count


__all__ = [
    "code_lang_for_ext",
    "extract_entry_preview",
    "ingest_crawler_zip",
    "mime_for_ext",
    "safe_unpack_zip",
    "zip_series_key",
]
