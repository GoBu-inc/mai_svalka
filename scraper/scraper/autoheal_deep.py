"""Глубокая ревизия (`autoheal-deep`, `recheck-all`) и обслуживающие вызовы backend (сплит F.3)."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .logging_setup import get_logger
from .settings import Settings

logger = get_logger("autoheal")

DEEP_DUPLICATES_LIMIT = 100


def _a():
    return sys.modules[__package__ + ".autoheal"]


def run_applicability_refresh_missing(
    settings: Settings,
    *,
    limit: int = 200,
    material_ids: list[int] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Трек A.2 / SCR-009: добор centroid/material_applicability через internal API (0 LLM)."""
    if dry_run:
        return {"dry_run": True, "skipped": True}
    mod = _a()
    base = mod._backend_base_url(settings)
    if not base:
        return {"dry_run": False, "skipped": True, "reason": "no_backend_url"}
    url = f"{base}/internal/applicability/refresh-missing"
    form_data: dict[str, str] = {
        "dry_run": "0",
        "limit": str(max(1, int(limit or 200))),
    }
    clean_ids = [int(mid) for mid in (material_ids or []) if int(mid) > 0]
    if clean_ids:
        form_data["material_ids"] = ",".join(str(mid) for mid in clean_ids)
    client_cls = mod.httpx.Client
    if client_cls is mod._DEFAULT_HTTPX_CLIENT:
        response = mod._shared_http_client().post(
            url,
            data=form_data,
            headers={"X-Ingest-Token": str(settings.ingest_token or "")},
            timeout=60.0,
        )
    else:
        with client_cls(timeout=60.0) as client:
            response = client.post(
                url,
                data=form_data,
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
    """Трек B.2: 14-дневный GC просроченных `legacy_storage_key` через internal API (0 LLM).

    Контракт: без раннего выхода до HTTP-вызова — backend сам безопасно блокирует
    очистку при `LEGACY_BACKUP_GC_ENABLED=false`.
    """
    if dry_run:
        return {"dry_run": True, "skipped": True}
    mod = _a()
    base = mod._backend_base_url(settings)
    if not base:
        return {"dry_run": False, "skipped": True, "reason": "no_backend_url"}
    url = f"{base}/internal/maintenance/cleanup-legacy-backups"
    body: dict[str, Any] = {"dry_run": False}
    if limit is not None:
        body["limit"] = max(1, min(int(limit), 2000))
    if min_age_days is not None:
        body["min_age_days"] = max(1, min(int(min_age_days), 365))
    with mod.httpx.Client(timeout=mod.LEGACY_BACKUP_GC_TIMEOUT) as client:
        response = client.post(
            url,
            json=body,
            headers={"X-Ingest-Token": str(settings.ingest_token or "")},
        )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
    payload = response.json()
    return payload if isinstance(payload, dict) else {"raw": payload}


def run_autoheal_deep(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit: int = 0,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Глубокая ревизия: дубли, висячие файлы хранилища, дерево, жалобы."""
    mod = _a()
    repo = mod.repository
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
        duplicates = repo.duplicate_material_pairs(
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
        stats["tree"] = mod.run_tree(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: дерево не обновлено: %s", exc)

    try:
        stats["storage"] = mod.run_storage(limit=limit, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: хранилище не проверено: %s", exc)

    try:
        stats["reports"] = mod.run_reports(
            settings, limit=20, dry_run=dry_run, log_path=log_path
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: жалобы не разобраны: %s", exc)

    try:
        watchdog = mod.run_processing_watchdog(settings, dry_run=dry_run)
        stats["processing_watchdog"] = {
            key: watchdog.get(key)
            for key in ("stuck", "requeued", "failed", "errors", "minutes")
        }
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: watchdog processing не выполнен: %s", exc)

    try:
        stats["vision_audit"] = mod.run_vision_audit(
            settings, limit=mod.DEEP_VISION_AUDIT_LIMIT, dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: Vision-аудит не выполнен: %s", exc)

    try:
        stats["ugc_audit"] = mod.run_ugc_pending_audit(settings, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: аудит pending UGC не выполнен: %s", exc)

    try:
        stats["applicability_missing"] = mod.run_applicability_refresh_missing(
            settings, limit=(int(limit) if limit else 200), dry_run=dry_run
        )
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-deep: добор material_applicability не выполнен: %s", exc)

    try:
        gc_limit = min(int(limit), 2000) if limit else None
        stats["legacy_backup_gc"] = mod.run_legacy_backup_gc(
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
    """Пакет I: полный повторный прогон ревизии базы (подготовка soak-теста)."""
    from .ai import budget as llm_budget

    mod = _a()
    repo = mod.repository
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
        stats["titles"] = mod.run_title_recheck(settings, dry_run=dry_run, limit=limit)
    except Exception as exc:  # noqa: BLE001 — ревизия не должна ломать санитар
        stats["errors"] += 1
        logger.warning("recheck-all: проверка заголовков не выполнена: %s", exc)
    try:
        stats["tree"] = mod.run_tree(limit=int(limit), dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: дерево не обновлено: %s", exc)
    try:
        duplicates = repo.duplicate_material_pairs(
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
        stats["storage"] = mod.run_storage(limit=0, dry_run=dry_run, log_path=log_path)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("recheck-all: хранилище не проверено: %s", exc)
    try:
        stats["autoheal_fast"] = mod.run_autoheal_fast(
            settings,
            limit=int(limit) if limit else mod.FAST_DEFAULT_LIMIT,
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
    "DEEP_DUPLICATES_LIMIT",
    "run_applicability_refresh_missing",
    "run_autoheal_deep",
    "run_legacy_backup_gc",
    "run_recheck_all",
]
