"""Авто-раскладка материалов по дереву навигации (Фаза 14, сплит F.2)."""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .classify_index import (
    SubjectIndex,
    compact_group_code,
    iter_group_tokens,
    normalize_key,
)
from .logging_setup import get_logger

logger = get_logger("maintenance")

_PERSON_INITIALS_RE = re.compile(
    r"(?<![\wА-Яа-яЁё\-])([А-ЯЁ][а-яё\-]{1,20})\s+([А-ЯЁ])\.\s*(?:([А-ЯЁ])\.?)?"
)
_PERSON_FULL_RE = re.compile(
    r"(?<![\wА-Яа-яЁё\-])([А-ЯЁ][а-яё\-]{1,20})\s+[А-ЯЁ][а-яё\-]{1,20}"
    r"\s+[А-ЯЁ][а-яё\-]{1,20}"
)


def _m():
    return sys.modules[__package__ + ".maintenance"]


@dataclass(frozen=True)
class GroupRef:
    """Группа расписания: `М8О-211БВ-25` → id + институт."""

    id: int
    code: str
    institute_id: int | None


@dataclass
class TreeMatch:
    """Результат авто-раскладки одного материала."""

    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None
    group: GroupRef | None = None
    reasons: list[str] = field(default_factory=list)

    def updates_for(self, current: dict[str, Any]) -> dict[str, int]:
        """Только те поля, которые сейчас пусты и найдены уверенно."""
        updates: dict[str, int] = {}
        if self.institute_id and current.get("institute_id") is None:
            updates["institute_id"] = int(self.institute_id)
        if self.subject_id and current.get("subject_id") is None:
            updates["subject_id"] = int(self.subject_id)
        if self.teacher_id and current.get("teacher_id") is None:
            updates["teacher_id"] = int(self.teacher_id)
        return updates


class TreeResolver:
    """Сопоставление текста материала с расписанием, предметами и преподавателями."""

    def __init__(
        self,
        *,
        institutes: list[dict[str, Any]] | None = None,
        groups: list[dict[str, Any]] | None = None,
        links: list[dict[str, Any]] | None = None,
        subjects: list[dict[str, Any]] | None = None,
        teachers: list[dict[str, Any]] | None = None,
    ) -> None:
        self._number_by_institute: dict[int, int] = {
            int(row["id"]): int(row["number"])
            for row in institutes or []
            if row.get("id") and row.get("number")
        }
        self._institute_by_number = {
            number: institute for institute, number in self._number_by_institute.items()
        }

        self._groups_exact: dict[str, GroupRef] = {}
        self._groups_prefix: dict[str, GroupRef] = {}
        for row in groups or []:
            code = str(row.get("code") or "")
            key = compact_group_code(code)
            if not key:
                continue
            ref = GroupRef(
                id=int(row["id"]),
                code=code,
                institute_id=int(row["institute_id"]) if row.get("institute_id") else None,
            )
            self._groups_exact.setdefault(key, ref)
            self._groups_prefix.setdefault(key[:6], ref)

        self.group_subjects: dict[int, set[int]] = {}
        self.group_teachers: dict[int, set[int]] = {}
        self.teacher_subjects: dict[int, set[int]] = {}
        self.teacher_groups: dict[int, set[int]] = {}
        for row in links or []:
            group_id = int(row["group_id"])
            subject_id = row.get("subject_id")
            teacher_id = row.get("teacher_id")
            if subject_id:
                self.group_subjects.setdefault(group_id, set()).add(int(subject_id))
                if teacher_id:
                    self.teacher_subjects.setdefault(int(teacher_id), set()).add(
                        int(subject_id)
                    )
            if teacher_id:
                self.group_teachers.setdefault(group_id, set()).add(int(teacher_id))
                self.teacher_groups.setdefault(int(teacher_id), set()).add(group_id)

        self.subject_institute: dict[int, int] = {}
        for row in subjects or []:
            if row.get("institute_id"):
                self.subject_institute[int(row["id"])] = int(row["institute_id"])
        self.subject_index = SubjectIndex(list(subjects or []))

        self._teachers_by_surname: dict[str, list[dict[str, Any]]] = {}
        for row in teachers or []:
            if row.get("id") is None:
                continue
            teacher_id = int(row["id"])
            surname = normalize_key(row.get("surname") or "")
            if len(surname) < 3:
                surname = normalize_key(str(row.get("full_name") or "").split(" ")[0])
            if len(surname) < 3:
                continue
            number = row.get("institute_number")
            self._teachers_by_surname.setdefault(surname, []).append(
                {
                    "id": teacher_id,
                    "initials": self.initials_of(
                        row.get("normalized_name"), row.get("full_name"), surname
                    ),
                    "institute_number": int(number) if number else None,
                    "subjects": self.teacher_subjects.get(teacher_id, set()),
                    "groups": self.teacher_groups.get(teacher_id, set()),
                }
            )

    @staticmethod
    def initials_of(
        normalized_name: str | None, full_name: str | None, surname: str
    ) -> str:
        """Инициалы преподавателя: `акбаров сс` → `сс`, ФИО → `сс`."""
        tokens = [
            token for token in normalize_key(normalized_name or "").split(" ") if token
        ]
        if tokens and tokens[0] == surname:
            tokens = tokens[1:]
        if not tokens:
            parts = [part for part in str(full_name or "").split(" ") if part]
            if len(parts) >= 2 and normalize_key(parts[0]) == surname:
                return "".join(normalize_key(part)[:1] for part in parts[1:])[:3]
            return ""
        if len(tokens) == 1 and re.fullmatch(r"[а-яё]{1,3}", tokens[0]):
            return tokens[0]
        return "".join(token[:1] for token in tokens)[:3]

    def match_group(self, text: str) -> GroupRef | None:
        """Группа по точному шифру (`М8О-211БВ-25` / `M8O-211BV-25`)."""
        for token in iter_group_tokens(text):
            key = compact_group_code(token)
            if not key:
                continue
            found = self._groups_exact.get(key)
            if found:
                return found
        return None

    def group_number(self, text: str) -> int | None:
        """Номер института по шифру группы (точный код → префикс)."""
        ref = self.match_group(text)
        if ref and ref.institute_id:
            return self._number_by_institute.get(ref.institute_id)
        for token in iter_group_tokens(text):
            key = compact_group_code(token)
            if not key:
                continue
            found = self._groups_prefix.get(key[:6])
            if found and found.institute_id:
                return self._number_by_institute.get(found.institute_id)
        return None

    def person_tokens(self, text: str) -> list[tuple[str, str]]:
        """Пары «фамилия, инициалы» из текста (ФИО и `Фамилия И.О.`)."""
        found: list[tuple[str, str]] = []
        for match in _PERSON_INITIALS_RE.finditer(text):
            surname = normalize_key(match.group(1))
            initials = normalize_key((match.group(2) or "") + (match.group(3) or ""))
            if len(surname) >= 3:
                found.append((surname, initials))
        for match in _PERSON_FULL_RE.finditer(text):
            parts = match.group(0).split()
            if len(parts) < 3:
                continue
            surname = normalize_key(parts[0])
            initials = normalize_key(parts[1][:1] + parts[2][:1])
            if len(surname) >= 3:
                found.append((surname, initials))
        unique: list[tuple[str, str]] = []
        for item in found:
            if item not in unique:
                unique.append(item)
        return unique

    def match_teacher(
        self,
        text: str,
        *,
        group: GroupRef | None = None,
        subject_id: int | None = None,
        institute_number: int | None = None,
    ) -> int | None:
        """Преподаватель по «Фамилия И.О.» с подтверждением связкой расписания."""
        for surname, initials in self.person_tokens(text):
            base = list(self._teachers_by_surname.get(surname) or [])
            if not base:
                continue
            if initials:
                by_initials = [
                    item for item in base if item["initials"].startswith(initials)
                ]
                if not by_initials:
                    continue
                base = by_initials
            confirmed: list[dict[str, Any]] = []
            if group is not None and subject_id is not None:
                confirmed = [
                    item
                    for item in base
                    if group.id in item["groups"] and subject_id in item["subjects"]
                ]
            if not confirmed and group is not None:
                confirmed = [item for item in base if group.id in item["groups"]]
            if not confirmed and subject_id is not None:
                confirmed = [item for item in base if subject_id in item["subjects"]]
            candidates = confirmed or base
            if len(candidates) != 1:
                continue
            candidate = candidates[0]
            if subject_id and candidate["subjects"] and subject_id not in candidate["subjects"]:
                continue
            if group is not None and candidate["groups"] and group.id not in candidate["groups"]:
                continue
            if not confirmed and len(base) != 1:
                continue
            if (
                not confirmed
                and institute_number
                and candidate["institute_number"]
                and int(candidate["institute_number"]) != int(institute_number)
            ):
                continue
            return int(candidate["id"])
        return None

    def resolve(self, *texts: str | None) -> TreeMatch:
        """Уверенная привязка материала по тексту (название, описание, чанки)."""
        text = "\n".join(str(item) for item in texts if item)
        match = TreeMatch()
        group = self.match_group(text)
        match.group = group
        group_subjects = self.group_subjects.get(group.id, set()) if group else set()

        number: int | None = None
        if group and group.institute_id:
            number = self._number_by_institute.get(group.institute_id)
            if number:
                match.reasons.append("group")
        if number is None:
            number = self.group_number(text)
            if number:
                match.reasons.append("group-prefix")
        if number and number in self._institute_by_number:
            match.institute_id = self._institute_by_number[number]

        subject_id: int | None = None
        found_subject, _name, mode = self.subject_index.match(text)
        if found_subject and mode == "exact":
            if group and group_subjects and found_subject not in group_subjects:
                match.reasons.append("subject-conflict")
            else:
                subject_id = found_subject
                match.subject_id = subject_id
                match.reasons.append("subject")
                if match.institute_id is None:
                    match.institute_id = self.subject_institute.get(subject_id)
                    if match.institute_id:
                        match.reasons.append("subject-institute")
        elif mode == "ambiguous":
            match.reasons.append("subject-ambiguous")

        teacher_id = self.match_teacher(
            text, group=group, subject_id=subject_id, institute_number=number
        )
        if teacher_id:
            match.teacher_id = teacher_id
            match.reasons.append("teacher")
        return match


def _row_text(row: dict[str, Any], head: str = "") -> str:
    """Текст материала для сопоставления: метаданные + первые чанки OCR."""
    return "\n".join(
        str(part)
        for part in (
            row.get("title"),
            row.get("description"),
            row.get("discipline"),
            row.get("teacher"),
            head,
        )
        if part
    )


def _refresh_updated_applicability(
    material_ids: list[int], settings: Any | None = None
) -> dict[str, Any]:
    """Пересчитывает `material_applicability` для обновлённых в `run_tree` материалов (`SCR-009`)."""
    if not material_ids:
        return {"skipped": True, "count": 0}
    from .autoheal_deep import run_applicability_refresh_missing
    from .settings import get_settings

    cfg = settings or get_settings()
    if not str(getattr(cfg, "ingest_url", "") or "").strip():
        return {"skipped": True, "reason": "no_backend_url"}
    total_refreshed = 0
    batches = 0
    for start in range(0, len(material_ids), 200):
        chunk = material_ids[start : start + 200]
        res = run_applicability_refresh_missing(
            cfg, limit=len(chunk), material_ids=chunk, dry_run=False
        )
        batches += 1
        total_refreshed += int(res.get("refreshed") or res.get("updated") or len(chunk))
    return {"batches": batches, "requested": len(material_ids), "refreshed": total_refreshed}


def run_tree(
    *,
    limit: int = 0,
    dry_run: bool = False,
    log_path: str | Path | None = None,
    resolver: TreeResolver | None = None,
    settings: Any | None = None,
) -> dict[str, Any]:
    """Модуль `tree`: заполняет пустые поля дерева по расписанию и справочникам."""
    mod = _m()
    repo = mod.repository
    planned_total = repo.count_materials_missing_tree()
    rows = repo.materials_missing_tree(limit)
    total = planned_total if not limit else min(planned_total, len(rows))
    if resolver is None:
        resolver = TreeResolver(**repo.tree_reference_data())
    progress = mod.ProgressReporter("tree", total, log_path)
    stats: dict[str, Any] = {
        "materials": len(rows),
        "matched": 0,
        "institute_id": 0,
        "subject_id": 0,
        "teacher_id": 0,
        "skipped": 0,
        "errors": 0,
        "dry_run": dry_run,
        "updated_ids": [],
    }
    heads = repo.material_chunk_heads([int(row["id"]) for row in rows]) if rows else {}
    updated_material_ids: list[int] = []
    for row in rows:
        material_id = int(row["id"])
        try:
            match = resolver.resolve(_row_text(row, heads.get(material_id, "")))
            updates = match.updates_for(row)
            if not updates:
                stats["skipped"] += 1
            elif dry_run:
                stats["matched"] += 1
                for key in ("institute_id", "subject_id", "teacher_id"):
                    if key in updates:
                        stats[key] += 1
            else:
                applied = repo.update_material_tree(material_id, **updates)
                stats["institute_id"] += int(applied["institute"])
                stats["subject_id"] += int(applied["subject"])
                stats["teacher_id"] += int(applied["teacher"])
                if any(applied.values()):
                    stats["matched"] += 1
                    updated_material_ids.append(material_id)
                else:
                    stats["skipped"] += 1
        except Exception as exc:  # noqa: BLE001 — один материал не ломает проход
            stats["errors"] += 1
            logger.warning("tree: материал %s не обработан: %s", material_id, exc)
        progress.advance(
            1,
            extra=(
                f"привязано: {stats['matched']}, inst={stats['institute_id']} "
                f"subj={stats['subject_id']} teacher={stats['teacher_id']}, "
                f"пропущено={stats['skipped']}"
            ),
        )
    if not dry_run and updated_material_ids:
        stats["updated_ids"] = updated_material_ids
        try:
            stats["applicability_refresh"] = _refresh_updated_applicability(
                updated_material_ids, settings=settings
            )
        except Exception as exc:  # noqa: BLE001 — не ломаем весь прогон tree
            stats["errors"] += 1
            logger.warning("tree: обновление material_applicability не удалось: %s", exc)
    progress.finish(
        extra=(
            f"материалов={stats['materials']}, привязано={stats['matched']}, "
            f"inst={stats['institute_id']} subj={stats['subject_id']} "
            f"teacher={stats['teacher_id']}, ошибок={stats['errors']}"
        )
    )
    return stats


__all__ = ["GroupRef", "TreeMatch", "TreeResolver", "_row_text", "run_tree"]
