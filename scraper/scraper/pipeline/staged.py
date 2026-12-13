"""До-ингест одобренных элементов Telegram из staging.

`crawler.ingest_approved` вызывается только в конце обхода сайта, поэтому ручное
одобрение карточки в боте ждало бы следующего обхода (интервал 168 ч). Этот шаг
крутится на каждом тике планировщика и работает только с элементами, у которых
файл лежит в общем томе `tg_staging` (то есть с Telegram) — поведение веб-очереди
не меняется.
"""
from __future__ import annotations

from typing import Any

from .. import repository
from ..logging_setup import get_logger
from ..settings import Settings
from ..tg import staging
from ..tg.decision import merged_findings
from .. import privacy
from .materials import ingest_file

logger = get_logger("pipeline.staged")


def _ingest_item(settings: Settings, item: dict[str, Any], path) -> dict[str, Any] | None:
    """До-ингест одного Telegram-элемента как студенческого (анонимного) материала.

    C-2 (аудит Фазы 10): путь модерации обязан вести себя так же, как harvester —
    `is_anonymous_source=True`, `source_url=""`, нейтральное описание, а `title`
    и `filename` проходят `sanitize_title`/`sanitize_filename`. Раньше карточка
    модерации уносила в библиотеку `t.me/...` в описании и ФИО/ник в имени файла.
    """
    findings = merged_findings(item.get("ai_classification") or {})
    raw_title = str(
        item.get("title") or findings.get("clean_title") or item.get("filename") or "Материал"
    )
    title = privacy.sanitize_title(raw_title) or "Учебный материал"
    filename = privacy.sanitize_filename(str(item.get("filename") or "file.bin"))
    with open(path, "rb") as handle:
        return ingest_file(
            settings,
            fileobj=handle,
            filename=filename,
            mime=str(item.get("mime_type") or "application/octet-stream"),
            title=title[:300],
            # Никаких ссылок на чат/сообщение в публичном описании.
            description=privacy.neutral_description()[:2000],
            discipline=str(findings.get("canonical_subject") or "")[:200],
            institute=(
                f"Институт №{findings['institute_number']}"
                if findings.get("institute_number")
                else ""
            ),
            course=findings.get("course"),
            teacher=str(findings.get("teacher_name") or "")[:200],
            db_type=str(findings.get("db_type") or "other"),
            source_url="",
            sha256=str(item.get("file_sha256") or ""),
            institute_id=findings.get("institute_id"),
            subject_id=findings.get("subject_id"),
            teacher_id=findings.get("teacher_id"),
            is_anonymous_source=True,
        )


def ingest_approved_staged(settings: Settings, *, limit: int | None = None) -> int:
    """Отправляет в библиотеку одобренные Telegram-элементы, файлы которых в staging."""
    base = staging.root(settings)
    batch = max(1, int(limit or settings.tg_ingest_batch))
    items = repository.approved_staged_items(limit=batch)
    if not items:
        return 0

    done = 0
    for item in items:
        item_id = int(item["id"])
        payload = item.get("payload_json") or {}
        relative = str(payload.get("staging_path") or "")
        path = staging.resolve_file(base, relative)
        if path is None:
            logger.warning("Staging-файл истёк для элемента %s (%s)", item_id, relative)
            repository.mark_item_failed(item_id, f"staging file missing: {relative}"[:500])
            continue

        try:
            result = _ingest_item(settings, item, path)
        except Exception as exc:  # noqa: BLE001 — один элемент не должен ронять тик
            logger.warning("Ingest элемента %s упал: %s", item_id, exc)
            repository.mark_item_ingested(item_id, None, f"ingest failed: {exc}"[:500])
            continue

        material_id = int(result["material_id"]) if result and result.get("material_id") else 0
        if material_id:
            repository.mark_item_ingested(item_id, material_id, "ingested from staging")
            staging.remove_file(base, relative)
            done += 1
            logger.info("Элемент %s отправлен в библиотеку (material %s)", item_id, material_id)
        else:
            repository.mark_item_ingested(item_id, None, "ingest failed")

    removed = staging.cleanup(base, settings.tg_staging_max_mb * 1024 * 1024)
    if removed:
        logger.info("Staging: удалено %s старых файлов (LRU)", removed)
    return done


__all__ = ["ingest_approved_staged"]
