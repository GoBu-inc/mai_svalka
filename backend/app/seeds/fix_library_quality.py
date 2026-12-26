"""Пакет F1: чистка библиотеки — мусорные/оборванные заголовки и сломанные теги.

Живые баги `/library` (скриншот со стенда):

* OCR-мусор `EdF 'rii2s*9'sa+egF ii` и оборванные заголовки
  (`... по математическому анализу за`, `... им. М.В`,
  `... по (на уровне формулировок)`) попадали в `approved`;
* алиас `материалы` у предмета «Материаловедение» (id 21) ловил форум-топик
  «Учебные материалы» и всем материалам темы ставил предмет «Материаловедение»
  + «Институт №9» (кафедра 903 → институт 9).

Скрипт детерминированный (без DeepSeek):

* откровенный OCR-мусор → `rejected` с удалением файлов/чанков/MinIO;
* оборванный заголовок → детерминированное переименование (подрезка хвоста),
  если не получается — пометка «нужен переименователь» (без порчи данных);
* «Материаловедение» на нерелевантных материалах → перепривязка предмета по
  заголовку/имени файла (через исправленный справочник без общих алиасов)
  либо очистка неверных полей предмета/института.

Dry-run по умолчанию:
    python -m app.seeds.fix_library_quality
Применить:
    python -m app.seeds.fix_library_quality --apply
"""
from __future__ import annotations

import argparse
import asyncio
import re
from typing import Any

from sqlalchemy import text

from app import storage
from app.db import SessionLocal
from app.services.outbox import collect_file_minio_keys
from app.services.title_quality import (
    clean_broken_title,
    is_garbage_or_broken_title,
    is_garbage_title,
)

#: Признаки настоящего материаловедения (иначе тег «Материаловедение» ошибочный).
MATERIALS_SCIENCE_RE = re.compile(
    r"материаловед|металловед|термообработ|сплав|стал[ьи]|чугун|полимер|композит|"
    r"кристалли|микроструктур|коррози|древесин|неметалл|литейн|диаграмм\w* состояния",
    re.IGNORECASE,
)
#: Общие слова-алиасы, которые не должны матчиться в предмет (как в classify_index).
_GENERIC_ALIASES = frozenset(
    {
        "материалы", "материал", "учебные материалы", "учебный материал",
        "прочее", "разное", "пособия", "пособие", "литература", "документы",
        "файлы", "задачи", "ответы", "билеты", "экзамен", "конспект",
        "конспекты", "лекции", "лабы", "тесты",
    }
)
_NON_WORD_RE = re.compile(r"[^0-9a-zа-яё]+")
_TRANSLIT = str.maketrans(
    {
        "a": "а", "b": "б", "c": "с", "d": "д", "e": "е", "f": "ф", "g": "г",
        "h": "н", "i": "и", "j": "й", "k": "к", "l": "л", "m": "м", "n": "н",
        "o": "о", "p": "р", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
        "v": "в", "w": "в", "x": "х", "y": "у", "z": "з",
    }
)


def _norm(value: Any) -> str:
    body = str(value or "").lower().replace("ё", "е").translate(_TRANSLIT)
    return re.sub(r"\s+", " ", _NON_WORD_RE.sub(" ", body)).strip()


def _stem_key(key: str) -> str:
    return " ".join(word[:-2] if len(word) >= 7 else word for word in key.split(" "))


class SubjectMatcher:
    """Мини-матчер предметов по справочнику `subjects` (без общих алиасов)."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._keys: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        for row in rows:
            for raw in [row.get("canonical_name"), *(row.get("aliases") or [])]:
                key = _norm(raw)
                if len(key.replace(" ", "")) < 4 or key in _GENERIC_ALIASES:
                    continue
                if key in seen:
                    continue
                seen.add(key)
                self._keys.append((key, row))
        self._keys.sort(key=lambda item: -len(item[0]))
        self._stems: list[tuple[str, dict[str, Any]]] = []
        stem_seen: set[str] = set()
        for key, row in self._keys:
            stem = _stem_key(key)
            if stem == key or stem in stem_seen:
                continue
            stem_seen.add(stem)
            self._stems.append((stem, row))
        self._stems.sort(key=lambda item: -len(item[0]))

    @staticmethod
    def _best(
        keys: list[tuple[str, dict[str, Any]]], haystack: str
    ) -> dict[str, Any] | None:
        best_len = 0
        best: dict[str, Any] | None = None
        words = set(haystack.split())
        for key, row in keys:
            if len(key) < 4:
                continue
            first = key.split(" ", 1)[0]
            # Быстрый предфильтр: первая словоформа ключа (или её основа) должна
            # быть в тексте — иначе regex по 1600+ ключам слишком медленный.
            head = first[:4] if len(first) >= 4 else first
            if head not in haystack and not any(word.startswith(head) for word in words):
                continue
            if f" {key} " in haystack or re.search(
                rf"(?<![0-9a-zа-я]){re.escape(key)}(?![0-9a-zа-я])", haystack
            ):
                if len(key) > best_len:
                    best_len = len(key)
                    best = row
        return best

    def match(self, *texts: str | None) -> dict[str, Any] | None:
        haystack = " " + " ".join(_norm(item) for item in texts if item) + " "
        if len(haystack.strip()) < 4:
            return None
        found = self._best(self._keys, haystack)
        if found is not None:
            return found
        stemmed = " " + _stem_key(haystack.strip()) + " "
        return self._best(self._stems, stemmed)


async def _delete_material_files(db: Any, material_id: int) -> int:
    """Удаляет объекты MinIO (включая raw/legacy/previews), `material_files`, чанки и dHash материала."""
    rows = (
        await db.execute(
            text(
                "SELECT id, storage_key, raw_storage_key, legacy_storage_key, preview_pages "
                "FROM material_files WHERE material_id = :m"
            ),
            {"m": material_id},
        )
    ).mappings().all()
    primary_keys, aux_keys = collect_file_minio_keys([dict(r) for r in rows])
    keys = primary_keys + aux_keys
    for key in keys:
        await asyncio.to_thread(storage.remove, key)
    await db.execute(
        text("DELETE FROM material_files WHERE material_id = :m"), {"m": material_id}
    )
    await db.execute(
        text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": material_id}
    )
    await db.execute(
        text("DELETE FROM material_phashes WHERE material_id = :m"), {"m": material_id}
    )
    await db.execute(
        text("DELETE FROM material_applicability WHERE material_id = :m"), {"m": material_id}
    )
    return len(keys)


async def _update_tsv(
    db: Any, material_id: int, title: str, description: str, discipline: str
) -> None:
    from app.services.tsvector import search_tsv_source

    await db.execute(
        text("UPDATE materials SET search_tsv = to_tsvector('russian', :tsv) WHERE id = :id"),
        {"id": material_id, "tsv": search_tsv_source(title, description, discipline)},
    )


_MATERIALS_SQL = """
SELECT m.id, m.title, m.description, m.discipline,
       left(coalesce(m.content_text, ''), 2000) AS content_text,
       q.original_filename AS original_filename
FROM materials m
LEFT JOIN LATERAL (
    SELECT (q2.payload_json->>'original_filename') AS original_filename
    FROM scraped_items_queue q2
    WHERE q2.material_id = m.id
    ORDER BY q2.id ASC
    LIMIT 1
) q ON TRUE
WHERE m.moderation_status = 'approved'
ORDER BY m.id ASC
"""

_SUBJECTS_SQL = """
SELECT s.id, s.canonical_name, s.aliases,
       d.institute_id, i.number AS institute_number
FROM subjects s
LEFT JOIN departments d ON d.id = s.department_id
LEFT JOIN institutes i ON i.id = d.institute_id
ORDER BY s.id ASC
"""


def _aliases(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, str) and raw.strip():
        import json

        try:
            data = json.loads(raw)
        except ValueError:
            return []
        return [str(item) for item in data] if isinstance(data, list) else []
    return []


async def _fix_one(
    db: Any, matcher: SubjectMatcher, row: Any, stats: dict[str, Any], *, apply: bool
) -> dict[str, int]:
    """Оборванный заголовок и/или сломанный тег «Материаловедение» у одного материала."""
    delta = {"renamed": 0, "needs_rename": 0, "subject_fixed": 0, "subject_cleared": 0}
    material_id = int(row["id"])
    title = str(row["title"] or "")
    description = str(row["description"] or "")
    discipline = str(row["discipline"] or "")
    original_filename = str(row.get("original_filename") or "")
    new_title = title
    if is_garbage_or_broken_title(title):
        cleaned = clean_broken_title(title)
        if cleaned and not is_garbage_or_broken_title(cleaned) and len(cleaned) >= 8:
            new_title = cleaned
            delta["renamed"] = 1
            stats["samples"].append(
                f"#{material_id} rename: {title[:60]!r} -> {cleaned[:60]!r}"
            )
            if apply:
                await db.execute(
                    text("UPDATE materials SET title = :t WHERE id = :id"),
                    {"t": new_title, "id": material_id},
                )
                await _update_tsv(db, material_id, new_title, description, discipline)
        else:
            delta["needs_rename"] = 1
            stats["samples"].append(f"#{material_id} needs-rename: {title[:80]!r}")
    if discipline.lower() == "материаловедение":
        context = (
            f"{new_title} {description} {original_filename} "
            f"{str(row.get('content_text') or '')[:2000]}"
        )
        if not MATERIALS_SCIENCE_RE.search(context):
            matched = matcher.match(new_title, original_filename)
            new_discipline = str(matched["canonical_name"]) if matched else ""
            new_subject_id = int(matched["id"]) if matched else None
            institute_id = (
                int(matched["institute_id"])
                if matched and matched.get("institute_id")
                else None
            )
            institute_number = (
                int(matched["institute_number"])
                if matched and matched.get("institute_number")
                else None
            )
            institute = (
                "ПИШ №14"
                if institute_number == 14
                else (f"Институт №{institute_number}" if institute_number else "")
            )
            key = "subject_fixed" if matched else "subject_cleared"
            delta[key] = 1
            stats["samples"].append(
                f"#{material_id} {key}: «{title[:50]}» → {new_discipline or '—'}"
            )
            if apply:
                await db.execute(
                    text(
                        "UPDATE materials SET discipline = :d, subject_id = :sid, "
                        "institute_id = :iid, institute = :inst WHERE id = :id"
                    ),
                    {
                        "d": new_discipline,
                        "sid": new_subject_id,
                        "iid": institute_id,
                        "inst": institute,
                        "id": material_id,
                    },
                )
                await _update_tsv(db, material_id, new_title, description, new_discipline)
    return delta


async def run(*, apply: bool = False, limit: int = 0) -> dict[str, Any]:
    """Пакет F1: чистка approved-материалов (заголовки + сломанные теги предметов)."""
    stats: dict[str, Any] = {
        "apply": bool(apply),
        "scanned": 0,
        "garbage_rejected": 0,
        "renamed": 0,
        "needs_rename": 0,
        "subject_fixed": 0,
        "subject_cleared": 0,
        "removed_objects": 0,
        "errors": 0,
        "samples": [],
    }
    async with SessionLocal() as db:
        subject_rows = (await db.execute(text(_SUBJECTS_SQL))).mappings().all()
        matcher = SubjectMatcher(
            [{**dict(row), "aliases": _aliases(row.get("aliases"))} for row in subject_rows]
        )
        sql = _MATERIALS_SQL + ("LIMIT :lim" if limit and int(limit) > 0 else "")
        params = {"lim": int(limit)} if limit and int(limit) > 0 else {}
        rows = (await db.execute(text(sql), params)).mappings().all()
        for row in rows:
            stats["scanned"] += 1
            material_id = int(row["id"])
            title = str(row["title"] or "")
            description = str(row["description"] or "")
            discipline = str(row["discipline"] or "")
            original_filename = str(row.get("original_filename") or "")
            try:
                if is_garbage_title(title):
                    stats["garbage_rejected"] += 1
                    stats["samples"].append(
                        f"#{material_id} reject-garbage: {title[:80]!r}"
                    )
                    if apply:
                        removed = await _delete_material_files(db, material_id)
                        stats["removed_objects"] += removed
                        note = (
                            f"fix_library_quality: нечитаемый OCR-заголовок ({title[:120]})"
                        )[:500]
                        await db.execute(
                            text(
                                "UPDATE materials SET status = 'ready', "
                                "moderation_status = 'rejected', moderation_note = :note, "
                                "error_message = :note, chunk_count = 0, "
                                "centroid_embedding = NULL, moderated_at = now(), updated_at = now() "
                                "WHERE id = :id"
                            ),
                            {"note": note, "id": material_id},
                        )
                    continue
                for counter, amount in (
                    await _fix_one(db, matcher, row, stats, apply=apply)
                ).items():
                    stats[counter] += int(amount)
            except Exception as exc:  # noqa: BLE001 — одна запись не рушит отчёт
                stats["errors"] += 1
                stats["samples"].append(
                    f"#{material_id} error: {type(exc).__name__}: {exc}"
                )
        if apply:
            await db.commit()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Пакет F1: чистка заголовков и сломанных тегов предметов"
    )
    parser.add_argument("--apply", action="store_true", help="применить изменения в БД")
    parser.add_argument("--limit", type=int, default=0, help="только первые N записей")
    args = parser.parse_args(argv)
    stats = asyncio.run(run(apply=args.apply, limit=args.limit))
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(
        f"[{mode}] просмотрено={stats['scanned']} "
        f"мусор→rejected={stats['garbage_rejected']} "
        f"переименовано={stats['renamed']} нужен-рейнейм={stats['needs_rename']} "
        f"предмет исправлен={stats['subject_fixed']} очищен={stats['subject_cleared']} "
        f"объектов MinIO удалено={stats['removed_objects']} ошибок={stats['errors']}"
    )
    for sample in stats["samples"][:400]:
        print("  " + sample)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
