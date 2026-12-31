"""Быстрый инкрементальный санитар (`autoheal-fast`) и проверка заголовков (сплит F.3)."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .logging_setup import get_logger
from .settings import Settings

logger = get_logger("autoheal")

FAST_DEFAULT_LIMIT = 25
TITLE_RECHECK_ENQUEUE_CAP = 25


def _a():
    return sys.modules[__package__ + ".autoheal"]


def is_clean_state(row: dict[str, Any], *, threshold: float = 0.7) -> bool:
    """Материал размечен чисто: предмет есть, не failed, нет жалоб и низкой уверенности."""
    if str(row.get("status") or "") == "failed" or row.get("subject_id") is None:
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
    row: dict[str, Any], *, threshold: float = 0.7, max_retries: int = 3
) -> bool:
    """Жёсткая политика: DeepSeek только для реально проблемных материалов."""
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
            return float(confidence) < float(threshold)
        except (TypeError, ValueError):
            return True
    return True


def _llm_repair_material(
    settings: Settings, ai: Any, matcher: Any, row: dict[str, Any], text: str
) -> dict[str, int]:
    """DeepSeek-добор предмета для «грязного» материала (вход ≤ LLM_MAX_INPUT_CHARS)."""
    from .ai.classifier import classify_material

    material_id = int(row.get("id") or 0)
    title = str(row.get("title") or "").strip()
    discipline = str(row.get("discipline") or "").strip()
    max_chars = int(getattr(settings, "llm_max_input_chars", 3000) or 3000)
    classification = classify_material(
        ai, settings, matcher,
        url="", page_title=title, anchor_text=discipline or title,
        filename=f"{title or 'material'}-{material_id}.pdf",
        mime="application/pdf", size_bytes=0,
        page_markdown=text[:max_chars], topic_title="",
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


def run_title_recheck(
    settings: Settings, *, dry_run: bool = False, limit: int = 0
) -> dict[str, Any]:
    """Пакет I / M3: ревизия заголовков и постановка `needs_rename` в LLM-переименование."""
    from .ai import budget as llm_budget
    from .material_naming import is_generic_title, is_noise_title
    from .title_quality import (
        clean_broken_title,
        is_garbage_or_broken_title,
        is_garbage_title,
    )

    mod = _a()
    repo = mod.repository
    stats: dict[str, Any] = {
        "limit": int(limit), "scanned": 0, "renamed": 0, "needs_rename": 0,
        "queued": 0, "garbage": 0, "errors": 0, "dry_run": bool(dry_run), "samples": [],
    }
    try:
        rows = repo.materials_title_recheck(int(limit))
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("title-recheck: выборка материалов не удалась: %s", exc)
        return stats
    raw_title_ids: set[int] = set()
    if rows and "title_source" not in rows[0]:
        mod_name = str(getattr(getattr(repo, "materials_title_recheck", None), "__module__", "") or "")
        if mod_name.endswith("maintenance_repo"):
            try:
                from sqlalchemy import text
                from .db import session

                with session() as db:
                    raw_rows = db.execute(
                        text(
                            "SELECT id FROM materials "
                            "WHERE status = 'ready' "
                            "  AND moderation_status IN ('approved', 'pending') "
                            "  AND title_source = 'raw'"
                        )
                    ).all()
                    raw_title_ids = {int(r[0]) for r in raw_rows if r and r[0]}
            except Exception:  # noqa: BLE001
                raw_title_ids = set()

    needs_rename_ids: list[int] = []
    for row in rows:
        material_id = int(row.get("id") or 0)
        title = str(row.get("title") or "")
        title_source = str(row.get("title_source") or "").strip().lower()
        is_raw_stuck = title_source == "raw" or material_id in raw_title_ids
        stats["scanned"] += 1
        try:
            is_bad = (
                is_garbage_or_broken_title(title)
                or is_generic_title(title)
                or is_noise_title(title)
            )
            if not is_bad and not is_raw_stuck:
                continue
            if is_bad:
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
                    and not is_generic_title(cleaned)
                    and not is_noise_title(cleaned)
                    and len(cleaned) >= 8
                ):
                    if not dry_run:
                        repo.update_material_title(material_id, cleaned)
                    stats["renamed"] += 1
                    if len(stats["samples"]) < 10:
                        stats["samples"].append(f"#{material_id} rename: {title[:60]!r} -> {cleaned[:60]!r}")
                    continue
            stats["needs_rename"] += 1
            if material_id > 0:
                needs_rename_ids.append(material_id)
            if len(stats["samples"]) < 10:
                tag = "raw-title" if is_raw_stuck and not is_bad else "needs-rename"
                stats["samples"].append(f"#{material_id} {tag}: {title[:80]!r}")
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning("title-recheck: материал %s не обработан: %s", material_id, exc)

    if not dry_run and needs_rename_ids:
        snap = llm_budget.snapshot(settings)
        used = int(snap.get("text_calls") or 0)
        text_limit = int(getattr(settings, "llm_max_calls_per_day", 0) or 0)
        remaining = max(0, text_limit - used) if text_limit > 0 else TITLE_RECHECK_ENQUEUE_CAP
        cap = min(TITLE_RECHECK_ENQUEUE_CAP, remaining)
        enqueue_batch = needs_rename_ids[:cap]
        if enqueue_batch:
            set_quality_fn = getattr(repo, "set_markup_quality", None)
            if callable(set_quality_fn):
                try:
                    set_quality_fn(enqueue_batch, "dirty")
                except Exception as exc:  # noqa: BLE001
                    logger.debug("title-recheck: не удалось пометить dirty: %s", exc)
            for mid in enqueue_batch:
                try:
                    mod._post_reprocess(settings, mid)
                    stats["queued"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("title-recheck: материал %s не поставлен в reprocess: %s", mid, exc)

    logger.info(
        "title-recheck: проверено=%s переименовано=%s нужен-рейнейм=%s поставлено=%s мусор=%s ошибок=%s",
        stats["scanned"], stats["renamed"], stats["needs_rename"], stats["queued"], stats["garbage"], stats["errors"],
    )
    return stats


def _row_has_files(repo: Any, row: dict[str, Any], material_id: int) -> bool:
    if "has_files" in row:
        return bool(row.get("has_files"))
    fn = getattr(repo, "material_has_files", None)
    return bool(fn(material_id)) if callable(fn) else False


def _low_confidence(row: dict[str, Any], threshold: float) -> bool:
    conf = row.get("ai_confidence")
    if conf is None:
        return False
    try:
        return float(conf) < float(threshold)
    except (TypeError, ValueError):
        return False


def _apply_tree_updates(
    repo: Any, material_id: int, updates: dict[str, int],
    *, force_subject_id: int | None, ai_confidence: float | None,
) -> dict[str, bool]:
    force_fn = getattr(repo, "update_material_tree_force_subject", None)
    if force_subject_id and callable(force_fn):
        return force_fn(
            material_id, subject_id=int(force_subject_id),
            institute_id=updates.get("institute_id"), teacher_id=updates.get("teacher_id"),
            ai_confidence=ai_confidence,
        )
    applied = repo.update_material_tree(material_id, **updates)
    if ai_confidence is not None:
        conf_fn = getattr(repo, "update_queue_ai_confidence", None)
        if callable(conf_fn):
            conf_fn(material_id, float(ai_confidence))
    return applied


def _run_preflight_audits(mod: Any, settings: Settings, stats: dict[str, Any], *, dry_run: bool) -> None:
    try:
        watchdog = mod.run_processing_watchdog(settings, dry_run=dry_run)
        stats["processing_watchdog"] = {
            k: watchdog.get(k) for k in ("stuck", "requeued", "failed", "errors", "minutes")
        }
        stats["stuck_processing"] = int(watchdog.get("requeued") or 0) + int(watchdog.get("failed") or 0)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-fast: watchdog processing не выполнен: %s", exc)
    try:
        stats["vision_audit"] = mod.run_vision_audit(settings, limit=mod.FAST_VISION_AUDIT_LIMIT, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-fast: Vision-аудит не выполнен: %s", exc)
    try:
        stats["ugc_audit"] = mod.run_ugc_pending_audit(settings, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        stats["errors"] += 1
        logger.warning("autoheal-fast: аудит pending UGC не выполнен: %s", exc)


def run_autoheal_fast(
    settings: Settings, *, limit: int = FAST_DEFAULT_LIMIT,
    dry_run: bool = False, log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Быстрый инкрементальный санитар: только грязные/новые записи (`SCR-003`)."""
    mod = _a()
    repo = mod.repository
    threshold = float(repo.AUTOHEAL_CONFIDENCE_THRESHOLD)
    max_retries = int(repo.AUTOHEAL_MAX_RETRIES)
    candidates = repo.autoheal_candidates(
        limit=limit, max_retries=max_retries, confidence_threshold=threshold
    )
    stats: dict[str, Any] = {
        "candidates": len(candidates), "processed": 0, "transient_skipped": 0,
        "matched": 0, "llm_matched": 0, "reprocessed": 0, "synced_clean": 0,
        "clean": 0, "dirty": 0, "retries_incremented": 0, "reports": {},
        "vision_audit": {}, "ugc_audit": {}, "processing_watchdog": {},
        "stuck_processing": 0, "errors": 0, "dry_run": dry_run,
    }
    from .ai import budget as llm_budget

    budget_before = llm_budget.snapshot(settings)
    _run_preflight_audits(mod, settings, stats, dry_run=dry_run)
    if not candidates:
        stats["finished_at"] = datetime.now(timezone.utc).isoformat()
        if not dry_run:
            llm_budget.log_cycle_summary(settings, budget_before, llm_budget.snapshot(settings), label="autoheal-fast")
        return stats

    ids = [int(row["id"]) for row in candidates]
    resolver = mod.TreeResolver(**repo.tree_reference_data())
    heads = repo.material_chunk_heads(ids)
    ai = matcher = None
    retry_ids: list[int] = []
    clean_sync_ids: list[int] = []

    for row in candidates:
        material_id = int(row["id"])
        try:
            if str(row.get("status") or "") == "failed" and _row_has_files(repo, row, material_id):
                if not dry_run:
                    mod._post_reprocess(settings, material_id)
                    stats["reprocessed"] += 1
                retry_ids.append(material_id)
                stats["processed"] += 1
                continue

            if is_clean_state(row, threshold=threshold):
                clean_sync_ids.append(material_id)
                stats["processed"] += 1
                continue

            text = heads.get(material_id, "")
            match = resolver.resolve(mod._row_text(row, text))
            updates = match.updates_for(row)
            low_conf = _low_confidence(row, threshold)
            force_subject_id: int | None = None
            if match.subject_id and (row.get("subject_id") is None or low_conf):
                force_subject_id = int(match.subject_id)
                updates.setdefault("subject_id", force_subject_id)

            llm_called = False
            need_subject = row.get("subject_id") is None and "subject_id" not in updates
            if (
                (need_subject or (low_conf and force_subject_id is None))
                and not dry_run
                and should_call_llm_for_material(row, threshold=threshold, max_retries=max_retries)
            ):
                if ai is None:
                    from .ai.classifier import SubjectMatcher
                    from .ai.client import DeepSeekJSON

                    ai = DeepSeekJSON(settings)
                    matcher = SubjectMatcher(repo.list_subjects())
                llm_called = True
                llm_updates = mod._llm_repair_material(settings, ai, matcher, row, text)
                if not llm_updates and getattr(ai, "last_call_transient", False):
                    stats["transient_skipped"] += 1
                    continue
                if llm_updates.get("subject_id"):
                    force_subject_id = int(llm_updates["subject_id"])
                    updates["subject_id"] = force_subject_id
                    stats["llm_matched"] += 1

            new_conf = 0.85 if (force_subject_id and low_conf) else None
            if (updates or force_subject_id) and not dry_run:
                applied = _apply_tree_updates(
                    repo, material_id, updates,
                    force_subject_id=force_subject_id, ai_confidence=new_conf,
                )
                if any(applied.values()):
                    stats["matched"] += 1
            elif updates or force_subject_id:
                stats["matched"] += 1

            stats["processed"] += 1
            if not (row.get("subject_id") is None and "subject_id" not in updates and not llm_called):
                retry_ids.append(material_id)
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            if mod._is_transient_error(exc):
                stats["transient_skipped"] += 1
            logger.warning("autoheal-fast: материал %s не обработан: %s", material_id, exc)

    if not dry_run and clean_sync_ids:
        sync_fn = getattr(repo, "heal_sync_clean_states", None)
        sync_fn(clean_sync_ids) if callable(sync_fn) else repo.set_markup_quality(clean_sync_ids, "clean")
        stats["synced_clean"] = len(clean_sync_ids)
        stats["clean"] += len(clean_sync_ids)

    if not dry_run and retry_ids:
        stats["retries_incremented"] = repo.increment_heal_retry(retry_ids)
        states = repo.materials_autoheal_state(retry_ids)
        clean_ids = [int(item["id"]) for item in states if is_clean_state(item, threshold=threshold)]
        dirty_ids = [int(item["id"]) for item in states if int(item["id"]) not in set(clean_ids)]
        repo.set_markup_quality(clean_ids, "clean")
        repo.set_markup_quality(dirty_ids, "dirty")
        stats["clean"] += len(clean_ids)
        stats["dirty"] += len(dirty_ids)

    open_reports = sum(1 for row in candidates if row.get("has_open_report"))
    if open_reports:
        try:
            stats["reports"] = mod.run_reports(
                settings, limit=min(5, max(1, open_reports)), dry_run=dry_run, log_path=log_path
            )
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning("autoheal-fast: разбор жалоб не выполнен: %s", exc)

    if not dry_run and (stats["matched"] > 0 or bool(stats.get("reports"))):
        try:
            stats["applicability_missing"] = mod.run_applicability_refresh_missing(settings, limit=50, dry_run=False)
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning("autoheal-fast: добор material_applicability не выполнен: %s", exc)

    stats["finished_at"] = datetime.now(timezone.utc).isoformat()
    if not dry_run:
        llm_budget.log_cycle_summary(settings, budget_before, llm_budget.snapshot(settings), label="autoheal-fast")
    return stats


__all__ = [
    "FAST_DEFAULT_LIMIT", "_llm_repair_material", "is_clean_state",
    "run_autoheal_fast", "run_title_recheck", "should_call_llm_for_material",
]
