"""Детерминированная дочистка дерева каталога (Пакет C, п.6; 0 затрат LLM).

Запуск (в контейнере `backend`):

    python -m app.seeds.cleanup_material_tree             # dry-run (по умолчанию)
    python -m app.seeds.cleanup_material_tree --apply     # записать изменения
    python -m app.seeds.cleanup_material_tree --show 20

Что делает (только `moderation_status='approved'`, без угадывания):
1. пустой `discipline` при `subject_id IS NOT NULL` ← `subjects.canonical_name`;
2. `subject_id IS NULL` + `discipline` однозначно равен `canonical_name`/алиасу
   справочника `subjects` (ровно один subject) → проставляем `subject_id`;
3. `institute_id IS NULL`, но однозначно выводится из связанного `subject`
   или `teacher` (кафедра → институт); при конфликте источников — пропуск;
4. пересчёт `search_tsv` для всех обновлённых строк.

Повторный запуск идемпотентен: после `--apply` dry-run показывает 0 изменений.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal
from ..services.tsvector import search_tsv_source

METRICS_SQL = """
SELECT count(*) AS total,
       count(*) FILTER (WHERE subject_id IS NULL) AS no_subject,
       count(*) FILTER (WHERE institute_id IS NULL) AS no_institute,
       count(*) FILTER (
           WHERE subject_id IS NOT NULL AND btrim(coalesce(discipline, '')) = ''
       ) AS subject_no_discipline,
       count(*) FILTER (
           WHERE subject_id IS NULL AND btrim(coalesce(discipline, '')) <> ''
       ) AS discipline_no_subject
FROM materials
WHERE moderation_status = 'approved'
"""

STEP1_SELECT = """
SELECT m.id, m.discipline, s.canonical_name
FROM materials m
JOIN subjects s ON s.id = m.subject_id
WHERE m.moderation_status = 'approved'
  AND m.subject_id IS NOT NULL
  AND btrim(coalesce(m.discipline, '')) = ''
ORDER BY m.id
"""
STEP1_UPDATE = """
UPDATE materials m
SET discipline = s.canonical_name, updated_at = now()
FROM subjects s
WHERE s.id = m.subject_id
  AND m.moderation_status = 'approved'
  AND m.subject_id IS NOT NULL
  AND btrim(coalesce(m.discipline, '')) = ''
RETURNING m.id
"""

_STEP2_MATCHES = """
matches AS (
    SELECT m.id AS material_id,
           min(s.id) AS subject_id,
           min(s.canonical_name) AS canonical_name,
           count(DISTINCT s.id) AS cnt
    FROM materials m
    JOIN subjects s ON (
        btrim(lower(replace(s.canonical_name, 'ё', 'е'))) =
        btrim(lower(replace(m.discipline, 'ё', 'е')))
        OR EXISTS (
            SELECT 1
            FROM jsonb_array_elements_text(coalesce(s.aliases, '[]'::jsonb)) AS a
            WHERE btrim(lower(replace(a, 'ё', 'е'))) =
                  btrim(lower(replace(m.discipline, 'ё', 'е')))
        )
    )
    WHERE m.moderation_status = 'approved'
      AND m.subject_id IS NULL
      AND btrim(coalesce(m.discipline, '')) <> ''
    GROUP BY m.id
    HAVING count(DISTINCT s.id) = 1
)
"""
STEP2_SELECT = (
    f"WITH {_STEP2_MATCHES} "
    "SELECT material_id, subject_id, canonical_name, cnt FROM matches "
    "ORDER BY material_id"
)
STEP2_UPDATE = (
    f"WITH {_STEP2_MATCHES} "
    "UPDATE materials m SET subject_id = matches.subject_id, updated_at = now() "
    "FROM matches WHERE m.id = matches.material_id "
    "RETURNING m.id"
)

SUBJECT_INSTITUTE_SQL = """
SELECT s.id, d.institute_id
FROM subjects s
JOIN departments d ON d.id = s.department_id
WHERE d.institute_id IS NOT NULL
"""
TEACHER_INSTITUTE_SQL = """
SELECT t.id, d.institute_id
FROM teachers t
JOIN departments d ON d.id = t.department_id
WHERE d.institute_id IS NOT NULL
"""
MATERIALS_NO_INSTITUTE_SQL = """
SELECT id, subject_id, teacher_id
FROM materials
WHERE moderation_status = 'approved'
  AND institute_id IS NULL
ORDER BY id
"""

async def metrics(db: AsyncSession) -> dict[str, int]:
    row = (await db.execute(text(METRICS_SQL))).mappings().one()
    return {key: int(value or 0) for key, value in row.items()}


async def collect_plan(db: AsyncSession) -> dict:
    """План дочистки без записи в БД (те же числа, что получит `--apply`)."""
    step1 = [
        (int(row.id), str(row.discipline or ""), str(row.canonical_name or ""))
        for row in (await db.execute(text(STEP1_SELECT))).all()
    ]
    step2 = [
        (int(row.material_id), int(row.subject_id), str(row.canonical_name or ""))
        for row in (await db.execute(text(STEP2_SELECT))).all()
    ]
    subject_inst = {
        int(row[0]): int(row[1])
        for row in (await db.execute(text(SUBJECT_INSTITUTE_SQL))).all()
        if row[1] is not None
    }
    teacher_inst = {
        int(row[0]): int(row[1])
        for row in (await db.execute(text(TEACHER_INSTITUTE_SQL))).all()
        if row[1] is not None
    }
    step3: list[tuple[int, int]] = []
    conflicts: list[tuple[int, list[int]]] = []
    # Шаг 2 может проставить subject_id в этом же прогоне — учитываем его сразу,
    # чтобы `--apply` и повторный dry-run сходились к нулю изменений.
    step2_subject = {material_id: subject_id for material_id, subject_id, _name in step2}
    for row in (await db.execute(text(MATERIALS_NO_INSTITUTE_SQL))).all():
        material_id = int(row.id)
        effective_subject = (
            int(row.subject_id) if row.subject_id is not None else step2_subject.get(material_id)
        )
        candidates: set[int] = set()
        if effective_subject is not None and effective_subject in subject_inst:
            candidates.add(subject_inst[effective_subject])
        if row.teacher_id is not None and int(row.teacher_id) in teacher_inst:
            candidates.add(teacher_inst[int(row.teacher_id)])
        if len(candidates) == 1:
            step3.append((material_id, next(iter(candidates))))
        elif len(candidates) > 1:
            conflicts.append((material_id, sorted(candidates)))
    return {
        "step1": step1,
        "step2": step2,
        "step3": step3,
        "conflicts": conflicts,
    }


async def apply_plan(db: AsyncSession, plan: dict) -> dict[str, int]:
    """Применяет шаги 1–3 и пересчитывает `search_tsv` для обновлённых строк."""
    updated_ids: set[int] = set()
    step1_ids = [
        int(row[0]) for row in (await db.execute(text(STEP1_UPDATE))).all()
    ]
    updated_ids.update(step1_ids)
    step2_ids = [
        int(row[0]) for row in (await db.execute(text(STEP2_UPDATE))).all()
    ]
    updated_ids.update(step2_ids)
    step3_count = 0
    for material_id, institute_id in plan["step3"]:
        result = await db.execute(
            text(
                "UPDATE materials SET institute_id = :inst, updated_at = now() "
                "WHERE id = :id AND institute_id IS NULL"
            ),
            {"inst": int(institute_id), "id": int(material_id)},
        )
        if result.rowcount:
            step3_count += 1
            updated_ids.add(int(material_id))
    tsv_count = 0
    ids = sorted(updated_ids)
    if ids:
        rows = (
            await db.execute(
                text(
                    "SELECT id, title, description, discipline, content_text "
                    "FROM materials WHERE id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        ).all()
        for row in rows:
            tsv_text = search_tsv_source(
                row.title, row.description, row.discipline, row.content_text
            )
            await db.execute(
                text(
                    "UPDATE materials SET search_tsv = to_tsvector('russian', :tsv_text) "
                    "WHERE id = :id"
                ),
                {"tsv_text": tsv_text, "id": int(row.id)},
            )
            tsv_count += 1
    await db.commit()
    return {
        "step1": len(step1_ids),
        "step2": len(step2_ids),
        "step3": step3_count,
        "tsv": tsv_count,
    }


async def _run(args) -> int:
    async with SessionLocal() as db:
        before = await metrics(db)
        plan = await collect_plan(db)
        show = max(0, int(args.show))
        print(f"ДО: {before}")
        print(
            f"шаг 1 (discipline ← subject.canonical_name): {len(plan['step1'])}; "
            f"шаг 2 (subject_id ← справочник): {len(plan['step2'])}; "
            f"шаг 3 (institute_id ← subject/teacher): {len(plan['step3'])}; "
            f"конфликтов (пропущены): {len(plan['conflicts'])}"
        )
        if show:
            for material_id, old, canonical in plan["step1"][:show]:
                print(f"  [шаг1 #{material_id}] discipline {old!r} → {canonical!r}")
            for material_id, subject_id, canonical in plan["step2"][:show]:
                print(f"  [шаг2 #{material_id}] subject_id → {subject_id} ({canonical})")
            for material_id, institute_id in plan["step3"][:show]:
                print(f"  [шаг3 #{material_id}] institute_id → {institute_id}")
            for material_id, variants in plan["conflicts"][:show]:
                print(f"  [конфликт #{material_id}] institute-кандидаты {variants} — пропуск")
        if not plan["step1"] and not plan["step2"] and not plan["step3"]:
            print("изменений нет (идемпотентно)")
            return 0
        if not args.apply:
            print("dry-run: изменения не записаны (добавьте --apply)")
            return 0
        applied = await apply_plan(db, plan)
        after = await metrics(db)
        print(f"применено: {applied}")
        print(f"ПОСЛЕ: {after}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Детерминированная дочистка дерева материалов (Пакет C)"
    )
    parser.add_argument("--apply", action="store_true", help="записать изменения")
    parser.add_argument("--show", type=int, default=10, help="сколько примеров печатать")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())


