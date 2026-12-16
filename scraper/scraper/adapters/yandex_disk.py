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

import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..logging_setup import get_logger

logger = get_logger("adapters.yandex_disk")

#: Расширения учебных материалов (как в облачном сборщике Telegram).
EDU_EXTENSIONS: tuple[str, ...] = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)


@dataclass(slots=True)
class YandexRunStats:
    pages_scanned: int = 0
    pages_changed: int = 0
    items_created: int = 0
    items_skipped: int = 0
    ingest_failures: int = 0
    files_total: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "pages_scanned": self.pages_scanned,
            "pages_changed": self.pages_changed,
            "items_created": self.items_created,
            "items_skipped": self.items_skipped,
        }


def _folder_title(cloud_file: Any) -> str:
    folder = str(getattr(cloud_file, "folder_path", "") or "").strip("/")
    if folder:
        name = folder.rsplit("/", 1)[-1]
        if name:
            return name[:120]
    return ""


def run_yandex_source(
    settings: Any,
    source: dict[str, Any],
    trigger: str = "schedule",
    *,
    max_files: int = 0,
    dry_run: bool = False,
) -> Any:
    """Прогон публичной папки Я.Диска: листинг → дедуп → скачивание → ingest."""
    from .. import material_naming, repository
    from ..ai.classifier import SubjectMatcher
    from ..fetching import make_client
    from ..pipeline.materials import ingest_file, wait_for_worker_slot
    from ..ssrf import assert_public_url
    from ..tg.cloud import download as cloud_download
    from ..tg.cloud.yandex import resolve_folder
    from .github_mai import infer_material_type

    source_id = int(source.get("id") or 0)
    config = dict(source.get("config_json") or {})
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
    tmp_dir = Path(tempfile.mkdtemp(prefix="yandex-disk-"))
    logger.info("Старт сбора Я.Диска #%s: %s (бюджет файлов %s)", run_id or "-", url, budget)
    try:
        assert_public_url(url, allow_local=bool(getattr(settings, "allow_local_domains", False)))
        with make_client(settings) as client:
            files, meta = resolve_folder(
                client,
                public_key=url,
                limit=max(1, int(config.get("max_files") or 40)),
                max_depth=int(config.get("max_depth") or 4),
                max_files=max(1, int(config.get("max_files") or 40)),
                max_file_bytes=int(getattr(settings, "tg_max_file_bytes", 100 * 1024 * 1024)),
                allowed_ext=getattr(settings, "tg_allowed_ext", EDU_EXTENSIONS),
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
                try:
                    downloaded = cloud_download(
                        client,
                        cloud_file,
                        tmp_dir,
                        max_bytes=int(
                            getattr(settings, "tg_max_file_bytes", 100 * 1024 * 1024)
                        ),
                        allowed_ext=getattr(settings, "tg_allowed_ext", EDU_EXTENSIONS),
                    )
                except Exception as exc:  # noqa: BLE001 — один файл не рвёт прогон
                    stats.items_skipped += 1
                    logger.info("Я.Диск: скачивание отклонено (%s)", exc)
                    continue
                filename = str(
                    downloaded.filename
                    or getattr(cloud_file, "filename_hint", "")
                    or "material"
                )
                folder = _folder_title(cloud_file)
                title_hint = " ".join(
                    part for part in (folder, Path(filename).stem.replace("_", " ")) if part
                ).strip() or Path(filename).stem
                free = matcher.match_free(folder, Path(filename).stem, title_hint)
                subject_name = str(free.get("canonical_subject") or "")
                subject_id = free.get("subject_id")
                db_type = infer_material_type(
                    str(getattr(cloud_file, "folder_path", "") or "") + "/" + filename,
                    title_hint,
                )
                title_value, description_value = material_naming.clean_material_fields(
                    title=title_hint,
                    description="Автоматически собрано: публичная папка Яндекс.Диска",
                    discipline=subject_name,
                    material_type=db_type,
                    filename=filename,
                )
                digest = str(downloaded.sha256 or "")
                file_md5 = str(downloaded.md5 or "")
                if digest and (
                    repository.find_existing_file(digest, file_md5 or None)
                    or repository.find_queue_by_sha(digest)
                ):
                    stats.items_skipped += 1
                    continue
                item_id = repository.insert_queue_item(
                    {
                        "source_id": source_id,
                        "run_id": run_id,
                        "item_kind": "material",
                        "url": url[:1000],
                        "file_url": str(cloud_file.url or url)[:1000],
                        "filename": filename[:300],
                        "mime_type": str(downloaded.mime or "application/octet-stream"),
                        "file_size": int(downloaded.size or 0),
                        "file_sha256": digest,
                        "file_md5": file_md5,
                        "title": title_value[:300],
                        "payload_json": {
                            "source": "yandex_disk",
                            "folder_path": str(getattr(cloud_file, "folder_path", "") or ""),
                        },
                        "ai_classification": {
                            "canonical_subject": subject_name,
                            "db_type": db_type,
                            "confidence": float(free.get("confidence") or 0.0),
                        },
                        "ai_confidence": float(free.get("confidence") or 0.0),
                        "moderation_status": "approved",
                        "moderation_note": "deterministic yandex_disk folder",
                    }
                )
                if item_id is None:
                    stats.items_skipped += 1
                    continue
                stats.items_created += 1
                wait_for_worker_slot(settings)
                with open(str(downloaded.path), "rb") as handle:
                    result = ingest_file(
                        settings,
                        fileobj=handle,
                        filename=filename,
                        mime=str(downloaded.mime or "application/octet-stream"),
                        title=title_value,
                        description=description_value,
                        discipline=subject_name,
                        institute="",
                        course=None,
                        teacher="",
                        db_type=db_type,
                        source_url=url[:1000],
                        sha256=digest,
                        subject_id=int(subject_id)
                        if subject_id
                        else subject_names.get(subject_name),
                    )
                if result and result.get("material_id"):
                    repository.mark_item_ingested(
                        int(item_id), int(result["material_id"]), "ingested (yandex_disk)"
                    )
                    ingested += 1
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
        )
    logger.info(
        "Сбор Я.Диска #%s завершён: status=%s, файлов=%s, создано=%s, пропущено=%s, ошибок=%s",
        run_id or "-",
        status,
        stats.files_total,
        stats.items_created,
        stats.items_skipped,
        stats.ingest_failures,
    )
    return stats


__all__ = ["EDU_EXTENSIONS", "YandexRunStats", "run_yandex_source"]


