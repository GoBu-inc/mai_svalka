"""Отправка одобренного файла в библиотеку через существующий пайплайн backend.

Файл передаётся потоком (файловый дескриптор), без чтения в память целиком.
"""
from __future__ import annotations

import atexit
import re
import threading
import time
from typing import Any, BinaryIO

import httpx

from .. import censorship, material_naming, pii_sanitizer, repository
from ..logging_setup import get_logger
from ..settings import Settings

logger = get_logger("pipeline.materials")

_DEFAULT_HTTPX_CLIENT = httpx.Client
_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None


def _shared_client() -> httpx.Client:
    """Потокобезопасный пул `httpx.Client` для отправки материалов в backend."""
    global _HTTP_CLIENT
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                timeout=180.0,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
        return _HTTP_CLIENT


def _close_shared_client() -> None:
    global _HTTP_CLIENT
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:  # noqa: BLE001
                pass
            _HTTP_CLIENT = None


atexit.register(_close_shared_client)

#: Пауза между проверками очереди индексации (сек).
QUEUE_POLL_SECONDS = 7.0
#: Максимум ожидания, пока `worker` разгребёт очередь (сек): 15 минут.
QUEUE_WAIT_TIMEOUT = 900.0


def wait_for_worker_slot(
    settings: Settings,
    *,
    max_processing: int | None = None,
    timeout: float = QUEUE_WAIT_TIMEOUT,
    pause: float = QUEUE_POLL_SECONDS,
    deadline: float | None = None,
) -> int:
    """Ждёт, пока в индексации останется меньше `max_processing` файлов.

    Защита RAM: реальный PDF пособия МАИ даёт 500–900 чанков и заметный пик
    памяти у `worker`. Заливать сотни файлов залпом нельзя — держим очередь
    короткой и разбираем её последовательно.
    """
    limit = max(1, max_processing or settings.max_processing_materials)
    local_deadline = time.monotonic() + max(0.0, timeout)
    if deadline is not None:
        local_deadline = min(local_deadline, float(deadline))
    if time.monotonic() >= local_deadline:
        logger.info("wait_for_worker_slot: бюджет времени исчерпан — выхожу без ожидания")
        return 0
    while True:
        try:
            pending = repository.count_processing_materials()
        except Exception as exc:  # noqa: BLE001 — сбой БД не должен рвать сбор
            logger.warning("Не удалось проверить очередь индексации: %s", exc)
            return 0
        if pending < limit:
            return pending
        if time.monotonic() >= local_deadline:
            logger.warning(
                "Очередь индексации всё ещё занята (%s файлов) — продолжаю по таймауту/бюджету",
                pending,
            )
            return pending
        remaining = max(0.0, local_deadline - time.monotonic())
        logger.info(
            "В очереди индексации %s файлов (лимит %s) — пауза %.0f c", pending, limit, min(pause, remaining)
        )
        time.sleep(min(pause, remaining))


def ingest_file(
    settings: Settings,
    *,
    fileobj: BinaryIO,
    filename: str,
    mime: str,
    title: str,
    description: str,
    discipline: str,
    institute: str,
    course: int | None,
    teacher: str,
    db_type: str,
    source_url: str | None = None,
    sha256: str,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
    is_anonymous_source: bool = False,
    tags: list[str] | None = None,
    original_sha256: str | None = None,
    quarantine_raw: bool = False,
    allow_profanity_override: bool = False,
    manual_override: bool = False,
) -> dict[str, Any] | None:
    effective_override = bool(allow_profanity_override or manual_override)
    # Фаза 14: контакты (телефон, почта, `t.me`, `@ник`, номер студбилета) не
    # попадают в БД, даже если источник их прислал. ФИО преподавателей,
    # маркеры `[Фото…]`/`[Скан…]` и официальные ресурсы МАИ не меняются.
    title, description = pii_sanitizer.sanitize_public_fields(
        title=title, description=description
    )
    # W0-02b (P1-23) / SCR-010: единый барьер цензуры до HTTP-отправки в backend.
    pre_verdict = censorship.check_parts(
        title,
        description,
        discipline,
        teacher,
        filename,
        mask_profanity=effective_override,
    )
    title_desc_verdict = censorship.check_parts(
        title,
        description,
        mask_profanity=effective_override,
    )
    has_spam = (
        censorship.SPAM_LINKS_CATEGORY in pre_verdict.categories
        or censorship.SPAM_LINKS_CATEGORY in title_desc_verdict.categories
    )
    blocked = (
        pre_verdict.action == censorship.ACTION_REJECT
        or (effective_override and has_spam)
        or (
            not effective_override
            and censorship.PROFANITY_CATEGORY in title_desc_verdict.categories
        )
    )
    if blocked:
        effective = (
            pre_verdict
            if pre_verdict.action == censorship.ACTION_REJECT or (effective_override and has_spam)
            else title_desc_verdict
        )
        category = censorship.hard_block_subcategory(effective)
        rule = effective.matches[0].rule if effective.matches else "reject"
        logger.warning(
            "Ingest отклонён цензурой (%s/%s) для %s",
            category,
            rule,
            filename,
        )
        return {
            "censored": True,
            "material_id": None,
            "category": category,
            "rule": rule,
            "reason": f"censored:{category}",
        }
    if effective_override and censorship.PROFANITY_CATEGORY in title_desc_verdict.categories:
        title = censorship.censor_mask(title)
        description = censorship.censor_mask(description)
    data = {
        "title": title[:300],
        "description": description[:2000],
        "discipline": discipline[:200],
        "institute": institute[:200],
        "teacher": teacher[:200],
        "type": db_type,
        "file_sha256": sha256,
    }
    clean_source_url = str(source_url or "").strip()
    if clean_source_url:
        data["source_url"] = clean_source_url[:1000]
    if manual_override:
        data["manual_override"] = "1"
    if tags:
        # Публичная маркировка фото/сканов (`photo-material`, `photo-pages-N`).
        cleaned = [
            re.sub(r"[^a-z0-9_-]+", "", str(tag).lower())[:32]
            for tag in tags
            if str(tag).strip()
        ]
        if cleaned:
            data["tags"] = ",".join(dict.fromkeys(cleaned))[:400]
    if is_anonymous_source:
        # Студенческий архив: backend поставит тег `anonymous-source` (worker
        # чистит текст перед записью чанков) и не добавит ссылку в описание.
        data["is_anonymous_source"] = "1"
    if original_sha256:
        data["original_sha256"] = str(original_sha256)[:64]
    if quarantine_raw:
        data["quarantine_raw"] = "1"
    norm_course = material_naming.normalize_course(course)
    if norm_course is not None:
        data["course"] = str(norm_course)
    # Явные ID дерева знаний (если scraper смог однозначно их определить).
    if institute_id:
        data["institute_id"] = str(institute_id)
    if subject_id:
        data["subject_id"] = str(subject_id)
    if teacher_id:
        data["teacher_id"] = str(teacher_id)

    fileobj.seek(0)
    files = {"file": (filename, fileobj, mime or "application/octet-stream")}

    try:
        if httpx.Client is _DEFAULT_HTTPX_CLIENT:
            response = _shared_client().post(
                settings.ingest_url,
                data=data,
                files=files,
                headers={"X-Ingest-Token": settings.ingest_token},
                timeout=180.0,
            )
        else:
            with httpx.Client(timeout=180) as client:
                response = client.post(
                    settings.ingest_url,
                    data=data,
                    files=files,
                    headers={"X-Ingest-Token": settings.ingest_token},
                )
    except httpx.HTTPError as exc:
        logger.warning("Ingest недоступен (%s): %s", settings.ingest_url, exc)
        return None

    if response.status_code == 451:
        raw_detail = ""
        code = "takedown_blocked"
        try:
            body = response.json()
            if isinstance(body, dict):
                raw_detail = str(body.get("detail") or "")
                code = str(body.get("code") or code)
        except ValueError:
            raw_detail = ""
        detail_text = raw_detail or response.text[:300]
        logger.info(
            "Ingest заблокирован takedown-реестром backend (HTTP 451, %s) для %s",
            code[:64],
            filename,
        )
        return {
            "takedown_blocked": True,
            "permanent_skip": True,
            "material_id": None,
            "code": code[:64],
            "reason": f"takedown_blocked:{code}"[:200],
            "detail": detail_text[:300],
            "status_code": 451,
        }

    if response.status_code == 422:
        raw_detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                raw_detail = str(body.get("detail") or "")
        except ValueError:
            raw_detail = ""
        raw_check = raw_detail or response.text[:300]
        if "censored:" in raw_check:
            match = re.search(r"censored:[^\s\"',;}]+", raw_check)
            marker = match.group(0) if match else "censored:reject"
            parts = marker.split(":")
            category = parts[1] if len(parts) > 1 and parts[1] else "reject"
            rule = parts[2] if len(parts) > 2 and parts[2] else "reject"
            logger.info(
                "Ingest отклонён шлюзом цензуры backend (HTTP 422, %s) для %s",
                marker[:120],
                filename,
            )
            return {
                "censored": True,
                "material_id": None,
                "category": category,
                "rule": rule,
                "reason": marker[:200],
                "status_code": 422,
            }

    if response.status_code >= 400:
        logger.warning("Ingest вернул HTTP %s: %s", response.status_code, response.text[:300])
        return None

    try:
        return response.json()
    except ValueError:
        return None
