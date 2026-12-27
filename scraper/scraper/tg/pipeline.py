"""Конвейер обработки сообщений Telegram (F.3).

Сборка кандидатов, фильтрация альбомов/облаков, `build_queue_payload` и
`enrich_classification` вынесены в `tg/pipeline_candidates.py`.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .. import censorship, material_naming, privacy, repository
from ..ai.classifier import SubjectMatcher, classify_material
from ..ai.client import DeepSeekJSON
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..pipeline.materials import ingest_file
from ..settings import Settings
from . import staging
from .decision import STATUS_APPROVED, STATUS_PENDING, decide_moderation
from .pipeline_candidates import (
    Downloader,
    _Candidate,
    album_candidate,
    build_queue_payload,
    cloud_candidates,
    collect_candidates,
    document_candidate,
    enrich_classification,
    filter_problem,
    hash_file,
)
from .types import KIND_ALBUM, TgMessage

logger = get_logger("tg.pipeline")

STATUS_QUEUED = "queued"
STATUS_DUPLICATE = "duplicate"
STATUS_SKIPPED = "skipped"
STATUS_INGESTED = "ingested"
STATUS_FAILED = "failed"


@dataclass(slots=True)
class MessageResult:
    status: str = STATUS_SKIPPED
    reason: str = ""
    kind: str = "other"
    queue_item_id: int | None = None
    material_id: int | None = None
    sha256: str = ""
    file_size: int = 0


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
            return MessageResult(status=STATUS_DUPLICATE, reason="already processed", kind=head.kind)
        if len(group) == 1 and head.file_unique_id:
            if await asyncio.to_thread(repository.find_queue_by_unique_id, head.file_unique_id):
                await self._record(head, head.kind or "other", STATUS_DUPLICATE, "duplicate_unique_id")
                return MessageResult(status=STATUS_DUPLICATE, reason="duplicate_unique_id", kind=head.kind)

        if not self._dirs_ready:
            await asyncio.to_thread(self._load_directory)

        kind = KIND_ALBUM if len(group) > 1 else (head.kind or "other")
        if problem := self._filter_problem(head, group, kind):
            await self._record(head, kind, STATUS_SKIPPED, problem)
            return MessageResult(status=STATUS_SKIPPED, reason=problem, kind=kind)

        items = await collect_candidates(
            head, group, kind,
            settings=self.settings, downloader=self.downloader, http=self.http, tmp_dir=self.tmp_dir,
        )
        if not items:
            await self._record(head, kind, STATUS_SKIPPED, "nothing to download")
            return MessageResult(status=STATUS_SKIPPED, reason="nothing to download", kind=kind)

        outcomes = [await self._process_candidate(msg, cand) for msg, cand in items]
        final = self._merge_outcomes(kind, outcomes)
        await self._record(
            head, kind, final.status, final.reason,
            sha256=final.sha256, file_size=final.file_size, queue_item_id=final.queue_item_id,
        )
        return final

    @staticmethod
    def _merge_outcomes(kind: str, outcomes: list[MessageResult]) -> MessageResult:
        priority = {STATUS_INGESTED: 5, STATUS_QUEUED: 4, "rejected": 3, STATUS_DUPLICATE: 2, STATUS_SKIPPED: 1}
        best = max(outcomes, key=lambda item: priority.get(item.status, 0))
        best.kind = kind
        return best

    def _filter_problem(self, head: TgMessage, group: list[TgMessage], kind: str) -> str:
        return filter_problem(head, group, kind, self.settings)

    async def _collect_candidates(self, head: TgMessage, group: list[TgMessage], kind: str) -> list[_Candidate]:
        items = await collect_candidates(
            head, group, kind,
            settings=self.settings, downloader=self.downloader, http=self.http, tmp_dir=self.tmp_dir,
        )
        return [cand for _msg, cand in items]

    def _drop_tmp(self, candidate: _Candidate) -> None:
        try:
            candidate.path.unlink(missing_ok=True)
        except OSError:
            pass

    async def _document_candidate(self, message: TgMessage) -> _Candidate | None:
        return await document_candidate(message, self.downloader, self.tmp_dir)

    async def _album_candidate(self, group: list[TgMessage]) -> _Candidate | None:
        return await album_candidate(group, self.downloader, self.tmp_dir, self.settings)

    async def _cloud_candidates(self, message: TgMessage) -> list[_Candidate]:
        return await cloud_candidates(message, self.settings, self.http, self.tmp_dir)

    async def _process_candidate(self, head: TgMessage, candidate: _Candidate) -> MessageResult:
        settings = self.settings
        if existing := await asyncio.to_thread(repository.find_existing_file, candidate.sha256, candidate.md5):
            self._drop_tmp(candidate)
            return MessageResult(
                status=STATUS_DUPLICATE, reason=f"already in library: material {existing}",
                sha256=candidate.sha256, file_size=candidate.size,
            )
        if await asyncio.to_thread(repository.find_queue_by_sha, candidate.sha256):
            self._drop_tmp(candidate)
            return MessageResult(
                status=STATUS_DUPLICATE, reason="already in moderation queue",
                sha256=candidate.sha256, file_size=candidate.size,
            )

        preview = await asyncio.to_thread(
            censor_gate.extract_text_preview, candidate.path, filename=candidate.filename, mime=candidate.mime
        )
        post_text = head.text or str(candidate.extra.get("group_text") or "")
        meta_verdict = censorship.check_parts(post_text, candidate.filename, candidate.title_hint)
        body_verdict = censorship.check_text(preview)
        if censor_gate.is_hard_or_profanity(meta_verdict) or censor_gate.is_hard_or_profanity(body_verdict):
            reject_v = meta_verdict if censor_gate.is_hard_or_profanity(meta_verdict) else body_verdict
            category, _fragment = censor_gate.verdict_detail(reject_v)
            note = f"censored:{category}"[:500]
            self._drop_tmp(candidate)
            censored_cls = {"is_educational": False, "censored": category, "auto_approve": False, "confidence": 0.0}
            payload = self._queue_payload(head, candidate, censored_cls, "rejected", note, "")
            item_id = await asyncio.to_thread(repository.insert_queue_item, payload)
            logger.info("TG %s: отклонён цензурой (%s)", head.url, category)
            return MessageResult(
                status="rejected", reason=note, queue_item_id=item_id,
                sha256=candidate.sha256, file_size=candidate.size,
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
                status=STATUS_DUPLICATE, reason="queue dedup by sha256",
                sha256=candidate.sha256, file_size=candidate.size,
            )
        if status != STATUS_APPROVED:
            logger.info("TG %s: %s (%s)", head.url, status, note)
            return MessageResult(
                status=STATUS_QUEUED if status == STATUS_PENDING else status, reason=note,
                queue_item_id=item_id, sha256=candidate.sha256, file_size=candidate.size,
            )
        if material_id := await self._ingest(item_id, candidate, classification, relative):
            return MessageResult(
                status=STATUS_INGESTED, reason=note, queue_item_id=item_id,
                material_id=material_id, sha256=candidate.sha256, file_size=candidate.size,
            )
        return MessageResult(
            status=STATUS_QUEUED, reason="approved, ingest failed (повторит scraper)",
            queue_item_id=item_id, sha256=candidate.sha256, file_size=candidate.size,
        )

    def _queue_payload(
        self, head: TgMessage, candidate: _Candidate, classification: dict[str, Any],
        status: str, note: str, relative: str,
    ) -> dict[str, Any]:
        return build_queue_payload(self.source_id, head, candidate, classification, status, note, relative)

    async def _classify(self, head: TgMessage, candidate: _Candidate) -> dict[str, Any]:
        ai, settings, matcher = self.ai, self.settings, self.matcher
        post_text = head.text or str(candidate.extra.get("group_text") or "")
        context = (post_text or candidate.title_hint or "")[:800]

        def _call() -> dict[str, Any]:
            return classify_material(
                ai, settings, matcher,
                url=head.url,
                page_title=head.chat_title or self.source.get("name") or "Telegram",
                anchor_text=(post_text or candidate.title_hint or "")[:300],
                filename=candidate.filename,
                mime=candidate.mime,
                size_bytes=int(candidate.size),
                page_markdown=context,
                topic_title=str(getattr(head, "topic_title", "") or ""),
            )

        try:
            data = await asyncio.to_thread(_call)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Классификация не удалась (%s) — отправляю на модерацию", exc)
            data = {
                "is_educational": True, "confidence": settings.tg_reject_below,
                "material_type": "другое", "db_type": "other",
                "canonical_subject": "new_subject", "clean_title": candidate.title_hint or candidate.filename,
            }
        return self._enrich(dict(data or {}))

    def _enrich(self, data: dict[str, Any]) -> dict[str, Any]:
        return enrich_classification(
            data, source=self.source, subject_names=self._subject_names,
            subject_map=self._subject_map, institute_map=self._institute_map,
            subject_institute_map=self._subject_institute_map,
        )

    async def _ingest(
        self, item_id: int, candidate: _Candidate, classification: dict[str, Any], relative: str
    ) -> int | None:
        stored = staging.resolve_file(self.staging_base, relative)
        if stored is None:
            logger.warning("Staging-файл пропал: %s", relative)
            return None
        title = (classification.get("clean_title") or candidate.title_hint or candidate.filename)[:300]
        description = privacy.neutral_description()
        title, description = material_naming.clean_material_fields(
            title=title, description=description,
            discipline=str(classification.get("canonical_subject") or ""),
            material_type=str(classification.get("db_type") or "other"),
            filename=candidate.filename, course=classification.get("course"),
        )
        title = privacy.sanitize_title(title) or "Учебный материал"

        def _call() -> dict[str, Any] | None:
            with open(stored, "rb") as handle:
                return ingest_file(
                    self.settings, fileobj=handle, filename=candidate.filename, mime=candidate.mime,
                    title=title, description=description,
                    discipline=str(classification.get("canonical_subject") or "")[:200],
                    institute=f"Институт №{classification['institute_number']}" if classification.get("institute_number") else "",
                    course=classification.get("course"),
                    teacher=str(classification.get("teacher_name") or "")[:200],
                    db_type=str(classification.get("db_type") or "other"),
                    source_url="", sha256=candidate.sha256,
                    institute_id=classification.get("institute_id"),
                    subject_id=classification.get("subject_id"),
                    teacher_id=classification.get("teacher_id"),
                    is_anonymous_source=True,
                )

        try:
            result = await asyncio.to_thread(_call)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ingest '%s' упал: %s", candidate.filename, exc)
            await asyncio.to_thread(repository.mark_item_ingested, item_id, None, f"ingest failed: {exc}"[:500])
            return None
        material_id = int(result["material_id"]) if result and result.get("material_id") else 0
        if material_id:
            await asyncio.to_thread(repository.mark_item_ingested, item_id, material_id, "ingested from telegram")
            await asyncio.to_thread(staging.remove_file, self.staging_base, relative)
            return material_id
        if censor_gate.is_censored_result(result):
            reason = str(result.get("reason") or "censored")[:500]
            try:
                await asyncio.to_thread(repository.set_moderation_status, item_id, "rejected", reason)
            except AttributeError:
                await asyncio.to_thread(repository.mark_item_ingested, item_id, None, reason)
            await asyncio.to_thread(staging.remove_file, self.staging_base, relative)
            return None
        await asyncio.to_thread(repository.mark_item_ingested, item_id, None, "ingest failed")
        return None

    async def _record(
        self, message: TgMessage, kind: str, status: str, reason: str = "",
        *, sha256: str = "", file_size: int = 0, queue_item_id: int | None = None,
    ) -> None:
        payload = {
            "source_id": self.source_id, "chat_id": int(message.chat_id),
            "message_id": int(message.message_id),
            "grouped_id": int(message.grouped_id) if message.grouped_id else None,
            "message_date": message.date, "kind": (kind or "other")[:20],
            "status": (status or STATUS_SKIPPED)[:20], "reason": (reason or "")[:200] or None,
            "file_sha256": sha256 or None, "file_size": int(file_size) if file_size else None,
            "file_unique_id": (message.file_unique_id or None) and str(message.file_unique_id)[:128],
            "queue_item_id": queue_item_id,
        }
        try:
            await asyncio.to_thread(repository.record_tg_message, payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось записать telegram_messages (%s): %s", kind, exc)


__all__ = [
    "Downloader", "MessageResult", "STATUS_DUPLICATE", "STATUS_FAILED",
    "STATUS_INGESTED", "STATUS_QUEUED", "STATUS_SKIPPED", "TgPipeline",
    "_Candidate", "hash_file",
]
