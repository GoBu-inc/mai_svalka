"""Жалобы на материалы и баг-репорты: валидация, вложения, экспорт и фасад (Фаза F.1)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage
from ..config import settings
from ..models import Material, UserReport
from . import censorship, privacy, text_safety
from .reports_rollback import ReportsRollbackService, delete_material_files, resolve_report  # noqa: F401
from .reports_triage import (  # noqa: F401
    QUARANTINE_REPORTER_THRESHOLD, ReportsTriageService, auto_photo_without_text,
    bug_subsystem, inspect_material_files_minio, looks_like_noise,
    prepare_broken_file_snapshot, triage_report,
)
from .tg_identity import resolve_rate_limit_identity, tg_anon_token
from .ugc_limits import SlidingWindowLimiter
from .ugc_photos import normalize_page
from .ugc_validation import KIND_IMAGE, UgcRejected, detect_kind, probe_image

KINDS = ("material_report", "bug_report")
CATEGORIES = (
    "trash", "wrong_meta", "pii", "duplicate", "broken_file",
    "ui_bug", "search_bug", "upload_bug", "other",
)
BUG_CATEGORIES = frozenset({"ui_bug", "search_bug", "upload_bug", "other"})
MATERIAL_CATEGORIES = frozenset({"trash", "wrong_meta", "pii", "duplicate", "broken_file", "other"})
STATUSES = ("open", "auto_fixed", "auto_quarantined", "resolved", "dismissed")
ACTIVE_STATUSES = ("open", "auto_quarantined")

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


def reporter_key_for(request: Any, ip: str | None) -> str:
    identity = resolve_rate_limit_identity(request, ip=ip)
    if identity.is_verified_tg and identity.tg_user_id is not None:
        basis = tg_anon_token(identity.tg_user_id)
    else:
        cookies = getattr(request, "cookies", {}) or {}
        raw = str(cookies.get("anon_token") or "").strip()
        basis = raw if raw else str(ip or "anonymous")
    return f"rk:{hashlib.sha256(f'reports:{basis}'.encode()).hexdigest()[:32]}"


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
    raw = text_safety.strip_nul(value).strip()[:MAX_DESCRIPTION]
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
    external_unknown = [h for h in links["unknown"] if str(h or "").lower() not in allowed_hosts]
    if links["blocked"] or links["phishing"] or external_unknown:
        return _REPORT_REFUSAL_MESSAGE
    return None


def _sanitize_meta_str(value: Any, limit: int) -> str:
    cleaned = _CONTROL_CHARS_RE.sub("", text_safety.strip_nul(value)).strip()
    if not cleaned:
        return ""
    return text_safety.strip_nul(censorship.censor_mask(privacy.mask_contacts(cleaned))).strip()[:limit]


def sanitize_page_url(value: Any) -> str | None:
    cleaned = _CONTROL_CHARS_RE.sub("", text_safety.strip_nul(value)).strip()
    if not cleaned or cleaned.lower().startswith(_DANGEROUS_SCHEMES):
        return None
    lowered = cleaned.lower()
    if not (lowered.startswith(("http://", "https://")) or (cleaned.startswith("/") and not cleaned.startswith("//"))):
        return None
    verdict = censorship.check_text(cleaned)
    if verdict.action in (censorship.ACTION_REJECT, censorship.ACTION_PENDING) or censorship.PROFANITY_CATEGORY in verdict.categories:
        return None
    links = censorship.classify_links(cleaned)
    if links["blocked"] or links["phishing"]:
        return None
    return text_safety.strip_nul(censorship.censor_mask(privacy.mask_contacts(cleaned))).strip()[:MAX_PAGE_URL] or None


def sanitize_description(value: Any) -> str:
    raw = text_safety.strip_nul(value).strip()[:MAX_DESCRIPTION]
    return text_safety.strip_nul(censorship.censor_mask(privacy.sanitize_student_pii(raw))).strip()[:MAX_DESCRIPTION]


def _clip(value: Any, limit: int) -> str:
    return _sanitize_meta_str(value, limit)


def sanitize_client_meta(payload: Any) -> dict[str, Any]:
    if isinstance(payload, str) and payload.strip():
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            payload = {}
    if not isinstance(payload, dict):
        return {}
    result: dict[str, Any] = {}
    vp = payload.get("viewport")
    if isinstance(vp, dict) and isinstance(vp.get("width"), (int, float)) and isinstance(vp.get("height"), (int, float)):
        result["viewport"] = {"width": int(vp["width"]), "height": int(vp["height"])}
    elif isinstance(vp, (int, float)):
        result["viewport"] = int(vp)
    elif isinstance(vp, str) and vp.strip() and (c_vp := _clip(vp, 80)):
        result["viewport"] = c_vp
    if payload.get("user_agent") and (c_ua := _clip(payload.get("user_agent"), 300)):
        result["user_agent"] = c_ua
    if isinstance(payload.get("screen"), (int, float)):
        result["screen"] = int(payload["screen"])
    if isinstance(payload.get("console_errors"), list):
        cleaned = [c for item in payload["console_errors"][:MAX_CONSOLE_ERRORS] if (c := _clip(item, 200))]
        if cleaned:
            result["console_errors"] = cleaned
    for key in ("locale", "platform", "app_version"):
        if payload.get(key) and (c_val := _clip(payload.get(key), 80)):
            result[key] = c_val
    if len(json.dumps(result, ensure_ascii=False)) > MAX_META_JSON:
        result = {k: result[k] for k in ("viewport", "user_agent") if k in result}
    return result


async def save_attachment(data: bytes, filename: str | None) -> str:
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
    except Exception as exc:  # noqa: BLE001
        raise UgcRejected(415, "Не удалось обработать изображение.") from exc
    key = f"reports/{uuid.uuid4().hex}.jpg"
    await asyncio.to_thread(storage.upload, key, cleaned, "image/jpeg")
    return key


def report_to_dict(report: UserReport, material_title: str | None = None) -> dict[str, Any]:
    return {
        "id": report.id, "kind": report.kind, "material_id": report.material_id,
        "material_title": material_title, "category": report.category,
        "description": report.description or "", "page_url": report.page_url,
        "client_meta": report.client_meta, "attachment_key": report.attachment_key,
        "reporter_key": report.reporter_key, "status": report.status,
        "resolution_note": report.resolution_note, "auto_action_log": report.auto_action_log,
        "created_at": report.created_at.isoformat() if report.created_at else None,
        "updated_at": report.updated_at.isoformat() if report.updated_at else None,
    }


def user_message(report: UserReport) -> str:
    if report.kind == "bug_report":
        return "Спасибо! Отчёт о баге отправлен разработчику."
    if report.status == "auto_quarantined":
        return "Спасибо! Материал временно скрыт до проверки администратором."
    if report.status == "auto_fixed":
        return "Спасибо! Контакты в материале замаскированы автоматически."
    return "Спасибо! Жалоба отправлена на проверку."


def _md_escape(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


async def export_markdown(db: AsyncSession) -> str:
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
        pairs = (await db.execute(select(Material.id, Material.title).where(Material.id.in_(material_ids)))).all()
        titles = {int(mid): str(title or "") for mid, title in pairs}
    lines = ["# Сводка открытых жалоб и баг-репортов", "", f"Обновлено: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", "", "## Баг-репорты"]
    bugs = [row for row in rows if row.kind == "bug_report"]
    material_reports = [row for row in rows if row.kind == "material_report"]
    if not bugs:
        lines.append("_нет открытых баг-репортов_")
    else:
        groups: dict[str, list[UserReport]] = {}
        for row in bugs:
            log = row.auto_action_log if isinstance(row.auto_action_log, dict) else {}
            groups.setdefault(str(log.get("subsystem") or "ui"), []).append(row)
        for subsystem in sorted(groups):
            lines.extend(["", f"### {subsystem}"])
            for row in groups[subsystem]:
                tail = f" — {_md_escape(row.page_url)}" if row.page_url else ""
                lines.append(f"- #{row.id} [{row.status}] {row.category}: {_md_escape(row.description)[:300]}{tail}")
    lines.extend(["", "## Жалобы на материалы"])
    if not material_reports:
        lines.append("_нет открытых жалоб_")
    else:
        for row in material_reports:
            title = _md_escape(titles.get(int(row.material_id or 0), ""))[:120]
            target = f" — материал #{row.material_id} «{title}»" if row.material_id else ""
            lines.append(f"- #{row.id} [{row.status}] {row.category}{target}: {_md_escape(row.description)[:300]}")
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "ACTIVE_STATUSES", "BUG_CATEGORIES", "CATEGORIES", "KINDS", "MATERIAL_CATEGORIES",
    "MAX_CONSOLE_ERRORS", "MAX_DESCRIPTION", "MAX_META_JSON", "MAX_PAGE_URL",
    "QUARANTINE_REPORTER_THRESHOLD", "ReportsRollbackService", "ReportsTriageService",
    "STATUSES", "auto_photo_without_text", "bug_subsystem", "delete_material_files",
    "export_markdown", "inspect_material_files_minio", "looks_like_noise",
    "prepare_broken_file_snapshot", "report_rate_limiter", "report_to_dict",
    "reporter_key_for", "resolve_report", "sanitize_client_meta", "sanitize_description",
    "sanitize_page_url", "save_attachment", "triage_report", "user_message",
    "validate_report_description",
]
