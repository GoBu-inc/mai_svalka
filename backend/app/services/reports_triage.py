"""Авто-триаж жалоб и баг-репортов без удержания БД-сессии на MinIO (Фаза F.1)."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage
from ..config import settings
from ..models import Material, UserReport
from . import censorship, privacy
from .reports_rollback import set_quarantined

QUARANTINE_REPORTER_THRESHOLD = 2

_DUPLICATE_ID_RE = re.compile(
    r"(?:/m/|#|id\s*[=:]\s*|№\s*|материал\w*\s*№?\s*|дубл\w*[^0-9]{0,20})(\d{1,9})",
    re.IGNORECASE,
)
_NOISE_MARKERS = (
    "реклама", "купить", "скидк", "промокод", "подслушано", "знакомств",
    "анекдот", "мем", "розыгрыш", "казино", "ставки", "новости",
)
_NOISE_TITLE_RE = re.compile(
    r"^(?:scan|img|image|dsc|photo|doc|document|file|untitled|без\s+названия"
    r"|учебн\w*\s+материал\w*|материал\w*)[\s_\-.№#]*\d*$",
    re.IGNORECASE,
)
_PHOTO_TAGS = frozenset({"photo-material", "scan-material"})
_PHOTO_TITLE_RE = re.compile(r"\[(?:фото|скан)", re.IGNORECASE)
_AUTO_PHOTO_DESCRIPTION_RE = re.compile(
    r"^(?:открытый\s+студенческий\s+архив\s+маи[\s.,:;-]*)?(?:фотоматериал|скан)\s+из\s+\d+\s+стр\.",
    re.IGNORECASE,
)


def looks_like_noise(title: str | None, description: str | None) -> bool:
    text_value = f"{title or ''} {description or ''}".strip().lower()
    if not text_value or any(m in text_value for m in _NOISE_MARKERS):
        return True
    return bool(_NOISE_TITLE_RE.match(str(title or "").strip()))


def auto_photo_without_text(material: Material) -> bool:
    tags = {str(tag).lower() for tag in (material.tags or [])}
    if not (tags & _PHOTO_TAGS or _PHOTO_TITLE_RE.search(str(material.title or ""))):
        return False
    description = str(material.description or "").strip()
    return True if not description else bool(_AUTO_PHOTO_DESCRIPTION_RE.match(description))


def bug_subsystem(page_url: str | None, description: str | None, category: str) -> str:
    if category == "search_bug":
        return "search"
    if category == "upload_bug":
        return "upload"
    url, txt = str(page_url or "").lower(), str(description or "").lower()
    if "/upload" in url or "загруз" in txt:
        return "upload"
    if "/library" in url or "/search" in url or "поиск" in txt or "фильтр" in txt:
        return "search"
    if "/tree" in url or "дерев" in txt:
        return "tree"
    if "/forum" in url:
        return "forum"
    if "/ai" in url:
        return "ai"
    if "/teachers" in url or "/m/" in url or "материал" in txt:
        return "materials"
    return "ui"


def _duplicate_target_from_text(description: str | None) -> int | None:
    match = _DUPLICATE_ID_RE.search(str(description or ""))
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


async def _chunk_count(db: AsyncSession, material_id: int) -> int:
    val = (await db.execute(text("SELECT count(*) FROM document_chunks WHERE material_id = :m"), {"m": material_id})).scalar_one()
    return int(val or 0)


async def _select_material_files(db: AsyncSession, material_id: int) -> list[dict[str, Any]]:
    res = await db.execute(
        text("SELECT id, storage_key, size FROM material_files WHERE material_id = :m ORDER BY id"),
        {"m": int(material_id)},
    )
    return [dict(row) for row in res.mappings().all()]


async def inspect_material_files_minio(rows: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """Проверяет объекты материала в MinIO (вне транзакции БД)."""
    if not rows:
        return 0, ["нет файлов в материале"]
    problems: list[str] = []
    for file_row in rows:
        file_id, key, expected = int(file_row["id"]), str(file_row["storage_key"] or ""), int(file_row["size"] or 0)
        if not key:
            problems.append(f"пустой storage_key (file_id={file_id})")
            continue
        try:
            stat = await asyncio.to_thread(storage.client().stat_object, settings.minio_bucket, key)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"нет объекта file_id={file_id} ({type(exc).__name__})")
            continue
        actual = int(getattr(stat, "size", 0) or 0)
        if actual <= 0:
            problems.append(f"объект пустой file_id={file_id}")
        elif expected and actual != expected:
            problems.append(f"размер {actual} != {expected} (file_id={file_id})")
    return len(rows), problems


async def prepare_broken_file_snapshot(db: AsyncSession, material_id: int) -> tuple[int, list[str]]:
    """Читает `material_files`, закрывает read-tx и проверяет MinIO вне транзакции."""
    rows = await _select_material_files(db, material_id)
    if db.in_transaction() and not (db.new or db.dirty or db.deleted):
        await db.rollback()
    return await inspect_material_files_minio(rows)


async def _update_material_tsv(db: AsyncSession, material: Material) -> None:
    from .tsvector import search_tsv_source

    await db.execute(
        text("UPDATE materials SET search_tsv = to_tsvector('russian', :tsv_text) WHERE id = :id"),
        {"id": material.id, "tsv_text": search_tsv_source(material.title, material.description, material.discipline)},
    )


async def _triage_pii(db: AsyncSession, report: UserReport, material: Material) -> None:
    from .ugc_audit import mask_pii

    changes: dict[str, Any] = {}
    masked_count = 0
    for field in ("title", "description"):
        old = str(getattr(material, field) or "")
        new, found = mask_pii(privacy.sanitize_student_pii(old))
        if new != old:
            setattr(material, field, new)
            changes[field] = True
            masked_count += max(1, len(found) if isinstance(found, (list, tuple, set, dict)) else int(bool(found)))
    if not changes:
        report.auto_action_log = {"action": "pii_not_found"}
        return
    await db.flush()
    await _update_material_tsv(db, material)
    report.status = "auto_fixed"
    report.resolution_note = "Контакты в материале замаскированы автоматически"
    report.auto_action_log = {
        "action": "pii_masked", "material_id": material.id,
        "fields_masked": list(changes.keys()), "masked_count": masked_count,
    }


async def _triage_broken_file(
    db: AsyncSession, report: UserReport, material: Material,
    *, broken_file_snapshot: tuple[int, list[str]] | None = None,
) -> None:
    snapshot = broken_file_snapshot or getattr(report, "_broken_file_snapshot", None)
    if snapshot is None:
        rows = await _select_material_files(db, int(material.id))
        file_count, problems = await inspect_material_files_minio(rows)
    else:
        file_count, problems = snapshot
    if problems:
        await set_quarantined(
            db, report, material, f"broken_file: {problems[0]}", "minio_check",
            {"files": file_count, "problems": problems[:10]},
        )
        return
    report.status = "dismissed"
    report.resolution_note = "Файл доступен в хранилище (проверено автоматически)"
    report.auto_action_log = {"action": "broken_file_ok", "material_id": material.id, "files": file_count}


async def _triage_abuse(db: AsyncSession, report: UserReport, material: Material) -> bool:
    from .ugc_audit import mask_pii

    fields = {"title": str(material.title or ""), "description": str(material.description or "")}
    for name, value in fields.items():
        verdict = censorship.check_text(value)
        if verdict.action == "reject" and verdict.hard_blocked:
            await set_quarantined(
                db, report, material, f"censorship: {','.join(verdict.categories) or 'hard_block'}",
                "abuse_check", {"field": name, "categories": list(verdict.categories)},
            )
            return True
    changes: dict[str, Any] = {}
    masked_count = 0
    for name, value in fields.items():
        masked = censorship.censor_mask(value)
        soft = censorship.check_text(value, mask_profanity=True)
        if soft.action == censorship.ACTION_MASK and censorship.PROFANITY_CATEGORY in soft.categories:
            masked = soft.cleaned_text
        masked, found = mask_pii(masked)
        if masked != value:
            setattr(material, name, masked)
            changes[name] = True
            masked_count += max(1, len(found) if isinstance(found, (list, tuple, set, dict)) else int(bool(found)))
    if not changes:
        return False
    await db.flush()
    await _update_material_tsv(db, material)
    report.status = "auto_fixed"
    report.resolution_note = "Мат/ПДн в материале замаскированы автоматически"
    report.auto_action_log = {
        "action": "abuse_masked", "material_id": material.id,
        "fields_masked": list(changes.keys()), "masked_count": masked_count,
    }
    return True


async def _triage_trash(db: AsyncSession, report: UserReport, material: Material) -> None:
    await db.flush()
    reporter_count = int((await db.execute(
        text(
            "SELECT count(DISTINCT reporter_key) FROM user_reports "
            "WHERE material_id = :m AND category IN ('trash', 'broken_file') AND status <> 'dismissed'"
        ),
        {"m": material.id},
    )).scalar_one() or 0)
    chunks = await _chunk_count(db, material.id)
    zero_chunk_noise = report.category == "trash" and chunks == 0 and (
        looks_like_noise(material.title, material.description) or auto_photo_without_text(material)
    )
    if reporter_count >= QUARANTINE_REPORTER_THRESHOLD or zero_chunk_noise:
        trigger = "reporter_threshold" if reporter_count >= QUARANTINE_REPORTER_THRESHOLD else "zero_chunks_noise"
        await set_quarantined(
            db, report, material, f"{report.category}: жалобы пользователей ({reporter_count})",
            trigger, {"reporter_count": reporter_count, "chunk_count": chunks},
        )
        return
    report.auto_action_log = {"action": "awaiting_more_reports", "reporter_count": reporter_count, "chunk_count": chunks}


async def _triage_duplicate(db: AsyncSession, report: UserReport, material: Material) -> None:
    target_id = _duplicate_target_from_text(report.description)
    duplicate_of, reason = None, ""
    if target_id and target_id != material.id:
        target = await db.get(Material, target_id)
        if target is not None and target.moderation_status == "approved":
            duplicate_of, reason = int(target.id), f"duplicate of #{target.id}"
    if duplicate_of is None:
        row = (await db.execute(
            text(
                "SELECT other.material_id FROM material_files mine "
                "JOIN material_files other ON other.file_hash = mine.file_hash AND other.material_id <> mine.material_id "
                "JOIN materials tm ON tm.id = other.material_id AND tm.moderation_status = 'approved' "
                "WHERE mine.material_id = :m AND mine.file_hash IS NOT NULL LIMIT 1"
            ),
            {"m": material.id},
        )).first()
        if row:
            duplicate_of, reason = int(row[0]), f"duplicate sha256 with #{int(row[0])}"
    if duplicate_of is None:
        row = (await db.execute(
            text(
                "SELECT p2.material_id FROM material_phashes p1 "
                "JOIN material_phashes p2 ON p2.phash = p1.phash AND p2.material_id <> p1.material_id "
                "JOIN materials tm ON tm.id = p2.material_id AND tm.moderation_status = 'approved' "
                "WHERE p1.material_id = :m LIMIT 1"
            ),
            {"m": material.id},
        )).first()
        if row:
            duplicate_of, reason = int(row[0]), f"duplicate dhash with #{int(row[0])}"
    if duplicate_of is not None and duplicate_of != material.id:
        await set_quarantined(db, report, material, reason, "duplicate", {"duplicate_of": duplicate_of})
        return
    report.auto_action_log = {"action": "duplicate_not_confirmed", "suggested_id": None}


class ReportsTriageService:
    """ООП-сервис автоматического триажа жалоб и баг-репортов."""

    @staticmethod
    async def triage_report(
        db: AsyncSession, report: UserReport, *, broken_file_snapshot: tuple[int, list[str]] | None = None,
    ) -> None:
        if report.kind == "bug_report":
            report.auto_action_log = {"action": "bug_tagged", "subsystem": bug_subsystem(report.page_url, report.description, report.category)}
            return
        if report.material_id is None:
            report.auto_action_log = {"action": "material_missing"}
            return
        material = await db.get(Material, report.material_id)
        if material is None:
            report.auto_action_log = {"action": "material_missing"}
            return
        if report.category == "broken_file":
            await _triage_broken_file(db, report, material, broken_file_snapshot=broken_file_snapshot)
        elif report.category == "pii":
            await _triage_pii(db, report, material)
            if report.status != "auto_fixed":
                await _triage_abuse(db, report, material)
        elif report.category == "trash":
            if not await _triage_abuse(db, report, material):
                await _triage_trash(db, report, material)
        elif report.category == "duplicate":
            await _triage_duplicate(db, report, material)
        elif report.category == "wrong_meta":
            report.auto_action_log = {"action": "queued_for_classifier", "hint": (report.description or "")[:200]}
        elif report.category == "other":
            if not await _triage_abuse(db, report, material):
                report.auto_action_log = {"action": "queued_for_moderator"}
        else:
            report.auto_action_log = {"action": "queued_for_moderator"}


async def triage_report(
    db: AsyncSession, report: UserReport, *, broken_file_snapshot: tuple[int, list[str]] | None = None,
) -> None:
    await ReportsTriageService.triage_report(db, report, broken_file_snapshot=broken_file_snapshot)


__all__ = [
    "QUARANTINE_REPORTER_THRESHOLD", "ReportsTriageService", "auto_photo_without_text",
    "bug_subsystem", "inspect_material_files_minio", "looks_like_noise",
    "prepare_broken_file_snapshot", "triage_report",
]
