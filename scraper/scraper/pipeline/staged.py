"""До-ингест одобренных элементов Telegram из staging.

`crawler.ingest_approved` вызывается только в конце обхода сайта, поэтому ручное
одобрение карточки в боте ждало бы следующего обхода (интервал 168 ч). Этот шаг
крутится на каждом тике планировщика и работает только с элементами, у которых
файл лежит в общем томе `tg_staging` (то есть с Telegram) — поведение веб-очереди
не меняется.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .. import censorship, privacy, repository
from ..logging_setup import get_logger
from ..settings import Settings
from ..tg import staging
from ..tg.decision import merged_findings
from . import censor_gate
from .materials import ingest_file

logger = get_logger("pipeline.staged")


MAX_INGEST_ATTEMPTS = 5
BASE_RETRY_MINUTES = 5


def _record_retry_or_fail(
    base,
    item: dict[str, Any],
    *,
    item_id: int,
    relative: str,
    reason: str,
) -> None:
    payload = item.get("payload_json") or {}
    attempts = int(payload.get("ingest_attempts") or 0) + 1
    if attempts >= MAX_INGEST_ATTEMPTS:
        repository.mark_item_failed(
            item_id, f"{reason} (после {attempts} попыток)"[:500]
        )
        staging.remove_file(base, relative)
        logger.warning(
            "Staging-элемент %s помечен failed после %s попыток (%s)",
            item_id,
            attempts,
            reason[:200],
        )
        return
    delay_minutes = BASE_RETRY_MINUTES * (3 ** (attempts - 1))
    next_retry_at = datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
    repository.record_staged_retry(
        item_id,
        attempts=attempts,
        next_retry_at=next_retry_at,
        note=reason[:500],
    )
    logger.info(
        "Staging-элемент %s: попытка %s/%s не удалась, повтор через %s мин (%s)",
        item_id,
        attempts,
        MAX_INGEST_ATTEMPTS,
        delay_minutes,
        reason[:160],
    )


def _ingest_item(
    settings: Settings,
    item: dict[str, Any],
    path,
    *,
    allow_profanity_override: bool = False,
    manual_override: bool = False,
) -> dict[str, Any] | None:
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
            allow_profanity_override=allow_profanity_override,
            manual_override=manual_override,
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

        # W0-02b (P1-23): повторная проверка цензуры до вызова ingest_file.
        ai_cls = item.get("ai_classification") or {}
        override = ai_cls.get("manual_override")
        has_manual_override = (
            bool(override)
            if isinstance(override, bool)
            else bool(
                isinstance(override, dict)
                and any(v not in (None, "") for v in override.values())
            )
        )
        findings = merged_findings(ai_cls)
        raw_title = str(item.get("title") or findings.get("clean_title") or item.get("filename") or "")
        raw_filename = str(item.get("filename") or path.name)
        description = privacy.neutral_description()
        preview = censor_gate.extract_text_preview(
            path,
            filename=raw_filename,
            mime=str(item.get("mime_type") or ""),
        )
        is_junk, junk_reason = censor_gate.is_junk_text_content(
            preview,
            title=raw_title,
            filename=raw_filename,
        )
        if is_junk:
            reason = f"junk:{junk_reason}"[:500]
            repository.set_moderation_status(item_id, "rejected", reason)
            staging.remove_file(base, relative)
            logger.info("Staging-элемент %s отклонён анти-мусорным гейтом (%s)", item_id, junk_reason)
            continue
        verdict = censorship.check_parts(raw_title, description, raw_filename, preview)
        blocked = (
            verdict.hard_blocked
            or (has_manual_override and censor_gate.has_spam_links(verdict))
            or (not has_manual_override and bool(verdict.categories))
        )
        if blocked:
            category, _fragment = censor_gate.verdict_detail(verdict)
            if (
                has_manual_override
                and not verdict.hard_blocked
                and censor_gate.has_spam_links(verdict)
            ):
                category = "spam_links"
            reason = f"censored:{category}"[:500]
            repository.set_moderation_status(item_id, "rejected", reason)
            staging.remove_file(base, relative)
            logger.info("Staging-элемент %s отклонён цензурой (%s)", item_id, category)
            continue

        try:
            result = _ingest_item(
                settings,
                item,
                path,
                allow_profanity_override=has_manual_override,
                manual_override=has_manual_override,
            )
        except Exception as exc:  # noqa: BLE001 — один элемент не должен ронять тик
            logger.warning("Ingest элемента %s упал: %s", item_id, exc)
            _record_retry_or_fail(
                base,
                item,
                item_id=item_id,
                relative=relative,
                reason=f"ingest failed: {exc}",
            )
            continue

        material_id = int(result["material_id"]) if result and result.get("material_id") else 0
        if material_id:
            repository.mark_item_ingested(item_id, material_id, "ingested from staging")
            staging.remove_file(base, relative)
            done += 1
            logger.info("Элемент %s отправлен в библиотеку (material %s)", item_id, material_id)
        elif censor_gate.is_takedown_result(result):
            reason = str(result.get("reason") or "takedown_blocked")[:500]
            repository.set_moderation_status(item_id, "rejected", reason)
            staging.remove_file(base, relative)
            logger.info("Staging-элемент %s заблокирован takedown-реестром (%s)", item_id, reason)
        elif censor_gate.is_censored_result(result):
            reason = str(result.get("reason") or "censored")[:500]
            repository.set_moderation_status(item_id, "rejected", reason)
            staging.remove_file(base, relative)
            logger.info("Staging-элемент %s отклонён цензурой ingest (%s)", item_id, reason)
        else:
            _record_retry_or_fail(
                base,
                item,
                item_id=item_id,
                relative=relative,
                reason="ingest failed",
            )

    removed = staging.cleanup(base, settings.tg_staging_max_mb * 1024 * 1024)
    if removed:
        logger.info("Staging: удалено %s старых файлов (LRU)", removed)
    return done


__all__ = ["ingest_approved_staged"]
