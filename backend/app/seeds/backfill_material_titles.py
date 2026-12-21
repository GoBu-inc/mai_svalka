"""Разовый бэкфилл названий и описаний материалов (Фаза 7D-1).

Прогоняет все материалы, у которых `title` безликий («Учебный материал»,
«Учебный материал 1», `scan_04.pdf`) или `description` служебный, и заменяет их
осмысленными через `app.services.material_naming` (ступени: текст → LLM (DeepSeek) →
фолбэк из метаданных).

Между запросами пауза (по умолчанию 1.0–1.6 с),
после ответа поля ещё раз проходят `privacy.py`, утечки ПДн считаются.

Запуск (в контейнере `backend`):
    python -m app.seeds.backfill_material_titles --dry-run
    python -m app.seeds.backfill_material_titles --apply
    python -m app.seeds.backfill_material_titles --apply --ids 20,21,23 --delay-min 1.2
"""
from __future__ import annotations

import argparse
import random
import sys
import time

from sqlalchemy import create_engine, text

from ..config import settings
from ..services import material_naming, privacy

_engine = None


def _db_engine():
    global _engine
    if _engine is None:
        sync_url = (
            settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
            .replace("postgresql+psycopg://", "postgresql+psycopg2://")
        )
        _engine = create_engine(
            sync_url,
            future=True,
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={"options": "-c statement_timeout=30000"},
        )
    return _engine


_SELECT_SQL = """
SELECT m.id, m.title, m.description, m.type, m.course, m.discipline, m.content_text,
       s.canonical_name AS subject_name,
       (SELECT f.filename FROM material_files f
         WHERE f.material_id = m.id ORDER BY f.id LIMIT 1) AS filename
FROM materials m
LEFT JOIN subjects s ON s.id = m.subject_id
{where}
ORDER BY m.id
"""


def _load_materials(ids: list[int] | None) -> list[dict]:
    where = "WHERE m.id = ANY(:ids)" if ids else ""
    with _db_engine().begin() as conn:
        rows = (
            conn.execute(text(_SELECT_SQL.format(where=where)), {"ids": ids or []})
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _discipline(row: dict) -> str:
    """Предмет материала: справочник `subjects` важнее свободного поля."""
    return str(row.get("subject_name") or row.get("discipline") or "")


def backfill(
    *,
    apply: bool,
    limit: int,
    delay: tuple[float, float],
    use_llm: bool,
    ids: list[int] | None,
) -> int:
    materials = _load_materials(ids)
    print(f"материалов к проверке: {len(materials)}")

    scanned = 0
    renamed = 0
    descriptions = 0
    llm_fallbacks = 0
    pii_leaks = 0
    skipped = 0
    samples: list[str] = []

    for row in materials:
        if limit and renamed + descriptions >= limit:
            break
        scanned += 1
        old_title = str(row.get("title") or "")
        old_description = str(row.get("description") or "")
        if not material_naming.needs_naming(old_title, old_description):
            skipped += 1
            continue

        discipline = _discipline(row)
        names = material_naming.suggest_names(
            content_text=row.get("content_text"),
            discipline=discipline,
            material_type=str(row.get("type") or "other"),
            filename=str(row.get("filename") or ""),
            course=row.get("course"),
            material_id=int(row["id"]),
            use_llm=use_llm,
        )
        content_length = len(str(row.get("content_text") or ""))
        if use_llm and names.source == "fallback" and content_length >= material_naming.MIN_USEFUL_CHARS:
            llm_fallbacks += 1

        replace_title = material_naming.is_generic_title(old_title) or material_naming.is_noise_title(
            old_title
        )
        replace_description = (
            material_naming.is_service_description(old_description)
            or material_naming.is_garbage_description(old_description)
        )
        new_title = names.title if replace_title else old_title
        new_description = names.description if replace_description else old_description
        new_title = new_title or old_title
        new_description = new_description or old_description

        # Двойная защита: проверяем ТОЛЬКО изменённые поля (старые данные не наша
        # ответственность). Однословный заголовок («Деталирование») — легитимный
        # термин, а не фамилия, поэтому person-эвристику к нему не применяем.
        for field_name, old_value, new_value in (
            ("title", old_title, new_title),
            ("description", old_description, new_description),
        ):
            if not new_value or new_value == old_value:
                continue
            if privacy.REDACTED in str(new_value):
                suspicious = True
            elif field_name == "title" and len(str(new_value).split()) <= 1:
                suspicious = False
            else:
                suspicious = bool(privacy.residual_pii(str(new_value)))
            if suspicious:
                pii_leaks += 1
                print(f"  ! ПДн/маска в {field_name} материала {row['id']} — пропуск поля")
                if field_name == "title":
                    new_title = old_title
                else:
                    new_description = old_description

        title_changed = new_title != old_title
        description_changed = new_description != old_description
        if title_changed:
            renamed += 1
        if description_changed:
            descriptions += 1
        if not title_changed and not description_changed:
            skipped += 1
            continue

        if len(samples) < 5 and title_changed:
            samples.append(f"#{row['id']}: «{old_title}» → «{new_title}»")

        if apply:
            with _db_engine().begin() as conn:
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET title = :title,
                            description = :description,
                            search_tsv = to_tsvector(
                                'russian',
                                left(
                                    coalesce(:title,'') || ' ' || coalesce(:description,'') || ' '
                                    || coalesce(discipline,'') || ' ' || coalesce(content_text,''),
                                    200000
                                )
                            ),
                            updated_at = now()
                        WHERE id = :id
                        """
                    ),
                    {
                        "title": new_title[:300],
                        "description": new_description[:4000],
                        "id": int(row["id"]),
                    },
                )

        if use_llm:
            low, high = delay
            time.sleep(max(0.0, random.uniform(min(low, high), max(low, high))))

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"\n=== {mode} ===")
    print(f"проверено: {scanned}, без изменений: {skipped}")
    print(f"переименовано title: {renamed}, заполнено/обновлено description: {descriptions}")
    print(f"фолбэк без LLM (текст был, LLM не ответил): {llm_fallbacks}")
    print(f"утечек ПДн в новых полях: {pii_leaks}")
    print("примеры «было → стало»:")
    for sample in samples:
        print(f"  {sample}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Бэкфилл названий/описаний материалов")
    parser.add_argument("--apply", action="store_true", help="записать изменения в БД")
    parser.add_argument("--dry-run", action="store_true", help="только показать, что изменится")
    parser.add_argument("--limit", type=int, default=0, help="максимум обновлений (0 — все)")
    parser.add_argument("--ids", default="", help="точечно: 20,21,23")
    parser.add_argument(
        "--delay-min", type=float, default=1.0, help="пауза между запросами LLM, с"
    )
    parser.add_argument("--delay-max", type=float, default=1.6)
    parser.add_argument("--no-llm", action="store_true", help="без LLM (ступени 1 и 3)")
    args = parser.parse_args(argv)

    apply = bool(args.apply) and not bool(args.dry_run)
    ids = [int(item) for item in args.ids.replace(" ", "").split(",") if item]
    return backfill(
        apply=apply,
        limit=max(0, args.limit),
        delay=(args.delay_min, args.delay_max),
        use_llm=not args.no_llm,
        ids=ids or None,
    )


if __name__ == "__main__":
    sys.exit(main())

