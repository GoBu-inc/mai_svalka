"""Обработка отдельных файлов, архивов, код-бандлов и фото GitHub/GitLab (W5-02 / F.3)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import re
import tempfile
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import httpx

from .. import censorship, material_naming, privacy, repository
from ..ai.classifier import SubjectMatcher
from ..ai.client import DeepSeekJSON
from ..classify_index import GroupIndex, SubjectIndex, TeacherIndex
from ..extract.attachments import AttachmentError, download_attachment
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..settings import Settings
from ..tg import staging
from .github_api import HarvestStats, blob_html_url, raw_url
from .github_bundling import (
    MIN_CODE_FILE_BYTES,
    code_language_for_ext,
    code_series_key,
    download_raw_bytes,
    inspect_archive,
)
from .github_cloud import (
    _ingest_single_payload,
    ingest_github_zip_archive,
    safe_variant_label,
)
from .github_consts import (
    ARCHIVE_EXTS,
    CODE_EXTS,
    GITHUB_ALLOWED_HOSTS,
    MAX_FILE_BYTES,
    MIN_BINARY_TEXT_CHARS,
    MIN_FILE_BYTES,
    MIN_TEXT_CHARS,
    NEUTRAL_CLASSIFY_URL,
    README_MIN_CHARS,
    _PLAIN_TEXT_EXTS,
)
from .github_readme import is_index_only_readme, is_template_readme, looks_like_toc, meaningful_length
from .github_scoring import (
    _safe_call,
    _safe_index,
    build_markdown,
    is_technical_stem,
    resolve_binding,
    title_from_path,
)

logger = get_logger("adapter.github_mai")

_CENSOR_WINDOW = 50_000
_CENSOR_OVERLAP = 256
_CENSOR_STEP = _CENSOR_WINDOW - _CENSOR_OVERLAP


def _gm():
    from . import github_mai as _mod

    return _mod


class _RunContext:
    """Разделяемые зависимости прогона (LLM, матчер, справочники)."""

    def __init__(
        self,
        settings: Settings,
        config: dict[str, Any],
        *,
        source_id: int = 0,
        run_id: int | None = None,
        deadline: float | None = None,
    ) -> None:
        self.settings = settings
        self.config = config
        self.source_id = source_id
        self.run_id = run_id
        self.deadline = deadline
        subjects = _gm().repository.list_subjects()
        self.matcher = SubjectMatcher(subjects)
        self.subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
        self.institute_map = _gm().repository.institute_ids_by_number()
        self.ai = DeepSeekJSON(settings)
        self.subject_index = SubjectIndex(subjects)
        self.teacher_index = _safe_index(TeacherIndex, _gm().repository.teachers_surname_index)
        self.group_index = _safe_index(GroupIndex, _gm().repository.study_group_index)
        self.subject_institute_map = _safe_call(_gm().repository.subject_institute_ids, {})
        self.institute_material_counts = _safe_call(_gm().repository.material_counts_by_institute, {})

    @property
    def rare_surnames(self) -> set[str]:
        return self.teacher_index.rare_surnames() if self.teacher_index else set()


def _check_text_windows(text: str, *, mask_profanity: bool = True) -> censorship.CensorshipResult:
    """Скользящая чанковая цензура (SCR-010): окно 50 000 симв., перекрытие 256."""
    body = str(text or "")
    if len(body) <= _CENSOR_WINDOW:
        return censorship.check_text(body, mask_profanity=mask_profanity)
    verdicts: list[censorship.CensorshipResult] = []
    total = len(body)
    for offset in range(0, total, _CENSOR_STEP):
        verdicts.append(censorship.check_text(body[offset : offset + _CENSOR_WINDOW], mask_profanity=mask_profanity))
        if offset + _CENSOR_WINDOW >= total:
            break
    return censorship.combine_results(*verdicts)


def _skip_files(stats: HarvestStats, reason: str, path: str, detail: str = "") -> str:
    stats.files_rejected += 1
    stats.items_skipped += 1
    stats.reject(reason)
    logger.info("skipped_%s: %s%s", reason, path, f" ({detail})" if detail else "")
    return "skipped"


def _mime_for(extension: str) -> str:
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".ipynb": "application/x-ipynb+json",
        ".tex": "application/x-tex",
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".doc": "application/msword",
        ".zip": "application/zip",
        ".7z": "application/x-7z-compressed",
        ".djvu": "image/vnd.djvu",
    }.get(extension, "application/octet-stream")


def _deterministic_classification(title: str, extension: str) -> dict[str, Any]:
    return {
        "is_educational": True, "confidence": 0.9, "material_type": "другое", "db_type": "other",
        "canonical_subject": "", "new_subject_suggestion": None, "course": None,
        "institute_number": None, "teacher_name": None,
        "clean_title": title or "Учебный материал", "auto_approve": True, "auto_approve_threshold": 0.0,
    }


@contextlib.contextmanager
def _acquire_file(
    client: httpx.Client, url: str, extension: str, settings: Settings,
    max_bytes: int, allowed_hosts: frozenset[str],
):
    dl_fn = _gm().download_attachment
    try:
        with dl_fn(client, url, settings) as downloaded:
            yield downloaded
        return
    except AttachmentError as exc:
        if extension != ".7z" or dl_fn is not download_attachment:
            raise exc
    raw_bytes = download_raw_bytes(
        client, url, max_bytes=max_bytes,
        allow_local=bool(getattr(settings, "allow_local_domains", False)),
        allowed_hosts=allowed_hosts,
    )
    with tempfile.SpooledTemporaryFile(
        max_size=1024 * 1024, suffix=".7z", dir=str(staging.spool_dir(settings))
    ) as tmp:
        tmp.write(raw_bytes)
        tmp.seek(0)
        yield SimpleNamespace(
            url=url, filename=url.rsplit("/", 1)[-1] or "archive.7z", size=len(raw_bytes),
            sha256=hashlib.sha256(raw_bytes).hexdigest(), md5=hashlib.md5(raw_bytes).hexdigest(),
            mime="application/x-7z-compressed", tmp=tmp,
        )


def _finalize_title_and_binding(
    ctx: _RunContext, *, path: str, owner: str, name: str, extension: str,
    clean_text: str, readme_context: str, classification: dict[str, Any], safe_filename: str,
) -> tuple[dict[str, Any], str, str, str]:
    binding = resolve_binding(
        ctx, path=path, repo_name=name, text=clean_text,
        classification=classification, readme_context=readme_context,
    )
    material_type = binding["material_type"] or classification.get("db_type") or "other"
    classification["db_type"] = material_type
    classification["institute_number"] = binding["institute_number"]
    classification["course"] = binding["course"]
    classification["canonical_subject"] = str(binding["subject_name"] or "")

    title_cand = privacy.sanitize_title(classification.get("clean_title") or "", owner_login=owner, repo_name=name)
    if not title_cand or material_naming.is_generic_title(title_cand) or is_technical_stem(title_cand):
        title_cand = ""
    title_value, _ = material_naming.clean_material_fields(
        title=title_cand, description=privacy.neutral_description(),
        discipline=binding["subject_name"], material_type=material_type,
        filename=safe_filename or f"material{extension}",
        course=binding["course"], content_text=clean_text or readme_context,
    )
    title_value = privacy.sanitize_title(title_value, owner_login=owner, repo_name=name)
    keep_original = extension not in _PLAIN_TEXT_EXTS
    slug = re.sub(r"[\s\-]+", "_", re.sub(r"[^\w\s\-]+", " ", title_value, flags=re.UNICODE)).strip("_")[:80]
    out_ext = extension if keep_original else ".md"
    filename_value = f"{slug or 'Учебный_материал'}{out_ext}"
    return binding, material_type, title_value, filename_value


def _process_file(
    ctx: _RunContext, client: httpx.Client, item: dict[str, Any],
    owner: str, name: str, branch: str, stats: HarvestStats, *,
    repo_description: str = "", readme_context: str = "", provider: str = "github",
    raw_url_override: str = "", file_html_url: str = "",
    allowed_hosts: frozenset[str] = GITHUB_ALLOWED_HOSTS,
) -> str:
    """Скачивает файл репозитория (вкл. `.zip`/`.7z`/`.djvu`) и заливает в backend."""
    if str(item.get("kind") or "") == "code_bundle":
        return _process_code_bundle(
            ctx, client, item, owner, name, branch, stats,
            repo_description=repo_description, readme_context=readme_context,
            provider=provider, file_html_url=file_html_url, allowed_hosts=allowed_hosts,
        )

    settings = ctx.settings
    path = str(item["path"])
    extension = path.lower()[path.rfind(".") :] if "." in path else ""
    url = raw_url_override or raw_url(owner, name, branch, path)
    html_url = file_html_url or blob_html_url(owner, name, branch, path)
    blob_sha = str(item.get("sha") or "")
    readme_candidate = bool(item.get("readme"))
    is_code = str(item.get("kind") or "") == "code_file" or extension in CODE_EXTS

    raw_filename = path.rsplit("/", 1)[-1]
    title_hint_pre = privacy.fix_mojibake(title_from_path(path))
    pre_verdict = censorship.check_parts(repo_description, path, raw_filename, title_hint_pre, readme_context[:1000])
    if censor_gate.is_hard_or_profanity(pre_verdict):
        category, _ = censor_gate.verdict_detail(pre_verdict)
        return _skip_files(stats, f"censored:{category}", path)

    try:
        if blob_sha and _gm().repository.find_queue_by_blob_sha(blob_sha):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_blob")
            return "skipped"
        if _gm().repository.find_queue_by_url(url):
            stats.files_deduped += 1
            stats.items_skipped += 1
            stats.reject("duplicate_url")
            return "skipped"
    except Exception as exc:  # noqa: BLE001
        logger.debug("дедуп до скачивания недоступен: %s", exc)

    max_bytes = int(float(ctx.config.get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024)
    is_djvu, is_archive = extension == ".djvu", extension in ARCHIVE_EXTS
    extra_tags: list[str] = []

    try:
        with _acquire_file(client, url, extension, settings, max_bytes, allowed_hosts) as downloaded:
            stats.pages_scanned += 1
            min_allowed = MIN_CODE_FILE_BYTES if is_code else MIN_FILE_BYTES
            if downloaded.size < min_allowed:
                return _skip_files(stats, "tiny_file", path, f"{downloaded.size} Б")
            if downloaded.size > max_bytes:
                return _skip_files(stats, "file_too_large", path, f"{downloaded.size} Б")

            data = downloaded.tmp.read()
            if is_code:
                directory = str(item.get("dir") or (path.rsplit("/", 1)[0] if "/" in path else "."))
                s_key = str(item.get("series_key") or code_series_key(f"{owner}/{name}", directory))
                v_label = safe_variant_label(
                    str(item.get("variant_label") or path), owner=owner, name=name
                )
                c_lang = str(item.get("code_language") or code_language_for_ext(extension))
                return _ingest_single_payload(
                    ctx,
                    stats=stats,
                    rel_path=path,
                    source_url=html_url,
                    file_url=url,
                    raw_bytes=data,
                    raw_sha256=downloaded.sha256,
                    extension=extension,
                    owner=owner,
                    name=name,
                    repo_description=repo_description,
                    readme_context=readme_context,
                    provider=provider,
                    series_key=s_key,
                    variant_label=v_label,
                    code_language=c_lang,
                    blob_sha=blob_sha,
                )
            if extension == ".zip":
                return ingest_github_zip_archive(
                    ctx,
                    data=data,
                    raw_sha256=downloaded.sha256,
                    path=path,
                    html_url=html_url,
                    raw_file_url=url,
                    owner=owner,
                    name=name,
                    stats=stats,
                    repo_description=repo_description,
                    readme_context=readme_context,
                    provider=provider,
                    blob_sha=blob_sha,
                )
            if is_archive:
                arch = inspect_archive(data, extension)
                if not arch.get("ok"):
                    return _skip_files(stats, str(arch.get("reason") or "bad_archive"), path)
                raw_text = str(arch.get("text") or "")
            else:
                try:
                    raw_text = _gm().read_source_text(data, extension)
                except Exception as exc:  # noqa: BLE001
                    return _skip_files(stats, "unreadable_file", path, type(exc).__name__)

            clean_text = privacy.sanitize_text(raw_text, owner_login=owner, repo_name=name, strict=True, body_mode=True)
            if is_djvu and not clean_text.strip():
                if bool(ctx.config.get("skip_djvu", False)):
                    return _skip_files(stats, "djvu_unsupported_text", path)
                extra_tags = ["scan-material"]
            elif is_archive:
                if not clean_text.strip() and not readme_context.strip():
                    clean_text = f"Учебный архив {title_hint_pre}"
            else:
                minimum = MIN_TEXT_CHARS if extension in {".md", ".txt", ".tex", ".ipynb"} else MIN_BINARY_TEXT_CHARS
                useful = meaningful_length(clean_text)
                if useful < minimum:
                    return _skip_files(stats, "readme_stub" if readme_candidate else "empty_or_scan", path, f"{useful} симв.")
                if readme_candidate:
                    if is_template_readme(clean_text):
                        return _skip_files(stats, "readme_template", path)
                    if useful < README_MIN_CHARS:
                        return _skip_files(stats, "readme_stub", path, f"{useful} симв.")
                    if looks_like_toc(clean_text) or is_index_only_readme(clean_text):
                        return _skip_files(stats, "readme_index_skipped", path)

            combined_censor = "\n".join(p for p in (clean_text, readme_context) if p)
            body_verdict = _check_text_windows(combined_censor, mask_profanity=True)
            if body_verdict.hard_blocked or body_verdict.action == censorship.ACTION_REJECT:
                category, _ = censor_gate.verdict_detail(body_verdict)
                return _skip_files(stats, f"censored:{category}", path)
            if censorship.PROFANITY_CATEGORY in body_verdict.categories:
                clean_text = censorship.censor_mask(clean_text)
            raw_verdict = _check_text_windows(raw_text, mask_profanity=False)
            body_pending = (
                censor_gate.has_spam_links(body_verdict)
                or censor_gate.has_spam_links(raw_verdict)
                or censor_gate.has_spam_links(pre_verdict)
            )

            safe_stem = privacy.sanitize_title(title_hint_pre, owner_login=owner, repo_name=name)
            safe_filename = privacy.sanitize_filename(path, owner_login=owner, repo_name=name)
            config = getattr(ctx, "config", {}) or {}
            if bool(config.get("classify_with_llm", True)):
                classification = _gm().classify_material(
                    ctx.ai, settings, ctx.matcher,
                    url=NEUTRAL_CLASSIFY_URL.format(quote(safe_filename or "material")),
                    page_title=safe_stem, anchor_text=safe_stem, filename=safe_filename,
                    mime=_mime_for(extension), size_bytes=downloaded.size,
                    page_markdown="\n".join(p for p in (readme_context, clean_text) if p)[:4000],
                )
            else:
                classification = _deterministic_classification(safe_stem, extension)
            classification.update({
                "is_educational": True, "auto_approve": True,
                "confidence": max(0.9, float(classification.get("confidence") or 0.0)),
            })

            binding, material_type, title_value, filename_value = _finalize_title_and_binding(
                ctx, path=path, owner=owner, name=name, extension=extension,
                clean_text=clean_text, readme_context=readme_context,
                classification=classification, safe_filename=safe_filename,
            )
            meta_verdict = censorship.check_parts(title_value, filename_value)
            if censor_gate.is_hard_or_profanity(meta_verdict):
                category, _ = censor_gate.verdict_detail(meta_verdict)
                return _skip_files(stats, f"censored:{category}", path)
            if censor_gate.has_spam_links(meta_verdict):
                body_pending = True

            keep_original = extension not in _PLAIN_TEXT_EXTS
            out_mime = _mime_for(extension) if keep_original else "text/markdown"
            raw_sha256 = downloaded.sha256
            payload = data if keep_original else build_markdown(title_value, clean_text)
            sha256 = hashlib.sha256(payload).hexdigest()
            md5 = hashlib.md5(payload).hexdigest()

            _find_orig = getattr(repository, "find_existing_file_by_original_sha", None)
            dup_orig = bool(raw_sha256 and callable(_find_orig) and _find_orig(raw_sha256))
            if dup_orig or _gm().repository.find_existing_file(sha256, md5) or _gm().repository.find_queue_by_sha(sha256):
                stats.files_deduped += 1
                stats.items_skipped += 1
                stats.reject("duplicate_content")
                return "skipped"
    except AttachmentError as exc:
        stats.items_skipped += 1
        logger.info("skipped_download_%s: %s (%s)", type(exc).__name__, path, exc)
        return "skipped"
    except Exception as exc:  # noqa: BLE001
        stats.items_skipped += 1
        logger.warning("Ошибка обработки файла репозитория %s: %s", path, exc)
        return "failed"

    return _enqueue_and_ingest(
        ctx, stats=stats, path=path, url=url, html_url=html_url, blob_sha=blob_sha,
        raw_sha256=raw_sha256, payload=payload, sha256=sha256, md5=md5,
        filename_value=filename_value, out_mime=out_mime, title_value=title_value,
        classification=classification, binding=binding, material_type=material_type,
        body_pending=body_pending, keep_original=keep_original, provider=provider,
        tags=extra_tags or None,
    )


def _enqueue_and_ingest(
    ctx: _RunContext, *, stats: HarvestStats, path: str, url: str, html_url: str,
    blob_sha: str, raw_sha256: str, payload: bytes, sha256: str, md5: str,
    filename_value: str, out_mime: str, title_value: str, classification: dict[str, Any],
    binding: dict[str, Any], material_type: str, body_pending: bool,
    keep_original: bool, provider: str, tags: list[str] | None = None,
) -> str:
    if body_pending:
        classification["auto_approve"] = False
        classification["censored_pending"] = "spam_links"
        moderation_status, note = "pending", "censored:spam_links (требуется проверка)"
    else:
        moderation_status = "approved"
        note = f"deterministic anti-noise ({classification['confidence']:.2f})"

    item_id = _gm().repository.insert_queue_item({
        "source_id": ctx.source_id, "run_id": ctx.run_id, "item_kind": "material",
        "url": (html_url or url)[:1000], "file_url": url[:1000],
        "filename": filename_value[:300], "mime_type": out_mime, "file_size": len(payload),
        "file_sha256": sha256, "file_md5": md5, "title": title_value[:300],
        "payload_json": {
            "source": f"{provider}_mai", "repo_file": path, "raw_sha256": raw_sha256,
            "blob_sha": blob_sha, "material_type": material_type,
            "institute_number": binding["institute_number"], "course": binding["course"],
            "subject_id": binding["subject_id"], "subject_status": binding["subject_status"],
            "teacher_id": binding["teacher_id"],
        },
        "ai_classification": classification, "ai_confidence": classification["confidence"],
        "moderation_status": moderation_status, "moderation_note": note,
    })
    if item_id is None:
        stats.files_deduped += 1
        stats.items_skipped += 1
        stats.reject("duplicate_queue")
        return "skipped"
    stats.items_created += 1
    if moderation_status != "approved":
        stats.reject("censored_pending:spam_links")
        return "pending"

    deadline = getattr(ctx, "deadline", None)
    if deadline is not None and time.monotonic() >= deadline:
        stats.budget_yield = True
        return "budget_yield"
    institute_map = getattr(ctx, "institute_map", {}) or {}
    subject_map = getattr(ctx, "subject_map", {}) or {}
    result = _gm().ingest_file(
        ctx.settings, fileobj=io.BytesIO(payload), filename=filename_value, mime=out_mime,
        title=title_value, description=privacy.neutral_description(), discipline=binding["subject_name"],
        institute=f"Институт №{binding['institute_number']}" if binding["institute_number"] else "",
        course=binding["course"], teacher=binding["teacher_name"], db_type=material_type,
        source_url=html_url[:1000], sha256=sha256,
        institute_id=institute_map.get(int(binding["institute_number"] or 0)),
        subject_id=binding["subject_id"] or subject_map.get(binding["subject_name"] or ""),
        teacher_id=binding["teacher_id"], is_anonymous_source=True,
        original_sha256=raw_sha256, quarantine_raw=keep_original, tags=tags,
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
        return _skip_files(stats, reason, path)
    stats.ingest_failures += 1
    _gm().repository.mark_item_ingested(int(item_id), None, "ingest failed")
    return "failed"


def _process_code_bundle(
    ctx: _RunContext, client: httpx.Client, item: dict[str, Any],
    owner: str, name: str, branch: str, stats: HarvestStats, *,
    repo_description: str = "", readme_context: str = "", provider: str = "github",
    file_html_url: str = "", allowed_hosts: frozenset[str] = GITHUB_ALLOWED_HOSTS,
) -> str:
    """Раскручивает директорию кода в отдельные файлы с единым `series_key` (без `code_bundle.zip`)."""
    path = str(item.get("path") or "")
    directory = str(item.get("dir") or ".")
    blob_sha = str(item.get("sha") or "")
    entries = list(item.get("files") or [])
    if not entries:
        return _skip_files(stats, "empty_bundle", path or directory)
    if blob_sha and _gm().repository.find_queue_by_blob_sha(blob_sha):
        stats.files_deduped += 1
        stats.items_skipped += 1
        stats.reject("duplicate_blob")
        return "skipped"

    s_key = code_series_key(f"{owner}/{name}", directory)
    ingested_any = False
    for idx, sub in enumerate(entries):
        if getattr(ctx, "deadline", None) is not None and time.monotonic() >= ctx.deadline:
            stats.budget_yield = True
            break
        sub_path = str(sub.get("path") or "")
        sub_url = str(sub.get("raw_url") or "") or raw_url(owner, name, branch, sub_path)
        sub_ext = f".{sub_path.rsplit('.', 1)[-1].lower()}" if "." in sub_path else ""
        try:
            raw_bytes = download_raw_bytes(
                client, sub_url, max_bytes=2 * 1024 * 1024,
                allow_local=bool(getattr(ctx.settings, "allow_local_domains", False)),
                allowed_hosts=allowed_hosts,
            )
        except Exception:  # noqa: BLE001
            continue
        sub_html = file_html_url or blob_html_url(owner, name, branch, sub_path)
        outcome = _ingest_single_payload(
            ctx, stats=stats, rel_path=sub_path, source_url=sub_html, file_url=sub_url,
            raw_bytes=raw_bytes, raw_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            extension=sub_ext, owner=owner, name=name,
            repo_description=repo_description, readme_context=readme_context,
            provider=provider, series_key=s_key,
            variant_label=safe_variant_label(sub_path, owner=owner, name=name),
            code_language=code_language_for_ext(sub_ext),
            blob_sha=str(sub.get("sha") or f"{blob_sha}:{idx}"),
        )
        if outcome == "ingested":
            ingested_any = True
        elif outcome == "budget_yield":
            break
    return "ingested" if ingested_any else "skipped"


from .github_images import _process_image_group  # noqa: E402, F401
