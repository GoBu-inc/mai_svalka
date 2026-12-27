"""Сбор, фильтрация и подготовка кандидатов из сообщений/альбомов Telegram (F.3)."""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

from .. import repository
from ..logging_setup import get_logger
from ..settings import Settings
from . import cloud as cloud_pkg
from .cloud.detect import detect_cloud_links
from .filters import file_ext, message_problem, sanitize_filename
from .merge import photos_to_pdf
from .types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, KIND_TEXT, TgMessage

logger = get_logger("tg.pipeline")


class Downloader(Protocol):
    """Скачивание медиа из Telegram (реализует `tg.telethon.TelegramGateway`)."""

    async def download_document(self, message: TgMessage, dest: Path) -> int: ...

    async def download_photo(self, message: TgMessage, dest: Path) -> int: ...


@dataclass(slots=True)
class _Candidate:
    """Файл-кандидат: то, что реально может попасть в библиотеку."""

    path: Path
    filename: str
    mime: str
    size: int
    sha256: str
    md5: str
    source_url: str = ""
    cloud_host: str = ""
    page_count: int = 0
    title_hint: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def hash_file(path: Path, chunk_size: int = 64 * 1024) -> tuple[str, str, int]:
    """sha256/md5/размер файла с диска (потоково, без чтения в ОЗУ)."""
    sha256, md5, size = hashlib.sha256(), hashlib.md5(), 0
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            size += len(chunk)
            sha256.update(chunk)
            md5.update(chunk)
    return sha256.hexdigest(), md5.hexdigest(), size


def filter_problem(head: TgMessage, group: list[TgMessage], kind: str, settings: Settings) -> str:
    """Проверяет сообщение или альбом (фото и/или документы) до скачивания."""
    if kind == KIND_ALBUM:
        photos = [m for m in group if m.kind in (KIND_ALBUM, KIND_PHOTO) and not m.skip_reason]
        docs = [
            m for m in group
            if m.kind == KIND_DOCUMENT
            and not message_problem(m, allowed_ext=settings.tg_allowed_ext, max_bytes=settings.tg_max_file_bytes)
        ]
        if photos or docs:
            return ""
        doc_errors = [
            message_problem(m, allowed_ext=settings.tg_allowed_ext, max_bytes=settings.tg_max_file_bytes)
            for m in group
            if m.kind == KIND_DOCUMENT
        ]
        return doc_errors[0] if doc_errors else "album without media"
    return message_problem(head, allowed_ext=settings.tg_allowed_ext, max_bytes=settings.tg_max_file_bytes)


async def document_candidate(
    message: TgMessage, downloader: Downloader | None, tmp_dir: Path, *, group_text: str = ""
) -> _Candidate | None:
    document = message.document
    if document is None or downloader is None:
        return None
    name = sanitize_filename(document.name or f"tg-{message.message_id}", f"tg-{message.message_id}")
    ext = file_ext(name) or ".bin"
    tmp_path = tmp_dir / f"doc-{message.chat_id}-{message.message_id}-{uuid.uuid4().hex[:8]}{ext}"
    try:
        declared = await downloader.download_document(message, tmp_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось скачать документ %s: %s", message.url, exc)
        tmp_path.unlink(missing_ok=True)
        return None
    sha256, md5, actual = hash_file(tmp_path)
    extra = {"group_text": group_text} if group_text and not message.text.strip() else {}
    return _Candidate(
        path=tmp_path,
        filename=name,
        mime=document.mime or "application/octet-stream",
        size=actual or declared,
        sha256=sha256,
        md5=md5,
        source_url=message.url,
        title_hint=Path(name).stem,
        extra=extra,
    )


async def album_candidate(
    group: list[TgMessage],
    downloader: Downloader | None,
    tmp_dir: Path,
    settings: Settings,
    *,
    group_text: str = "",
) -> _Candidate | None:
    """Фото/альбом → многостраничный PDF (Pillow + img2pdf, детерминированно)."""
    if downloader is None or not group:
        return None
    max_pages = max(1, int(settings.tg_max_album_pages))
    pages: list[bytes] = []
    page_paths: list[Path] = []
    head = group[0]
    caption = (group_text or head.text or f"Альбом {head.message_id}")[:120]
    try:
        for index, message in enumerate(group[:max_pages]):
            page_path = tmp_dir / f"ph-{message.chat_id}-{message.message_id}-{index}.jpg"
            await downloader.download_photo(message, page_path)
            if not page_path.is_file() or page_path.stat().st_size == 0:
                raise ValueError(f"empty photo page {message.message_id}")
            pages.append(page_path.read_bytes())
            page_paths.append(page_path)
        pdf_bytes = await asyncio.to_thread(photos_to_pdf, pages, max_pages=max_pages, title=caption)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось склеить альбом %s: %s", head.url, exc)
        return None
    finally:
        for path in page_paths:
            path.unlink(missing_ok=True)
        pages.clear()

    pdf_path = tmp_dir / f"album-{head.chat_id}-{head.message_id}.pdf"
    pdf_path.write_bytes(pdf_bytes)
    sha256, md5, actual = hash_file(pdf_path)
    return _Candidate(
        path=pdf_path,
        filename=f"album-{head.message_id}.pdf",
        mime="application/pdf",
        size=actual,
        sha256=sha256,
        md5=md5,
        source_url=head.url,
        page_count=len(page_paths) or len(group),
        title_hint=caption,
    )


async def cloud_candidates(
    message: TgMessage, settings: Settings, http: httpx.Client | None, tmp_dir: Path
) -> list[_Candidate]:
    """Публичные файлы из ссылок поста (Яндекс.Диск / Google Диск / GitHub)."""
    if not settings.tg_cloud_enabled or http is None:
        return []
    links = detect_cloud_links(message.text, limit=3)
    if not links:
        return []
    candidates: list[_Candidate] = []
    try:
        from .. import discovery

        await asyncio.to_thread(
            discovery.propose_external_links, message.text or "", discovered_from=f"tg:{message.chat_id}"
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("propose_external_links недоступен: %s", exc)

    for link in links:
        try:
            files = await asyncio.to_thread(
                cloud_pkg.resolve,
                http,
                link,
                gh_token=settings.tg_github_token,
                limit=8,
                max_file_bytes=settings.tg_max_file_bytes,
                allowed_ext=settings.tg_allowed_ext,
            )
        except Exception as exc:  # noqa: BLE001
            logger.info("Облако %s: не удалось разобрать ссылку (%s)", link.host, exc)
            continue
        if link.host == "yandex" and any(getattr(item, "folder_path", "") for item in files):
            try:
                from .. import discovery

                await asyncio.to_thread(
                    discovery.propose_yandex_folder,
                    link.url,
                    stats={
                        "total_files": len(files),
                        "sample_names": [i.filename_hint for i in files if i.filename_hint],
                        "folder_paths": [i.folder_path for i in files if i.folder_path],
                    },
                    discovered_from=f"tg:{message.chat_id}",
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("propose_yandex_folder недоступен: %s", exc)
        for cloud_file in files:
            if cloud_file.md5 or cloud_file.sha256:
                try:
                    existing = await asyncio.to_thread(
                        repository.find_existing_file, cloud_file.sha256 or None, cloud_file.md5 or None
                    )
                    queued = (
                        await asyncio.to_thread(repository.find_queue_by_sha, cloud_file.sha256)
                        if cloud_file.sha256
                        else None
                    )
                except Exception:  # noqa: BLE001
                    existing, queued = None, None
                if existing or queued:
                    logger.info(
                        "Облако %s: пропуск дубля %s (md5/sha256 из метаданных)",
                        link.host,
                        cloud_file.filename_hint or cloud_file.ref,
                    )
                    continue
            try:
                downloaded = await asyncio.to_thread(
                    cloud_pkg.download,
                    http,
                    cloud_file,
                    tmp_dir,
                    max_bytes=settings.tg_max_file_bytes,
                    allowed_ext=settings.tg_allowed_ext,
                )
            except Exception as exc:  # noqa: BLE001
                logger.info("Облако %s: скачивание отклонено (%s)", link.host, exc)
                continue
            folder_title = (
                Path(cloud_file.folder_path.rsplit("/", 1)[-1]).stem
                if getattr(cloud_file, "folder_path", "")
                else ""
            )
            title_hint = " ".join(p for p in (folder_title, Path(downloaded.filename).stem) if p).strip()
            candidates.append(
                _Candidate(
                    path=Path(downloaded.path),
                    filename=downloaded.filename,
                    mime=downloaded.mime,
                    size=downloaded.size,
                    sha256=downloaded.sha256,
                    md5=downloaded.md5,
                    source_url=message.url,
                    cloud_host=link.host,
                    title_hint=(title_hint or Path(downloaded.filename).stem)[:120],
                    extra={"source_link": link.url, "folder_path": getattr(cloud_file, "folder_path", "")},
                )
            )
    return candidates


async def collect_candidates(
    head: TgMessage,
    group: list[TgMessage],
    kind: str,
    *,
    settings: Settings,
    downloader: Downloader | None,
    http: httpx.Client | None,
    tmp_dir: Path,
) -> list[tuple[TgMessage, _Candidate]]:
    """Собирает кандидатов с учётом смешанных и документных альбомов."""
    group_text = "\n".join(item.text.strip() for item in group if item.text.strip())
    if kind == KIND_ALBUM:
        items: list[tuple[TgMessage, _Candidate]] = []
        photos = [m for m in group if m.kind in (KIND_ALBUM, KIND_PHOTO) and not m.skip_reason]
        docs = [
            m for m in group
            if m.kind == KIND_DOCUMENT
            and not message_problem(m, allowed_ext=settings.tg_allowed_ext, max_bytes=settings.tg_max_file_bytes)
        ]
        if photos:
            if (cand := await album_candidate(photos, downloader, tmp_dir, settings, group_text=group_text)) is not None:
                items.append((photos[0], cand))
        for doc in docs:
            if doc.file_unique_id:
                try:
                    if await asyncio.to_thread(repository.find_queue_by_unique_id, doc.file_unique_id):
                        continue
                except Exception:  # noqa: BLE001
                    pass
            if (cand := await document_candidate(doc, downloader, tmp_dir, group_text=group_text)) is not None:
                items.append((doc, cand))
        return items
    if kind == KIND_PHOTO:
        cand = await album_candidate([head], downloader, tmp_dir, settings)
        return [(head, cand)] if cand is not None else []
    if kind == KIND_DOCUMENT:
        cand = await document_candidate(head, downloader, tmp_dir)
        return [(head, cand)] if cand is not None else []
    if kind == KIND_TEXT:
        return [(head, cand) for cand in await cloud_candidates(head, settings, http, tmp_dir)]
    return []


def build_queue_payload(
    source_id: int,
    head: TgMessage,
    candidate: _Candidate,
    classification: dict[str, Any],
    status: str,
    note: str,
    relative: str,
) -> dict[str, Any]:
    post_text = (head.text or str(candidate.extra.get("group_text") or ""))[:1000]
    return {
        "source_id": source_id,
        "item_kind": "material",
        "url": head.url[:1000],
        "file_url": (candidate.source_url or head.url)[:1000],
        "filename": candidate.filename[:300],
        "mime_type": candidate.mime[:120],
        "file_size": int(candidate.size),
        "file_sha256": candidate.sha256,
        "file_md5": candidate.md5,
        "file_unique_id": (head.file_unique_id or None) and str(head.file_unique_id)[:128],
        "title": (classification.get("clean_title") or candidate.title_hint or candidate.filename)[:300],
        "payload_json": {
            "staging_path": relative,
            "staging_sha256": candidate.sha256,
            "tg_chat_id": int(head.chat_id),
            "tg_message_id": int(head.message_id),
            "tg_grouped_id": head.grouped_id,
            "tg_file_unique_id": str(head.file_unique_id or ""),
            "chat_title": head.chat_title,
            "page_count": candidate.page_count,
            "cloud_host": candidate.cloud_host or None,
            "source_link": candidate.extra.get("source_link") or head.url,
            "folder_path": candidate.extra.get("folder_path") or None,
            "post_text": post_text,
            "material_type": classification.get("material_type"),
        },
        "ai_classification": classification,
        "ai_confidence": classification.get("confidence"),
        "moderation_status": status,
        "moderation_note": note,
    }


def enrich_classification(
    data: dict[str, Any],
    *,
    source: dict[str, Any],
    subject_names: dict[int, str],
    subject_map: dict[str, int] | None,
    institute_map: dict[int, int] | None,
    subject_institute_map: dict[str, int] | None,
) -> dict[str, Any]:
    """Дополняет классификацию подсказками канала и резолвит id дерева знаний."""
    subject = str(data.get("canonical_subject") or "")
    default_subject_id = source.get("default_subject_id")
    if subject in ("", "new_subject") and default_subject_id:
        if by_id := subject_names.get(int(default_subject_id), ""):
            subject = by_id
            data["canonical_subject"] = by_id
    subject_id = data.get("subject_id") or (subject_map or {}).get(subject)
    if not subject_id and default_subject_id:
        subject_id = int(default_subject_id)
    data["subject_id"] = subject_id
    institute_id = (institute_map or {}).get(int(data.get("institute_number") or 0))
    if not institute_id:
        institute_id = source.get("default_institute_id")
    if not institute_id:
        institute_id = (subject_institute_map or {}).get(subject)
    data["institute_id"] = int(institute_id) if institute_id else None
    data["source_kind"] = "telegram"
    data["chat_title"] = source.get("name") or ""
    return data


__all__ = [
    "Downloader",
    "_Candidate",
    "album_candidate",
    "build_queue_payload",
    "cloud_candidates",
    "collect_candidates",
    "document_candidate",
    "enrich_classification",
    "filter_problem",
    "hash_file",
]
