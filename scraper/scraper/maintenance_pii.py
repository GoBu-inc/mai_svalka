"""Ретро-санитайзер ПДн/контактов и `anonymous-source` (Фаза 14, сплит F.2)."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from . import pii_sanitizer, privacy
from .classify_index import TeacherIndex
from .logging_setup import get_logger

logger = get_logger("maintenance")

_ACADEMIC_EN_WORDS = frozenset(
    {
        "lecture",
        "lectures",
        "lection",
        "lections",
        "algoritm",
        "algoritms",
        "algorithm",
        "algorithms",
        "integral",
        "integrals",
        "lesson",
        "lessons",
        "chapter",
        "chapters",
        "lab",
        "labs",
        "part",
        "parts",
        "task",
        "tasks",
        "variant",
        "variants",
        "exam",
        "exams",
        "ticket",
        "tickets",
        "seminar",
        "seminars",
        "practice",
        "theory",
        "method",
        "methods",
        "theorem",
        "theorems",
        "matrix",
        "vector",
        "graph",
        "graphs",
        "tree",
        "sort",
        "search",
        "notes",
        "summary",
        "homework",
        "coursework",
        "report",
        "test",
        "tests",
        "diff",
        "equations",
        "calculus",
        "linear",
        "algebra",
        "physics",
        "math",
    }
)
_KNOWN_STUDENT_PII_RE = re.compile(
    r"(?:esmedlyaev|esmedlyev|esmsedlyev|lyabina|sorokin)", re.IGNORECASE
)
_LATIN_WORD_RE = re.compile(r"[a-z]{3,}")
_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)


def _is_protected_academic_en_title(title: str) -> bool:
    """Защита англ. академических заголовков вида `'02 thomas algoritm'` (`SCR-009`)."""
    raw = str(title or "").strip()
    if not raw or "@" in raw or _KNOWN_STUDENT_PII_RE.search(raw):
        return False
    if _CYRILLIC_RE.search(raw):
        return False
    words = {w.lower() for w in _LATIN_WORD_RE.findall(raw)}
    return bool(words & _ACADEMIC_EN_WORDS)


def _build_teacher_index(repo: Any) -> TeacherIndex | None:
    fn = getattr(repo, "teachers_surname_index", None)
    if not callable(fn):
        return None
    try:
        rows = fn()
        return TeacherIndex(rows) if rows else None
    except Exception:  # noqa: BLE001
        return None


def _m():
    return sys.modules[__package__ + ".maintenance"]


def run_anonymous_pii(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Идемпотентная зачистка ПДн `anonymous-source` (Фаза 23, P1-5)."""
    mod = _m()
    repo = mod.repository
    teacher_index = _build_teacher_index(repo)
    stats: dict[str, Any] = {
        "scanned": 0,
        "titles_fixed": 0,
        "teachers_cleared": 0,
        "errors": 0,
        "dry_run": dry_run,
    }
    for row in repo.anonymous_materials(limit):
        stats["scanned"] += 1
        material_id = int(row["id"])
        old_title = str(row.get("title") or "")
        if old_title and _is_protected_academic_en_title(old_title):
            new_title = old_title
        else:
            new_title = privacy.sanitize_title(old_title) if old_title else old_title
        old_teacher = str(row.get("teacher") or "")
        teacher_unverified = row.get("teacher_id") is None and bool(old_teacher)
        if teacher_unverified and teacher_index is not None:
            resolved_id, _ = teacher_index.resolve(old_teacher, None)
            if resolved_id is not None:
                teacher_unverified = False
        new_teacher = "" if teacher_unverified else old_teacher
        title_changed = bool(new_title) and new_title != old_title
        teacher_changed = new_teacher != old_teacher
        if not (title_changed or teacher_changed):
            continue
        if dry_run:
            if title_changed:
                stats["titles_fixed"] += 1
            if teacher_changed:
                stats["teachers_cleared"] += 1
            mod.append_log(
                log_path,
                f"pii-anonymous (dry-run) #{material_id}: title {old_title!r} → {new_title!r}; "
                f"teacher {old_teacher!r} → {new_teacher!r}",
            )
            continue
        try:
            if repo.update_material_public_fields(
                material_id,
                title=new_title if title_changed else None,
                description=None,
                teacher=new_teacher if teacher_changed else None,
            ):
                if title_changed:
                    stats["titles_fixed"] += 1
                if teacher_changed:
                    stats["teachers_cleared"] += 1
        except Exception as exc:  # noqa: BLE001 — одна запись не ломает проход
            stats["errors"] += 1
            logger.warning("pii-anonymous: материал %s не очищен: %s", material_id, exc)
    logger.info(
        "pii-anonymous: просканировано=%s, заголовков исправлено=%s, teacher очищено=%s, ошибок=%s%s",
        stats["scanned"],
        stats["titles_fixed"],
        stats["teachers_cleared"],
        stats["errors"],
        " (dry-run)" if dry_run else "",
    )
    return stats


def run_pii(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """Модуль `pii`: ретро-маскировка контактов в публичных полях и чанках."""
    mod = _m()
    repo = mod.repository
    materials_total = repo.count_materials_with_contacts()
    chunks_total = repo.count_chunks_with_contacts()
    progress = mod.ProgressReporter("pii", materials_total + chunks_total, log_path)
    stats: dict[str, Any] = {
        "materials_scanned": 0,
        "materials_masked": 0,
        "chunks_scanned": 0,
        "chunks_masked": 0,
        "errors": 0,
        "dry_run": dry_run,
    }

    for row in repo.materials_with_contacts(limit):
        stats["materials_scanned"] += 1
        raw_title = row.get("title")
        raw_description = row.get("description")
        title = pii_sanitizer.mask_contacts(raw_title)
        description = (
            None if raw_description is None else pii_sanitizer.mask_contacts(raw_description)
        )
        desc_changed = description is not None and description != raw_description
        if title != (raw_title or "") or desc_changed:
            if dry_run:
                stats["materials_masked"] += 1
            else:
                try:
                    if repo.update_material_public_fields(
                        int(row["id"]), title=title, description=description
                    ):
                        stats["materials_masked"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("pii: материал %s не очищен: %s", row["id"], exc)
        progress.advance(
            1,
            extra=(
                f"материалов: {stats['materials_masked']}/{materials_total}, "
                f"чанков: {stats['chunks_masked']}/{chunks_total}"
            ),
        )

    for chunk in repo.chunks_with_contacts(limit):
        stats["chunks_scanned"] += 1
        original = str(chunk.get("content") or "")
        cleaned = pii_sanitizer.mask_contacts(original)
        if cleaned != original:
            if dry_run:
                stats["chunks_masked"] += 1
            else:
                try:
                    if repo.update_chunk_content(int(chunk["id"]), cleaned):
                        stats["chunks_masked"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("pii: чанк %s не очищен: %s", chunk["id"], exc)
        progress.advance(
            1,
            extra=(
                f"материалов: {stats['materials_masked']}/{materials_total}, "
                f"чанков: {stats['chunks_masked']}/{chunks_total}"
            ),
        )

    try:
        anonymous = mod.run_anonymous_pii(
            limit=limit, dry_run=dry_run, log_path=log_path
        )
        stats["anonymous"] = anonymous
        stats["errors"] += int(anonymous.get("errors") or 0)
    except Exception as exc:  # noqa: BLE001 — модуль pii не должен падать целиком
        stats["errors"] += 1
        logger.warning("pii: зачистка anonymous-source не выполнена: %s", exc)

    progress.finish(
        extra=(
            f"материалов очищено={stats['materials_masked']}/{materials_total}, "
            f"чанков очищено={stats['chunks_masked']}/{chunks_total}, "
            f"ошибок={stats['errors']}"
        )
    )
    return stats


__all__ = ["run_anonymous_pii", "run_pii"]
