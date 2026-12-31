"""Идемпотентная очистка материалов студенческого архива (P0-1/P0-2/P0-3).

Запуск (в контейнере `backend`):

    python -m app.seeds.sanitize_anonymous_materials                # dry-run
    python -m app.seeds.sanitize_anonymous_materials --apply        # поля + чанки
    python -m app.seeds.sanitize_anonymous_materials --apply --index
    python -m app.seeds.sanitize_anonymous_materials --apply --index --batch 3

Что делает для каждого материала с тегом `anonymous-source`:

1. **Автор.** Подпись `materials.teacher` сверяется со справочником `teachers`
   строго (фамилия + первая буква имени). Неподтверждённое ФИО студента и мусор
   вида «Оценка:» зануляются: `teacher=''`, `teacher_id=NULL`.
2. **Заголовок и имя файла.** `sanitize_title()` / `sanitize_filename()` убирают
   одиночные фамилии («ЛР4 6 Довженко» → «Лабораторная работа 4»), шифры групп,
   ники и ссылки. Если имя файла изменилось — объект в MinIO переименовывается,
   чтобы фамилия не осталась в URL скачивания.
3. **Текст.** `content_text` переобезличивается тем же санитайзером.
4. **Чанки.** С `--index` материалы ставятся в очередь `worker` волнами по
   `--batch` (по умолчанию 3): воркер сам удалит старые чанки и запишет новые.
   Метаданные LLM не вызываются: у материалов с тегами `scraper`/`anonymous-source`
   `should_skip_metadata_llm()` возвращает True, поэтому платный DeepSeek не тратится.

Скрипт не импортирует `app.worker` (torch): задачи ставятся по имени через Celery.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import re
import time
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage
from ..config import settings
from ..db import SessionLocal
from ..services.outbox import stage_index_material
from ..services.privacy import (
    REDACTED,
    sanitize_filename,
    sanitize_text,
    sanitize_title,
)
from ..services.teacher_verify import verify_author
from ..worker_relay import drain_outbox_best_effort

ANONYMOUS_TAG = "anonymous-source"
#: Расширения, которые `worker` умеет индексировать.
INDEXABLE_EXT = (".pdf", ".docx", ".txt", ".md")
#: Пометка, совпадающая с `app.worker.PRIVACY_RESIDUAL_NOTE`.
RESIDUAL_NOTE = (
    "Студенческий материал: остаточные персональные данные не удалены — "
    "индексация пропущена, файл доступен для скачивания."
)
#: Фамилии студентов, реально просочившиеся в RAG (аудит 11.12.2026). Маскируются
#: без учёта регистра — в т.ч. внутри словарных словоформ («клименко»).
LEAKED_SURNAMES = ("Клименко", "Довженко")
_SANITIZE_HAS_BODY_MODE = "body_mode" in inspect.signature(sanitize_text).parameters


def _sanitize_body_text(value: str) -> str:
    if _SANITIZE_HAS_BODY_MODE:
        return sanitize_text(value, body_mode=True)
    return sanitize_text(value)


@dataclass
class FileChange:
    """Переименование одного файла материала."""

    file_id: int
    old_name: str
    new_name: str
    old_key: str
    new_key: str


@dataclass
class Plan:
    """Что скрипт собирается сделать с одним материалом."""

    material_id: int
    title: str
    new_title: str
    teacher: str
    new_teacher: str
    teacher_id: int | None
    content_len: int
    new_teacher_id: int | None = None
    files: list[FileChange] = field(default_factory=list)

    @property
    def teacher_changed(self) -> bool:
        return (self.teacher or "") != self.new_teacher or self.teacher_id is not None

    @property
    def changed(self) -> bool:
        return (
            self.teacher_changed
            or self.new_title != (self.title or "")
            or bool(self.files)
        )

def _new_key(old_key: str, new_name: str) -> str:
    """Тот же префикс каталога, нейтральное имя файла."""
    prefix = old_key.rsplit("/", 1)[0] if "/" in old_key else ""
    return f"{prefix}/{new_name}" if prefix else new_name


def _rename_object(old_key: str, new_key: str) -> bool:
    """Копирует объект в MinIO под новым ключом и удаляет старый."""
    try:
        from minio.commonconfig import CopySource  # локальный импорт: нужен только здесь

        client = storage.client()
        client.copy_object(
            settings.minio_bucket, new_key, CopySource(settings.minio_bucket, old_key)
        )
        client.remove_object(settings.minio_bucket, old_key)
        return True
    except Exception as exc:  # noqa: BLE001 — не смогли переименовать: имя всё равно чистим
        print(f"    WARN: не удалось переименовать объект {old_key!r}: {exc}")
        return False


def _mask(value: str) -> str:
    """Маскировка ФИО для консольного вывода (ПДн в логи не пишем)."""
    text_value = (value or "").strip()
    if not text_value:
        return "—"
    return text_value[0] + "***"


async def _teacher_is_attributable(db: AsyncSession, teacher_id: int) -> bool:
    """Есть ли у записи `teachers` признаки реального преподавателя.

    Фамилия+инициалы могут совпасть с однофамильцем, случайно попавшим в справочник
    (аудит 11.12.2026: «Иванов Дмитрий Анатольевич» склеился с «…Алексеевич»).
    Для студенческого архива публикуем автора только если запись атрибутируема:
    есть кафедра, отзывы или ИИ-досье.
    """
    row = (
        await db.execute(
            text(
                "SELECT department_id, coalesce(reviews_count, 0) AS reviews, teaching_style "
                "FROM teachers WHERE id = :id"
            ),
            {"id": int(teacher_id)},
        )
    ).first()
    if not row:
        return False
    return bool(row.department_id or int(row.reviews or 0) > 0 or row.teaching_style)


async def build_plans(db: AsyncSession, limit: int | None = None) -> list[Plan]:
    """Строит план правок по всем материалам с тегом `anonymous-source`."""
    sql = (
        "SELECT id, title, teacher, teacher_id, length(coalesce(content_text, '')) AS content_len "
        "FROM materials WHERE :tag = ANY(tags) ORDER BY id"
    )
    params: dict = {"tag": ANONYMOUS_TAG}
    if limit:
        sql += " LIMIT :limit"
        params["limit"] = int(limit)
    rows = (await db.execute(text(sql), params)).all()

    plans: list[Plan] = []
    for row in rows:
        verified = await verify_author(db, row.teacher)
        if verified is None:
            new_teacher, new_teacher_id = "", None
        elif not await _teacher_is_attributable(db, verified[1]):
            # Однофамилец/неатрибутируемая запись — не публикуем.
            new_teacher, new_teacher_id = "", None
        else:
            new_teacher, new_teacher_id = verified

        plan = Plan(
            material_id=int(row.id),
            title=row.title or "",
            new_title=sanitize_title(row.title) or "Учебный материал",
            teacher=row.teacher or "",
            new_teacher=new_teacher,
            teacher_id=row.teacher_id,
            content_len=int(row.content_len or 0),
            new_teacher_id=new_teacher_id,
        )

        files = (
            await db.execute(
                text(
                    "SELECT id, filename, storage_key FROM material_files "
                    "WHERE material_id = :mid ORDER BY id"
                ),
                {"mid": plan.material_id},
            )
        ).all()
        for file_row in files:
            old_name = file_row.filename or ""
            old_key = file_row.storage_key or ""
            key_base = old_key.rsplit("/", 1)[-1] if old_key else ""
            new_name = sanitize_filename(old_name) if old_name else ""
            # Ключ объекта тоже не должен содержать фамилию/шифр: иначе она светится
            # в URL скачивания. Приводим ключ к очищенному имени файла.
            safe_key_base = sanitize_filename(key_base) if key_base else ""
            needs_name = bool(new_name) and new_name != old_name
            needs_key = bool(key_base) and safe_key_base != key_base
            if not (needs_name or needs_key):
                continue
            target_name = new_name or safe_key_base or key_base
            plan.files.append(
                FileChange(
                    file_id=int(file_row.id),
                    old_name=old_name,
                    new_name=target_name,
                    old_key=old_key,
                    new_key=_new_key(old_key, target_name),
                )
            )
        plans.append(plan)
    return plans


async def apply_plans(db: AsyncSession, plans: list[Plan]) -> dict[str, int]:
    """Применяет план: файлы (MinIO + БД), заголовок, автор, текст. Коммит на материал."""
    stats = {
        "materials": 0,
        "teachers": 0,
        "titles": 0,
        "files": 0,
        "objects": 0,
        "content": 0,
    }

    for plan in plans:
        touched = False

        for change in plan.files:
            renamed = False
            if change.old_key and change.new_key != change.old_key:
                renamed = await asyncio.to_thread(
                    _rename_object, change.old_key, change.new_key
                )
            await db.execute(
                text(
                    "UPDATE material_files SET filename = :name, storage_key = :key "
                    "WHERE id = :id"
                ),
                {
                    "name": change.new_name,
                    "key": change.new_key if renamed else change.old_key,
                    "id": change.file_id,
                },
            )
            stats["files"] += 1
            stats["objects"] += 1 if renamed else 0
            touched = True

        content_row = (
            await db.execute(
                text(
                    "SELECT coalesce(content_text, '') AS content "
                    "FROM materials WHERE id = :id"
                ),
                {"id": plan.material_id},
            )
        ).first()
        raw_content = (content_row.content if content_row else "") or ""
        clean_content = _sanitize_body_text(raw_content) if raw_content else ""
        if clean_content != raw_content:
            stats["content"] += 1
            touched = True

        if plan.teacher_changed:
            stats["teachers"] += 1
            touched = True
        if plan.new_title != plan.title:
            stats["titles"] += 1
            touched = True

        if not touched:
            continue

        await db.execute(
            text(
                """
                UPDATE materials
                SET title = :title,
                    teacher = :teacher,
                    teacher_id = :teacher_id,
                    content_text = :content,
                    search_tsv = to_tsvector(
                        'russian',
                        left(
                            coalesce(:title_fts, '') || ' ' || coalesce(description, '')
                            || ' ' || coalesce(discipline, ''),
                            200000
                        )
                    ),
                    updated_at = now()
                WHERE id = :id
                """
            ),
            {
                "title": plan.new_title or plan.title,
                "title_fts": plan.new_title or plan.title,
                "teacher": plan.new_teacher,
                "teacher_id": plan.new_teacher_id,
                "content": clean_content,
                "id": plan.material_id,
            },
        )
        await db.commit()
        stats["materials"] += 1

    return stats


async def _wait_wave(db: AsyncSession, ids: list[int], timeout: int) -> bool:
    """Ждёт, пока волна задач отработает (status != processing)."""
    # id берутся из БД (int), не из пользовательского ввода — подстановка безопасна.
    ids_sql = ",".join(str(int(mid)) for mid in ids)
    started = False
    started_at = time.monotonic()
    while time.monotonic() - started_at < timeout:
        row = (
            await db.execute(
                text(
                    "SELECT count(*) FILTER (WHERE status = 'processing') AS active "
                    f"FROM materials WHERE id IN ({ids_sql})"
                )
            )
        ).one()
        active = int(row.active or 0)
        if active:
            started = True
        elif started:
            return True
        elif time.monotonic() - started_at > 90:
            return True  # воркер не взял задачу (например, формат не индексируется)
        await asyncio.sleep(4)
    return False


async def mask_chunks(db: AsyncSession) -> dict[str, int]:
    """Быстрая маскировка ПДн прямо в `document_chunks` (без пересчёта эмбеддингов).

    Полная переиндексация через `worker` пересчитывает и тексты, и эмбеддинги, но
    на CPU это часы. Этот проход убирает ПДн из RAG **сразу**: текст чанка
    санитизируется, `search_tsv` пересобирается; вектор остаётся прежним (сдвиг
    семантики от маскировки нескольких токенов пренебрежим, а полную пересборку
    всё равно делает `--index`).
    """
    rows = (
        await db.execute(
            text(
                "SELECT c.id, c.content FROM document_chunks c "
                "JOIN materials m ON m.id = c.material_id "
                "WHERE :tag = ANY(m.tags) ORDER BY c.id"
            ),
            {"tag": ANONYMOUS_TAG},
        )
    ).all()

    total = 0
    changed = 0
    dedup_deleted = 0
    surname_res = [
        re.compile(rf"(?<![А-Яа-яЁё]){re.escape(surname)}", re.IGNORECASE)
        for surname in LEAKED_SURNAMES
    ]
    for row in rows:
        total += 1
        clean = _sanitize_body_text(row.content or "")
        # Дополнительно — фамилии из аудита без учёта регистра (словарные формы).
        for pattern in surname_res:
            clean = pattern.sub(REDACTED, clean)
        if clean == (row.content or ""):
            continue
        try:
            async with db.begin_nested():
                await db.execute(
                    text(
                        "UPDATE document_chunks SET content = :content, "
                        "search_tsv = to_tsvector('russian', left(:tsv, 200000)) WHERE id = :id"
                    ),
                    {"content": clean, "tsv": clean, "id": int(row.id)},
                )
            changed += 1
        except IntegrityError:
            # Коллизия md5 с уже существующим чанком того же материала -> удаляем дубль.
            async with db.begin_nested():
                await db.execute(
                    text("DELETE FROM document_chunks WHERE id = :id"),
                    {"id": int(row.id)},
                )
            dedup_deleted += 1
        if (changed + dedup_deleted) % 200 == 0:
            await db.commit()
    await db.commit()
    return {"total": total, "changed": changed, "dedup_deleted": dedup_deleted}


async def reindex(db: AsyncSession, material_ids: list[int], batch: int, timeout: int) -> int:
    """Ставит материалы в обработку через Transactional Outbox волнами по `batch` (RAM-лимит)."""
    queued = 0
    total_waves = (len(material_ids) + batch - 1) // batch

    for wave_index, start in enumerate(range(0, len(material_ids), batch), start=1):
        wave = material_ids[start : start + batch]
        sent: list[int] = []
        wave_events = 0
        for material_id in wave:
            rows = (
                await db.execute(
                    text(
                        "SELECT id, storage_key, filename FROM material_files "
                        "WHERE material_id = :mid ORDER BY id"
                    ),
                    {"mid": material_id},
                )
            ).all()
            indexable_items = [
                (int(file_row.id), str(file_row.storage_key))
                for file_row in rows
                if file_row.storage_key
                and (file_row.filename or "").lower().endswith(INDEXABLE_EXT)
            ]
            if not indexable_items:
                continue
            await db.execute(
                text(
                    "UPDATE materials SET status = 'processing', error_message = NULL, "
                    "updated_at = now() WHERE id = :mid"
                ),
                {"mid": int(material_id)},
            )
            for fid, key in indexable_items:
                await stage_index_material(
                    db,
                    material_id=int(material_id),
                    storage_key=key,
                    queue="bulk",
                    file_id=fid,
                )
                queued += 1
                wave_events += 1
            sent.append(int(material_id))
        if wave_events:
            await db.commit()
            await drain_outbox_best_effort(limit=max(20, wave_events))
        print(f"  волна {wave_index}/{total_waves}: поставлено материалов {len(sent)}")
        if sent:
            await _wait_wave(db, sent, timeout)
    return queued


async def _run(args) -> int:
    async with SessionLocal() as db:
        plans = await build_plans(db, args.limit)
        changed = [plan for plan in plans if plan.changed]
        print(f"материалов anonymous-source: {len(plans)}; требуют правок: {len(changed)}")

        for plan in changed[: args.show]:
            if plan.teacher_changed:
                print(
                    f"  [#{plan.material_id}] автор {_mask(plan.teacher)} → "
                    f"{_mask(plan.new_teacher) if plan.new_teacher else 'удалён'}"
                )
            if plan.new_title != plan.title:
                print(
                    f"  [#{plan.material_id}] заголовок {plan.title[:48]!r} → "
                    f"{plan.new_title[:48]!r}"
                )
            for change in plan.files:
                print(f"  [#{plan.material_id}] файл {change.old_name!r} → {change.new_name!r}")

        if not args.apply:
            print("dry-run: изменения не записаны (добавьте --apply)")
            return 0

        stats = await apply_plans(db, plans)
        print(
            "применено: материалов {materials}, авторов {teachers}, заголовков {titles}, "
            "файлов {files} (объектов переименовано {objects}), текстов {content}".format(
                **stats
            )
        )

        if args.mask_chunks:
            masked = await mask_chunks(db)
            print(
                "маскировка чанков: всего {total}, изменено {changed}".format(**masked)
            )

        if args.index:
            ids = [plan.material_id for plan in plans]
            print(f"переиндексация {len(ids)} материалов волнами по {args.batch}…")
            queued = await reindex(db, ids, args.batch, args.timeout)
            print(f"поставлено задач индексации: {queued}")
            print("остаточные ПДн воркер логирует как WARNING privacy_residual")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Очистка материалов студенческого архива")
    parser.add_argument("--apply", action="store_true", help="записать изменения (иначе dry-run)")
    parser.add_argument("--index", action="store_true", help="переиндексировать чанки через worker")
    parser.add_argument(
        "--mask-chunks",
        action="store_true",
        help="быстро замаскировать ПДн прямо в document_chunks (без пересчёта эмбеддингов)",
    )
    parser.add_argument("--limit", type=int, default=None, help="обработать только N материалов")
    parser.add_argument(
        "--batch", type=int, default=3, help="сколько материалов в очереди одновременно"
    )
    parser.add_argument("--timeout", type=int, default=900, help="таймаут ожидания волны, сек")
    parser.add_argument("--show", type=int, default=20, help="сколько примеров печатать")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
