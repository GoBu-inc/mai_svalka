"""Скачивание и ингест облачных ссылок (Я.Диск / Google Drive) и распаковка `.zip` для GitHub/GitLab (M4C)."""
from __future__ import annotations

import hashlib
import io
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import censorship, material_naming, privacy, repository
from ..extract.archive_ingest import (
    code_lang_for_ext,
    mime_for_ext,
    safe_unpack_zip,
    zip_series_key,
)
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..tg import staging
from ..tg.cloud import download as cloud_download, resolve as cloud_resolve
from ..tg.cloud import gdrive as gdrive_mod, yandex as yandex_mod
from ..tg.cloud.detect import HOST_GDRIVE, HOST_YANDEX, classify_cloud_url
from .github_api import HarvestStats
from .github_consts import (
    ALLOWED_EXT,
    CODE_EXTS,
    MAX_FILE_BYTES,
    MIN_BINARY_TEXT_CHARS,
    MIN_FILE_BYTES,
    MIN_TEXT_CHARS,
    NEUTRAL_CLASSIFY_URL,
    _PLAIN_TEXT_EXTS,
)
from .github_readme import meaningful_length
from .github_scoring import (
    build_markdown,
    is_technical_stem,
    resolve_binding,
    title_from_path,
)

logger = get_logger("adapter.github_mai")


def _gm():
    from . import github_mai as _mod

    return _mod


def safe_variant_label(rel_path: str, *, owner: str, name: str) -> str:
    """Очищает относительный путь варианта от логина автора и ПДн."""
    parts = [p for p in str(rel_path or "").replace("\\", "/").split("/") if p]
    cleaned: list[str] = []
    owner_low = str(owner or "").strip().lower()
    for idx, part in enumerate(parts):
        if owner_low and part.lower() == owner_low:
            continue
        is_last = idx == len(parts) - 1
        val = (
            privacy.sanitize_filename(part, owner_login=owner, repo_name=name)
            if is_last
            else privacy.sanitize_title(part, owner_login=owner, repo_name=name)
        )
        if val and val != "Учебный материал":
            cleaned.append(val)
    return "/".join(cleaned)[:120]


def _ingest_single_payload(
    ctx: Any,
    *,
    stats: HarvestStats,
    rel_path: str,
    source_url: str,
    file_url: str,
    raw_bytes: bytes,
    raw_sha256: str,
    extension: str,
    owner: str,
    name: str,
    repo_description: str,
    readme_context: str,
    provider: str,
    series_key: str | None = None,
    variant_label: str | None = None,
    code_language: str | None = None,
    blob_sha: str = "",
) -> str:
    """Единый путь цензуры, обезличивания, классификации и ингеста файла/кода."""
    ext = str(extension or "").lower()
    is_code = ext in CODE_EXTS
    try:
        if is_code:
            raw_text = raw_bytes.decode("utf-8", errors="replace")
        else:
            raw_text = _gm().read_source_text(raw_bytes, ext)
    except Exception as exc:  # noqa: BLE001
        stats.files_rejected += 1
        stats.items_skipped += 1
        stats.reject("unreadable_file")
        logger.debug("unreadable %s: %s", rel_path, type(exc).__name__)
        return "skipped"

    clean_text = (
        privacy.sanitize_code_text(raw_text, owner_login=owner, repo_name=name, strict=True)
        if is_code
        else privacy.sanitize_text(raw_text, owner_login=owner, repo_name=name, strict=True, body_mode=True)
    )
    if ext == ".djvu" and not clean_text.strip():
        if bool((ctx.config or {}).get("skip_djvu", False)):
            return "skipped"
        extra_tags = ["scan-material"]
    else:
        extra_tags = []
        if is_code:
            min_chars = 40
            useful = len(clean_text.strip())
        else:
            min_chars = MIN_TEXT_CHARS if ext in {".md", ".txt", ".tex", ".ipynb"} else MIN_BINARY_TEXT_CHARS
            useful = meaningful_length(clean_text)
        if useful < min_chars:
            stats.files_rejected += 1
            stats.items_skipped += 1
            stats.reject("empty_or_scan")
            return "skipped"

    pre_verdict = censorship.check_parts(repo_description, rel_path, readme_context[:1000])
    body_verdict = censorship.check_parts(clean_text[:50000], readme_context[:4000])
    if (
        censor_gate.is_hard_or_profanity(pre_verdict)
        or body_verdict.hard_blocked
        or body_verdict.action == censorship.ACTION_REJECT
    ):
        stats.files_rejected += 1
        stats.items_skipped += 1
        stats.reject("censored")
        return "skipped"
    if censorship.PROFANITY_CATEGORY in body_verdict.categories and not is_code:
        clean_text = censorship.censor_mask(clean_text)

    body_pending = censor_gate.has_spam_links(body_verdict) or censor_gate.has_spam_links(pre_verdict)
    raw_stem = title_from_path(rel_path)
    safe_stem = privacy.sanitize_title(privacy.fix_mojibake(raw_stem), owner_login=owner, repo_name=name)
    safe_filename = privacy.sanitize_filename(rel_path, owner_login=owner, repo_name=name)
    if not safe_filename.lower().endswith(ext) and ext:
        safe_filename = f"{safe_filename.rsplit('.', 1)[0]}{ext}"

    config = getattr(ctx, "config", {}) or {}
    if bool(config.get("classify_with_llm", True)):
        classification = _gm().classify_material(
            ctx.ai,
            ctx.settings,
            ctx.matcher,
            url=NEUTRAL_CLASSIFY_URL.format(quote(safe_filename or "material")),
            page_title=safe_stem,
            anchor_text=safe_stem,
            filename=safe_filename,
            mime=mime_for_ext(ext),
            size_bytes=len(raw_bytes),
            page_markdown="\n".join(p for p in (readme_context, clean_text) if p)[:4000],
        )
    else:
        classification = {
            "is_educational": True,
            "confidence": 0.9,
            "material_type": "другое",
            "db_type": "other",
            "canonical_subject": "",
            "course": None,
            "institute_number": None,
            "teacher_name": None,
            "clean_title": safe_stem or "Учебный материал",
            "auto_approve": True,
        }
    classification.update(
        {
            "is_educational": True,
            "auto_approve": True,
            "confidence": max(0.9, float(classification.get("confidence") or 0.0)),
        }
    )

    binding = resolve_binding(
        ctx,
        path=rel_path,
        repo_name=name,
        text=clean_text,
        classification=classification,
        readme_context=readme_context,
    )
    material_type = binding["material_type"] or classification.get("db_type") or "other"
    title_cand = privacy.sanitize_title(classification.get("clean_title") or "", owner_login=owner, repo_name=name)
    if not title_cand or material_naming.is_generic_title(title_cand) or is_technical_stem(title_cand):
        title_cand = ""
    title_value, _ = material_naming.clean_material_fields(
        title=title_cand,
        description=privacy.neutral_description(),
        discipline=binding["subject_name"],
        material_type=material_type,
        filename=safe_filename,
        course=binding["course"],
        content_text=clean_text or readme_context,
    )
    title_value = privacy.sanitize_title(title_value, owner_login=owner, repo_name=name)

    keep_original = ext not in _PLAIN_TEXT_EXTS
    if is_code:
        payload = clean_text.encode("utf-8")
        out_mime = mime_for_ext(ext)
        filename_value = safe_filename
    elif keep_original:
        payload = raw_bytes
        out_mime = mime_for_ext(ext)
        slug = re.sub(r"[\s\-]+", "_", re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)).strip("_")[:80]
        filename_value = f"{slug or 'Учебный_материал'}{ext}"
    else:
        payload = build_markdown(title_value, clean_text)
        out_mime = "text/markdown"
        slug = re.sub(r"[\s\-]+", "_", re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)).strip("_")[:80]
        filename_value = f"{slug or 'Учебный_материал'}.md"

    sha256 = hashlib.sha256(payload).hexdigest()
    md5 = hashlib.md5(payload).hexdigest()
    _find_orig = getattr(repository, "find_existing_file_by_original_sha", None)
    dup_orig = bool(raw_sha256 and callable(_find_orig) and _find_orig(raw_sha256))
    if dup_orig or _gm().repository.find_existing_file(sha256, md5) or _gm().repository.find_queue_by_sha(sha256):
        stats.files_deduped += 1
        stats.items_skipped += 1
        stats.reject("duplicate_content")
        return "skipped"

    meta_verdict = censorship.check_parts(title_value, filename_value)
    if censor_gate.is_hard_or_profanity(meta_verdict):
        stats.files_rejected += 1
        stats.items_skipped += 1
        stats.reject("censored")
        return "skipped"
    if censor_gate.has_spam_links(meta_verdict):
        body_pending = True

    mod_status = "pending" if body_pending else "approved"
    note = "censored:spam_links (требуется проверка)" if body_pending else f"deterministic ({provider})"
    item_id = _gm().repository.insert_queue_item(
        {
            "source_id": ctx.source_id,
            "run_id": ctx.run_id,
            "item_kind": "material",
            "url": source_url[:1000],
            "file_url": file_url[:1000],
            "filename": filename_value[:300],
            "mime_type": out_mime,
            "file_size": len(payload),
            "file_sha256": sha256,
            "file_md5": md5,
            "title": title_value[:300],
            "payload_json": {
                "source": f"{provider}_mai",
                "repo_file": rel_path,
                "raw_sha256": raw_sha256,
                "blob_sha": blob_sha,
                "series_key": series_key,
                "variant_label": variant_label,
                "code_language": code_language,
                "material_type": material_type,
                "institute_number": binding["institute_number"],
                "course": binding["course"],
                "subject_id": binding["subject_id"],
            },
            "ai_classification": classification,
            "ai_confidence": classification["confidence"],
            "moderation_status": mod_status,
            "moderation_note": note,
        }
    )
    if item_id is None:
        stats.files_deduped += 1
        stats.items_skipped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1
    if mod_status != "approved":
        return "pending"

    deadline = getattr(ctx, "deadline", None)
    if deadline is not None and time.monotonic() >= deadline:
        stats.budget_yield = True
        return "budget_yield"

    institute_map = getattr(ctx, "institute_map", {}) or {}
    subject_map = getattr(ctx, "subject_map", {}) or {}
    extra_ingest: dict[str, Any] = {}
    if series_key:
        extra_ingest["series_key"] = series_key
    if variant_label:
        extra_ingest["variant_label"] = variant_label
    if code_language:
        extra_ingest["code_language"] = code_language

    result = _gm().ingest_file(
        ctx.settings,
        fileobj=io.BytesIO(payload),
        filename=filename_value,
        mime=out_mime,
        title=title_value,
        description=privacy.neutral_description(),
        discipline=binding["subject_name"],
        institute=f"Институт №{binding['institute_number']}" if binding["institute_number"] else "",
        course=binding["course"],
        teacher=binding["teacher_name"],
        db_type=material_type,
        source_url=source_url[:1000],
        sha256=sha256,
        institute_id=institute_map.get(int(binding["institute_number"] or 0)),
        subject_id=binding["subject_id"] or subject_map.get(binding["subject_name"] or ""),
        teacher_id=binding["teacher_id"],
        is_anonymous_source=True,
        original_sha256=raw_sha256,
        quarantine_raw=(keep_original or is_code),
        tags=extra_tags or None,
        **extra_ingest,
    )
    if result and result.get("material_id"):
        _gm().repository.mark_item_ingested(int(item_id), int(result["material_id"]), "ingested")
        stats.count_ingested(binding["institute_number"], material_type)
        return "ingested"
    if censor_gate.is_censored_result(result):
        reason = str(result.get("reason") or "censored")[:500]
        try:
            _gm().repository.set_moderation_status(int(item_id), "rejected", reason)
        except AttributeError:
            _gm().repository.mark_item_ingested(int(item_id), None, reason)
        return "skipped"
    stats.ingest_failures += 1
    _gm().repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


def ingest_github_zip_archive(
    ctx: Any,
    *,
    data: bytes,
    raw_sha256: str,
    path: str,
    html_url: str,
    raw_file_url: str,
    owner: str,
    name: str,
    stats: HarvestStats,
    repo_description: str = "",
    readme_context: str = "",
    provider: str = "github",
    blob_sha: str = "",
    max_entries: int = 25,
) -> str:
    """Безопасно распаковывает `.zip` и ингестит файлы под единым `series_key`."""
    res = safe_unpack_zip(data)
    if not res.ok:
        stats.files_rejected += 1
        stats.items_skipped += 1
        stats.reject(str(res.reason or "bad_archive"))
        return "skipped"

    series_key = zip_series_key(raw_sha256)
    ingested_any = False
    for idx, entry in enumerate(res.entries[:max_entries]):
        if getattr(ctx, "deadline", None) is not None and time.monotonic() >= ctx.deadline:
            stats.budget_yield = True
            break
        if entry.is_image:
            continue
        v_label = safe_variant_label(entry.rel_path, owner=owner, name=name) or entry.filename
        code_lang = code_lang_for_ext(entry.ext) if entry.is_code else None
        entry_sha = hashlib.sha256(entry.data).hexdigest()
        outcome = _ingest_single_payload(
            ctx,
            stats=stats,
            rel_path=entry.rel_path,
            source_url=html_url,
            file_url=f"{raw_file_url}#{entry.rel_path}",
            raw_bytes=entry.data,
            raw_sha256=entry_sha,
            extension=entry.ext,
            owner=owner,
            name=name,
            repo_description=repo_description,
            readme_context=readme_context,
            provider=provider,
            series_key=series_key,
            variant_label=v_label,
            code_language=code_lang,
            blob_sha=(blob_sha if idx == 0 else f"{blob_sha}:{idx}") if blob_sha else "",
        )
        if outcome == "ingested":
            ingested_any = True
        elif outcome == "budget_yield":
            break
    return "ingested" if ingested_any else "skipped"


def process_readme_cloud_links(
    ctx: Any,
    client: Any,
    cloud_links: list[dict[str, str]],
    *,
    owner: str,
    name: str,
    stats: HarvestStats,
    repo_description: str = "",
    provider: str = "github",
    max_files_per_link: int = 12,
) -> int:
    """Скачивает и ингестит файлы/папки (`cloud_folder`) Яндекс.Диска и Google Drive из README."""
    if not cloud_links:
        return 0
    settings = ctx.settings
    dest_dir = Path(staging.spool_dir(settings))
    allowed_ext = tuple(
        dict.fromkeys(
            [
                *yandex_mod.EDU_EXTENSIONS,
                *gdrive_mod.EDU_EXTENSIONS,
                *ALLOWED_EXT,
                *CODE_EXTS,
                ".zip",
            ]
        )
    )
    max_bytes = int(float((ctx.config or {}).get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024)
    ingested_total = 0

    for item in cloud_links:
        if getattr(ctx, "deadline", None) is not None and time.monotonic() >= ctx.deadline:
            stats.budget_yield = True
            break
        raw_url = str(item.get("url") or "").strip()
        link = classify_cloud_url(raw_url)
        if link is None or link.host not in (HOST_YANDEX, HOST_GDRIVE):
            continue
        readme_ctx = str(item.get("context") or "")
        try:
            resolved = cloud_resolve(
                client,
                link,
                limit=max_files_per_link,
                max_depth=3,
                max_files=max_files_per_link,
                max_file_bytes=max_bytes,
                allowed_ext=allowed_ext,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Облачная ссылка в README недоступна %s: %s", link.url, exc)
            continue

        folder_series = (
            f"cloud:{hashlib.sha256(link.url.encode('utf-8')).hexdigest()[:16]}"
            if len(resolved) > 1 or link.kind == "folder"
            else None
        )
        for cf in resolved[:max_files_per_link]:
            if getattr(ctx, "deadline", None) is not None and time.monotonic() >= ctx.deadline:
                stats.budget_yield = True
                break
            if cf.sha256 and (
                _gm().repository.find_existing_file(cf.sha256, cf.md5 or "")
                or _gm().repository.find_queue_by_sha(cf.sha256)
            ):
                stats.files_deduped += 1
                continue
            dl = None
            try:
                dl = cloud_download(
                    client,
                    cf,
                    dest_dir,
                    max_bytes=max_bytes,
                    allowed_ext=allowed_ext,
                )
                raw_bytes = Path(dl.path).read_bytes()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ошибка скачивания облачного файла из README %s: %s", cf.url, exc)
                continue
            finally:
                if dl is not None and getattr(dl, "path", ""):
                    try:
                        os.unlink(dl.path)
                    except OSError:
                        pass

            ext = f".{dl.filename.rsplit('.', 1)[-1].lower()}" if "." in dl.filename else ""
            min_allowed = 80 if ext in CODE_EXTS else MIN_FILE_BYTES
            if len(raw_bytes) < min_allowed:
                continue
            folder_ctx = "\n".join(p for p in (readme_ctx, getattr(cf, "folder_path", "")) if p)
            if ext == ".zip":
                res = ingest_github_zip_archive(
                    ctx,
                    data=raw_bytes,
                    raw_sha256=dl.sha256,
                    path=dl.filename,
                    html_url=link.url,
                    raw_file_url=cf.url or link.url,
                    owner=owner,
                    name=name,
                    stats=stats,
                    repo_description=repo_description,
                    readme_context=folder_ctx,
                    provider=provider,
                )
                if res == "ingested":
                    ingested_total += 1
                continue

            rel = f"{str(getattr(cf, 'folder_path', '') or '').strip('/')}/{dl.filename}".strip("/")
            outcome = _ingest_single_payload(
                ctx,
                stats=stats,
                rel_path=rel or dl.filename,
                source_url=link.url,
                file_url=cf.url or link.url,
                raw_bytes=raw_bytes,
                raw_sha256=dl.sha256,
                extension=ext,
                owner=owner,
                name=name,
                repo_description=repo_description,
                readme_context=folder_ctx,
                provider=provider,
                series_key=folder_series,
                variant_label=safe_variant_label(rel, owner=owner, name=name) if folder_series else None,
                code_language=code_lang_for_ext(ext) if ext in CODE_EXTS else None,
            )
            if outcome == "ingested":
                ingested_total += 1
    return ingested_total


__all__ = [
    "ingest_github_zip_archive",
    "process_readme_cloud_links",
    "safe_variant_label",
]
