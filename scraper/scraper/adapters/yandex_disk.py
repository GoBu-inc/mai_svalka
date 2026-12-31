"""Пакет H: сбор материалов из публичных папок Я.Диска (адаптер `yandex_disk`).

Автоодобренный кандидат `cloud_folder` регистрируется в `web_sources` с
`adapter_name='yandex_disk'`; `due_sources` планировщика отдаёт его в
`run_source`, который роутит источник сюда. Публичный REST API
`cloud-api.yandex.net` не требует токена и отдаёт метаданные (`md5`/`sha256`/
`size`/`folder_path`) — дедуп выполняется ДО скачивания.

Предохранители: SSRF-проверка ссылки, лимит файлов за прогон
(`max_files_per_run`), `TG_MAX_FILE_MB`, только учебные расширения
(`TG_ALLOWED_EXT`), рекурсия папки ограничена `tg.cloud.yandex` (глубина ≤ 4,
≤ 40 файлов), вежливая задержка между скачиваниями.
"""
from __future__ import annotations

import inspect
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..logging_setup import get_logger

logger = get_logger("adapters.yandex_disk")

#: Расширения учебных материалов (как в облачном сборщике Telegram, включая код).
EDU_EXTENSIONS: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".md", ".tex", ".txt", ".djvu", ".ipynb", ".zip",
    ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
    ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sql", ".m", ".sh",
)


@dataclass(slots=True)
class YandexRunStats:
    pages_scanned: int = 0
    pages_changed: int = 0
    items_created: int = 0
    items_skipped: int = 0
    ingest_failures: int = 0
    files_total: int = 0
    censored: int = 0
    budget_yield: bool = False

    def as_dict(self) -> dict[str, int]:
        return {
            "pages_scanned": self.pages_scanned,
            "pages_changed": self.pages_changed,
            "items_created": self.items_created,
            "items_skipped": self.items_skipped,
        }

    def summary(self) -> dict[str, int]:
        return {
            **self.as_dict(),
            "ingest_failures": self.ingest_failures,
            "files_total": self.files_total,
            "censored": self.censored,
        }


def _folder_title(cloud_file: Any) -> str:
    folder = str(getattr(cloud_file, "folder_path", "") or "").strip("/")
    if folder:
        name = folder.rsplit("/", 1)[-1]
        if name:
            return name[:120]
    return ""


def _resolve_default_institute_id(source: dict[str, Any], repository: Any) -> int | None:
    raw_pk = source.get("default_institute_id")
    if raw_pk not in (None, ""):
        try:
            return int(raw_pk)
        except (TypeError, ValueError):
            return None
    config = source.get("config_json") or {}
    raw_pk_cfg = config.get("default_institute_id")
    if raw_pk_cfg not in (None, ""):
        try:
            return int(raw_pk_cfg)
        except (TypeError, ValueError):
            return None
    raw_num = config.get("default_institute")
    if raw_num not in (None, ""):
        try:
            by_number = repository.institute_ids_by_number()
            return by_number.get(int(raw_num))
        except Exception:  # noqa: BLE001
            return None
    return None


def _call_resolve_folder(resolve_folder: Any, client: Any, url: str, **kwargs: Any) -> Any:
    deadline = kwargs.pop("deadline", None)
    try:
        sig = inspect.signature(resolve_folder)
        accepts_deadline = "deadline" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_deadline = False
    if accepts_deadline and deadline is not None:
        kwargs["deadline"] = deadline
    return resolve_folder(client, public_key=url, **kwargs)


def run_yandex_source(
    settings: Any,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    max_files: int = 0,
    dry_run: bool = False,
    deadline: float | None = None,
) -> Any:
    """Прогон публичной папки Я.Диска: листинг -> дедуп -> скачивание -> ingest."""
    from .. import censorship, material_naming, privacy, repository
    from ..ai.classifier import SubjectMatcher
    from ..extract.archive_ingest import code_lang_for_ext, mime_for_ext
    from ..fetching import make_client
    from ..pipeline import censor_gate
    from ..pipeline.materials import ingest_file
    from ..ssrf import assert_public_url
    from ..tg import staging
    from ..tg.cloud import download as cloud_download
    from ..tg.cloud.gdrive import resolve_folder as gdrive_resolve_folder
    from ..tg.cloud.yandex import resolve_folder
    from .github_mai import infer_material_type

    source_id = int(source.get("id") or 0)
    source_name = str(source.get("name") or "")
    config = dict(source.get("config_json") or {})
    # W0-02b: публичные папки Я.Диска — студенческие шары (по умолчанию анонимно).
    is_anonymous = bool(config.get("is_anonymous_source", True))
    institute_id = _resolve_default_institute_id(source, repository)
    stats = YandexRunStats()
    url = str(source.get("base_url") or "").strip()
    run_id = None
    if not dry_run and source_id:
        run_id = repository.create_run(source_id, trigger)
    status = "ok"
    error_summary: str | None = None
    budget = max(
        1,
        int(
            max_files
            or config.get("max_files_per_run")
            or getattr(settings, "max_ingest_per_run", 3)
            or 3
        ),
    )
    tmp_dir = Path(tempfile.mkdtemp(prefix="yandex-disk-", dir=str(staging.spool_dir(settings))))
    logger.info("Старт сбора Я.Диска #%s: %s (бюджет файлов %s)", run_id or "-", url, budget)
    allowed_ext = tuple(
        dict.fromkeys([*(getattr(settings, "tg_allowed_ext", ()) or ()), *EDU_EXTENSIONS])
    )
    try:
        assert_public_url(url, allow_local=bool(getattr(settings, "allow_local_domains", False)))
        with make_client(settings) as client:
            if str(source.get("adapter_name") or "").strip().lower() == "gdrive_folder" or "drive.google.com" in url.lower():
                import re as _re

                m_gid = _re.search(r"/folders/([A-Za-z0-9_-]+)", url)
                files, meta = gdrive_resolve_folder(
                    client,
                    m_gid.group(1) if m_gid else "",
                    limit=max(1, int(config.get("max_files") or 40)),
                    max_depth=int(config.get("max_depth") or 3),
                    max_files=max(1, int(config.get("max_files") or 40)),
                    allowed_ext=allowed_ext,
                    deadline=deadline,
                )
            else:
                files, meta = _call_resolve_folder(
                    resolve_folder,
                    client,
                    url,
                    limit=max(1, int(config.get("max_files") or 40)),
                    max_depth=int(config.get("max_depth") or 4),
                    max_files=max(1, int(config.get("max_files") or 40)),
                    max_file_bytes=int(getattr(settings, "tg_max_file_bytes", 100 * 1024 * 1024)),
                    allowed_ext=allowed_ext,
                    deadline=deadline,
                )
            stats.files_total = len(files)
            stats.pages_scanned = 1
            logger.info(
                "Я.Диск: файлов в папке %s (всего в листинге %s, папок %s)",
                len(files),
                (meta or {}).get("total_files"),
                (meta or {}).get("folders"),
            )
            if not files:
                stats.items_skipped += 1
            subjects = repository.list_subjects()
            matcher = SubjectMatcher(subjects)
            subject_names = {
                str(item.get("canonical_name") or ""): int(item["id"])
                for item in subjects
                if item.get("id") is not None
            }
            ingested = 0
            for cloud_file in files:
                if deadline is not None and time.monotonic() >= deadline:
                    stats.budget_yield = True
                    logger.info("Я.Диск #%s: бюджет времени исчерпан — уступаю тик", run_id or "-")
                    break
                if ingested >= budget:
                    break
                if dry_run:
                    continue
                md5 = str(getattr(cloud_file, "md5", "") or "")
                sha256 = str(getattr(cloud_file, "sha256", "") or "")
                if md5 or sha256:
                    if repository.find_existing_file(sha256 or None, md5 or None) or (
                        sha256 and repository.find_queue_by_sha(sha256)
                    ):
                        stats.items_skipped += 1
                        continue
                file_name_hint = str(getattr(cloud_file, "filename_hint", "") or "")
                folder_path = str(getattr(cloud_file, "folder_path", "") or "")
                # W0-02b (P1-23): предфильтр по метаданным ДО скачивания файла.
                pre_verdict = censorship.check_parts(file_name_hint, folder_path, source_name)
                if censor_gate.is_hard_or_profanity(pre_verdict):
                    category, _fragment = censor_gate.verdict_detail(pre_verdict)
                    stats.items_skipped += 1
                    stats.censored += 1
                    logger.info(
                        "Я.Диск: цензура до скачивания %s (%s)",
                        file_name_hint or folder_path,
                        category,
                    )
                    continue
                try:
                    downloaded = cloud_download(
                        client,
                        cloud_file,
                        tmp_dir,
                        max_bytes=int(
                            getattr(settings, "tg_max_file_bytes", 100 * 1024 * 1024)
                        ),
                        allowed_ext=allowed_ext,
                    )
                except Exception as exc:  # noqa: BLE001 — один файл не рвёт прогон
                    stats.items_skipped += 1
                    logger.info("Я.Диск: скачивание отклонено (%s)", exc)
                    continue
                raw_filename = str(
                    downloaded.filename
                    or file_name_hint
                    or "material"
                )
                folder = _folder_title(cloud_file)
                title_hint = " ".join(
                    part for part in (folder, Path(raw_filename).stem.replace("_", " ")) if part
                ).strip() or Path(raw_filename).stem
                digest = str(downloaded.sha256 or "")
                file_md5 = str(downloaded.md5 or "")
                if digest and (
                    repository.find_existing_file(digest, file_md5 or None)
                    or repository.find_queue_by_sha(digest)
                ):
                    stats.items_skipped += 1
                    continue

                if is_anonymous:
                    public_filename = privacy.sanitize_filename(raw_filename)
                    title_seed = privacy.sanitize_title(title_hint)
                    base_description = privacy.neutral_description()
                else:
                    public_filename = raw_filename
                    title_seed = title_hint
                    base_description = "Автоматически собрано: публичная папка Яндекс.Диска"

                # W0-02b (P1-23): проверка текстового превью файла до ингеста.
                preview = censor_gate.extract_text_preview(
                    Path(downloaded.path),
                    filename=raw_filename,
                    mime=str(downloaded.mime or ""),
                )
                body_verdict = censorship.check_text(preview)
                name_verdict = censorship.check_parts(raw_filename, title_hint)
                if censor_gate.is_hard_or_profanity(body_verdict) or censor_gate.is_hard_or_profanity(
                    name_verdict
                ):
                    reject_v = (
                        body_verdict
                        if censor_gate.is_hard_or_profanity(body_verdict)
                        else name_verdict
                    )
                    category, _fragment = censor_gate.verdict_detail(reject_v)
                    stats.items_skipped += 1
                    stats.censored += 1
                    repository.insert_queue_item(
                        {
                            "source_id": source_id,
                            "run_id": run_id,
                            "item_kind": "material",
                            "url": url[:1000],
                            "file_url": str(cloud_file.url or url)[:1000],
                            "filename": public_filename[:300],
                            "mime_type": str(downloaded.mime or "application/octet-stream"),
                            "file_size": int(downloaded.size or 0),
                            "file_sha256": digest,
                            "file_md5": file_md5,
                            "title": title_seed[:300],
                            "payload_json": {
                                "source": "yandex_disk",
                                "folder_path": folder_path,
                                "censored": True,
                                "category": category,
                            },
                            "ai_classification": {
                                "is_educational": False,
                                "censored": category,
                                "auto_approve": False,
                                "confidence": 0.0,
                            },
                            "ai_confidence": 0.0,
                            "moderation_status": "rejected",
                            "moderation_note": f"censored:{category}"[:500],
                        }
                    )
                    logger.info("Я.Диск: файл отклонён цензурой %s (%s)", public_filename, category)
                    continue

                free = matcher.match_free(folder, Path(raw_filename).stem, title_hint)
                subject_name = str(free.get("canonical_subject") or "")
                subject_id = free.get("subject_id")
                db_type = infer_material_type(
                    folder_path + "/" + raw_filename,
                    title_hint,
                )
                title_value, description_value = material_naming.clean_material_fields(
                    title=title_seed,
                    description=base_description,
                    discipline=subject_name,
                    material_type=db_type,
                    filename=public_filename,
                )
                if is_anonymous:
                    title_value = privacy.sanitize_title(title_value) or "Учебный материал"
                    description_value = privacy.neutral_description()

                pending_links = (
                    censor_gate.has_spam_links(body_verdict)
                    or censor_gate.has_spam_links(name_verdict)
                    or censor_gate.has_spam_links(pre_verdict)
                )
                auto_approve = not pending_links
                moderation_status = "approved" if auto_approve else "pending"
                moderation_note = (
                    "deterministic yandex_disk folder"
                    if auto_approve
                    else "censored:spam_links (требуется проверка)"
                )
                ai_cls: dict[str, Any] = {
                    "canonical_subject": subject_name,
                    "db_type": db_type,
                    "confidence": float(free.get("confidence") or 0.0),
                    "auto_approve": auto_approve,
                }
                if pending_links:
                    ai_cls["censored_pending"] = "spam_links"

                item_id = repository.insert_queue_item(
                    {
                        "source_id": source_id,
                        "run_id": run_id,
                        "item_kind": "material",
                        "url": url[:1000],
                        "file_url": str(cloud_file.url or url)[:1000],
                        "filename": public_filename[:300],
                        "mime_type": str(downloaded.mime or "application/octet-stream"),
                        "file_size": int(downloaded.size or 0),
                        "file_sha256": digest,
                        "file_md5": file_md5,
                        "title": title_value[:300],
                        "payload_json": {
                            "source": "yandex_disk",
                            "folder_path": folder_path,
                        },
                        "ai_classification": ai_cls,
                        "ai_confidence": float(free.get("confidence") or 0.0),
                        "moderation_status": moderation_status,
                        "moderation_note": moderation_note,
                    }
                )
                if item_id is None:
                    stats.items_skipped += 1
                    continue
                stats.items_created += 1
                if moderation_status != "approved":
                    logger.info(
                        "Я.Диск: файл отправлен в карантин pending (spam_links): %s",
                        public_filename,
                    )
                    continue
                if deadline is not None and time.monotonic() >= deadline:
                    stats.budget_yield = True
                    break
                ext = Path(public_filename).suffix.lower()
                code_lang = code_lang_for_ext(ext)
                eff_mime = mime_for_ext(ext) if code_lang else str(downloaded.mime or "application/octet-stream")
                with open(str(downloaded.path), "rb") as handle:
                    result = ingest_file(
                        settings,
                        fileobj=handle,
                        filename=public_filename,
                        mime=eff_mime,
                        title=title_value,
                        description=description_value,
                        discipline=subject_name,
                        institute="",
                        course=None,
                        teacher="",
                        db_type=db_type,
                        source_url=url[:1000],
                        sha256=digest,
                        institute_id=institute_id,
                        subject_id=int(subject_id)
                        if subject_id
                        else subject_names.get(subject_name),
                        is_anonymous_source=is_anonymous,
                        quarantine_raw=(ext not in {".md", ".txt"}),
                        code_language=code_lang,
                    )
                if result and result.get("material_id"):
                    repository.mark_item_ingested(
                        int(item_id), int(result["material_id"]), "ingested (yandex_disk)"
                    )
                    ingested += 1
                elif censor_gate.is_takedown_result(result):
                    reason = str(result.get("reason") or "takedown_blocked")[:500]
                    stats.items_skipped += 1
                    try:
                        repository.set_moderation_status(int(item_id), "rejected", reason)
                    except AttributeError:
                        repository.mark_item_ingested(int(item_id), None, reason)
                elif censor_gate.is_censored_result(result):
                    reason = str(result.get("reason") or "censored")[:500]
                    stats.items_skipped += 1
                    stats.censored += 1
                    try:
                        repository.set_moderation_status(int(item_id), "rejected", reason)
                    except AttributeError:
                        repository.mark_item_ingested(int(item_id), None, reason)
                else:
                    stats.ingest_failures += 1
                    repository.mark_item_ingested(int(item_id), None, "ingest failed")
                time.sleep(0.5)
            stats.pages_changed = ingested
    except Exception as exc:  # noqa: BLE001 — источник не должен ронять планировщик
        logger.exception("Сбор Я.Диска источника %s упал", source_id)
        status = "failed"
        error_summary = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    if status == "ok" and stats.ingest_failures:
        status = "partial"
        error_summary = f"ingest failures: {stats.ingest_failures}"
    if run_id is not None:
        repository.finish_run(run_id, status=status, **stats.as_dict(), error_summary=error_summary)
        repository.update_source_state(
            source_id,
            status=status,
            error=error_summary,
            clear_request=(trigger == "manual"),
            new_items=int(stats.items_created or 0),
            budget_yield=bool(stats.budget_yield),
        )
    logger.info(
        "Сбор Я.Диска #%s завершён: status=%s, файлов=%s, создано=%s, пропущено=%s, цензура=%s, ошибок=%s",
        run_id or "-",
        status,
        stats.files_total,
        stats.items_created,
        stats.items_skipped,
        stats.censored,
        stats.ingest_failures,
    )
    return stats


__all__ = ["EDU_EXTENSIONS", "YandexRunStats", "run_yandex_source"]


