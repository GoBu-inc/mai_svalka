"""Возобновляемый CLI-бэкфилл Трека B.1 для исторических `legacy` PDF.

Примеры запуска в контейнере `worker-bulk` (`1024m`, `2 CPU`):
    python -m app.seeds.backfill_b1_legacy_pdfs --dry-run --stage all
    python -m app.seeds.backfill_b1_legacy_pdfs --apply --stage canary
    python -m app.seeds.backfill_b1_legacy_pdfs --apply --stage all
    python -m app.seeds.backfill_b1_legacy_pdfs --rollback --ids 10,20

Жёсткие инварианты:
* 0 вызовов DeepSeek и `ml-service`, 0 переиндексации чанков;
* официальные PDF -> `skipped_official` + `preview/{fid}/p1..3.webp` (`storage_key` не меняется);
* студенческие PDF -> `BinarySanitizer` -> `clean/...` + `preview/{fid}/p1..3.webp` + `legacy_storage_key`;
* при единичной ошибке / `residual_pii` / `manual_review` / `duplicate_clean_hash` файл остаётся
  в `legacy` без пропажи с сайта и без генерации превью поверх неочищенного файла.
"""
from __future__ import annotations

import argparse
import atexit
from concurrent.futures import CancelledError, ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
import json
import logging
import multiprocessing
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..services import legacy_pdf_backfill as svc

logger = logging.getLogger("backfill_b1_legacy_pdfs")

DEFAULT_CHECKPOINT = "/tmp/b1_legacy_pdf_ckpt.json"
DEFAULT_REPORT = "/tmp/b1_legacy_pdf_report.json"

_SUCCESS_STATUSES = frozenset(
    {
        "clean",
        "clean_preview_failed",
        "skipped_official",
        "skipped_official_unsupported",
        "skipped_official_preview_failed",
        "already_processed",
    }
)
_SKIPPED_OR_ERROR_STATUSES = frozenset(
    {
        "clean_preview_failed",
        "sanitizer_failed",
        "sanitizer_manual_review",
        "duplicate_clean_hash",
        "not_pdf_magic",
        "minio_missing",
        "error",
        "skipped_official_unsupported",
        "skipped_official_preview_failed",
    }
)


def parse_id_list(raw: str | None) -> list[int]:
    """Парсит строку ID через запятую (`1,2,3`) в упорядоченный список уникальных int."""
    if not raw:
        return []
    result: list[int] = []
    seen: set[int] = set()
    for part in str(raw).split(","):
        token = part.strip()
        if not token:
            continue
        val = int(token)
        if val <= 0:
            raise ValueError(f"ID должен быть положительным целым, получено: {token!r}")
        if val not in seen:
            result.append(val)
            seen.add(val)
    return result


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Атомарно записывает JSON на диск через временный файл `.tmp` + `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_checkpoint(path: Path) -> dict[str, Any]:
    """Загружает JSON-чекпоинт или возвращает пустую структуру."""
    if not path.is_file():
        return {"processed": {}, "updated_at": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("processed"), dict):
            return data
    except (OSError, ValueError):
        logger.warning("b1_cli: повреждённый чекпоинт %s — начинаю с чистого", path)
    return {"processed": {}, "updated_at": None}


def save_checkpoint(path: Path, checkpoint: dict[str, Any]) -> None:
    checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
    atomic_write_json(path, checkpoint)


def process_rss_mib() -> float | None:
    """Читает текущий VmRSS процесса в MiB из `/proc/self/status` (Linux)."""
    status_path = Path("/proc/self/status")
    if not status_path.is_file():
        return None
    try:
        for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return round(int(parts[1]) / 1024.0, 1)
    except (OSError, ValueError):
        pass
    return None


def filter_stage_candidates(
    candidates: Sequence[svc.LegacyPdfCandidate],
    *,
    stage: str,
    limit: int = 0,
) -> list[svc.LegacyPdfCandidate]:
    """Фильтрует кандидатов по стадии (`all|official|student|canary`) и `--limit`."""
    if stage == "official":
        selected = [c for c in candidates if c.category == "official"]
    elif stage == "student":
        selected = [c for c in candidates if c.category == "student"]
    elif stage == "canary":
        selected = svc.select_canary_candidates(candidates, max_official=10, max_student=10)
    else:
        # Сначала быстрые официальные, затем студенческие
        selected = sorted(
            candidates,
            key=lambda c: (0 if c.category == "official" else 1, c.file_id),
        )
    if limit and limit > 0:
        selected = selected[:limit]
    return selected


def summarize_inventory(candidates: Sequence[svc.LegacyPdfCandidate]) -> dict[str, Any]:
    """Сводка текущих `legacy` PDF в БД по категориям, статусам модерации и размерам."""
    by_cat: Counter[str] = Counter()
    by_mod: Counter[str] = Counter()
    by_cat_mod: Counter[str] = Counter()
    by_preview: Counter[str] = Counter()
    total_bytes = 0
    max_bytes = 0
    gt_10mb = 0
    for c in candidates:
        by_cat[c.category] += 1
        by_mod[c.moderation_status] += 1
        by_cat_mod[f"{c.category}:{c.moderation_status}"] += 1
        by_preview[c.preview_status] += 1
        total_bytes += c.size
        if c.size > max_bytes:
            max_bytes = c.size
        if c.size > svc.TEMPFILE_THRESHOLD_BYTES:
            gt_10mb += 1
    return {
        "total_legacy_pdfs": len(candidates),
        "by_category": dict(by_cat),
        "by_moderation_status": dict(by_mod),
        "by_category_moderation": dict(by_cat_mod),
        "by_preview_status": dict(by_preview),
        "total_bytes": total_bytes,
        "max_bytes": max_bytes,
        "gt_10mb_count": gt_10mb,
    }


def _resolve_rollback_file_ids(
    engine: Engine, *, file_ids: Sequence[int], material_ids: Sequence[int]
) -> list[int]:
    resolved = list(file_ids)
    seen = set(resolved)
    if material_ids:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id FROM material_files WHERE material_id = ANY(:mids) ORDER BY id ASC"),
                {"mids": [int(x) for x in material_ids]},
            ).scalars().all()
            for fid in rows:
                val = int(fid)
                if val not in seen:
                    resolved.append(val)
                    seen.add(val)
    return resolved


def run_rollback(
    engine: Engine,
    *,
    file_ids: Sequence[int],
    material_ids: Sequence[int],
    checkpoint_path: Path,
    report_path: Path,
) -> dict[str, Any]:
    """Выполняет откат выбранных ID обратно в `legacy` и чистит их из чекпоинта."""
    target_ids = _resolve_rollback_file_ids(engine, file_ids=file_ids, material_ids=material_ids)
    ckpt = load_checkpoint(checkpoint_path)
    processed_map: dict[str, Any] = ckpt.setdefault("processed", {})

    results: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    ckpt_changed = False
    for fid in target_ids:
        res = svc.rollback_legacy_pdf(fid, engine=engine)
        counts[res.status] += 1
        results.append(res.to_dict())
        if res.status == "rolled_back" and str(fid) in processed_map:
            del processed_map[str(fid)]
            ckpt_changed = True
    if ckpt_changed:
        save_checkpoint(checkpoint_path, ckpt)

    report = {
        "mode": "rollback",
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "requested_file_ids": target_ids,
        "counts": dict(counts),
        "results": results,
    }
    atomic_write_json(report_path, report)
    return report


def summarize_checkpoint(processed_map: dict[str, Any]) -> dict[str, Any]:
    """Кумулятивная сводка по всем записям в чекпоинте (сохраняется между этапами и dry-run)."""
    by_status: Counter[str] = Counter()
    by_cat_status: Counter[str] = Counter()
    previews_ready = 0
    redactions_total = 0
    for entry in processed_map.values():
        if not isinstance(entry, dict):
            continue
        st = str(entry.get("status") or "unknown")
        cat = str(entry.get("category") or "unknown")
        by_status[st] += 1
        by_cat_status[f"{cat}:{st}"] += 1
        if str(entry.get("preview_status") or "") == "ready":
            previews_ready += 1
        redactions_total += int(entry.get("redactions_count") or 0)
    return {
        "total": sum(by_status.values()),
        "by_status": dict(by_status),
        "by_category_status": dict(by_cat_status),
        "previews_ready": previews_ready,
        "redactions_total": redactions_total,
    }


def _should_preserve_apply_report(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(existing, dict) and existing.get("mode") == "apply"
    except (OSError, ValueError):
        return False


def _worker_init() -> None:
    os.environ["OMP_THREAD_LIMIT"] = "1"
    atexit.register(svc.dispose_sync_engine)


def _worker_process_one(candidate: svc.LegacyPdfCandidate) -> svc.BackfillItemResult:
    return svc.process_legacy_pdf(candidate)


def run_backfill(
    engine: Engine,
    *,
    apply: bool,
    stage: str,
    limit: int = 0,
    file_ids: Sequence[int] | None = None,
    material_ids: Sequence[int] | None = None,
    checkpoint_path: Path = Path(DEFAULT_CHECKPOINT),
    report_path: Path = Path(DEFAULT_REPORT),
    retry_errors: bool = False,
    workers: int = 1,
    preserve_apply_report: bool = False,
) -> dict[str, Any]:
    """Основной цикл бэкфилла (`--dry-run` или `--apply`) с чекпоинтом и JSON-отчётом."""
    started_at = datetime.now(timezone.utc).isoformat()
    t_start = time.monotonic()
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    eff_workers = max(1, min(4, int(workers or 1)))

    candidates = svc.load_legacy_pdf_candidates(
        engine, file_ids=file_ids or None, material_ids=material_ids or None
    )
    stage_pool = filter_stage_candidates(candidates, stage=stage, limit=0)
    checkpoint = load_checkpoint(checkpoint_path)
    processed_map: dict[str, Any] = checkpoint.setdefault("processed", {})

    counts: Counter[str] = Counter()
    counts_by_cat: dict[str, Counter[str]] = {"official": Counter(), "student": Counter()}
    skipped_ckpt_reasons: Counter[str] = Counter()
    skipped_and_failed: list[dict[str, Any]] = []
    processed_samples: list[dict[str, Any]] = []

    skipped_ckpt_count = 0
    todo: list[svc.LegacyPdfCandidate] = []
    for c in stage_pool:
        prev_entry = processed_map.get(str(c.file_id))
        if prev_entry is not None and not retry_errors:
            prev_status = str((prev_entry or {}).get("status") or "unknown")
            skipped_ckpt_count += 1
            skipped_ckpt_reasons[prev_status] += 1
            counts[f"skipped_ckpt:{prev_status}"] += 1
            if prev_status in _SKIPPED_OR_ERROR_STATUSES:
                skipped_and_failed.append(dict(prev_entry))
            continue
        todo.append(c)

    if limit and limit > 0:
        todo = todo[:limit]
    new_candidates_count = len(todo)
    processed_now = 0
    previews_ready = 0
    redactions_total = 0
    size_before_sum = 0
    size_after_sum = 0

    def _record(res: svc.BackfillItemResult) -> None:
        nonlocal processed_now, previews_ready, redactions_total, size_before_sum, size_after_sum
        processed_now += 1
        counts[res.status] += 1
        counts_by_cat[res.category][res.status] += 1
        redactions_total += res.redactions_count
        size_before_sum += res.size_before
        size_after_sum += res.size_after
        if res.preview_status == "ready":
            previews_ready += 1

        entry = {
            "file_id": res.file_id,
            "material_id": res.material_id,
            "category": res.category,
            "status": res.status,
            "sanitization_status": res.sanitization_status,
            "preview_status": res.preview_status,
            "preview_pages": res.preview_pages,
            "reason": res.reason,
            "residual_pii": res.residual_pii,
            "redactions_count": res.redactions_count,
            "pages_count": res.pages_count,
            "duplicate_of": res.duplicate_of,
            "duration_ms": res.duration_ms,
        }
        processed_map[str(res.file_id)] = entry
        save_checkpoint(checkpoint_path, checkpoint)

        if res.status in _SKIPPED_OR_ERROR_STATUSES:
            skipped_and_failed.append(entry)
        elif len(processed_samples) < 30:
            processed_samples.append(entry)

        if processed_now % 20 == 0:
            rss = process_rss_mib()
            elapsed = round(time.monotonic() - t_start, 1)
            print(
                f"  [b1:{stage}] done={processed_now}/{new_candidates_count} "
                f"elapsed={elapsed}s rss={rss}MiB counts={dict(counts)}",
                flush=True,
            )

    if not apply:
        for c in todo:
            counts[f"dry_run:{c.category}"] += 1
            counts_by_cat[c.category]["dry_run_candidate"] += 1
    elif eff_workers <= 1 or len(todo) <= 1:
        for c in todo:
            _record(svc.process_legacy_pdf(c, engine=engine))
    else:
        normal = [c for c in todo if c.size <= svc.TEMPFILE_THRESHOLD_BYTES]
        large = [c for c in todo if c.size > svc.TEMPFILE_THRESHOLD_BYTES]
        if normal:
            mp_ctx = multiprocessing.get_context("spawn")
            chunk_size = 40
            for offset in range(0, len(normal), chunk_size):
                batch = normal[offset : offset + chunk_size]
                completed_fids: set[int] = set()
                pool_broken = False
                try:
                    with ProcessPoolExecutor(
                        max_workers=eff_workers,
                        mp_context=mp_ctx,
                        initializer=_worker_init,
                    ) as pool:
                        futs = {pool.submit(_worker_process_one, c): c for c in batch}
                        for fut in as_completed(futs):
                            cand = futs[fut]
                            try:
                                res = fut.result()
                            except (BrokenProcessPool, CancelledError) as exc:
                                if not pool_broken:
                                    logger.warning(
                                        "b1_cli: дочерний процесс прерван (%s) — переключаю остаток батча в последовательный режим",
                                        exc,
                                    )
                                pool_broken = True
                                continue
                            except Exception as exc:  # noqa: BLE001
                                res = svc.BackfillItemResult(
                                    file_id=cand.file_id,
                                    material_id=cand.material_id,
                                    category=cand.category,
                                    status="error",
                                    sanitization_status="legacy",
                                    preview_status=cand.preview_status,
                                    preview_pages=cand.preview_pages,
                                    reason=f"worker_error:{type(exc).__name__}:{exc}"[:200],
                                    old_storage_key=cand.storage_key,
                                    new_storage_key=cand.storage_key,
                                    size_before=cand.size,
                                    size_after=cand.size,
                                )
                            completed_fids.add(cand.file_id)
                            _record(res)
                except BrokenProcessPool as exc:
                    logger.warning("b1_cli: BrokenProcessPool при закрытии пула (%s)", exc)
                    pool_broken = True
                if pool_broken:
                    for cand in batch:
                        if cand.file_id not in completed_fids:
                            _record(svc.process_legacy_pdf(cand, engine=engine))
        for c in large:
            _record(svc.process_legacy_pdf(c, engine=engine))

    # Полный срез ошибок из чекпоинта (для отчёта после многоэтапного прогона)
    all_ckpt_issues = [
        dict(v)
        for v in processed_map.values()
        if isinstance(v, dict) and str(v.get("status") or "") in _SKIPPED_OR_ERROR_STATUSES
    ]

    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "stage": stage,
        "workers": eff_workers,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "duration_s": round(time.monotonic() - t_start, 2),
        "rss_mib": process_rss_mib(),
        "checkpoint_path": str(checkpoint_path),
        "checkpoint_summary": summarize_checkpoint(processed_map),
        "inventory": summarize_inventory(candidates),
        "selected": len(stage_pool),
        "skipped_checkpoint": skipped_ckpt_count,
        "skipped_checkpoint_reasons": dict(skipped_ckpt_reasons),
        "new_unprocessed_candidates": new_candidates_count,
        "processed_now": processed_now,
        "previews_ready": previews_ready,
        "redactions_total": redactions_total,
        "size_before_bytes": size_before_sum,
        "size_after_bytes": size_after_sum,
        "counts": dict(counts),
        "counts_by_category": {k: dict(v) for k, v in counts_by_cat.items()},
        "processed_samples": processed_samples,
        "skipped_and_failed": skipped_and_failed,
        "checkpoint_issues_total": len(all_ckpt_issues),
        "checkpoint_issues": all_ckpt_issues,
    }
    if not apply and preserve_apply_report and _should_preserve_apply_report(report_path):
        report["report_preserved"] = True
    else:
        atomic_write_json(report_path, report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Трек B.1: мягкий бэкфилл legacy PDF")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="только аудит без изменений (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="применить бэкфилл")
    mode.add_argument("--rollback", action="store_true", help="откатить выбранные --ids обратно в legacy")
    parser.add_argument(
        "--stage",
        choices=["all", "official", "student", "canary"],
        default="all",
        help="выборка: all | official | student | canary (до 10 official + до 10 student)",
    )
    parser.add_argument("--limit", type=int, default=0, help="максимум новых файлов за прогон (0 = без лимита)")
    parser.add_argument("--workers", type=int, default=1, help="число изолированных процессов (1..4; файлы >10 МБ всегда последовательно)")
    parser.add_argument("--ids", default="", help="список material_files.id через запятую (напр. 1,2,3)")
    parser.add_argument("--material-ids", default="", help="опциональный список materials.id через запятую")
    parser.add_argument("--checkpoint", default=DEFAULT_CHECKPOINT, help="путь к JSON-чекпоинту")
    parser.add_argument("--report", default=DEFAULT_REPORT, help="путь к JSON-отчёту")
    parser.add_argument(
        "--retry-errors", action="store_true", help="повторно прогнать файлы из чекпоинта с ошибками"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    file_ids = parse_id_list(args.ids)
    material_ids = parse_id_list(args.material_ids)
    ckpt_path = Path(args.checkpoint)
    report_path = Path(args.report)
    engine = svc.get_sync_engine()

    if args.rollback:
        if not file_ids and not material_ids:
            print("ERROR: для --rollback укажите --ids (или --material-ids)", flush=True)
            return 2
        res = run_rollback(
            engine,
            file_ids=file_ids,
            material_ids=material_ids,
            checkpoint_path=ckpt_path,
            report_path=report_path,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
        ok = all(item.get("status") == "rolled_back" for item in res.get("results") or ())
        return 0 if ok else 1

    report = run_backfill(
        engine,
        apply=bool(args.apply),
        stage=str(args.stage),
        limit=int(args.limit or 0),
        file_ids=file_ids,
        material_ids=material_ids,
        checkpoint_path=ckpt_path,
        report_path=report_path,
        retry_errors=bool(args.retry_errors),
        workers=int(args.workers or 1),
        preserve_apply_report=(not bool(args.apply) and str(args.report) == DEFAULT_REPORT),
    )
    summary = {k: v for k, v in report.items() if k not in ("skipped_and_failed", "checkpoint_issues")}
    summary["skipped_and_failed_count"] = len(report["skipped_and_failed"])
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
