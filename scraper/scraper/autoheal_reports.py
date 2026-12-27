"""Vision-аудит, аудит pending UGC и watchdog зависших `processing` (сплит F.3)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx

from . import repository
from .logging_setup import get_logger
from .settings import Settings

logger = get_logger("autoheal")

FAST_VISION_AUDIT_LIMIT = 15
DEEP_VISION_AUDIT_LIMIT = 60
VISION_AUDIT_TIMEOUT = 30.0
LEGACY_BACKUP_GC_TIMEOUT = 60.0
PROCESSING_WATCHDOG_LIMIT = 50
UGC_AUDIT_LIMIT = 10


def _a():
    return sys.modules[__package__ + ".autoheal"]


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
    client_cls = _a().httpx.Client
    if client_cls is _a()._DEFAULT_HTTPX_CLIENT:
        response = _a()._shared_http_client().post(
            url,
            headers={"X-Ingest-Token": str(settings.ingest_token or "")},
            timeout=VISION_AUDIT_TIMEOUT,
        )
    else:
        with client_cls(timeout=VISION_AUDIT_TIMEOUT) as client:
            response = client.post(
                url, headers={"X-Ingest-Token": str(settings.ingest_token or "")}
            )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")


def run_vision_audit(
    settings: Settings,
    *,
    limit: int = FAST_VISION_AUDIT_LIMIT,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Фаза 21: дочистка старых фото/сканов и добор `pending` через Vision."""
    from .ai import budget as llm_budget

    mod = _a()
    repo = mod.repository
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
        candidates = repo.vision_audit_candidates(effective_limit)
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
            mod._post_reprocess(settings, material_id)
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
    """Пакет F1: дообработка UGC-материалов (web/bot), застрявших в `pending`."""
    from .ai import budget as llm_budget

    mod = _a()
    repo = mod.repository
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
        rows = repo.ugc_pending_audit_candidates(effective)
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
            mod._post_reprocess(settings, material_id)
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
    """Фаза 23 (P1-1): зависшие `processing` → переобработка или `failed`."""
    mod = _a()
    repo = mod.repository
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
            else repo.fail_exhausted_stuck_processing(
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
        rows = repo.stuck_processing_materials(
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
            mod._post_reprocess(settings, material_id)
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
        try:
            repo.increment_heal_retry([material_id])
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


__all__ = [
    "DEEP_VISION_AUDIT_LIMIT",
    "FAST_VISION_AUDIT_LIMIT",
    "LEGACY_BACKUP_GC_TIMEOUT",
    "PROCESSING_WATCHDOG_LIMIT",
    "UGC_AUDIT_LIMIT",
    "VISION_AUDIT_TIMEOUT",
    "_backend_base_url",
    "_is_transient_error",
    "_post_reprocess",
    "run_processing_watchdog",
    "run_ugc_pending_audit",
    "run_vision_audit",
]
