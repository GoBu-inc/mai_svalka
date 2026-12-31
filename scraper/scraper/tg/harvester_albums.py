"""Разбор смешанных/документных альбомов, дефолтов источника и облачных постов TG (F.3)."""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any, Callable

from .. import censorship, repository
from ..extract.page_grouping import is_photo_item
from ..fetching import make_client
from ..logging_setup import get_logger
from ..pipeline import censor_gate
from ..settings import Settings
from . import cloud as cloud_pkg
from .cloud import gdrive as gdrive_mod
from .cloud import yandex as yandex_mod
from .cloud.detect import HOST_GDRIVE, HOST_YANDEX, detect_cloud_folders, detect_cloud_links
from .harvester_context import build_context
from .harvester_posts import TgPost
from .harvester_types import ALLOWED_EXT, SyncStats
from .signals import is_advertisement

logger = get_logger("tg.harvester")


def build_unit_context(
    posts: list[TgPost],
    index_of: dict[int, int],
    unit: list[TgPost],
) -> str:
    """Общий контекст группы (ветка форума + все подписи группы + окно ±2)."""
    if not unit:
        return ""
    head = unit[0]
    context_text = build_context(posts, index_of.get(head.message_id, 0))
    captions = "\n".join(item.text for item in unit if item.text.strip())
    topic_title = next((item.topic_title for item in unit if item.topic_title), "")
    topic_line = f"Ветка: {topic_title}" if topic_title else ""
    return "\n".join(
        part for part in (topic_line, captions, context_text) if part
    ).strip()


def expand_unit_items(
    unit: list[TgPost],
    *,
    last_id: int,
    max_file_bytes: int,
    select_fn: Callable[..., tuple[bool, str, str]],
) -> list[dict[str, Any]]:
    """Разбирает юнит (вкл. документные и смешанные альбомы) в список задач плана.

    Фото-элементы группы объединяются в один элемент `kind="photo"`, а каждый
    документ группы (`unit[1:]` не теряются!) идёт отдельным элементом `kind="document"`.
    """
    if not unit:
        return []
    if len(unit) == 1:
        head = unit[0]
        take, reason, kind = select_fn(
            head,
            last_msg_id=last_id,
            max_doc_bytes=max_file_bytes,
            max_photo_bytes=max_file_bytes,
        )
        if not take:
            return [{"kind": "skip", "posts": unit, "head": head, "reason": reason}]
        return [{"kind": kind, "posts": unit, "head": head, "reason": ""}]

    photo_items = [item for item in unit if is_photo_item(item)]
    doc_items = [
        item for item in unit if item.has_document and not is_photo_item(item)
    ]
    if not photo_items and not doc_items:
        head = unit[0]
        take, reason, kind = select_fn(
            head,
            last_msg_id=last_id,
            max_doc_bytes=max_file_bytes,
            max_photo_bytes=max_file_bytes,
        )
        if not take:
            return [{"kind": "skip", "posts": unit, "head": head, "reason": reason}]
        return [{"kind": kind, "posts": unit, "head": head, "reason": ""}]

    entries: list[dict[str, Any]] = []
    raw_gid = next((int(item.grouped_id) for item in unit if getattr(item, "grouped_id", None)), None)
    mixed_or_multi_doc = raw_gid is not None and (
        len(doc_items) >= 2 or (bool(photo_items) and bool(doc_items))
    )
    if photo_items:
        if any(item.text.strip() and is_advertisement(item.text) for item in unit):
            entries.append(
                {
                    "kind": "skip",
                    "posts": photo_items,
                    "head": photo_items[0],
                    "reason": "advertisement",
                }
            )
        else:
            valid_photos: list[TgPost] = []
            for photo in photo_items:
                take, reason, _kind = select_fn(
                    photo,
                    last_msg_id=last_id,
                    max_doc_bytes=max_file_bytes,
                    max_photo_bytes=max_file_bytes,
                )
                if take:
                    valid_photos.append(photo)
                else:
                    entries.append(
                        {
                            "kind": "skip",
                            "posts": [photo],
                            "head": photo,
                            "reason": reason,
                        }
                    )
            if valid_photos:
                photo_entry: dict[str, Any] = {
                    "kind": "photo",
                    "posts": valid_photos,
                    "head": valid_photos[0],
                    "reason": "",
                }
                if mixed_or_multi_doc:
                    photo_entry["album_grouped_id"] = raw_gid
                entries.append(photo_entry)

    for doc in doc_items:
        take, reason, _kind = select_fn(
            doc,
            last_msg_id=last_id,
            max_doc_bytes=max_file_bytes,
            max_photo_bytes=max_file_bytes,
        )
        if not take:
            entries.append(
                {"kind": "skip", "posts": [doc], "head": doc, "reason": reason}
            )
        else:
            doc_entry: dict[str, Any] = {
                "kind": "document",
                "posts": [doc],
                "head": doc,
                "reason": "",
            }
            if mixed_or_multi_doc:
                doc_entry["album_grouped_id"] = raw_gid
            entries.append(doc_entry)

    entries.sort(key=lambda item: min(int(p.message_id) for p in item["posts"]))
    return entries


def load_source_defaults(
    repo: Any, source_id: int
) -> tuple[int | None, int | None]:
    """Читает `default_institute_id` и `default_subject_id` из `web_sources`."""
    if not source_id:
        return None, None
    getter = getattr(repo, "get_source", None)
    if not callable(getter):
        return None, None
    try:
        source = getter(int(source_id)) or {}
    except Exception as exc:  # noqa: BLE001
        logger.debug("get_source(%s) недоступен: %s", source_id, exc)
        return None, None
    if not isinstance(source, dict):
        return None, None
    inst_raw = source.get("default_institute_id")
    subj_raw = source.get("default_subject_id")
    inst_id = int(inst_raw) if inst_raw else None
    subj_id = int(subj_raw) if subj_raw else None
    return inst_id, subj_id


def propose_cloud_folders_in_posts(posts: list[TgPost], *, chat_id: int) -> None:
    """Регистрирует публичные папки облаков (в т.ч. GDrive) из постов канала."""
    try:
        from .. import discovery
    except Exception:  # noqa: BLE001
        return
    for post in posts:
        text = str(post.text or "")
        if not text:
            continue
        if not detect_cloud_folders(text, limit=3):
            continue
        try:
            discovery.propose_external_links(
                text, discovered_from=f"tg:{int(chat_id)}"
            )
        except Exception:  # noqa: BLE001
            continue


def _process_cloud_post_sync(
    hv_mod: Any,
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
    tmp_dir: Path,
    max_file_bytes: int,
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
) -> str:
    """Скачивает и публикует облачные файлы короткого поста (вне `telegram.lock`)."""
    text = str(post.text or "")
    try:
        from .. import discovery

        discovery.propose_external_links(text, discovered_from=f"tg:{int(chat_id)}")
    except Exception as exc:  # noqa: BLE001
        logger.debug("propose_external_links недоступен: %s", exc)

    if not getattr(settings, "tg_cloud_enabled", True):
        return "skipped"
    links = detect_cloud_links(text, limit=3)
    if not links:
        return "skipped"

    allowed_ext = tuple(getattr(settings, "tg_allowed_ext", ALLOWED_EXT) or ALLOWED_EXT)
    gh_token = str(getattr(settings, "tg_github_token", "") or "")
    repo = getattr(hv_mod, "repository", repository)
    outcomes: list[str] = []

    with make_client(settings) as client:
        for link in links:
            if link.host == HOST_GDRIVE:
                link_allowed_ext = tuple(dict.fromkeys([*allowed_ext, *gdrive_mod.EDU_EXTENSIONS]))
            elif link.host == HOST_YANDEX:
                link_allowed_ext = tuple(dict.fromkeys([*allowed_ext, *yandex_mod.EDU_EXTENSIONS]))
            else:
                link_allowed_ext = allowed_ext
            try:
                files = cloud_pkg.resolve(
                    client,
                    link,
                    gh_token=gh_token,
                    limit=gdrive_mod.MAX_FOLDER_FILES if link.host == HOST_GDRIVE else 8,
                    max_file_bytes=max_file_bytes,
                    allowed_ext=link_allowed_ext,
                )
            except Exception as exc:  # noqa: BLE001
                logger.info("TG облако %s: ошибка разбора (%s)", link.host, exc)
                continue

            if link.host == "yandex" and any(
                getattr(item, "folder_path", "") for item in files
            ):
                try:
                    from .. import discovery

                    folder_paths = [
                        item.folder_path for item in files if item.folder_path
                    ]
                    sample_names = [
                        item.filename_hint for item in files if item.filename_hint
                    ]
                    discovery.propose_yandex_folder(
                        link.url,
                        stats={
                            "total_files": len(files),
                            "sample_names": sample_names,
                            "folder_paths": folder_paths,
                        },
                        discovered_from=f"tg:{int(chat_id)}",
                    )
                except Exception:  # noqa: BLE001
                    pass

            for cloud_file in files:
                if cloud_file.md5 or cloud_file.sha256:
                    try:
                        existing = repo.find_existing_file(
                            cloud_file.sha256 or None, cloud_file.md5 or None
                        )
                        queued = (
                            repo.find_queue_by_sha(cloud_file.sha256)
                            if cloud_file.sha256
                            else None
                        )
                    except Exception:  # noqa: BLE001
                        existing, queued = None, None
                    if existing or queued:
                        stats.deduped += 1
                        stats.reject("duplicate_cloud_meta")
                        continue

                pre = censorship.check_parts(
                    cloud_file.filename_hint,
                    getattr(cloud_file, "folder_path", ""),
                )
                if censor_gate.is_hard_or_profanity(pre):
                    category, _frag = censor_gate.verdict_detail(pre)
                    stats.skipped += 1
                    stats.reject(f"censored:{category}")
                    continue

                try:
                    downloaded = cloud_pkg.download(
                        client,
                        cloud_file,
                        tmp_dir,
                        max_bytes=max_file_bytes,
                        allowed_ext=link_allowed_ext,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.info("TG облако %s: скачивание отклонено (%s)", link.host, exc)
                    continue

                dl_path = Path(downloaded.path)
                try:
                    data = dl_path.read_bytes()
                finally:
                    try:
                        dl_path.unlink(missing_ok=True)
                    except OSError:
                        pass

                folder_path = str(getattr(cloud_file, "folder_path", "") or "")
                cloud_ctx = "\n".join(
                    part for part in (context_text, folder_path) if part
                )
                outcome = hv_mod._publish(
                    ctx,
                    settings,
                    handle=handle,
                    chat_id=chat_id,
                    post=post,
                    context_text=cloud_ctx,
                    data=data,
                    filename=downloaded.filename,
                    source_id=source_id,
                    stats=stats,
                    default_institute_id=default_institute_id,
                    default_subject_id=default_subject_id,
                )
                outcomes.append(outcome)

    if "ingested" in outcomes:
        return "ingested"
    if "pending" in outcomes:
        return "pending"
    if "failed" in outcomes:
        return "failed"
    return "skipped"


async def process_cloud_post(
    hv_mod: Any,
    ctx: Any,
    settings: Settings,
    *,
    handle: str,
    chat_id: int,
    post: TgPost,
    context_text: str,
    source_id: int,
    stats: SyncStats,
    tmp_dir: Path,
    max_file_bytes: int,
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
) -> str:
    """Async-обёртка над `_process_cloud_post_sync` для Фазы B."""
    return await asyncio.to_thread(
        _process_cloud_post_sync,
        hv_mod,
        ctx,
        settings,
        handle=handle,
        chat_id=chat_id,
        post=post,
        context_text=context_text,
        source_id=source_id,
        stats=stats,
        tmp_dir=tmp_dir,
        max_file_bytes=max_file_bytes,
        default_institute_id=default_institute_id,
        default_subject_id=default_subject_id,
    )


def _ctx_with_defaults(
    ctx: Any, default_institute_id: int | None, default_subject_id: int | None
) -> Any:
    if default_institute_id is None and default_subject_id is None:
        return ctx

    class _CtxProxy:
        def __getattr__(self, name: str) -> Any:
            return getattr(ctx, name)

    proxy = _CtxProxy()
    proxy.default_institute_id = default_institute_id
    proxy.default_subject_id = default_subject_id
    return proxy


def _defaults_kwargs(
    fn: Any, default_institute_id: int | None, default_subject_id: int | None
) -> dict[str, Any]:
    if default_institute_id is None and default_subject_id is None:
        return {}
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    extra: dict[str, Any] = {}
    if has_var_kw or "default_institute_id" in params:
        extra["default_institute_id"] = default_institute_id
    if has_var_kw or "default_subject_id" in params:
        extra["default_subject_id"] = default_subject_id
    return extra


async def process_staged_entry(
    hv_mod: Any,
    ctx: Any,
    settings: Settings,
    entry: dict[str, Any],
    *,
    handle: str,
    chat_id: int,
    source_id: int,
    stats: SyncStats,
    phash: Any,
    tmp_dir: Path,
    max_file_bytes: int,
    default_institute_id: int | None = None,
    default_subject_id: int | None = None,
) -> str:
    """Обрабатывает один элемент плана в Фазе B (после освобождения `telegram.lock`)."""
    head: TgPost = entry["head"]
    kind = str(entry["kind"])
    context_text = str(entry["context_text"])
    album_gid = entry.get("album_grouped_id")
    series_key = (
        f"tg_album:{int(chat_id)}:{int(album_gid)}"
        if album_gid is not None and chat_id
        else None
    )
    series_kwargs: dict[str, Any] = {"series_key": series_key} if series_key else {}
    if kind == "photo":
        photo_ctx = _ctx_with_defaults(ctx, default_institute_id, default_subject_id)
        return await hv_mod._process_photo_files(
            photo_ctx, settings, handle=handle, chat_id=chat_id,
            downloaded_pages=entry["pages"], context_text=context_text,
            source_id=source_id, stats=stats, phash=phash,
            pre_skipped=entry["pre_skipped"],
            **_defaults_kwargs(hv_mod._process_photo_files, default_institute_id, default_subject_id),
            **series_kwargs,
        )
    if kind == "document":
        doc_path: Path = entry["path"]
        try:
            data = await asyncio.to_thread(doc_path.read_bytes)
        finally:
            try:
                doc_path.unlink(missing_ok=True)
            except OSError:
                pass
        return await asyncio.to_thread(
            hv_mod._publish, ctx, settings, handle=handle, chat_id=chat_id,
            post=head, context_text=context_text, data=data,
            filename=entry["filename"], source_id=source_id, stats=stats,
            default_institute_id=default_institute_id, default_subject_id=default_subject_id,
            **series_kwargs,
        )
    if kind == "cloud":
        return await process_cloud_post(
            hv_mod, ctx, settings, handle=handle, chat_id=chat_id, post=head,
            context_text=context_text, source_id=source_id, stats=stats,
            tmp_dir=tmp_dir, max_file_bytes=max_file_bytes,
            default_institute_id=default_institute_id, default_subject_id=default_subject_id,
        )
    if default_institute_id is None and default_subject_id is None:
        return await hv_mod._process_guide(
            ctx, settings, handle=handle, chat_id=chat_id, post=head,
            context_text=context_text, source_id=source_id, stats=stats,
        )
    return await asyncio.to_thread(
        hv_mod._publish, ctx, settings, handle=handle, chat_id=chat_id,
        post=head, context_text=context_text, data=str(head.text or "").encode("utf-8"),
        filename=f"Учебный_материал_{int(head.message_id)}.md", source_id=source_id, stats=stats,
        default_institute_id=default_institute_id, default_subject_id=default_subject_id,
    )


__all__ = [
    "build_unit_context",
    "expand_unit_items",
    "load_source_defaults",
    "process_cloud_post",
    "process_staged_entry",
    "propose_cloud_folders_in_posts",
]
