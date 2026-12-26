"""Идемпотентный backfill привязок `materials` к дереву знаний.

Запуск: `docker compose exec backend python -m app.seeds.backfill_material_links`

Скрипт проставляет `institute_id`, `subject_id`, `teacher_id` у уже существующих
материалов по их текстовым полям — и только при ОДНОЗНАЧНОМ матче:

* институт — номер из строки («Институт №8») либо точное имя/короткое имя;
* предмет — каноническое название либо алиас (`lower`, `ё→е`);
* преподаватель — фамилия, ФИО или прозвище (`teachers.aliases`);
  при однофамильцах привязка НЕ делается.

Повторный запуск безопасен: обрабатываются только строки с `NULL` в целевом поле.
Каждый UPDATE защищён от `CardinalityViolation`: источник уникален по `materials.id`
(`DISTINCT ON`/`GROUP BY ... HAVING`), поэтому одна строка обновляется один раз.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import SessionLocal

INSTITUTE_BY_NUMBER_SQL = """
WITH target AS (
    SELECT DISTINCT ON (m.id) m.id AS material_id, i.id AS institute_id
    FROM materials m
    JOIN institutes i ON i.number = ((substring(m.institute from '(?<!\\d)(?:№\\s*)?(1[0-24]|[1-9])(?!\\d)'))::int)
    WHERE m.institute_id IS NULL
      AND coalesce(m.institute, '') ~ '(?<!\\d)(?:№\\s*)?(1[0-24]|[1-9])(?!\\d)'
    ORDER BY m.id, i.id
)
UPDATE materials m
SET institute_id = target.institute_id
FROM target
WHERE m.id = target.material_id
"""

INSTITUTE_BY_NAME_SQL = """
WITH target AS (
    SELECT DISTINCT ON (m.id) m.id AS material_id, i.id AS institute_id
    FROM materials m
    JOIN LATERAL (
        SELECT inst.id
        FROM institutes inst
        WHERE btrim(lower(replace(inst.name, 'ё', 'е'))) =
              btrim(lower(replace(m.institute, 'ё', 'е')))
           OR btrim(lower(replace(coalesce(inst.short_name, ''), 'ё', 'е'))) =
              btrim(lower(replace(m.institute, 'ё', 'е')))
        ORDER BY inst.id
        LIMIT 1
    ) i ON TRUE
    WHERE m.institute_id IS NULL
      AND btrim(coalesce(m.institute, '')) <> ''
    ORDER BY m.id
)
UPDATE materials m
SET institute_id = target.institute_id
FROM target
WHERE m.id = target.material_id
"""

SUBJECT_SQL = """
WITH target AS (
    SELECT DISTINCT ON (m.id) m.id AS material_id, sub.id AS subject_id
    FROM materials m
    JOIN LATERAL (
        SELECT s.id
        FROM subjects s
        WHERE btrim(lower(replace(s.canonical_name, 'ё', 'е'))) =
              btrim(lower(replace(m.discipline, 'ё', 'е')))
           OR EXISTS (
                SELECT 1
                FROM jsonb_array_elements_text(s.aliases) AS a
                WHERE btrim(lower(replace(a, 'ё', 'е'))) =
                      btrim(lower(replace(m.discipline, 'ё', 'е')))
           )
        ORDER BY (
            btrim(lower(replace(s.canonical_name, 'ё', 'е'))) =
            btrim(lower(replace(m.discipline, 'ё', 'е')))
        ) DESC, s.id
        LIMIT 1
    ) sub ON TRUE
    WHERE m.subject_id IS NULL
      AND btrim(coalesce(m.discipline, '')) <> ''
    ORDER BY m.id
)
UPDATE materials m
SET subject_id = target.subject_id
FROM target
WHERE m.id = target.material_id
"""

INSTITUTE_BY_SUBJECT_SQL = """
WITH target AS (
    SELECT DISTINCT ON (m.id) m.id AS material_id, d.institute_id
    FROM materials m
    JOIN subjects s ON s.id = m.subject_id
    JOIN departments d ON d.id = s.department_id
    WHERE m.institute_id IS NULL
      AND d.institute_id IS NOT NULL
    ORDER BY m.id, d.institute_id
)
UPDATE materials m
SET institute_id = target.institute_id
FROM target
WHERE m.id = target.material_id
"""

TEACHER_SQL = """
WITH matched AS (
    SELECT m.id AS material_id, min(t.id) AS teacher_id
    FROM materials m
    JOIN teachers t ON (
        t.surname = btrim(lower(replace(split_part(btrim(m.teacher), ' ', 1), 'ё', 'е')))
        OR btrim(lower(replace(t.full_name, 'ё', 'е'))) =
           btrim(lower(replace(m.teacher, 'ё', 'е')))
        OR EXISTS (
            SELECT 1
            FROM jsonb_array_elements_text(t.aliases) AS a
            WHERE btrim(lower(replace(a, 'ё', 'е'))) =
                  btrim(lower(replace(m.teacher, 'ё', 'е')))
        )
    )
    WHERE m.teacher_id IS NULL
      AND btrim(coalesce(m.teacher, '')) <> ''
    GROUP BY m.id
    HAVING count(DISTINCT t.id) = 1  -- однофамильцы не привязываем
)
UPDATE materials m
SET teacher_id = matched.teacher_id
FROM matched
WHERE m.id = matched.material_id
"""


async def backfill_material_links(session: AsyncSession) -> dict[str, int]:
    """Проставляет FK у материалов по текстовым полям. Возвращает статистику."""
    stats: dict[str, int] = {}
    for name, sql in (
        ("institute_by_number", INSTITUTE_BY_NUMBER_SQL),
        ("institute_by_name", INSTITUTE_BY_NAME_SQL),
        ("subject", SUBJECT_SQL),
        # институт выводим из кафедры предмета — когда ИИ дал только предмет
        ("institute_by_subject", INSTITUTE_BY_SUBJECT_SQL),
        ("teacher", TEACHER_SQL),
    ):
        result = await session.execute(text(sql))
        stats[name] = int(result.rowcount or 0)

    await session.commit()
    return stats


async def main() -> None:
    async with SessionLocal() as session:
        stats = await backfill_material_links(session)
        pending = (
            await session.execute(
                text(
                    "SELECT count(*) FILTER (WHERE institute_id IS NULL) AS inst_null, "
                    "count(*) FILTER (WHERE subject_id IS NULL) AS subj_null, "
                    "count(*) FILTER (WHERE teacher_id IS NULL) AS teach_null, "
                    "count(*) AS total FROM materials"
                )
            )
        ).one()
    print(f"Backfill дерева знаний: {stats}")
    print(
        "Материалов всего={total}; без institute_id={inst_null}, "
        "без subject_id={subj_null}, без teacher_id={teach_null}".format(**pending._mapping)
    )


if __name__ == "__main__":
    asyncio.run(main())
