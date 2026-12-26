"""Двухуровневый инкрементальный автохил (Фаза 18).

* **Быстрый санитар** (`autoheal-fast`, каждые `AUTOHEAL_FAST_MINUTES=45`):
  выбирает из БД ТОЛЬКО грязные/новые записи — `subject_id IS NULL`, низкая
  уверенность классификации (`confidence < 0.7`), открытая жалоба,
  `status='failed'` или новые непроверенные загрузки, строго при
  `heal_retry_count < 3`. Чисто размеченные материалы повторно через LLM не
  гоняются (их выборка не возвращает). Каждая попытка увеличивает
  `heal_retry_count` (CHECK <= 3 в БД) и обновляет `markup_quality`.
* **Глубокая ревизия** (`autoheal-deep`, cron `AUTOHEAL_DEEP_CRON=0 4 * * 0`):
  глобальный поиск дублей (sha256-хэши и dHash), проверка висячих файлов в
  хранилище (осиротевшие объекты MinIO) и актуализация дерева
  предметов/институтов/преподавателей.
* **Vision-аудит** (`run_vision_audit`, Фаза 21; fast ~15 и deep ~60 за проход):
  ставит старые фото/сканы и отложенные `pending`-фото на переобработку через
  `POST /internal/materials/{mid}/reprocess` в пределах остатка дневного лимита
  `vision_calls` — воркер прогоняет их через DeepSeek Vision (мемы → `rejected`,
  учебные → `approved`).

Модуль не импортирует ML/backend — только stdlib + scraper.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from . import repository
from .logging_setup import get_logger
from .maintenance import (
    TreeResolver,
    _row_text,
    run_reports,
    run_storage,
    run_tree,
)
from .settings import Settings

logger = get_logger("autoheal")

FAST_DEFAULT_LIMIT = 25
DEEP_DUPLICATES_LIMIT = 100
#: Фаза 21: сколько фото/сканов отправлять в Vision-аудит за проход.
FAST_VISION_AUDIT_LIMIT = 15
DEEP_VISION_AUDIT_LIMIT = 60
#: Таймаут POST /internal/materials/{mid}/reprocess (backend в docker-сети).
VISION_AUDIT_TIMEOUT = 30.0
#: Таймаут POST /internal/maintenance/cleanup-legacy-backups (Трек B.2).
LEGACY_BACKUP_GC_TIMEOUT = 60.0
#: Фаза 23 (P1-1) + W2-02a (B-2.4): сколько зависших `processing` разбирать за проход.
PROCESSING_WATCHDOG_LIMIT = 50
#: Пакет F1: сколько `pending`-UGC (web/bot) отправлять на AI-аудит за проход.
UGC_AUDIT_LIMIT = 10


def is_clean_state(row: dict[str, Any], *, threshold: float = 0.7) -> bool:
    """Материал размечен чисто: предмет есть, не failed, нет жалоб и низкой уверенности."""
    if str(row.get("status") or "") == "failed":
        return False
    if row.get("subject_id") is None:
        return False
    if row.get("has_open_report"):
        return False
    confidence = row.get("ai_confidence")
    if confidence is not None:
        try:
            if float(confidence) < float(threshold):
                return False
        except (TypeError, ValueError):
            pass
    return True


def should_call_llm_for_material(
    row: dict[str, Any],
    *,
    threshold: float = 0.7,
    max_retries: int = 3,
) -> bool:
    """Жёсткая политика: DeepSeek только для реально проблемных материалов.

    НЕ вызывается, если:
    * материал уже чисто размечен (`markup_quality='clean'`);
    * `heal_retry_count >= 3` (исчерпаны попытки);
    * `subject_id` уверенно определён (`confidence >= 0.7`) и нет открытой жалобы.
    """
    if str(row.get("markup_quality") or "").strip().lower() == "clean":
        return False
    try:
        retries = int(row.get("heal_retry_count") or 0)
    except (TypeError, ValueError):
        retries = 0
    if retries >= max(1, int(max_retries)):
        return False
    if row.get("has_open_report"):
        return True
    if row.get("subject_id") is not None:
        confidence = row.get("ai_confidence")
        if confidence is None:
            return False
        try:
            if float(confidence) >= float(threshold):
                return False
        except (TypeError, ValueError):
            return True
    return True


def _llm_repair_material(
    settings: Settings,
    ai: Any,
    matcher: Any,
    row: dict[str, Any],
    text: str,
) -> dict[str, int]:
    """DeepSeek-добор предмета для «грязного» материала (вход ≤ LLM_MAX_INPUT_CHARS)."""
    from .ai.classifier import classify_material

    material_id = int(row.get("id") or 0)
    title = str(row.get("title") or "").strip()
    discipline = str(row.get("discipline") or "").strip()
    max_chars = int(getattr(settings, "llm_max_input_chars", 3000) or 3000)
    classification = classify_material(
        ai,
        settings,
        matcher,
        url="",
        page_title=title,
        anchor_text=discipline or title,
        filename=f"{title or 'material'}-{material_id}.pdf",
        mime="application/pdf",
        size_bytes=0,
        page_markdown=text[:max_chars],
        topic_title="",
    )
    updates: dict[str, int] = {}
    subject_id = classification.get("subject_id")
    if subject_id is None:
        name = str(classification.get("canonical_subject") or "")
        if name and name != "new_subject":
            subject_id = matcher.subject_id_for(name)
    if subject_id:
        updates["subject_id"] = int(subject_id)
    return updates


def _backend_base_url(settings: Settings) -> str:
    """Базовый URL backend из `SCRAPER_INGEST_URL` (`…/internal/ingest/material`)."""
    raw = str(getattr(settings, "ingest_url", "") or "").strip().rstrip("/")
    marker = "/internal/"
    if marker in raw:
        return raw.split(marker, 1)[0]
    return raw


def _is_transient_error(exc: BaseException) -> bool:
    """Транзиентный сетевой сбой или HTTP 429/502/503/504 backend (W5-01 / P2-29)."""
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException, ConnectionError, TimeoutError)):
        return True
    msg = str(exc)
    return any(f"HTTP {code}" in msg for code in ("429", "502", "503", "504"))


def _post_reprocess(settings: Settings, material_id: int) -> None:
    """Ставит материал в очередь переобработки backend (`POST …/reprocess`)."""
    url = f"{_backend_base_url(settings)}/internal/materials/{int(material_id)}/reprocess"
    with httpx.Client(timeout=VISION_AUDIT_TIMEOUT) as client:
        response = client.post(
            url, headers={"X-Ingest-Token": str(settings.ingest_token or "")}
        )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")


def run_applicability_refresh_missing(
    settings: Settings,
    *,
    limit: int = 200,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Трек A.2: страховочный добор centroid/material_applicability через internal API (0 LLM)."""
    if dry_run:
        return {"dry_run": True, "skipped": True}
    base = _backend_base_url(settings)
    if not base:
        return {"dry_run": False, "skipped": True, "reason": "no_backend_url"}
    url = f"{base}/internal/applicability/refresh-missing"
    with httpx.Client(timeout=60.0) as client:
        response = client.post(
            url,
            data={"dry_run": "0", "limit": str(max(1, int(limit or 200)))},
            headers={"X-Ingest-Token": str(settings.ingest_token or "")},
        )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
    payload = response.json()
    return payload if isinstance(payload, dict) else {"raw": payload}


def run_legacy_backup_gc(
    settings: Settings,
    *,
    limit: int | None = None,
    min_age_days: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Трек B.2: 14-дневный GC просроченных `legacy_storage_key` через internal API (0 LLM)."""
    if dry_run:
        return {"dry_run": True, "skipped": True}
    base = _backend_base_url(settings)
    if not base:
        return {"dry_run": False, "skipped": True, "reason": "no_backend_url"}
    url = f"{base}/internal/maintenance/cleanup-legacy-backups"
    body: dict[str, Any] = {"dry_run": False}
    if limit is not None:
        body["limit"] = max(1, min(int(limit), 2000))
    if min_age_days is not None:
        body["min_age_days"] = max(1, min(int(min_age_days), 365))
    with httpx.Client(timeout=LEGACY_BACKUP_GC_TIMEOUT) as client:
        response = client.post(
            url,
            json=body,
            headers={"X-Ingest-Token": str(settings.ingest_token or "")},
        )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
    payload = response.json()
    return payload if isinstance(payload, dict) else {"raw": payload}


def run_vision_audit(
    settings: Settings,
    *,
    limit: int = FAST_VISION_AUDIT_LIMIT,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Фаза 21: дочистка старых фото/сканов и добор `pending` через Vision.

    Остаток дневного лимита `vision_calls` (`scraper.ai.budget`) ограничивает
    пачку: воркер сам не одобрит фото/скан без вердикта Vision. Кандидаты —
    `status='ready'` с файлом в `material_files`: сначала `moderation_status='pending'`
    от scraper, затем опубликованные `approved` фото/сканы с `vision_meta IS NULL`.
    """
    from .ai import budget as llm_budget

    stats: dict[str, Any] = {
        "limit": int(limit),
        "candidates": 0,
        "queued": 0,
        "errors": 0,
        "ids": [],
        "vision_used": 0,
        "vision_limit": 0,
        "vision_remaining": 0,
        "dry_run": bool(dry_run),
    }
    snap = llm_budget.snapshot(settings)
    used = int(snap.get("vision_calls") or 0)
    vision_limit = int(getattr(settings, "vision_max_calls_per_day", 0) or 0)
    remaining = max(0, vision_limit - used) if vision_limit > 0 else max(1, int(limit))
    stats["vision_used"] = used
    stats["vision_limit"] = vision_limit
    stats["vision_remaining"] = remaining
    if remaining <= 0:
        stats["skipped_reason"] = "vision_budget_exhausted"
        logger.info(
            "vision-audit: дневной лимит Vision исчерпан (%s/%s) — пропуск",
            used,
            vision_limit,
        )
        return stats

    effective_limit = max(1, min(max(1, int(limit)), remaining))
    try:
        candidates = repository.vision_audit_candidates(effective_limit)
    except Exception as exc:  # noqa: BLE001 — аудит не должен ломать автохил
        logger.warning("vision-audit: выборка кандидатов не удалась: %s", exc)
        stats["errors"] += 1
        return stats
    stats["candidates"] = len(candidates)
    if not candidates:
        logger.info(
            "vision-audit: кандидатов нет (Vision %s/%s)", used, vision_limit
        )
        return stats

    for row in candidates:
        material_id = int(row.get("id") or 0)
        if not material_id:
            continue
        stats["ids"].append(material_id)
        if dry_run:
            continue
        try:
            _post_reprocess(settings, material_id)
            stats["queued"] += 1
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning(
                "vision-audit: материал %s не поставлен в очередь: %s", material_id, exc
            )
    logger.info(
        "vision-audit: кандидатов=%s поставлено=%s ошибок=%s (Vision %s/%s, остаток %s)",
        stats["candidates"],
        stats["queued"],
        stats["errors"],
        used,
        vision_limit,
        remaining,
    )
    return stats


def run_ugc_pending_audit(
    settings: Settings,
    *,
    limit: int = UGC_AUDIT_LIMIT,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Пакет F1: дообработка UGC-материалов (web/bot), застрявших в `pending`.

    Воркер сам проводит AI-аудит (`services/ugc_audit.py`) и переводит материал
    в `approved`/`rejected`. Если дневной лимит LLM исчерпан, материалы остаются
    `pending` до следующих суток — здесь они снова ставятся в очередь
    (`POST /internal/materials/{mid}/reprocess`) в пределах остатка бюджета.
    """
    from .ai import budget as llm_budget

    stats: dict[str, Any] = {
        "limit": int(limit),
        "candidates": 0,
        "queued": 0,
        "errors": 0,
        "ids": [],
        "dry_run": bool(dry_run),
        "skipped_reason": "",
        "text_used": 0,
        "text_limit": 0,
    }
    snap = llm_budget.snapshot(settings)
    used = int(snap.get("text_calls") or 0)
    text_limit = int(getattr(settings, "llm_max_calls_per_day", 0) or 0)
    stats["text_used"] = used
    stats["text_limit"] = text_limit
    if text_limit > 0 and used >= text_limit:
        stats["skipped_reason"] = "text_budget_exhausted"
        logger.info(
            "ugc-audit: дневной лимит текстовых вызовов исчерпан (%s/%s) — пропуск до 00:00 МСК",
            used,
            text_limit,
        )
        return stats
    remaining = max(1, text_limit - used) if text_limit > 0 else max(1, int(limit))
    effective = max(1, min(max(1, int(limit)), remaining))
    try:
        rows = repository.ugc_pending_audit_candidates(effective)
    except Exception as exc:  # noqa: BLE001 — аудит не должен ломать санитар
        stats["errors"] += 1
        logger.warning("ugc-audit: выборка pending UGC не удалась: %s", exc)
        return stats
    stats["candidates"] = len(rows)
    for row in rows:
        material_id = int(row.get("id") or 0)
        if not material_id:
            continue
        stats["ids"].append(material_id)
        if dry_run:
            continue
        try:
            _post_reprocess(settings, material_id)
            stats["queued"] += 1
            logger.info("ugc-audit: UGC-материал %s возвращён в очередь AI-аудита", material_id)
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning(
                "ugc-audit: материал %s не поставлен в очередь: %s", material_id, exc
            )
    logger.info(
        "ugc-audit: кандидатов=%s поставлено=%s ошибок=%s (текстовый бюджет %s/%s)",
        stats["candidates"],
        stats["queued"],
        stats["errors"],
        used,
        text_limit,
    )
    return stats


def run_processing_watchdog(
    settings: Settings,
    *,
    minutes: int = repository.STUCK_PROCESSING_MINUTES,
    max_retries: int = repository.AUTOHEAL_MAX_RETRIES,
    limit: int = PROCESSING_WATCHDOG_LIMIT,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Фаза 23 (P1-1): зависшие `processing` → переобработка или `failed`.

    `visibility_timeout=900` возвращает `unacked`-задачу, но материал может
    зависнуть и по другой причине (воркер не поднялся, Redis потерял сообщение).
    Watchdog ищет записи без обновления дольше `minutes` (15) и ставит их в
    очередь через `POST /internal/materials/{mid}/reprocess`, увеличивая
    `heal_retry_count` (CHECK ≤ 3 в БД). После исчерпания попыток материал
    получает `failed`, чтобы проблемный файл не крутился в бесконечном цикле.
    """
    stats: dict[str, Any] = {
        "minutes": int(minutes),
        "stuck": 0,
        "requeued": 0,
        "failed": 0,
        "errors": 0,
        "ids": [],
        "failed_ids": [],
        "dry_run": bool(dry_run),
    }
    try:
        failed_ids = (
            []
            if dry_run
            else repository.fail_exhausted_stuck_processing(
                minutes=minutes, max_retries=max_retries
            )
        )
        stats["failed_ids"] = failed_ids
        stats["failed"] = len(failed_ids)
        if failed_ids:
            logger.warning(
                "processing-watchdog: помечены failed (лимит попыток): %s", failed_ids
            )
    except Exception as exc:  # noqa: BLE001 — watchdog не должен ломать санитар
        stats["errors"] += 1
        logger.warning("processing-watchdog: не удалось закрыть исчерпанные processing: %s", exc)
    try:
        rows = repository.stuck_processing_materials(
            minutes=minutes, max_retries=max_retries, limit=limit
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("processing-watchdog: выборка зависших processing не удалась: %s", exc)
        return stats
    stats["stuck"] = len(rows)
    consecutive_transient = 0
    for row in rows:
        material_id = int(row.get("id") or 0)
        if not material_id:
            continue
        stats["ids"].append(material_id)
        if dry_run:
            continue
        try:
            _post_reprocess(settings, material_id)
            consecutive_transient = 0
            stats["requeued"] += 1
            logger.info("processing-watchdog: материал %s возвращён в очередь", material_id)
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning(
                "processing-watchdog: материал %s не поставлен в очередь: %s",
                material_id,
                exc,
            )
            if _is_transient_error(exc):
                consecutive_transient += 1
                if consecutive_transient >= 3:
                    logger.warning(
                        "processing-watchdog: 3 транзиентных сбоя backend подряд — прерываю батч"
                    )
                    break
            else:
                consecutive_transient = 0
            continue
        # W2-02a (B-2.4) / W5-01 (P2-29): попытка засчитывается ТОЛЬКО после успешного reprocess.
        try:
            repository.increment_heal_retry([material_id])
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning(
                "processing-watchdog: счётчик попыток материала %s не обновлён: %s",
                material_id,
                exc,
            )
    logger.info(
        "processing-watchdog: зависших=%s возвращено=%s failed=%s ошибок=%s (порог %s мин)",
        stats["stuck"],
        stats["requeued"],
        stats["failed"],
        stats["errors"],
        stats["minutes"],
    )
    return stats


def run_title_recheck(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int = 0,
) -> dict[str, Any]:
    """Пакет I: детерминированная проверка оборванных/мусорных заголовков по всей базе.

    Не тратит LLM-квоту: `title_quality.is_garbage_or_broken_title` +
    `clean_broken_title` (зеркало `backend/app/seeds/fix_library_quality.py`).
    Реально переименовывает только безопасно «подрезанные» заголовки; OCR-мусор
    и непоправимые обрывы лишь считаются (`needs_rename`/`garbage`) — данные
    не портятся. Повторный прогон идемпотентен.
    """
    from .title_quality import clean_broken_title, is_garbage_or_broken_title, is_garbage_title

    stats: dict[str, Any] = {
        "limit": int(limit),
        "scanned": 0,
        "renamed": 0,
        "needs_rename": 0,
        "garbage": 0,
        "errors": 0,
        "dry_run": bool(dry_run),
        "samples": [],
    }
    try:
        rows = repository.materials_title_recheck(int(limit))
    except Exception as exc:  # noqa: BLE001 — ревизия не должна ломать санитар
        stats["errors"] += 1
        logger.warning("title-recheck: выборка материалов не удалась: %s", exc)
        return stats
    for row in rows:
        material_id = int(row.get("id") or 0)
        title = str(row.get("title") or "")
        stats["scanned"] += 1
        try:
            if not is_garbage_or_broken_title(title):
                continue
            if is_garbage_title(title):
                stats["garbage"] += 1
                if len(stats["samples"]) < 10:
                    stats["samples"].append(f"#{material_id} garbage: {title[:80]!r}")
                continue
            cleaned = clean_broken_title(title)
            if (
                cleaned
                and cleaned != title
                and not is_garbage_or_broken_title(cleaned)
                and len(cleaned) >= 8
            ):
                if not dry_run:
                    repository.update_material_title(material_id, cleaned)
                stats["renamed"] += 1
                if len(stats["samples"]) < 10:
                    stats["samples"].append(
                        f"#{material_id} rename: {title[:60]!r} -> {cleaned[:60]!r}"
                    )
            else:
                stats["needs_rename"] += 1
                if len(stats["samples"]) < 10:
                    stats["samples"].append(
                        f"#{material_id} needs-rename: {title[:80]!r}"
                    )
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning("title-recheck: материал %s не обработан: %s", material_id, exc)
    logger.info(
        "title-recheck: проверено=%s переименовано=%s нужен-рейнейм=%s мусор=%s ошибок=%s",
        stats["scanned"],
        stats["renamed"],
        stats["needs_rename"],
        stats["garbage"],
        stats["errors"],
    )
    return stats


def run_autoheal_fast(
    settings: Settings,
    *,
    limit: int = FAST_DEFAULT_LIMIT,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Быстрый инкрементальный санитар: только грязные/новые записи."""
    candidates = repository.autoheal_candidates(
        limit=limit,
        max_retries=repository.AUTOHEAL_MAX_RETRIES,
        confidence_threshold=repository.AUTOHEAL_CONFIDENCE_THRESHOLD,
    )
    stats: dict[str, Any] = {
        "candidates": len(candidates),
        "processed": 0,
        "transient_skipped": 0,
        "matched": 0,
        "llm_matched": 0,
        "clean": 0,
        "dirty": 0,
        "retries_incremented": 0,
        "reports": {},
        "vision_audit": {},
        "ugc_audit": {},
        "processing_watchdog": {},
        "stuck_processing": 0,
        "errors": 0,
        "dry_run": dry_run,
    }
    from .ai import budget as llm_budget

    budget_before = llm_budget.snapshot(settings)
    # Фаза 23 (P1-1): watchdog зависших `processing` — до Vision-аудита, чтобы
    # «потерянные» задачи вернулись в работу даже при исчерпанном лимите Vision.
    try:
        watchdog = run_processing_watchdog(settings, dry_run=dry_run)
        stats["processing_watchdog"] = {
            key: watchdog.get(key)
            for key in ("stuck", "requeued", "failed", "errors", "minutes")
        }
        stats["stuck_processing"] = int(watchdog.get("requeued") or 0) + int(
            watchdog.get("failed") or 0
        )
    except Exception as exc:  # noqa: BLE001 — watchdog не должен ломать санитар
        stats["errors"] += 1
        logger.warning("autoheal-fast: watchdog processing не выполнен: %s", exc)
    # Фаза 21: Vision-аудит идёт всегда (даже если «грязных» кандидатов нет) —
    # иначе старые мемы и отложенные `pending`-фото никогда не дочищались бы.
    try:
        stats["vision_audit"] = run_vision_audit(
            settings, limit=FAST_VISION_AUDIT_LIMIT, dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001 — аудит не должен ломать санитар
        stats["errors"] += 1
        logger.warning("autoheal-fast: Vision-аудит не выполнен: %s", exc)
    # Пакет F1: pending-UGC (web/bot) — AI-аудит в воркере (дневной бюджет LLM).
    try:
        stats["ugc_audit"] = run_ugc_pending_audit(settings, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 — аудит не должен ломать санитар
        stats["errors"] += 1
        logger.warning("autoheal-fast: аудит pending UGC не выполнен: %s", exc)
    if not candidates:
        stats["finished_at"] = datetime.now(timezone.utc).isoformat()
        if not dry_run:
            llm_budget.log_cycle_summary(
                settings, budget_before, llm_budget.snapshot(settings), label="autoheal-fast"
            )
        return stats

    ids = [int(row["id"]) for row in candidates]
    resolver = TreeResolver(**repository.tree_reference_data())
    heads = repository.material_chunk_heads(ids)
    ai = None
    matcher = None
    processed: list[int] = []
    for row in candidates:
        material_id = int(row["id"])
        try:
            text = heads.get(material_id, "")
            match = resolver.resolve(_row_text(row, text))
            updates = match.updates_for(row)
            # Бесплатные правила не справились → DeepSeek только для «грязных»
            # материалов (чистые/retry>=3/уверенный subject без жалобы не трогаем).
            if (
                not updates
                and not dry_run
                and should_call_llm_for_material(
                    row, max_retries=repository.AUTOHEAL_MAX_RETRIES
                )
            ):
                if ai is None:
                    from .ai.classifier import SubjectMatcher
                    from .ai.client import DeepSeekJSON

                    ai = DeepSeekJSON(settings)
                    matcher = SubjectMatcher(repository.list_subjects())
                updates = _llm_repair_material(settings, ai, matcher, row, text)
                if not updates and getattr(ai, "last_call_transient", False):
                    # W5-01 (P2-29): транзиентный сбой LLM/стоп-кран не сжигает попытку
                    # и не помечает материал ложным `dirty`.
                    stats["transient_skipped"] += 1
                    continue
                if updates:
                    stats["llm_matched"] += 1
            if updates and not dry_run:
                applied = repository.update_material_tree(material_id, **updates)
                if any(applied.values()):
                    stats["matched"] += 1
            elif updates:
                stats["matched"] += 1
            # W5-01 (P2-29): добавляем в `processed` строго после успешной обработки.
            processed.append(material_id)
            stats["processed"] += 1
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            if _is_transient_error(exc):
                stats["transient_skipped"] += 1
            logger.warning("autoheal-fast: материал %s не обработан: %s", material_id, exc)

    if not dry_run and processed:
        stats["retries_incremented"] = repository.increment_heal_retry(processed)
        states = repository.materials_autoheal_state(processed)
        clean_ids = [
            int(item["id"])
            for item in states
            if is_clean_state(
                item, threshold=repository.AUTOHEAL_CONFIDENCE_THRESHOLD
            )
        ]
        dirty_ids = [int(item["id"]) for item in states if int(item["id"]) not in set(clean_ids)]
        repository.set_markup_quality(clean_ids, "clean")
        repository.set_markup_quality(dirty_ids, "dirty")
        stats["clean"] = len(clean_ids)
        stats["dirty"] = len(dirty_ids)

    open_reports = sum(1 for row in candidates if row.get("has_open_report"))
    if open_reports:
        try:
            stats["reports"] = run_reports(
                settings,
                limit=min(5, max(1, open_reports)),
                dry_run=dry_run,
                log_path=log_path,
            )
        except Exception as exc:  # noqa: BLE001 — жалобы не должны ломать санитар
            stats["errors"] += 1
            logger.warning("autoheal-fast: разбор жалоб не выполнен: %s", exc)

    if not dry_run and (stats["matched"] > 0 or bool(stats.get("reports"))):
        try:
            stats["applicability_missing"] = run_applicability_refresh_missing(
                settings, limit=50, dry_run=False
            )
        except Exception as exc:  # noqa: BLE001 — добор не должен ломать санитар
            stats["errors"] += 1
            logger.warning("autoheal-fast: добор material_applicability не выполнен: %s", exc)

    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        llm_budget.log_cycle_summary(
            settings, budget_before, llm_budget.snapshot(settings), label="autoheal-fast"
        )
    return stats


def run_autoheal_deep(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int = 0,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Глубокая ревизия: дубли, висячие файлы хранилища, дерево, жалобы."""
    stats: dict[str, Any] = {
        "dry_run": dry_run,
        "duplicates": {},
        "tree": {},
        "storage": {},
        "reports": {},
        "vision_audit": {},
        "ugc_audit": {},
        "processing_watchdog": {},
        "applicability_missing": {},
        "legacy_backup_gc": {},
        "errors": 0,
    }
    from .ai import budget as llm_budget

    budget_before = llm_budget.snapshot(settings)
    try:
        duplicates = repository.duplicate_material_pairs(
            max_distance=getattr(settings, "image_phash_distance", 6),
            limit=DEEP_DUPLICATES_LIMIT,
        )
        stats["duplicates"] = {
            "file_hash_groups": len(duplicates.get("by_file_hash") or []),
            "phash_pairs": len(duplicates.get("by_phash") or []),
            "file_hash_sample": (duplicates.get("by_file_hash") or [])[:10],
            "phash_sample": (duplicates.get("by_phash") or [])[:10],
        }
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: поиск дублей не выполнен: %s", exc)

    try:
        stats["tree"] = run_tree(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: дерево не обновлено: %s", exc)

    try:
        stats["storage"] = run_storage(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: хранилище не проверено: %s", exc)

    try:
        stats["reports"] = run_reports(
            settings, limit=20, dry_run=dry_run, log_path=log_path
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: жалобы не разобраны: %s", exc)

    try:
        watchdog = run_processing_watchdog(settings, dry_run=dry_run)
        stats["processing_watchdog"] = {
            key: watchdog.get(key)
            for key in ("stuck", "requeued", "failed", "errors", "minutes")
        }
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: watchdog processing не выполнен: %s", exc)

    try:
        stats["vision_audit"] = run_vision_audit(
            settings, limit=DEEP_VISION_AUDIT_LIMIT, dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: Vision-аудит не выполнен: %s", exc)

    try:
        stats["ugc_audit"] = run_ugc_pending_audit(settings, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: аудит pending UGC не выполнен: %s", exc)

    try:
        stats["applicability_missing"] = run_applicability_refresh_missing(
            settings, limit=(int(limit) if limit else 200), dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: добор material_applicability не выполнен: %s", exc)

    try:
        gc_limit = min(int(limit), 2000) if limit else None
        stats["legacy_backup_gc"] = run_legacy_backup_gc(
            settings, limit=gc_limit, dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: очистка legacy_storage_key не выполнена: %s", exc)

    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        llm_budget.log_cycle_summary(
            settings, budget_before, llm_budget.snapshot(settings), label="autoheal-deep"
        )
    return stats


def run_recheck_all(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int = 0,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Пакет I: полный повторный прогон ревизии базы (подготовка soak-теста).

    * **Детерминированно по ВСЕЙ базе** (без маркеров «уже проверено»):
      заголовки (`run_title_recheck`), дерево предметов/институтов/преподавателей
      (`maintenance.run_tree`), поиск дублей (`duplicate_material_pairs`),
      гигиена MinIO (`maintenance.run_storage`);
    * **LLM/Vision — строго в остатке дневной квоты**: `run_autoheal_fast`
      (watchdog `processing`, Vision-аудит, UGC-аудит, DeepSeek для «грязных»)
      — каждый вызов проверяется `ai/budget.reserve_call` (Redis `llm_budget:*`).
    """
    from .ai import budget as llm_budget

    stats: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "limit": int(limit),
        "titles": {},
        "tree": {},
        "duplicates": {},
        "storage": {},
        "autoheal_fast": {},
        "errors": 0,
    }
    budget_before = llm_budget.snapshot(settings)
    try:
        stats["titles"] = run_title_recheck(settings, dry_run=dry_run, limit=limit)
    except Exception as exc:  # noqa: BLE001 — ревизия не должна ломать санитар
        stats["errors"] += 1
        logger.warning("recheck-all: проверка заголовков не выполнена: %s", exc)
    try:
        stats["tree"] = run_tree(limit=int(limit), dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: дерево не обновлено: %s", exc)
    try:
        duplicates = repository.duplicate_material_pairs(
            max_distance=getattr(settings, "image_phash_distance", 6),
            limit=DEEP_DUPLICATES_LIMIT,
        )
        stats["duplicates"] = {
            "file_hash_groups": len(duplicates.get("by_file_hash") or []),
            "phash_pairs": len(duplicates.get("by_phash") or []),
            "file_hash_sample": (duplicates.get("by_file_hash") or [])[:10],
            "phash_sample": (duplicates.get("by_phash") or [])[:10],
        }
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: поиск дублей не выполнен: %s", exc)
    try:
        stats["storage"] = run_storage(limit=0, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: хранилище не проверено: %s", exc)
    try:
        stats["autoheal_fast"] = run_autoheal_fast(
            settings,
            limit=int(limit) if limit else FAST_DEFAULT_LIMIT,
            dry_run=dry_run,
            log_path=log_path,
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: автохил fast не выполнен: %s", exc)
    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        llm_budget.log_cycle_summary(
            settings, budget_before, llm_budget.snapshot(settings), label="recheck-all"
        )
    return stats


__all__ = [
    "DEEP_VISION_AUDIT_LIMIT",
    "FAST_DEFAULT_LIMIT",
    "FAST_VISION_AUDIT_LIMIT",
    "LEGACY_BACKUP_GC_TIMEOUT",
    "PROCESSING_WATCHDOG_LIMIT",
    "UGC_AUDIT_LIMIT",
    "is_clean_state",
    "run_autoheal_deep",
    "run_autoheal_fast",
    "run_legacy_backup_gc",
    "run_processing_watchdog",
    "run_recheck_all",
    "run_title_recheck",
    "run_ugc_pending_audit",
    "run_vision_audit",
    "should_call_llm_for_material",
]

