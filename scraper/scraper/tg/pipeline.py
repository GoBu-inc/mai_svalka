"""Конвейер обработки сообщений Telegram.

Порядок (жёсткий, антибан и дедуп):

1. идемпотентность `(chat_id, message_id)` → `telegram_messages`;
2. фильтры (видео/стикер/размер/расширение) — до скачивания;
3. скачивание **один раз** в staging (диск, не ОЗУ): документ, альбом → PDF,
   либо публичные файлы из облачных ссылок поста;
4. дедуп по `sha256`/`md5` против библиотеки и очереди;
5. ИИ-классификация (DeepSeek) + подсказки канала (`default_subject_id`);
6. пороги → `approved` (сразу ingest) / `pending` (карточка админу) / `rejected`;
7. запись в `scraped_items_queue` + `telegram_messages`.

Все блокирующие вызовы (psycopg2, httpx, LLM, PDF) уходят в `asyncio.to_thread`,
чтобы не блокировать event loop Telethon.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

import httpx

from .. import censorship, material_naming, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file
from ..settings import Settings
from . import staging
from . import cloud as cloud_pkg
from .cloud.detect import detect_cloud_links
from .decision import STATUS_APPROVED, STATUS_PENDING, decide_moderation
from .filters import file_ext, message_problem, sanitize_filename
from .merge import photos_to_pdf
from .types import KIND_ALBUM, KIND_DOCUMENT, KIND_PHOTO, KIND_TEXT, TgMessage

logger = get_logger("tg.pipeline")

STATUS_QUEUED = "queued"
STATUS_DUPLICATE = "duplicate"
STATUS_SKIPPED = "skipped"
STATUS_INGESTED = "ingested"
STATUS_FAILED = "failed"


class Downloader(Protocol):
    """Скачивание медиа из Telegram (реализует `tg.telethon.TelegramGateway`)."""

    async def download_document(self, message: TgMessage, dest: Path) -> int: ...

    async def download_photo(self, message: TgMessage, dest: Path) -> int: ...


@dataclass(slots=True)
class MessageResult:
    status: str = STATUS_SKIPPED
    reason: str = ""
    kind: str = "other"
    queue_item_id: int | None = None
    material_id: int | None = None
    sha256: str = ""
    file_size: int = 0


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
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            size += len(chunk)
            sha256.update(chunk)
            md5.update(chunk)
    return sha256.hexdigest(), md5.hexdigest(), size


class TgPipeline:
    """Обработка одного сообщения или альбома."""

    def __init__(
        self,
        settings: Settings,
        source: dict[str, Any],
        *,
        downloader: Downloader | None = None,
        ai: DeepSeekJSON | None = None,
        http: httpx.Client | None = None,
        matcher: SubjectMatcher | None = None,
        subject_map: dict[str, int] | None = None,
        institute_map: dict[int, int] | None = None,
        subject_institute_map: dict[str, int] | None = None,
        staging_base: Path | None = None,
    ) -> None:
        self.settings = settings
        self.source = dict(source or {})
        self.source_id = int(self.source.get("id") or 0)
        self.downloader = downloader
        self.ai = ai or DeepSeekJSON(settings)
        self.http = http
        self._matcher = matcher
        self._subject_map = subject_map
        self._institute_map = institute_map
        self._subject_institute_map = subject_institute_map
        self._subject_names: dict[int, str] = {}
        self.staging_base = staging_base or staging.root(settings)
        self._dirs_ready = False

    # --- справочники (ленивая загрузка, синхронная БД → to_thread) -------------

    def _load_directory(self) -> None:
        if self._subject_map is None:
            subjects = repository.list_subjects()
            self._subject_map = {str(item["canonical_name"]): int(item["id"]) for item in subjects}
            self._subject_names = {int(item["id"]): str(item["canonical_name"]) for item in subjects}
            if self._matcher is None:
                self._matcher = SubjectMatcher(subjects)
        if self._institute_map is None:
            self._institute_map = repository.institute_ids_by_number()
        if self._subject_institute_map is None:
            self._subject_institute_map = repository.subject_institute_ids()
        self._dirs_ready = True

    @property
    def subject_map(self) -> dict[str, int]:
        if self._subject_map is None:
            self._load_directory()
        return dict(self._subject_map or {})

    @property
    def matcher(self) -> SubjectMatcher:
        if self._matcher is None:
            self._load_directory()
        return self._matcher  # type: ignore[return-value]

    @property
    def tmp_dir(self) -> Path:
        _incoming, tmp = staging.ensure_dirs(self.staging_base)
        return tmp

    async def handle(self, message: TgMessage) -> MessageResult:
        return await self.process([message])

    async def handle_album(self, messages: list[TgMessage]) -> MessageResult:
        return await self.process(messages)

    async def process(self, group: list[TgMessage]) -> MessageResult:
        if not group:
            return MessageResult(reason="empty group")
        head = group[0]
        if not head.chat_id or not head.message_id:
            return MessageResult(reason="message without id", kind=head.kind)

        if await asyncio.to_thread(repository.tg_message_seen, head.chat_id, head.message_id):
            return MessageResult(
                status=STATUS_DUPLICATE, reason="already processed", kind=head.kind
            )
        # Пакет D: дедуп по `file_unique_id` ДО `GetFileRequest` (тот же файл
        # из пересылки/другого чата не скачивается повторно).
        if head.file_unique_id:
            seen = await asyncio.to_thread(
                repository.find_queue_by_unique_id, head.file_unique_id
            )
            if seen:
                await self._record(head, head.kind or "other", STATUS_DUPLICATE, "duplicate_unique_id")
                return MessageResult(
                    status=STATUS_DUPLICATE, reason="duplicate_unique_id", kind=head.kind
                )

        if not self._dirs_ready:
            await asyncio.to_thread(self._load_directory)

        kind = KIND_ALBUM if len(group) > 1 else (head.kind or "other")
        problem = self._filter_problem(head, group, kind)
        if problem:
            await self._record(head, kind, STATUS_SKIPPED, problem)
            return MessageResult(status=STATUS_SKIPPED, reason=problem, kind=kind)

        candidates = await self._collect_candidates(head, group, kind)
        if not candidates:
            await self._record(head, kind, STATUS_SKIPPED, "nothing to download")
            return MessageResult(status=STATUS_SKIPPED, reason="nothing to download", kind=kind)

        outcomes: list[MessageResult] = []
        for candidate in candidates:
            outcomes.append(await self._process_candidate(head, candidate))

        final = self._merge_outcomes(kind, outcomes)
        await self._record(
            head,
            kind,
            final.status,
            final.reason,
            sha256=final.sha256,
            file_size=final.file_size,
            queue_item_id=final.queue_item_id,
        )
        return final

    @staticmethod
    def _merge_outcomes(kind: str, outcomes: list[MessageResult]) -> MessageResult:
        """Итоговый статус сообщения по приоритету (одна строка в telegram_messages)."""
        priority = {
            STATUS_INGESTED: 5,
            STATUS_QUEUED: 4,
            "rejected": 3,
            STATUS_DUPLICATE: 2,
            STATUS_SKIPPED: 1,
        }
        best = max(outcomes, key=lambda item: priority.get(item.status, 0))
        best.kind = kind
        return best

    # --- фильтры и сбор кандидатов -------------------------------------------

    def _filter_problem(self, head: TgMessage, group: list[TgMessage], kind: str) -> str:
        settings = self.settings
        if kind == KIND_ALBUM:
            photos = [item for item in group if item.kind in (KIND_ALBUM, KIND_PHOTO)]
            if not photos:
                return "album without photos"
            return ""
        return message_problem(
            head,
            allowed_ext=settings.tg_allowed_ext,
            max_bytes=settings.tg_max_file_bytes,
        )

    async def _collect_candidates(
        self, head: TgMessage, group: list[TgMessage], kind: str
    ) -> list[_Candidate]:
        candidate: _Candidate | None = None
        if kind == KIND_ALBUM:
            candidate = await self._album_candidate(group)
        elif kind == KIND_PHOTO:
            candidate = await self._album_candidate([head])
        elif kind == KIND_DOCUMENT:
            candidate = await self._document_candidate(head)
        elif kind == KIND_TEXT:
            return await self._cloud_candidates(head)
        return [candidate] if candidate else []

    def _drop_tmp(self, candidate: _Candidate) -> None:
        try:
            candidate.path.unlink(missing_ok=True)
        except OSError:
            pass

    async def _document_candidate(self, message: TgMessage) -> _Candidate | None:
        document = message.document
        if document is None or self.downloader is None:
            return None
        name = sanitize_filename(
            document.name or f"tg-{message.message_id}", f"tg-{message.message_id}"
        )
        ext = file_ext(name) or ".bin"
        tmp_path = self.tmp_dir / f"doc-{message.chat_id}-{message.message_id}-{uuid.uuid4().hex[:8]}{ext}"
        try:
            declared = await self.downloader.download_document(message, tmp_path)
        except Exception as exc:  # noqa: BLE001 — одно сообщение не должно ронять обход
            logger.warning("Не удалось скачать документ %s: %s", message.url, exc)
            tmp_path.unlink(missing_ok=True)
            return None

        sha256, md5, actual = hash_file(tmp_path)
        return _Candidate(
            path=tmp_path,
            filename=name,
            mime=document.mime or "application/octet-stream",
            size=actual or declared,
            sha256=sha256,
            md5=md5,
            source_url=message.url,
            title_hint=Path(name).stem,
        )

    async def _album_candidate(self, group: list[TgMessage]) -> _Candidate | None:
        """Фото/альбом → многостраничный PDF (Pillow + img2pdf, детерминированно)."""
        if self.downloader is None or not group:
            return None
        max_pages = max(1, int(self.settings.tg_max_album_pages))
        pages: list[bytes] = []
        page_paths: list[Path] = []
        head = group[0]
        try:
            for index, message in enumerate(group[:max_pages]):
                page_path = self.tmp_dir / f"ph-{message.chat_id}-{message.message_id}-{index}.jpg"
                await self.downloader.download_photo(message, page_path)
                if not page_path.is_file() or page_path.stat().st_size == 0:
                    raise ValueError(f"empty photo page {message.message_id}")
                pages.append(page_path.read_bytes())
                page_paths.append(page_path)
            title = (head.text or f"Альбом {head.message_id}")[:120]
            pdf_bytes = await asyncio.to_thread(
                photos_to_pdf, pages, max_pages=max_pages, title=title
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось склеить альбом %s: %s", head.url, exc)
            return None
        finally:
            for path in page_paths:
                path.unlink(missing_ok=True)
            pages.clear()

        pdf_path = self.tmp_dir / f"album-{head.chat_id}-{head.message_id}.pdf"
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
            title_hint=(head.text or f"Альбом {head.message_id}")[:120],
        )

    async def _cloud_candidates(self, message: TgMessage) -> list[_Candidate]:
        """Публичные файлы из ссылок поста (Яндекс.Диск / Google Диск / GitHub)."""
        if not self.settings.tg_cloud_enabled or self.http is None:
            return []
        links = detect_cloud_links(message.text, limit=3)
        if not links:
            return []

        candidates: list[_Candidate] = []
        # Пакет D: внешние учебные площадки/папки облаков → очередь находок.
        try:
            from .. import discovery

            await asyncio.to_thread(
                discovery.propose_external_links,
                message.text or "",
                discovered_from=f"tg:{message.chat_id}",
            )
        except Exception as exc:  # noqa: BLE001 — очередь находок не рвёт пост
            logger.debug("propose_external_links недоступен: %s", exc)

        for link in links:
            try:
                files = await asyncio.to_thread(
                    cloud_pkg.resolve,
                    self.http,
                    link,
                    gh_token=self.settings.tg_github_token,
                    limit=8,
                    max_file_bytes=self.settings.tg_max_file_bytes,
                    allowed_ext=self.settings.tg_allowed_ext,
                )
            except Exception as exc:  # noqa: BLE001
                logger.info("Облако %s: не удалось разобрать ссылку (%s)", link.host, exc)
                continue
            # Пакет D: крупная публичная папка → discovered_sources(cloud_folder).
            if link.host == "yandex" and any(getattr(item, "folder_path", "") for item in files):
                try:
                    from .. import discovery

                    folder_paths = [item.folder_path for item in files if item.folder_path]
                    sample_names = [item.filename_hint for item in files if item.filename_hint]
                    await asyncio.to_thread(
                        discovery.propose_yandex_folder,
                        link.url,
                        stats={
                            "total_files": len(files),
                            "sample_names": sample_names,
                            "folder_paths": folder_paths,
                        },
                        discovered_from=f"tg:{message.chat_id}",
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("propose_yandex_folder недоступен: %s", exc)
            for cloud_file in files:
                # Дедуп по md5/sha256 из метаданных API Я.Диска ДО скачивания.
                if cloud_file.md5 or cloud_file.sha256:
                    try:
                        existing = await asyncio.to_thread(
                            repository.find_existing_file,
                            cloud_file.sha256 or None,
                            cloud_file.md5 or None,
                        )
                        queued = (
                            await asyncio.to_thread(
                                repository.find_queue_by_sha, cloud_file.sha256
                            )
                            if cloud_file.sha256
                            else None
                        )
                    except Exception:  # noqa: BLE001 — дедуп не должен мешать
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
                        self.http,
                        cloud_file,
                        self.tmp_dir,
                        max_bytes=self.settings.tg_max_file_bytes,
                        allowed_ext=self.settings.tg_allowed_ext,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.info("Облако %s: скачивание отклонено (%s)", link.host, exc)
                    continue
                folder_title = ""
                if getattr(cloud_file, "folder_path", ""):
                    folder_title = Path(cloud_file.folder_path.rsplit("/", 1)[-1]).stem
                title_hint = " ".join(
                    part for part in (folder_title, Path(downloaded.filename).stem) if part
                ).strip()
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
                        extra={
                            "source_link": link.url,
                            "folder_path": getattr(cloud_file, "folder_path", ""),
                        },
                    )
                )
        return candidates

    # --- один файл: дедуп → классификация → очередь → ingest ------------------

    async def _process_candidate(self, head: TgMessage, candidate: _Candidate) -> MessageResult:
        settings = self.settings
        existing = await asyncio.to_thread(
            repository.find_existing_file, candidate.sha256, candidate.md5
        )
        if existing:
            self._drop_tmp(candidate)
            return MessageResult(
                status=STATUS_DUPLICATE,
                reason=f"already in library: material {existing}",
                sha256=candidate.sha256,
                file_size=candidate.size,
            )
        if await asyncio.to_thread(repository.find_queue_by_sha, candidate.sha256):
            self._drop_tmp(candidate)
            return MessageResult(
                status=STATUS_DUPLICATE,
                reason="already in moderation queue",
                sha256=candidate.sha256,
                file_size=candidate.size,
            )

        # W0-02b (P1-23): цензура метаданных и превью тела (в т.ч. облачных файлов).
        preview = await asyncio.to_thread(
            censor_gate.extract_text_preview,
            candidate.path,
            filename=candidate.filename,
            mime=candidate.mime,
        )
        meta_verdict = censorship.check_parts(head.text, candidate.filename, candidate.title_hint)
        body_verdict = censorship.check_text(preview)
        if censor_gate.is_hard_or_profanity(meta_verdict) or censor_gate.is_hard_or_profanity(
            body_verdict
        ):
            reject_v = (
                meta_verdict if censor_gate.is_hard_or_profanity(meta_verdict) else body_verdict
            )
            category, _fragment = censor_gate.verdict_detail(reject_v)
            note = f"censored:{category}"[:500]
            self._drop_tmp(candidate)
            censored_cls = {
                "is_educational": False,
                "censored": category,
                "auto_approve": False,
                "confidence": 0.0,
            }
            payload = self._queue_payload(head, candidate, censored_cls, "rejected", note, "")
            item_id = await asyncio.to_thread(repository.insert_queue_item, payload)
            logger.info("TG %s: отклонён цензурой (%s)", head.url, category)
            return MessageResult(
                status="rejected",
                reason=note,
                queue_item_id=item_id,
                sha256=candidate.sha256,
                file_size=candidate.size,
            )

        classification = await self._classify(head, candidate)
        status, note = decide_moderation(
            classification,
            subject_resolved=bool(classification.get("subject_id")),
            auto_threshold=settings.tg_auto_approve_confidence,
            reject_below=settings.tg_reject_below,
        )
        if censor_gate.has_spam_links(body_verdict) or censor_gate.has_spam_links(meta_verdict):
            classification["auto_approve"] = False
            classification["censored_pending"] = "spam_links"
            if status == STATUS_APPROVED:
                status = STATUS_PENDING
                note = "censored:spam_links (требуется проверка)"

        _stored, relative = await asyncio.to_thread(
            staging.store_file, self.staging_base, candidate.sha256, candidate.filename, candidate.path
        )
        payload = self._queue_payload(head, candidate, classification, status, note, relative)
        item_id = await asyncio.to_thread(repository.insert_queue_item, payload)
        if item_id is None:
            await asyncio.to_thread(staging.remove_file, self.staging_base, relative)
            return MessageResult(
                status=STATUS_DUPLICATE,
                reason="queue dedup by sha256",
                sha256=candidate.sha256,
                file_size=candidate.size,
            )

        if status != STATUS_APPROVED:
            logger.info("TG %s: %s (%s)", head.url, status, note)
            return MessageResult(
                status=STATUS_QUEUED if status == STATUS_PENDING else status,
                reason=note,
                queue_item_id=item_id,
                sha256=candidate.sha256,
                file_size=candidate.size,
            )

        material_id = await self._ingest(item_id, candidate, classification, relative)
        if material_id:
            return MessageResult(
                status=STATUS_INGESTED,
                reason=note,
                queue_item_id=item_id,
                material_id=material_id,
                sha256=candidate.sha256,
                file_size=candidate.size,
            )
        return MessageResult(
            status=STATUS_QUEUED,
            reason="approved, ingest failed (повторит scraper)",
            queue_item_id=item_id,
            sha256=candidate.sha256,
            file_size=candidate.size,
        )

    def _queue_payload(
        self,
        head: TgMessage,
        candidate: _Candidate,
        classification: dict[str, Any],
        status: str,
        note: str,
        relative: str,
    ) -> dict[str, Any]:
        confidence = classification.get("confidence")
        payload_json = {
            # Относительный путь в общем томе tg_staging: по нему бот отправляет
            # карточку, а scraper делает финальный ingest без запросов в Telegram.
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
            "post_text": (head.text or "")[:1000],
            "material_type": classification.get("material_type"),
        }
        return {
            "source_id": self.source_id,
            "item_kind": "material",
            "url": head.url[:1000],
            "file_url": (candidate.source_url or head.url)[:1000],
            "filename": candidate.filename[:300],
            "mime_type": candidate.mime[:120],
            "file_size": int(candidate.size),
            "file_sha256": candidate.sha256,
            "file_md5": candidate.md5,
            "file_unique_id": (head.file_unique_id or None)
            and str(head.file_unique_id)[:128],
            "title": (
                classification.get("clean_title") or candidate.title_hint or candidate.filename
            )[:300],
            "payload_json": payload_json,
            "ai_classification": classification,
            "ai_confidence": confidence,
            "moderation_status": status,
            "moderation_note": note,
        }

    async def _classify(self, head: TgMessage, candidate: _Candidate) -> dict[str, Any]:
        """ИИ-классификация: текст поста + имя файла + подсказки канала."""
        ai = self.ai
        settings = self.settings
        matcher = self.matcher
        context = (head.text or candidate.title_hint or "")[:800]

        def _call() -> dict[str, Any]:
            return classify_material(
                ai,
                settings,
                matcher,
                url=head.url,
                page_title=head.chat_title or self.source.get("name") or "Telegram",
                anchor_text=(head.text or candidate.title_hint or "")[:300],
                filename=candidate.filename,
                mime=candidate.mime,
                size_bytes=int(candidate.size),
                page_markdown=context,
                topic_title=str(getattr(head, "topic_title", "") or ""),
            )

        try:
            data = await asyncio.to_thread(_call)
        except Exception as exc:  # noqa: BLE001 — LLM не должен ломать сбор
            logger.warning("Классификация не удалась (%s) — отправляю на модерацию", exc)
            data = {
                "is_educational": True,
                "confidence": settings.tg_reject_below,
                "material_type": "другое",
                "db_type": "other",
                "canonical_subject": "new_subject",
                "clean_title": candidate.title_hint or candidate.filename,
            }
        return self._enrich(dict(data or {}))

    def _enrich(self, data: dict[str, Any]) -> dict[str, Any]:
        """Дополняет классификацию подсказками канала и резолвит id дерева знаний."""
        subject = str(data.get("canonical_subject") or "")
        default_subject_id = self.source.get("default_subject_id")
        if subject in ("", "new_subject") and default_subject_id:
            by_id = self._subject_names.get(int(default_subject_id), "")
            if by_id:
                subject = by_id
                data["canonical_subject"] = by_id

        subject_id = data.get("subject_id") or (self._subject_map or {}).get(subject)
        if not subject_id and default_subject_id:
            subject_id = int(default_subject_id)
        data["subject_id"] = subject_id

        institute_id = (self._institute_map or {}).get(int(data.get("institute_number") or 0))
        if not institute_id:
            institute_id = self.source.get("default_institute_id")
        if not institute_id:
            institute_id = (self._subject_institute_map or {}).get(subject)
        data["institute_id"] = int(institute_id) if institute_id else None
        data["source_kind"] = "telegram"
        data["chat_title"] = self.source.get("name") or ""
        return data

    async def _ingest(
        self,
        item_id: int,
        candidate: _Candidate,
        classification: dict[str, Any],
        relative: str,
    ) -> int | None:
        """Отправляет файл из staging в библиотеку (без повторного скачивания)."""
        stored = staging.resolve_file(self.staging_base, relative)
        if stored is None:
            logger.warning("Staging-файл пропал: %s", relative)
            return None

        title = (
            classification.get("clean_title") or candidate.title_hint or candidate.filename
        )[:300]
        description = f"Собрано из Telegram: {candidate.source_url}"[:2000]
        # Авто-нейминг (Фаза 7D-1): безликое имя файла не попадает в библиотеку.
        title, description = material_naming.clean_material_fields(
            title=title,
            description=description,
            discipline=str(classification.get("canonical_subject") or ""),
            material_type=str(classification.get("db_type") or "other"),
            filename=candidate.filename,
            course=classification.get("course"),
        )

        def _call() -> dict[str, Any] | None:
            with open(stored, "rb") as handle:
                return ingest_file(
                    self.settings,
                    fileobj=handle,
                    filename=candidate.filename,
                    mime=candidate.mime,
                    title=title,
                    description=description,
                    discipline=str(classification.get("canonical_subject") or "")[:200],
                    institute=(
                        f"Институт №{classification['institute_number']}"
                        if classification.get("institute_number")
                        else ""
                    ),
                    course=classification.get("course"),
                    teacher=str(classification.get("teacher_name") or "")[:200],
                    db_type=str(classification.get("db_type") or "other"),
                    source_url=(candidate.source_url or "")[:1000],
                    sha256=candidate.sha256,
                    institute_id=classification.get("institute_id"),
                    subject_id=classification.get("subject_id"),
                    teacher_id=classification.get("teacher_id"),
                )

        try:
            result = await asyncio.to_thread(_call)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ingest '%s' упал: %s", candidate.filename, exc)
            await asyncio.to_thread(
                repository.mark_item_ingested, item_id, None, f"ingest failed: {exc}"[:500]
            )
            return None

        material_id = int(result["material_id"]) if result and result.get("material_id") else 0
        if material_id:
            await asyncio.to_thread(
                repository.mark_item_ingested, item_id, material_id, "ingested from telegram"
            )
            await asyncio.to_thread(staging.remove_file, self.staging_base, relative)
            return material_id
        if censor_gate.is_censored_result(result):
            reason = str(result.get("reason") or "censored")[:500]
            try:
                await asyncio.to_thread(
                    repository.set_moderation_status, item_id, "rejected", reason
                )
            except AttributeError:
                await asyncio.to_thread(repository.mark_item_ingested, item_id, None, reason)
            await asyncio.to_thread(staging.remove_file, self.staging_base, relative)
            return None

        await asyncio.to_thread(repository.mark_item_ingested, item_id, None, "ingest failed")
        return None

    async def _record(
        self,
        message: TgMessage,
        kind: str,
        status: str,
        reason: str = "",
        *,
        sha256: str = "",
        file_size: int = 0,
        queue_item_id: int | None = None,
    ) -> None:
        """Журнал обработки: одна строка на сообщение (идемпотентность + аудит)."""
        payload = {
            "source_id": self.source_id,
            "chat_id": int(message.chat_id),
            "message_id": int(message.message_id),
            "grouped_id": int(message.grouped_id) if message.grouped_id else None,
            "message_date": message.date,
            "kind": (kind or "other")[:20],
            "status": (status or STATUS_SKIPPED)[:20],
            "reason": (reason or "")[:200] or None,
            "file_sha256": sha256 or None,
            "file_size": int(file_size) if file_size else None,
            "file_unique_id": (message.file_unique_id or None)
            and str(message.file_unique_id)[:128],
            "queue_item_id": queue_item_id,
        }
        try:
            await asyncio.to_thread(repository.record_tg_message, payload)
        except Exception as exc:  # noqa: BLE001 — журнал не должен ломать сбор
            logger.warning("Не удалось записать telegram_messages (%s): %s", kind, exc)
