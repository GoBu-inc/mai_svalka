"""Celery-воркер: индексация файлов материала (PDF/DOCX/TXT → чанки + эмбеддинги).

Пайплайн одного файла:
1. скачать объект из MinIO;
2. определить формат (`app.services.extractors`) и извлечь текст
   (для PDF — с OCR-фолбэком на первые страницы);
3. почистить текст, вытащить метаданные через LLM, нарезать на чанки;
4. записать чанки пачками (короткие транзакции, без «idle in transaction»);
5. проставить `status` + `error_message` в `materials`.

Правила проекта, которые здесь соблюдаются:
* транзакция не держится во время эмбеддингов/HTTP (метаданные коммитятся сразу,
  чанки пишутся пачками по 16 — прогресс виден в БД, локов нет);
* тексты чистятся от NUL и C0 до записи (PostgreSQL такие байты не принимает);
* `acks_late` + `reject_on_worker_lost`: если воркер перезапустили/уронили,
  задача вернётся в очередь, а не потеряется (так в декабре 2026 «пропали» 8 PDF);
* `.doc` (Word 97-2003) не индексируется — в образе нет конвертера. Материал
  получает `status='ready'` + честную пометку в `error_message`, файл доступен
  для скачивания. `python-docx` тоже нет, поэтому DOCX читается стандартной
  библиотекой (`zipfile` + XML) — тяжёлый образ с PyTorch не пересобираем.
"""
from __future__ import annotations

import logging

from celery import Celery
from sqlalchemy import create_engine, text

from . import storage
from .ai_service import extract_metadata_sync, get_embeddings
from .config import settings
from .services import extractors
from .services import image_ocr
from .services import material_naming
from .services.metadata_policy import metadata_provider, should_skip_metadata_llm
from .services.privacy import (
    clean_placeholder,
    is_anonymous_material,
    mask_contacts,
    residual_pii,
    sanitize_text,
)
from .services.tsvector import search_tsv_source, trim_for_tsvector

logger = logging.getLogger(__name__)

#: Пометка материала, чей текст не удалось полностью обезличить: файл отдаётся,
#: но в RAG он не попадает (аудит 11.12.2026, P0-1).
PRIVACY_RESIDUAL_NOTE = (
    "Студенческий материал: остаточные персональные данные не удалены — "
    "индексация пропущена, файл доступен для скачивания."
)

celery_app = Celery("hub", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    # At-least-once: задача подтверждается после выполнения.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    # Реальный PDF на 800 чанков индексируется ~15 минут; час — с запасом.
    task_time_limit=3600,
    task_soft_time_limit=3300,
    broker_connection_retry_on_startup=True,
    # Фаза 18: две очереди приоритетов. `high` — живые пользователи (сайт/бот),
    # `bulk` — фоновый scraper, тяжёлый OCR, backfill и автохил. Дефолт `high`;
    # старые сообщения из очереди `celery` продолжает слушать worker (-Q high,celery).
    task_default_queue="high",
    task_routes={
        "app.worker.process_document": {"queue": "high"},
        "app.worker.process_pdf_file": {"queue": "high"},
    },
)

# Батч эмбеддингов: реальные PDF МАИ дают 400–900 чанков, поштучный encode()
# на CPU занимает ~14 с на чанк. Пачка из 16 ускоряет обработку на порядок.
EMBED_BATCH_SIZE = 16
# OCR фото/сканов: страницы рендерятся и распознаются ПО ОДНОЙ (пик RAM — одна
# страница). Для скана без текстового слоя длиннее OCR_MAX_SCAN_PAGES страниц
# распознаём только первые N (защита от OCR-бомб), PDF сохраняется целиком.
OCR_MAX_PAGES = max(1, int(getattr(settings, "ocr_max_scan_pages", 25) or 25))
OCR_LANG = str(getattr(settings, "worker_ocr_lang", "rus+eng") or "rus+eng")
OCR_DPI = max(100, int(getattr(settings, "worker_ocr_dpi", 200)))
# Меньше символов — считаем, что текстового слоя нет и нужен OCR.
MIN_TEXT_CHARS = 100

_engine = None


def _db_engine():
    """Один sync-engine на процесс (раньше создавался на каждый вызов статуса)."""
    global _engine
    if _engine is None:
        sync_url = settings.database_url.replace(
            "postgresql+asyncpg://", "postgresql+psycopg2://"
        )
        _engine = create_engine(sync_url, pool_pre_ping=True, pool_recycle=1800)
    return _engine


def update_status(material_id: int, status: str, error_message: str | None = None) -> None:
    """Обновляет статус и `updated_at` (от него зависит версия кэша `/search/ai`)."""
    try:
        with _db_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE materials SET status = :status, error_message = :err, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"status": status, "err": error_message, "id": material_id},
            )
    except Exception as exc:  # noqa: BLE001 — из-за статуса воркер падать не должен
        logger.error(
            "Не удалось обновить статус материала %s на %s: %s", material_id, status, exc
        )


# Обратная совместимость: воркер исторически экспортировал эти функции.
clean_extracted_text = extractors.clean_extracted_text
split_text = extractors.split_text


def _download(storage_key: str) -> bytes:
    response = storage.client().get_object(settings.minio_bucket, storage_key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def _material_tags(material_id: int) -> list[str]:
    """Теги материала (для `anonymous-source` — очистка текста перед чанками)."""
    try:
        with _db_engine().begin() as conn:
            row = conn.execute(
                text("SELECT tags FROM materials WHERE id = :id"), {"id": material_id}
            ).fetchone()
    except Exception as exc:  # noqa: BLE001 — без тегов индексация всё равно идёт
        logger.warning("Не удалось прочитать теги материала %s: %s", material_id, exc)
        return []
    return [str(tag) for tag in (row[0] or [])] if row else []


def _material_context(material_id: int) -> dict:
    """Публичные поля материала для авто-нейминга (title/description/предмет/тип)."""
    try:
        with _db_engine().begin() as conn:
            row = (
                conn.execute(
                    text(
                        """
                        SELECT m.title, m.description, m.discipline, m.type, m.course,
                               (SELECT f.filename FROM material_files f
                                 WHERE f.material_id = m.id ORDER BY f.id LIMIT 1) AS filename
                        FROM materials m WHERE m.id = :id
                        """
                    ),
                    {"id": material_id},
                )
                .mappings()
                .first()
            )
    except Exception as exc:  # noqa: BLE001 — без метаданных индексация всё равно идёт
        logger.warning("Не удалось прочитать поля материала %s: %s", material_id, exc)
        return {}
    return dict(row) if row else {}


# OCR-логика вынесена в `app.services.image_ocr` (без torch): постраничный
# рендер PDF, `--- Страница N ---` и устойчивость к пустым/битым листам.


def _index_text(
    material_id: int,
    storage_key: str,
    extracted_text: str,
    note: str | None = None,
    *,
    anonymous: bool = False,
    skip_metadata_llm: bool = False,
) -> None:
    """Чистит текст, тянет метаданные, пишет чанки и ставит `ready`/`failed`."""
    extracted_text = extractors.clean_extracted_text(extracted_text)
    # M-2: контакты (e-mail, телефоны, личные ссылки/ники) вырезаются из ВСЕХ
    # материалов — не только из студенческого архива. ФИО преподавателей
    # сохраняются: правило трогает только контакты и ссылки.
    extracted_text = mask_contacts(extracted_text)

    if anonymous:
        # Двойная защита (Фаза 6): scraper уже обезличил файл, но перед записью
        # чанков повторно вырезаем ФИО/контакты/ссылки/шифры групп. Если ПДн
        # остались — строгий проход; если и он не помог, чанки НЕ пишем вовсе
        # (аудит 11.12.2026, P0-1: «обезличено 8916 → 8916» было ложным успехом).
        before = len(extracted_text)
        extracted_text = sanitize_text(extracted_text)
        residual = residual_pii(extracted_text)
        if residual:
            extracted_text = sanitize_text(extracted_text, strict=True)
            residual = residual_pii(extracted_text)
        logger.info(
            "Материал %s: студенческий архив — текст обезличен (%s → %s симв.), остаток: %s",
            material_id,
            before,
            len(extracted_text),
            ",".join(residual) or "нет",
        )
        if residual:
            logger.warning(
                "privacy_residual material=%s categories=%s — чанки не записаны",
                material_id,
                ",".join(residual),
            )
            with _db_engine().begin() as conn:
                conn.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :id"),
                    {"id": material_id},
                )
            update_status(material_id, "ready", PRIVACY_RESIDUAL_NOTE)
            return

    if not extracted_text.strip():
        logger.warning("Материал %s: текст не извлечён вообще", material_id)
        update_status(material_id, "failed", extractors.NO_TEXT_NOTE)
        return

    if skip_metadata_llm:
        # Материалы scraper уже классифицированы на бесплатном GigaChat, а
        # anonymous-source вообще не использует teacher из LLM. Платный DeepSeek
        # в фоне не вызываем никогда (см. app/services/metadata_policy.py).
        logger.info(
            "Материал %s: метаданные заданы scraper — LLM не вызывается", material_id
        )
        ai_meta: dict = {}
    else:
        logger.info("Анализ метаданных для материала %s...", material_id)
        ai_meta = extract_metadata_sync(
            extracted_text, provider=metadata_provider(settings.worker_llm_provider)
        )
    ai_title = clean_placeholder(ai_meta.get("title", ""))
    ai_disc = clean_placeholder(ai_meta.get("discipline", ""))
    # Для студенческого архива преподавателя из LLM не берём: модель легко
    # подставит сюда автора-студента с титульника.
    ai_teacher = "" if anonymous else clean_placeholder(ai_meta.get("teacher", ""))
    ai_course = ai_meta.get("course")

    # --- Авто-нейминг (Фаза 7D-1): generic title / служебное описание → GigaChat ---
    # Вызывается и для материалов scraper (`skip_metadata_llm`), потому что это
    # отдельная задача и только бесплатный GigaChat: платный DeepSeek не участвует.
    context = _material_context(material_id)
    existing_title = str(context.get("title") or "")
    existing_description = str(context.get("description") or "")
    names = None
    if material_naming.needs_naming(existing_title, existing_description):
        names = material_naming.suggest_names(
            content_text=extracted_text,
            discipline=str(context.get("discipline") or ""),
            material_type=str(context.get("type") or "other"),
            filename=str(context.get("filename") or ""),
            course=context.get("course"),
            material_id=material_id,
        )
        logger.info(
            "Материал %s: авто-нейминг (%s) → «%s»", material_id, names.source, names.title
        )

    replace_title = bool(
        names and names.title and material_naming.is_generic_title(existing_title)
    )
    replace_description = bool(
        names
        and names.description
        and material_naming.is_service_description(existing_description)
    )
    tsv_title = (
        names.title
        if replace_title and names and names.title
        else (existing_title or ai_title or "")
    )
    tsv_description = (
        names.description
        if replace_description and names and names.description
        else existing_description
    )

    raw_chunks = extractors.split_text(extracted_text)
    chunks = [chunk for chunk in raw_chunks if len(chunk.strip()) > 10]
    if not chunks:
        logger.warning("Материал %s: после нарезки не осталось валидных чанков", material_id)
        update_status(material_id, "failed", "После нарезки не осталось валидных чанков.")
        return

    logger.info("Материал %s: файл разбит на %s чанков", material_id, len(chunks))

    engine = _db_engine()

    # Две КОРОТКИЕ транзакции (правило проекта: не держать транзакцию при долгих
    # операциях). Иначе UPDATE materials висит минутами, пока считаются эмбеддинги,
    # и блокирует backfill/правки (в pg_stat_activity — `idle in transaction`).
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM document_chunks WHERE material_id = :id"), {"id": material_id}
        )
        conn.execute(
            text(
                """
                UPDATE materials
                SET content_text = :extracted_text,
                    title = CASE
                        WHEN :replace_title THEN :new_title
                        WHEN title = '' OR title IS NULL THEN :ai_title
                        ELSE title END,
                    description = CASE
                        WHEN :replace_description THEN :new_desc
                        ELSE description END,
                    discipline = CASE WHEN discipline = '' OR discipline IS NULL THEN :ai_disc ELSE discipline END,
                    teacher = CASE WHEN teacher = '' OR teacher IS NULL THEN :ai_teacher ELSE teacher END,
                    course = CASE WHEN course IS NULL THEN :ai_course ELSE course END,
                    error_message = NULL,
                    search_tsv = to_tsvector('russian', :tsv_text)
                WHERE id = :id
                """
            ),
            {
                "extracted_text": extracted_text,
                "id": material_id,
                "ai_title": ai_title,
                "ai_disc": ai_disc,
                "ai_teacher": ai_teacher,
                "ai_course": ai_course,
                "replace_title": replace_title,
                "new_title": (names.title if names else None),
                "replace_description": replace_description,
                "new_desc": (names.description if names else None),
                "tsv_title": tsv_title,
                "tsv_description": tsv_description,
                # Фаза 18: `to_tsvector` не принимает > 1 МБ; режем до ~500 КБ
                # UTF-8 (полная разбивка на `document_chunks` остаётся целиком).
                "tsv_text": search_tsv_source(
                    tsv_title,
                    tsv_description,
                    context.get("discipline") or ai_disc,
                    extracted_text,
                ),
            },
        )
        meta = conn.execute(
            text("SELECT title, discipline FROM materials WHERE id = :id"), {"id": material_id}
        ).fetchone()

    final_title = (meta[0] if meta and meta[0] else "") or "Без названия"
    final_disc = (meta[1] if meta and meta[1] else "") or "Общее"
    context_header = f"Предмет: {final_disc}. Документ: {final_title}.\n\n"

    # Эмбеддинги считаем ВНЕ транзакции, чанки пишем пачками (короткий коммит на
    # пачку): прогресс виден в БД, блокировки не держатся, падение не теряет всё.
    contextualized = [context_header + chunk for chunk in chunks]
    for start in range(0, len(contextualized), EMBED_BATCH_SIZE):
        batch = contextualized[start : start + EMBED_BATCH_SIZE]
        vectors = get_embeddings(batch)
        with engine.begin() as conn:
            for chunk, vector in zip(batch, vectors):
                conn.execute(
                    text(
                        """
                        INSERT INTO document_chunks (material_id, content, embedding, search_tsv)
                        VALUES (:mid, :content, :vec, to_tsvector('russian', :tsv_content))
                        """
                    ),
                    {
                        "mid": material_id,
                        "content": chunk,
                        "vec": str(vector),
                        # Даже аномально длинный чанк не уронит вставку в tsvector.
                        "tsv_content": trim_for_tsvector(chunk),
                    },
                )

    update_status(material_id, "ready", note)
    logger.info("Файл %s успешно обработан. Всего чанков: %s.", storage_key, len(chunks))


def _process(material_id: int, storage_key: str) -> None:
    """Синхронная обработка одного файла — общая для обеих задач Celery."""
    update_status(material_id, "processing")

    try:
        tags = _material_tags(material_id)
        anonymous = is_anonymous_material(tags)
        skip_llm = should_skip_metadata_llm(tags)
        data = _download(storage_key)
        kind = extractors.detect_kind(storage_key, None, data)

        if kind == extractors.KIND_DOC:
            # Индексировать нечем, но и «ломать» материал нельзя: он скачивается.
            update_status(material_id, "ready", extractors.DOC_UNSUPPORTED_NOTE)
            logger.info("Материал %s: .doc не индексируется (нет конвертера)", material_id)
            return

        if kind == extractors.KIND_OTHER:
            update_status(material_id, "ready", extractors.UNSUPPORTED_NOTE)
            logger.info("Материал %s: формат не индексируется (%s)", material_id, kind)
            return

        if kind == extractors.KIND_PDF:
            extracted_text, note = image_ocr.extract_pdf_text(
                data,
                lang=OCR_LANG,
                max_pages=OCR_MAX_PAGES,
                dpi=OCR_DPI,
                min_chars=MIN_TEXT_CHARS,
            )
        elif kind == extractors.KIND_IMAGE:
            extracted_text, note = image_ocr.extract_image_text(data, lang=OCR_LANG)
        else:
            extracted_text, note = extractors.extract_text(kind, data)

        if not extracted_text.strip() and kind in (
            extractors.KIND_PDF,
            extractors.KIND_IMAGE,
        ):
            # Пустая/нечитаемая картинка не должна вешать воркер и не должна
            # «терять» файл: материал остаётся ready и доступным для скачивания.
            logger.info("Материал %s: OCR не распознал текст (%s)", material_id, kind)
            update_status(material_id, "ready", extractors.OCR_EMPTY_NOTE)
            return

        _index_text(
            material_id,
            storage_key,
            extracted_text,
            note,
            anonymous=anonymous,
            skip_metadata_llm=skip_llm,
        )

    except Exception as exc:  # noqa: BLE001 — статус обязан отражать любую ошибку
        logger.exception("Ошибка обработки материала %s (файл %s)", material_id, storage_key)
        update_status(material_id, "failed", f"{type(exc).__name__}: {exc}"[:1000])


@celery_app.task(name="app.worker.process_document")
def process_document(material_id: int, storage_key: str) -> None:
    """Единая точка индексации: PDF, DOCX, TXT/MD + честная пометка для .doc."""
    _process(material_id, storage_key)


def enqueue_process_document(
    material_id: int, storage_key: str, *, queue: str = "high"
) -> None:
    """Ставит индексацию в очередь приоритета (`high` — живой пользователь, `bulk` — фон)."""
    target = "bulk" if str(queue or "").strip().lower() == "bulk" else "high"
    process_document.apply_async(args=[int(material_id), str(storage_key)], queue=target)


@celery_app.task(name="app.worker.process_pdf_file")
def process_pdf_file(material_id: int, storage_key: str) -> None:
    """Совместимость: в очереди Redis могли остаться задачи со старым именем."""
    _process(material_id, storage_key)
