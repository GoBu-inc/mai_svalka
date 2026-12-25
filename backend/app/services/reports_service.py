"""Жалобы на материалы и баг-репорты (Фаза 16).

Безопасный приём и авто-триаж без жёсткого удаления:

* лимит — скользящее окно 5/час и 25/сутки на анонимный `reporter_key` + IP;
* скриншот — только изображение по magic bytes, ≤ `REPORTS_MAX_ATTACHMENT_MB`,
  EXIF/GPS вычищаются через `ugc_photos.normalize_page` до заливки в MinIO;
* описание санитизируется `privacy.mask_contacts` (ПДн в тикет не попадают);
* `pii` — контакты в материале маскируются, тикет → `auto_fixed`, diff в лог;
* `trash`/`broken_file` — ≥2 жалоб от разных `reporter_key` ИЛИ (0 чанков +
  жалоба `trash` + эвристика шума) → материал в карантин `pending` (файл в
  MinIO цел), тикет → `auto_quarantined`;
* `duplicate` — подтверждение по ID из описания / совпавшему sha256 или dHash →
  карантин дубля, тикет → `auto_quarantined`;
* `wrong_meta` — остаётся `open` с пометкой для ночного классификатора;
* `bug_report` — тег подсистемы по `page_url`/тексту + сводка `/reports/export.md`.

Откат карантина (`restore_material=true`) восстанавливает `moderation_status`
из `auto_action_log` (старые значения сохраняются при каждом авто-действии).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from urllib.parse import urlparse

from .. import storage
from ..config import settings
from ..models import Material, MaterialFile, UserReport
from . import censorship, privacy
from .applicability_service import (
    acquire_material_lock_async,
    clear_material_applicability_async,
    refresh_material_applicability_async,
)
from .outbox import collect_file_minio_keys, stage_delete_minio_object
from .tg_identity import resolve_rate_limit_identity, tg_anon_token
from .ugc_limits import SlidingWindowLimiter
from .ugc_photos import normalize_page
from .ugc_validation import KIND_IMAGE, UgcRejected, detect_kind, probe_image

KINDS = ("material_report", "bug_report")
CATEGORIES = (
    "trash",
    "wrong_meta",
    "pii",
    "duplicate",
    "broken_file",
    "ui_bug",
    "search_bug",
    "upload_bug",
    "other",
)
BUG_CATEGORIES = frozenset({"ui_bug", "search_bug", "upload_bug", "other"})
MATERIAL_CATEGORIES = frozenset({"trash", "wrong_meta", "pii", "duplicate", "broken_file", "other"})
STATUSES = ("open", "auto_fixed", "auto_quarantined", "resolved", "dismissed")
ACTIVE_STATUSES = ("open", "auto_quarantined")
#: Порог «≥ N жалоб от разных reporter_key» для авто-карантина (trash/broken_file).
QUARANTINE_REPORTER_THRESHOLD = 2

MAX_DESCRIPTION = 4000
MAX_PAGE_URL = 500
MAX_META_JSON = 4000
MAX_CONSOLE_ERRORS = 10

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_DANGEROUS_SCHEMES = ("javascript:", "data:", "vbscript:", "file:")
_REPORT_REFUSAL_MESSAGE = (
    "Обращение отклонено: описание содержит запрещённый контент, "
    "оскорбительные выражения, подозрительные ссылки или попытку обойти правила."
)
_LOCAL_REPORT_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

report_rate_limiter = SlidingWindowLimiter(
    per_window=settings.reports_rate_per_hour,
    window_seconds=3600,
    per_day=settings.reports_rate_per_day,
    namespace="reports",
)

_DUPLICATE_ID_RE = re.compile(
    r"(?:/m/|#|id\s*[=:]\s*|№\s*|материал\w*\s*№?\s*|дубл\w*[^0-9]{0,20})(\d{1,9})",
    re.IGNORECASE,
)
_NOISE_MARKERS = (
    "реклама",
    "купить",
    "скидк",
    "промокод",
    "подслушано",
    "знакомств",
    "анекдот",
    "мем",
    "розыгрыш",
    "казино",
    "ставки",
    "новости",
)
_NOISE_TITLE_RE = re.compile(
    r"^(?:scan|img|image|dsc|photo|doc|document|file|untitled|без\s+названия"
    r"|учебн\w*\s+материал\w*|материал\w*)[\s_\-.№#]*\d*$",
    re.IGNORECASE,
)
#: Маркеры авто-собранного фото/скана (`ugc_photos.photo_tags`).
_PHOTO_TAGS = frozenset({"photo-material", "scan-material"})
#: Маркер страниц в заголовке (`[Фото, N стр.]` / `[Скан, N стр.]`).
_PHOTO_TITLE_RE = re.compile(r"\[(?:фото|скан)", re.IGNORECASE)
#: Авто-описание фото-материала (`ugc_photos.photo_description`) — без смысловых слов.
_AUTO_PHOTO_DESCRIPTION_RE = re.compile(
    r"^(?:открытый\s+студенческий\s+архив\s+маи[\s.,:;-]*)?"
    r"(?:фотоматериал|скан)\s+из\s+\d+\s+стр\.",
    re.IGNORECASE,
)


def reporter_key_for(request: Any, ip: str | None) -> str:
    """Анонимный ключ жалобщика: `verified_tg` HMAC (приоритет), иначе `anon_token`, иначе IP."""
    identity = resolve_rate_limit_identity(request, ip=ip)
    if identity.is_verified_tg and identity.tg_user_id is not None:
        basis = tg_anon_token(identity.tg_user_id)
    else:
        cookies = getattr(request, "cookies", {}) or {}
        raw = str(cookies.get("anon_token") or "").strip()
        basis = raw if raw else str(ip or "anonymous")
    digest = hashlib.sha256(f"reports:{basis}".encode()).hexdigest()[:32]
    return f"rk:{digest}"


def _allowed_report_hosts() -> set[str]:
    hosts = set(_LOCAL_REPORT_HOSTS)
    configured = str(getattr(settings, "public_web_url", "") or "").strip()
    if configured:
        try:
            host = (urlparse(configured).hostname or "").lower()
            if host:
                hosts.add(host)
        except ValueError:
            pass
    return hosts


def validate_report_description(value: Any) -> str | None:
    """Проверяет текст жалобы до записи в БД/MinIO (W1-03, P2-16).

    Возвращает текст отказа (для HTTP `422`) при жёстком блоке, мате, спам-ссылках,
    сторонних неизвестных ссылках или jailbreak; иначе `None`.
    """
    raw = str(value or "").replace("\x00", "").strip()[:MAX_DESCRIPTION]
    if not raw:
        return None
    verdict = censorship.check_text(raw)
    if (
        verdict.action in (censorship.ACTION_REJECT, censorship.ACTION_PENDING)
        or censorship.PROFANITY_CATEGORY in verdict.categories
        or censorship.detect_jailbreak(raw)
    ):
        return _REPORT_REFUSAL_MESSAGE
    links = censorship.classify_links(raw)
    allowed_hosts = _allowed_report_hosts()
    external_unknown = [
        host for host in links["unknown"] if str(host or "").lower() not in allowed_hosts
    ]
    if links["blocked"] or links["phishing"] or external_unknown:
        return _REPORT_REFUSAL_MESSAGE
    return None


def _sanitize_meta_str(value: Any, limit: int) -> str:
    cleaned = _CONTROL_CHARS_RE.sub("", str(value or "")).strip()
    if not cleaned:
        return ""
    masked = censorship.censor_mask(privacy.mask_contacts(cleaned))
    return masked.replace("\x00", "").strip()[:limit]


def sanitize_page_url(value: Any) -> str | None:
    """Очищает `page_url`: без управляющих символов, опасных схем, спама и ПДн."""
    cleaned = _CONTROL_CHARS_RE.sub("", str(value or "")).strip()
    if not cleaned:
        return None
    lowered = cleaned.lower()
    if lowered.startswith(_DANGEROUS_SCHEMES):
        return None
    if not (
        lowered.startswith(("http://", "https://"))
        or (cleaned.startswith("/") and not cleaned.startswith("//"))
    ):
        return None
    verdict = censorship.check_text(cleaned)
    if (
        verdict.action in (censorship.ACTION_REJECT, censorship.ACTION_PENDING)
        or censorship.PROFANITY_CATEGORY in verdict.categories
    ):
        return None
    links = censorship.classify_links(cleaned)
    if links["blocked"] or links["phishing"]:
        return None
    masked = censorship.censor_mask(privacy.mask_contacts(cleaned)).replace("\x00", "").strip()
    return masked[:MAX_PAGE_URL] or None


def sanitize_description(value: Any) -> str:
    """Описание тикета: ПДн студента → `[скрыто]`, мат → `[***]`, без NUL."""
    raw = str(value or "").replace("\x00", "").strip()[:MAX_DESCRIPTION]
    cleaned = censorship.censor_mask(privacy.sanitize_student_pii(raw))
    return cleaned.replace("\x00", "").strip()[:MAX_DESCRIPTION]


def _clip(value: Any, limit: int) -> str:
    return _sanitize_meta_str(value, limit)


def sanitize_client_meta(payload: Any) -> dict[str, Any]:
    """`client_meta` → безопасный компактный dict (viewport/user_agent/console_errors)."""
    if isinstance(payload, str) and payload.strip():
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            payload = {}
    if not isinstance(payload, dict):
        return {}

    result: dict[str, Any] = {}
    viewport = payload.get("viewport")
    if isinstance(viewport, dict):
        width = viewport.get("width")
        height = viewport.get("height")
        if isinstance(width, (int, float)) and isinstance(height, (int, float)):
            result["viewport"] = {"width": int(width), "height": int(height)}
    elif isinstance(viewport, (int, float)):
        result["viewport"] = int(viewport)
    elif isinstance(viewport, str) and viewport.strip():
        cleaned_vp = _clip(viewport, 80)
        if cleaned_vp:
            result["viewport"] = cleaned_vp

    user_agent = payload.get("user_agent")
    if user_agent:
        cleaned_ua = _clip(user_agent, 300)
        if cleaned_ua:
            result["user_agent"] = cleaned_ua

    screen = payload.get("screen")
    if isinstance(screen, (int, float)):
        result["screen"] = int(screen)

    console = payload.get("console_errors")
    if isinstance(console, list):
        cleaned = [
            item_clean
            for item in console[:MAX_CONSOLE_ERRORS]
            if (item_clean := _clip(item, 200))
        ]
        if cleaned:
            result["console_errors"] = cleaned

    for key in ("locale", "platform", "app_version"):
        if payload.get(key):
            cleaned_val = _clip(payload.get(key), 80)
            if cleaned_val:
                result[key] = cleaned_val

    # Суммарный предохранитель: слишком большой JSON урезаем до viewport+UA.
    if len(json.dumps(result, ensure_ascii=False)) > MAX_META_JSON:
        result = {key: result[key] for key in ("viewport", "user_agent") if key in result}
    return result


async def save_attachment(data: bytes, filename: str | None) -> str:
    """Проверяет скриншот (magic bytes, размер, image-бомба), чистит EXIF, кладёт в MinIO."""
    limit = max(1, int(settings.reports_max_attachment_mb)) * 1024 * 1024
    if not data:
        raise UgcRejected(415, "Пустой файл скриншота.")
    if len(data) > limit:
        raise UgcRejected(413, f"Скриншот больше {settings.reports_max_attachment_mb} МБ.")
    if detect_kind(data, filename) != KIND_IMAGE:
        raise UgcRejected(415, "Прикрепить можно только изображение (JPG, PNG, WebP).")
    probe_image(data)
    try:
        cleaned = normalize_page(data, max_side=max(400, int(settings.ugc_photo_max_side)))
    except Exception as exc:  # noqa: BLE001 — битые байты
        raise UgcRejected(415, "Не удалось обработать изображение.") from exc
    key = f"reports/{uuid.uuid4().hex}.jpg"
    await asyncio.to_thread(storage.upload, key, cleaned, "image/jpeg")
    return key


def looks_like_noise(title: str | None, description: str | None) -> bool:
    """Эвристика «не-учебный шум» для одиночной жалобы `trash` без чанков."""
    text_value = f"{title or ''} {description or ''}".strip().lower()
    if not text_value:
        return True
    if any(marker in text_value for marker in _NOISE_MARKERS):
        return True
    return bool(_NOISE_TITLE_RE.match(str(title or "").strip()))


def auto_photo_without_text(material: Material) -> bool:
    """Фото/скан без OCR-текста и без смысловых метаданных (K-4, вариант C).

    Условия: материал собран из фото/сканов (тег `photo-material`/`scan-material`
    или маркер `[Фото…]`/`[Скан…]` в заголовке) И описание пустое либо совпадает
    с авто-шаблоном «Фотоматериал из N стр., текст распознаётся автоматически
    (OCR)». Легитимный «скан без текста» с осмысленным названием под правило
    не попадает — для него остаётся порог «≥2 жалобы от разных ключей».
    """
    tags = {str(tag).lower() for tag in (material.tags or [])}
    if not (tags & _PHOTO_TAGS or _PHOTO_TITLE_RE.search(str(material.title or ""))):
        return False
    description = str(material.description or "").strip()
    if not description:
        return True
    return bool(_AUTO_PHOTO_DESCRIPTION_RE.match(description))


def bug_subsystem(page_url: str | None, description: str | None, category: str) -> str:
    """Тег подсистемы для баг-репорта по категории, URL и тексту."""
    if category == "search_bug":
        return "search"
    if category == "upload_bug":
        return "upload"
    url = str(page_url or "").lower()
    text_value = str(description or "").lower()
    if "/upload" in url or "загруз" in text_value:
        return "upload"
    if "/library" in url or "/search" in url or "поиск" in text_value or "фильтр" in text_value:
        return "search"
    if "/tree" in url or "дерев" in text_value:
        return "tree"
    if "/forum" in url:
        return "forum"
    if "/ai" in url:
        return "ai"
    if "/teachers" in url or "/m/" in url or "материал" in text_value:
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


def report_to_dict(report: UserReport, material_title: str | None = None) -> dict[str, Any]:
    """Публичное представление тикета (для админки, бота и export.md)."""
    payload: dict[str, Any] = {
        "id": report.id,
        "kind": report.kind,
        "material_id": report.material_id,
        "material_title": material_title,
        "category": report.category,
        "description": report.description or "",
        "page_url": report.page_url,
        "client_meta": report.client_meta,
        "attachment_key": report.attachment_key,
        "reporter_key": report.reporter_key,
        "status": report.status,
        "resolution_note": report.resolution_note,
        "auto_action_log": report.auto_action_log,
        "created_at": report.created_at.isoformat() if report.created_at else None,
        "updated_at": report.updated_at.isoformat() if report.updated_at else None,
    }
    return payload


def user_message(report: UserReport) -> str:
    """Честный ответ пользователю: что именно сделала система."""
    if report.kind == "bug_report":
        return "Спасибо! Отчёт о баге отправлен разработчику."
    if report.status == "auto_quarantined":
        return "Спасибо! Материал временно скрыт до проверки администратором."
    if report.status == "auto_fixed":
        return "Спасибо! Контакты в материале замаскированы автоматически."
    return "Спасибо! Жалоба отправлена на проверку."


async def _chunk_count(db: AsyncSession, material_id: int) -> int:
    value = (
        await db.execute(
            text("SELECT count(*) FROM document_chunks WHERE material_id = :m"),
            {"m": material_id},
        )
    ).scalar_one()
    return int(value or 0)


def _quarantine_log(material: Material, reason: str) -> dict[str, Any]:
    """Лог авто-карантина: сохраняет старые значения для отката."""
    return {
        "action": "quarantine",
        "material_id": material.id,
        "old_moderation_status": material.moderation_status or "approved",
        "old_moderation_note": material.moderation_note,
        "reason": reason,
    }


async def _set_quarantined(
    db: AsyncSession,
    report: UserReport,
    material: Material,
    reason: str,
    trigger: str,
    extra: dict[str, Any] | None = None,
) -> None:
    """Мягкий карантин: `pending` (скрыт из каталога/поиска), файл в MinIO цел."""
    await acquire_material_lock_async(db, int(material.id))
    log = _quarantine_log(material, reason)
    log["trigger"] = trigger
    if extra:
        log.update(extra)
    material.moderation_status = "pending"
    material.moderation_note = f"auto-quarantine: {reason}"[:500]
    material.moderated_at = datetime.now(timezone.utc)
    report.status = "auto_quarantined"
    report.resolution_note = reason[:500]
    report.auto_action_log = log
    await db.flush()
    await clear_material_applicability_async(db, int(material.id))
    await db.execute(
        update(UserReport)
        .where(
            UserReport.material_id == material.id,
            UserReport.id != report.id,
            UserReport.status == "open",
            UserReport.category.in_(("trash", "broken_file", "duplicate")),
        )
        .values(
            status="auto_quarantined",
            resolution_note="Материал отправлен в карантин по связанной жалобе",
        )
    )


async def _triage_pii(db: AsyncSession, report: UserReport, material: Material) -> None:
    """Маскирует контакты/паспорт в title/description; если что-то замаскировано → `auto_fixed`.

    Пакет F1: усиленный детектор ПДн (`ugc_audit.mask_pii`: телефон/e-mail/
    паспорт) — типовые жалобы обрабатываются автоматически, без админа.
    """
    from .ugc_audit import mask_pii

    changes: dict[str, Any] = {}
    masked_count = 0
    for field in ("title", "description"):
        old = str(getattr(material, field) or "")
        new = privacy.sanitize_student_pii(old)
        new, found = mask_pii(new)
        if new != old:
            setattr(material, field, new)
            changes[field] = True
            masked_count += max(1, len(found) if isinstance(found, (list, tuple, set, dict)) else int(bool(found)))
    if not changes:
        report.auto_action_log = {"action": "pii_not_found"}
        return
    await db.flush()
    from .tsvector import search_tsv_source

    await db.execute(
        text(
            "UPDATE materials SET search_tsv = to_tsvector('russian', :tsv_text) "
            "WHERE id = :id"
        ),
        {
            "id": material.id,
            "tsv_text": search_tsv_source(
                material.title, material.description, material.discipline
            ),
        },
    )
    report.status = "auto_fixed"
    report.resolution_note = "Контакты в материале замаскированы автоматически"
    report.auto_action_log = {
        "action": "pii_masked",
        "material_id": material.id,
        "fields_masked": list(changes.keys()),
        "masked_count": masked_count,
    }


async def _minio_problems(material_id: int) -> tuple[int, list[str]]:
    """Пакет F1: проверка файлов материала в MinIO (наличие, ненулевой размер).

    Возвращает `(количество файлов, список проблем)`. Клиент MinIO синхронный
    — каждый вызов уводится в поток (`asyncio.to_thread`).
    """
    rows = (
        await _db_select_files(material_id)
    )
    if not rows:
        return 0, ["нет файлов в материале"]
    problems: list[str] = []
    for file_row in rows:
        file_id = int(file_row["id"])
        key = str(file_row["storage_key"] or "")
        expected = int(file_row["size"] or 0)
        if not key:
            problems.append(f"пустой storage_key (file_id={file_id})")
            continue
        try:
            stat = await asyncio.to_thread(
                storage.client().stat_object, settings.minio_bucket, key
            )
        except Exception as exc:  # noqa: BLE001 — объекта нет в MinIO
            problems.append(f"нет объекта file_id={file_id} ({type(exc).__name__})")
            continue
        actual = int(getattr(stat, "size", 0) or 0)
        if actual <= 0:
            problems.append(f"объект пустой file_id={file_id}")
        elif expected and actual != expected:
            problems.append(f"размер {actual} != {expected} (file_id={file_id})")
    return len(rows), problems


async def _db_select_files(material_id: int) -> list[dict[str, Any]]:
    """Строки `material_files` материала (через глобальный engine-сеанс)."""
    from ..db import SessionLocal

    async with SessionLocal() as session:
        result = await session.execute(
            text(
                "SELECT id, storage_key, size FROM material_files "
                "WHERE material_id = :m ORDER BY id"
            ),
            {"m": material_id},
        )
        return [dict(row) for row in result.mappings().all()]


async def _triage_broken_file(
    db: AsyncSession, report: UserReport, material: Material
) -> None:
    """Пакет F1: жалоба «битый/недоступный файл» → проверка MinIO и автодействие.

    Объект отсутствует/пустой/размер не совпадает → материал скрывается
    (карантин) и жалоба закрывается (`auto_quarantined`). Файл на месте →
    жалоба автоматически закрывается (`dismissed`, без действий модератора).
    """
    file_count, problems = await _minio_problems(int(material.id))
    if problems:
        await _set_quarantined(
            db,
            report,
            material,
            f"broken_file: {problems[0]}",
            "minio_check",
            {"files": file_count, "problems": problems[:10]},
        )
        return
    report.status = "dismissed"
    report.resolution_note = "Файл доступен в хранилище (проверено автоматически)"
    report.auto_action_log = {
        "action": "broken_file_ok",
        "material_id": material.id,
        "files": file_count,
    }


async def _triage_abuse(
    db: AsyncSession, report: UserReport, material: Material
) -> bool:
    """Пакет F1: усиленный прогон цензуры и ПДн для жалоб `trash`/`other`/`pii`.

    * жёсткий блок (18+/казино/нарко/угрозы) в заголовке/описании → скрытие
      материала + жалоба `auto_quarantined`;
    * мат → маскирование `[***]` и жалоба `auto_fixed`;
    * ПДн (телефон/e-mail/паспорт) → маскирование и `auto_fixed`.

    Возвращает `True`, если авто-действие выполнено.
    """
    from .censorship import ACTION_MASK, check_text, censor_mask, PROFANITY_CATEGORY
    from .ugc_audit import mask_pii

    fields = {
        "title": str(material.title or ""),
        "description": str(material.description or ""),
    }
    for name, value in fields.items():
        verdict = check_text(value)
        if verdict.action == "reject" and verdict.hard_blocked:
            await _set_quarantined(
                db,
                report,
                material,
                f"censorship: {','.join(verdict.categories) or 'hard_block'}",
                "abuse_check",
                {"field": name, "categories": list(verdict.categories)},
            )
            return True
    changes: dict[str, Any] = {}
    masked_count = 0
    for name, value in fields.items():
        masked = censor_mask(value)
        soft = check_text(value, mask_profanity=True)
        if soft.action == ACTION_MASK and PROFANITY_CATEGORY in soft.categories:
            masked = soft.cleaned_text
        masked, found = mask_pii(masked)
        if masked != value:
            setattr(material, name, masked)
            changes[name] = True
            masked_count += max(1, len(found) if isinstance(found, (list, tuple, set, dict)) else int(bool(found)))
    if not changes:
        return False
    await db.flush()
    from .tsvector import search_tsv_source

    await db.execute(
        text(
            "UPDATE materials SET search_tsv = to_tsvector('russian', :tsv_text) "
            "WHERE id = :id"
        ),
        {
            "id": material.id,
            "tsv_text": search_tsv_source(
                material.title, material.description, material.discipline
            ),
        },
    )
    report.status = "auto_fixed"
    report.resolution_note = "Мат/ПДн в материале замаскированы автоматически"
    report.auto_action_log = {
        "action": "abuse_masked",
        "material_id": material.id,
        "fields_masked": list(changes.keys()),
        "masked_count": masked_count,
    }
    return True


async def _triage_trash(db: AsyncSession, report: UserReport, material: Material) -> None:
    """`trash`/`broken_file`: порог разных жалоб или 0 чанков + шум → карантин."""
    await db.flush()
    reporter_count = int(
        (
            await db.execute(
                text(
                    "SELECT count(DISTINCT reporter_key) FROM user_reports "
                    "WHERE material_id = :m AND category IN ('trash', 'broken_file') "
                    "AND status <> 'dismissed'"
                ),
                {"m": material.id},
            )
        ).scalar_one()
        or 0
    )
    chunks = await _chunk_count(db, material.id)
    zero_chunk_noise = (
        report.category == "trash"
        and chunks == 0
        and (
            looks_like_noise(material.title, material.description)
            # K-4 (вариант C): фото/скан без OCR-текста и без смыслового описания
            # скрываем сразу — пользы в каталоге нет, а жалоба уже есть.
            or auto_photo_without_text(material)
        )
    )
    if reporter_count >= QUARANTINE_REPORTER_THRESHOLD or zero_chunk_noise:
        trigger = (
            "reporter_threshold"
            if reporter_count >= QUARANTINE_REPORTER_THRESHOLD
            else "zero_chunks_noise"
        )
        await _set_quarantined(
            db,
            report,
            material,
            f"{report.category}: жалобы пользователей ({reporter_count})",
            trigger,
            {"reporter_count": reporter_count, "chunk_count": chunks},
        )
        return
    report.auto_action_log = {
        "action": "awaiting_more_reports",
        "reporter_count": reporter_count,
        "chunk_count": chunks,
    }


async def _triage_duplicate(db: AsyncSession, report: UserReport, material: Material) -> None:
    """`duplicate`: ID дубля в описании либо совпавший sha256/dHash → карантин дубля."""
    target_id = _duplicate_target_from_text(report.description)
    duplicate_of: int | None = None
    reason = ""
    if target_id and target_id != material.id:
        target = await db.get(Material, target_id)
        if target is not None and target.moderation_status == "approved":
            duplicate_of = int(target.id)
            reason = f"duplicate of #{target.id}"
    if duplicate_of is None:
        row = (
            await db.execute(
                text(
                    "SELECT other.material_id FROM material_files mine "
                    "JOIN material_files other ON other.file_hash = mine.file_hash "
                    "AND other.material_id <> mine.material_id "
                    "JOIN materials tm ON tm.id = other.material_id "
                    "AND tm.moderation_status = 'approved' "
                    "WHERE mine.material_id = :m AND mine.file_hash IS NOT NULL LIMIT 1"
                ),
                {"m": material.id},
            )
        ).first()
        if row:
            duplicate_of = int(row[0])
            reason = f"duplicate sha256 with #{duplicate_of}"
    if duplicate_of is None:
        row = (
            await db.execute(
                text(
                    "SELECT p2.material_id FROM material_phashes p1 "
                    "JOIN material_phashes p2 ON p2.phash = p1.phash "
                    "AND p2.material_id <> p1.material_id "
                    "JOIN materials tm ON tm.id = p2.material_id "
                    "AND tm.moderation_status = 'approved' "
                    "WHERE p1.material_id = :m LIMIT 1"
                ),
                {"m": material.id},
            )
        ).first()
        if row:
            duplicate_of = int(row[0])
            reason = f"duplicate dhash with #{duplicate_of}"
    if duplicate_of is not None and duplicate_of != material.id:
        await _set_quarantined(
            db, report, material, reason, "duplicate", {"duplicate_of": duplicate_of}
        )
        return
    report.auto_action_log = {
        "action": "duplicate_not_confirmed",
        "suggested_id": None,
    }


async def triage_report(db: AsyncSession, report: UserReport) -> None:
    """Безопасный авто-триаж нового тикета (вызывать после `flush`).

    Пакет F1: типовые жалобы обрабатываются автоматически —
    `broken_file` (проверка MinIO → скрытие/закрытие), `pii`/`trash`/`other`
    (усиленный прогон цензуры + детектор ПДн → маскирование или снятие с
    публикации), `duplicate` (карантин дубля), `trash` (порог ≥2 жалоб).
    """
    if report.kind == "bug_report":
        subsystem = bug_subsystem(report.page_url, report.description, report.category)
        report.auto_action_log = {"action": "bug_tagged", "subsystem": subsystem}
        return
    if report.material_id is None:
        report.auto_action_log = {"action": "material_missing"}
        return
    material = await db.get(Material, report.material_id)
    if material is None:
        report.auto_action_log = {"action": "material_missing"}
        return
    if report.category == "broken_file":
        await _triage_broken_file(db, report, material)
    elif report.category == "pii":
        await _triage_pii(db, report, material)
        if report.status == "auto_fixed":
            return
        # ПДн в метаданных не нашлись — усиленный прогон цензуры/ПДн.
        if await _triage_abuse(db, report, material):
            return
    elif report.category == "trash":
        if await _triage_abuse(db, report, material):
            return
        await _triage_trash(db, report, material)
    elif report.category == "duplicate":
        await _triage_duplicate(db, report, material)
    elif report.category == "wrong_meta":
        report.auto_action_log = {
            "action": "queued_for_classifier",
            "hint": (report.description or "")[:200],
        }
    elif report.category == "other":
        if await _triage_abuse(db, report, material):
            return
        report.auto_action_log = {"action": "queued_for_moderator"}
    else:
        report.auto_action_log = {"action": "queued_for_moderator"}


async def delete_material_files(db: AsyncSession, material_id: int) -> int:
    """Удаляет `material_files`, чанки и dHash и ставит удаление всех MinIO-объектов в `outbox_events`."""
    files = (
        await db.execute(select(MaterialFile).where(MaterialFile.material_id == material_id))
    ).scalars().all()
    primary_keys, aux_keys = collect_file_minio_keys(files)
    all_keys = primary_keys + aux_keys
    for key in all_keys:
        await stage_delete_minio_object(
            db,
            storage_key=key,
            material_id=material_id,
            reason="report_delete_material",
        )
    await db.execute(delete(MaterialFile).where(MaterialFile.material_id == material_id))
    await db.execute(
        text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": material_id}
    )
    await db.execute(
        text("UPDATE materials SET chunk_count = 0 WHERE id = :m"), {"m": material_id}
    )
    await db.execute(
        text("DELETE FROM material_phashes WHERE material_id = :m"), {"m": material_id}
    )
    return len(primary_keys)


async def resolve_report(
    db: AsyncSession,
    report: UserReport,
    *,
    status: str,
    note: str = "",
    restore_material: bool = False,
    delete_material: bool = False,
    quarantine_material: bool = False,
) -> UserReport:
    """Решение админа: закрыть/отклонить тикет, вернуть из карантина/скрыть материал.

    `quarantine_material=True` — ручной карантин (`pending`) с сохранением прежних
    значений в `auto_action_log` (потом можно вернуть кнопкой «↩️ Вернуть»).
    """
    if status not in ("resolved", "dismissed"):
        raise ValueError("status must be 'resolved' or 'dismissed'")

    resolution: dict[str, Any] = {
        "status": status,
        "note": note[:1000],
        "at": datetime.now(timezone.utc).isoformat(),
    }
    if (restore_material or delete_material or quarantine_material) and report.material_id:
        await acquire_material_lock_async(db, int(report.material_id))
        material = await db.get(Material, report.material_id)
        if material is not None:
            log = dict(report.auto_action_log or {})
            if quarantine_material and (material.moderation_status or "approved") != "pending":
                log.update(
                    {
                        "action": "quarantine",
                        "material_id": material.id,
                        "old_moderation_status": material.moderation_status or "approved",
                        "old_moderation_note": material.moderation_note,
                        "trigger": "admin",
                        "reason": (note or "Карантин по жалобе")[:200],
                    }
                )
                material.moderation_status = "pending"
                material.moderation_note = (note or "Карантин по жалобе")[:500]
                material.moderated_at = datetime.now(timezone.utc)
                resolution["quarantined"] = True
            if restore_material:
                original = str(log.get("old_moderation_status") or "approved")
                if original not in ("pending", "approved", "rejected"):
                    original = "approved"
                material.moderation_status = original
                material.moderation_note = log.get("old_moderation_note")
                material.moderated_at = None
                resolution["restored_to"] = original
            if delete_material:
                resolution["deleted_objects"] = await delete_material_files(
                    db, material.id
                )
                material.moderation_status = "rejected"
                material.moderation_note = (note or "Удалено по жалобе")[:500]
                material.moderated_at = datetime.now(timezone.utc)
                material.chunk_count = 0
                material.centroid_embedding = None
                material.indexing_notice_code = None
            log["resolution"] = resolution
            report.auto_action_log = log
            await db.flush()
            if delete_material:
                await clear_material_applicability_async(
                    db, int(material.id), clear_centroid=True
                )
            elif (material.moderation_status or "approved") == "approved":
                await refresh_material_applicability_async(
                    db, int(material.id), recompute_centroid=None
                )
            else:
                await clear_material_applicability_async(db, int(material.id))

    report.status = status
    report.resolution_note = (note or report.resolution_note or "")[:1000] or None
    await db.flush()
    return report


def _md_escape(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


async def export_markdown(db: AsyncSession) -> str:
    """Компактная сводка открытых багов и жалоб для разработчика (`GET /reports/export.md`)."""
    rows = (
        await db.execute(
            select(UserReport)
            .where(UserReport.status.in_(("open", "auto_quarantined", "auto_fixed")))
            .order_by(UserReport.created_at.desc(), UserReport.id.desc())
            .limit(200)
        )
    ).scalars().all()

    material_ids = {int(row.material_id) for row in rows if row.material_id}
    titles: dict[int, str] = {}
    if material_ids:
        pairs = (
            await db.execute(
                select(Material.id, Material.title).where(Material.id.in_(material_ids))
            )
        ).all()
        titles = {int(mid): str(title or "") for mid, title in pairs}

    lines = ["# Сводка открытых жалоб и баг-репортов", ""]
    lines.append(f"Обновлено: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append("")

    bugs = [row for row in rows if row.kind == "bug_report"]
    material_reports = [row for row in rows if row.kind == "material_report"]

    lines.append("## Баг-репорты")
    if not bugs:
        lines.append("_нет открытых баг-репортов_")
    else:
        groups: dict[str, list[UserReport]] = {}
        for row in bugs:
            log = row.auto_action_log if isinstance(row.auto_action_log, dict) else {}
            subsystem = str(log.get("subsystem") or "ui")
            groups.setdefault(subsystem, []).append(row)
        for subsystem in sorted(groups):
            lines.append("")
            lines.append(f"### {subsystem}")
            for row in groups[subsystem]:
                tail = f" — {_md_escape(row.page_url)}" if row.page_url else ""
                lines.append(
                    f"- #{row.id} [{row.status}] {row.category}: "
                    f"{_md_escape(row.description)[:300]}{tail}"
                )

    lines.append("")
    lines.append("## Жалобы на материалы")
    if not material_reports:
        lines.append("_нет открытых жалоб_")
    else:
        for row in material_reports:
            title = _md_escape(titles.get(int(row.material_id or 0), ""))[:120]
            target = f" — материал #{row.material_id} «{title}»" if row.material_id else ""
            lines.append(
                f"- #{row.id} [{row.status}] {row.category}{target}: "
                f"{_md_escape(row.description)[:300]}"
            )
    lines.append("")
    return "\n".join(lines)



