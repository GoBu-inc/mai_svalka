"""Сервис автосклейки вариантов заданий/чертежей и папок кода в единую карточку (M3 / §3.4)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from mai_common.variant_grouping import detect_assignment_series

from ..repositories import variant_folder_repo as repo
from ..worker_moderation import _is_locked_quarantine
from .ai_cache import bump_ai_cache_epoch_sync
from .applicability_service import refresh_material_applicability_sync
from ..worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)


def _is_transient_db_err(exc: BaseException) -> bool:
    from ..worker_helpers import _is_transient_worker_error

    return _is_transient_worker_error(exc)


def merge_or_assign_variant_folder_sync(
    engine: Any,
    src_material_id: int,
    *,
    file_id: int | None = None,
    series_key_hint: str | None = None,
    variant_label_hint: str | None = None,
    series_base_hint: str | None = None,
    refresh_fn=refresh_material_applicability_sync,
    bump_cache_fn=bump_ai_cache_epoch_sync,
) -> int:
    """Определяет серию/вариант после LLM-синтеза и атомарно сливает `:src -> :target`.

    Возвращает итоговый `material_id` (`target_id` при слиянии или `src_material_id` иначе).
    """
    src_id = int(src_material_id)
    has_file_phashes = repo.has_file_phashes_table_sync(engine)
    with engine.begin() as conn:
        state = repo.fetch_material_state_sync(conn, src_id)
        if state is None:
            return src_id
        src_mod = str(state.get("moderation_status") or "").strip().lower()
        if src_mod == "rejected":
            return src_id
        if _is_locked_quarantine(
            {"moderation_status": src_mod, "moderation_note": state.get("moderation_note")}
        ):
            return src_id
        if "chunk_count" in state and int(state.get("chunk_count") or 0) <= 0:
            return src_id
        first_san = str(state.get("first_sanitization_status") or "").strip().lower()
        if first_san in ("pending", "failed", "manual_review"):
            return src_id

        eff_file_id = file_id if file_id is not None else state.get("first_file_id")
        grouped = detect_assignment_series(
            title=state.get("title"),
            raw_title=state.get("raw_title"),
            description=state.get("description"),
            filename=state.get("first_filename"),
            subject_id=state.get("subject_id"),
            discipline=state.get("discipline"),
            material_type=state.get("type"),
            series_base=series_base_hint,
            existing_series_key=series_key_hint or state.get("series_key"),
            existing_variant_label=variant_label_hint or state.get("first_variant_label"),
            code_language=state.get("first_code_language"),
        )
        series_key = grouped.series_key
        variant_label = grouped.variant_label
        sort_order = int(grouped.sort_order or 0)

        if not series_key:
            if variant_label or sort_order:
                repo.assign_series_on_material_sync(
                    conn,
                    material_id=src_id,
                    file_id=eff_file_id,
                    series_key=None,
                    variant_label=variant_label,
                    sort_order=sort_order,
                )
            return src_id

        if src_mod != "approved" or repo.has_src_merge_blocker_sync(
            conn, src_id=src_id, file_id=eff_file_id
        ):
            repo.assign_series_on_material_sync(
                conn,
                material_id=src_id,
                file_id=eff_file_id,
                series_key=series_key,
                variant_label=variant_label,
                sort_order=sort_order,
            )
            return src_id

        # 1) Блокировка серии
        repo.acquire_series_lock_sync(conn, series_key)

        # 2) Поиск целевой карточки-папки (только ready + approved + совместимые subject/semester)
        target = repo.find_merge_target_sync(
            conn,
            series_key=series_key,
            src_id=src_id,
            src_subject_id=state.get("subject_id"),
            src_semester=state.get("semester"),
            src_origin_institute_id=state.get("origin_institute_id"),
            has_work_stem=bool(
                grouped.series_base or series_base_hint or grouped.reason == "explicit_series_key"
            ),
        )
        if target is None:
            repo.assign_series_on_material_sync(
                conn,
                material_id=src_id,
                file_id=eff_file_id,
                series_key=series_key,
                variant_label=variant_label,
                sort_order=sort_order,
            )
            return src_id

        target_id, target_mod = target
        # 3) Жёсткий запрет слияния != approved
        if target_mod != "approved" or target_mod != src_mod:
            repo.assign_series_on_material_sync(
                conn,
                material_id=src_id,
                file_id=eff_file_id,
                series_key=series_key,
                variant_label=variant_label,
                sort_order=sort_order,
            )
            return src_id

        # 4) Канонический порядок блокировок min(id) -> max(id)
        repo.acquire_material_pair_locks_sync(conn, target_id, src_id)

        merged, staged_raw = repo.execute_merge_in_tx_sync(
            conn,
            target_id=target_id,
            src_id=src_id,
            file_id=eff_file_id,
            series_key=series_key,
            variant_label=variant_label,
            sort_order=sort_order,
            series_base=grouped.series_base or series_base_hint,
            has_file_phashes=has_file_phashes,
        )
        if not merged:
            return src_id

        try:
            refresh_fn(conn, target_id, recompute_centroid=True)
        except Exception as exc:  # noqa: BLE001 — не глотаем транзиентные ошибки БД
            if _is_transient_db_err(exc):
                raise
            logger.warning(
                "variant_folder: не удалось обновить applicability для target=%s: %s",
                target_id,
                exc,
            )

    if staged_raw:
        drain_outbox_sync_best_effort(limit=max(20, len(staged_raw)), engine=engine)
    bump_cache_fn()
    logger.info(
        "variant_folder: материал %s слит в карточку-папку %s (series=%s, variant=%s)",
        src_id,
        target_id,
        series_key,
        variant_label,
    )
    return int(target_id)


def process_variant_folder_after_index(
    material_id: int,
    *,
    file_id: int | None = None,
    series_base_hint: str | None = None,
    variant_label_hint: str | None = None,
    engine: Any = None,
) -> int:
    """Обёртка для `worker_pipeline.py` и `moderation.py`: пробрасывает транзиентные ошибки БД."""
    if engine is None:
        from ..worker_helpers import _db_engine

        engine = _db_engine()
    try:
        return merge_or_assign_variant_folder_sync(
            engine,
            int(material_id),
            file_id=file_id,
            series_base_hint=series_base_hint,
            variant_label_hint=variant_label_hint,
        )
    except Exception as exc:  # noqa: BLE001 — mock-движки не падают, но транзиентные DB-ошибки летят вверх
        if _is_transient_db_err(exc):
            raise
        logger.warning(
            "variant_folder: пропуск слияния для material=%s (%s: %s)",
            material_id,
            type(exc).__name__,
            exc,
        )
        return int(material_id)


async def process_variant_folder_after_index_async(
    material_id: int,
    *,
    file_id: int | None = None,
) -> int:
    """Async-обёртка для вызова после коммита в роутере модерации."""
    try:
        return await asyncio.to_thread(
            process_variant_folder_after_index,
            int(material_id),
            file_id=file_id,
        )
    except Exception as exc:  # noqa: BLE001 — ошибка склейки не должна откатывать уже закоммиченный approve
        logger.warning(
            "variant_folder: не удалось выполнить post-approve merge для material=%s: %s",
            material_id,
            exc,
        )
        return int(material_id)


__all__ = [
    "merge_or_assign_variant_folder_sync",
    "process_variant_folder_after_index",
    "process_variant_folder_after_index_async",
]
