"""Единственное место, где подключается Telethon.

Строго **read-only**: `get_entity` / `get_messages` / `download_media`.
Никаких вступлений в чаты по инвайтам, исходящих сообщений и реакций — за это
отвечает и код, и тест-страж `tests/test_tg_readonly_guard.py`.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Callable

from .. import locks
from ..logging_setup import get_logger
from ..settings import Settings
from .limiter import TgRateLimiter, call_with_floodwait, flood_wait_seconds
from .telethon_session import (
    FILE_REFERENCE_ERROR_NAMES,
    PROXY_TYPES,
    TelegramAuthError,
    TelegramConfigError,
    TelegramReadOnlyError,
    _make_session,
    _remember_source,
    _require_credentials,
    interactive_login,
    interactive_login_to_file,
    is_file_reference_expired,
    parse_proxy,
    session_file_parts,
    session_file_path,
    session_lock_path,
    session_source_marker,
    session_sources,
)
from .types import (
    KIND_CHANNEL,
    KIND_GROUP,
    KIND_MEGAGROUP,
    TgDialog,
    TgMessage,
    TgTopic,
    dialog_view,
    message_view,
    normalized_entity_id,
    topic_view,
)

logger = get_logger("tg.telethon")

DOWNLOAD_TIMEOUT_SECONDS = 180
DOWNLOAD_REFERENCE_RETRIES = 2
INVITE_MARKERS = ("t.me/+", "joinchat/", "t.me/joinchat")
_ALLOWED_DIALOG_KINDS = frozenset({KIND_CHANNEL, KIND_MEGAGROUP, KIND_GROUP})


def build_client(settings: Settings, *, source: str | None = None):
    """Создаёт TelegramClient: файл сессии или `TG_SESSION_STRING` (Фаза 9A/12)."""
    _require_credentials(settings)
    from telethon import TelegramClient

    return TelegramClient(
        _make_session(settings, source),
        settings.tg_api_id,
        settings.tg_api_hash,
        device_model="MAI Student Hub",
        system_version="Linux",
        app_version="mai-svalka-tg/1.0",
        proxy=parse_proxy(settings.tg_proxy),
        flood_sleep_threshold=0,
        connection_retries=3,
        retry_delay=5,
        timeout=30,
        auto_reconnect=True,
    )


async def _safe_disconnect(client: Any) -> None:
    try:
        if client is not None and client.is_connected():
            await client.disconnect()
    except Exception:  # noqa: BLE001
        logger.debug("disconnect пробного клиента не удался")


class TelegramGateway:
    """Тонкая обёртка над Telethon: паузы, FloodWait, read-only операции."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Any = None,
        limiter: TgRateLimiter | None = None,
        lock_path: str | Path | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self.limiter = limiter or TgRateLimiter(settings.tg_delay_min, settings.tg_delay_max)
        self.session_source: str | None = None
        self._lock_path = lock_path
        self._tg_lock: locks.FileLock | None = None
        self._rpc_lock = asyncio.Lock()

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = build_client(self.settings)
        return self._client

    async def _acquire_telegram_lock(self) -> None:
        wait = max(0, int(getattr(self.settings, "tg_lock_wait_seconds", 0) or 0))
        lock = locks.telegram_lock(session_lock_path(self.settings, self._lock_path), timeout=wait)
        if not await asyncio.to_thread(lock.acquire, wait):
            raise TelegramConfigError(
                "Telegram-сессия занята другим процессом "
                f"(lock {lock.path}); повторите позже или дождитесь завершения текущего сбора"
            )
        self._tg_lock = lock

    def _release_telegram_lock(self) -> None:
        lock = self._tg_lock
        self._tg_lock = None
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001
                logger.debug("release telegram lock не удался")

    async def _connect_authorized(self) -> Any:
        """Подключает первый АВТОРИЗОВАННЫЙ источник сессии (file → string)."""
        sources = session_sources(self.settings)
        if not sources:
            raise TelegramConfigError(
                "нет авторизованной сессии: выполните `docker compose exec -it scraper "
                "python -m scraper tg-login` (файл /app/.state/tg_user.session)"
            )
        tried: list[str] = []
        for source in sources:
            client = None
            try:
                client = build_client(self.settings, source=source)
                if not client.is_connected():
                    await client.connect()
                authorized = bool(await client.is_user_authorized())
            except Exception as exc:  # noqa: BLE001
                tried.append(f"{source}:{type(exc).__name__}")
                await _safe_disconnect(client)
                continue
            if not authorized:
                tried.append(f"{source}:not_authorized")
                await _safe_disconnect(client)
                continue
            if source != sources[0]:
                logger.warning("Источник сессии %s не авторизован — использую %s", sources[0], source)
            self._client = client
            self.session_source = source
            _remember_source(self.settings, source)
            return client
        raise TelegramAuthError(
            "ни один источник сессии не авторизован ("
            + ", ".join(tried)
            + "): выполните `docker compose exec -it scraper python -m scraper tg-login`"
        )

    async def __aenter__(self) -> "TelegramGateway":
        if self._client is not None:
            client = self._client
            if not client.is_connected():
                await client.connect()
            if not await client.is_user_authorized():
                raise TelegramAuthError("сессия не авторизована — выполните: python -m scraper tg-login")
            return self
        await self._acquire_telegram_lock()
        try:
            await self._connect_authorized()
        except BaseException:
            self._release_telegram_lock()
            raise
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            logger.debug("disconnect не удался (не критично)")
        finally:
            self._release_telegram_lock()

    async def _reconnect(self) -> None:
        import random as _random

        client = self._client
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            logger.debug("reconnect: disconnect не удался")
        await asyncio.sleep(_random.uniform(1.5, 3.0))
        await client.connect()
        if not await client.is_user_authorized():
            raise TelegramAuthError("сессия не авторизована после переподключения — выполните tg-login")

    async def call(self, factory: Callable[[], Any], label: str) -> Any:
        async with self._rpc_lock:
            return await call_with_floodwait(
                factory, limiter=self.limiter, on_reconnect=self._reconnect, label=label
            )

    async def paced_call(self, factory: Callable[[], Any], label: str) -> Any:
        """Один запрос с паузой, БЕЗ обработки FloodWait."""
        async with self._rpc_lock:
            await self.limiter.wait()
            try:
                return await factory()
            except Exception as exc:  # noqa: BLE001
                from .limiter import is_transient

                if flood_wait_seconds(exc) is None and is_transient(exc):
                    logger.warning("%s: сбой соединения %s — переподключение", label, type(exc).__name__)
                    await self._reconnect()
                raise

    async def resolve_chat_paced(self, chat_ref: str) -> Any:
        ref = (chat_ref or "").strip()
        if not ref:
            raise TelegramConfigError("chat_ref пуст")
        if any(marker in ref for marker in INVITE_MARKERS):
            raise TelegramReadOnlyError("приватные инвайт-ссылки запрещены: сборщик не вступает в чаты")
        try:
            return await self.paced_call(lambda: self.client.get_entity(ref), f"get_entity({ref[:40]})")
        except TelegramReadOnlyError:
            raise
        except Exception as exc:
            if flood_wait_seconds(exc) is not None or not re.fullmatch(r"-?\d{5,}", ref):
                raise
            cached = getattr(self, "_dialog_cache", None)
            if cached is None:
                raw = await self.paced_call(lambda: self.client.get_dialogs(limit=None), "get_dialogs(paced)")
                cached = list(raw or [])
                self._dialog_cache = cached
            target_id = int(ref)
            for dialog in cached:
                entity = getattr(dialog, "entity", None)
                if entity is not None and int(normalized_entity_id(entity)) == target_id:
                    return entity
            raise

    async def fetch_message_paced(self, entity: Any, message_id: int) -> Any:
        raw = await self.paced_call(
            lambda: self.client.get_messages(entity, ids=int(message_id)), f"get_messages({message_id})"
        )
        return raw[0] if isinstance(raw, list) and raw else (None if isinstance(raw, list) else raw)

    async def download_media_paced(self, raw_message: Any, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        path = await asyncio.wait_for(
            self.paced_call(
                lambda: self.client.download_media(raw_message, file=str(dest)), "download_media(paced)"
            ),
            timeout=DOWNLOAD_TIMEOUT_SECONDS,
        )
        if not path:
            raise TelegramConfigError("Telegram не отдал файл (media недоступно)")
        return int(Path(path).stat().st_size)

    @staticmethod
    def _title_of(entity: Any) -> tuple[str, str]:
        return (
            str(getattr(entity, "title", "") or getattr(entity, "username", "") or ""),
            str(getattr(entity, "username", "") or ""),
        )

    async def resolve_chat(self, chat_ref: str) -> Any:
        """Резолвит `@username` / ссылку / numeric id. Инвайты запрещены."""
        ref = (chat_ref or "").strip()
        if not ref:
            raise TelegramConfigError("chat_ref пуст")
        if any(marker in ref for marker in INVITE_MARKERS):
            raise TelegramReadOnlyError("приватные инвайт-ссылки запрещены: сборщик не вступает в чаты")
        try:
            return await self.call(lambda: self.client.get_entity(ref), f"get_entity({ref[:40]})")
        except TelegramReadOnlyError:
            raise
        except Exception:
            if not re.fullmatch(r"-?\d{5,}", ref):
                raise
            entity = await self.find_dialog_by_id(int(ref))
            if entity is None:
                raise
            return entity

    async def find_dialog_by_id(self, chat_id: int) -> Any:
        """`-100…` → entity из диалогов аккаунта (кэш `access_hash` без вступления)."""
        cached = getattr(self, "_dialog_cache", None)
        if cached is None:
            raw = await self.call(lambda: self.client.get_dialogs(limit=None), "get_dialogs")
            cached = list(raw or [])
            self._dialog_cache = cached
        for dialog in cached:
            entity = getattr(dialog, "entity", None)
            if entity is not None and int(normalized_entity_id(entity)) == int(chat_id):
                return entity
        return None

    async def refresh_messages(self, entity: Any, ids: list[int] | int) -> list[Any]:
        """Перечитывает сообщения с сервера — свежий `file_reference` для медиа."""
        if entity is None:
            return []
        raw_ids = [ids] if isinstance(ids, int) else list(ids or [])
        wanted = [int(item) for item in raw_ids if int(item or 0)]
        if not wanted:
            return []
        payload: Any = wanted[0] if len(wanted) == 1 else wanted
        raw = await self.call(
            lambda: self.client.get_messages(entity, ids=payload), f"get_messages(refresh:{len(wanted)})"
        )
        if raw is None:
            return []
        if not isinstance(raw, list):
            raw = [raw]
        return [item for item in raw if item is not None]

    async def fetch_history(
        self, entity: Any, *, limit: int, min_id: int = 0, reverse: bool = False, reply_to: int | None = None
    ) -> list[TgMessage]:
        """Сообщения чата (по возрастанию id)."""
        title, username = self._title_of(entity)
        raw = await self.call(
            lambda: self.client.get_messages(
                entity, limit=max(1, int(limit)), min_id=int(min_id or 0), reverse=bool(reverse), reply_to=reply_to
            ),
            "get_messages",
        )
        views = [message_view(item, chat_title=title, chat_username=username) for item in (raw or [])]
        return sorted(views, key=lambda view: view.message_id)

    async def fetch_topics(self, entity: Any, *, limit: int = 0) -> list[TgTopic]:
        """Топики форума (мегагруппы). Для обычного чата/канала — пустой список."""
        if entity is None or not bool(getattr(entity, "forum", False)):
            return []
        from telethon.tl.functions.messages import GetForumTopicsRequest

        topics: list[TgTopic] = []
        seen: set[int] = set()
        offset_topic = 0
        page_size = 100
        for _page in range(10):
            try:
                result = await self.call(
                    lambda offset_topic=offset_topic: self.client(
                        GetForumTopicsRequest(
                            peer=entity, offset_date=None, offset_id=0, offset_topic=offset_topic, limit=page_size
                        )
                    ),
                    "GetForumTopics",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось получить топики форума: %s", exc)
                break
            page = [v for item in (getattr(result, "topics", None) or []) if (v := topic_view(item)) is not None]
            added = 0
            for topic in page:
                if topic.topic_id not in seen:
                    seen.add(topic.topic_id)
                    topics.append(topic)
                    added += 1
            if limit and len(topics) >= int(limit):
                return topics[: int(limit)]
            if not page or added == 0 or len(page) < page_size:
                break
            offset_topic = page[-1].topic_id
        return topics

    async def list_dialogs_with_entities(self, *, limit: int = 0) -> list[tuple[TgDialog, Any]]:
        """Группы/каналы аккаунта с entity (личные переписки User отброшены)."""
        raw = await self.call(lambda: self.client.get_dialogs(limit=(int(limit) or None)), "get_dialogs")
        entries: list[tuple[TgDialog, Any]] = []
        for item in raw or []:
            view = dialog_view(item)
            if view is None or view.kind not in _ALLOWED_DIALOG_KINDS:
                continue
            entries.append((view, getattr(item, "entity", None) or getattr(item, "peer", None)))
        return entries

    async def list_dialogs(self, *, limit: int = 0) -> list[TgDialog]:
        """Группы/каналы аккаунта для `tg-list-chats` (личные переписки — нет)."""
        return [view for view, _entity in await self.list_dialogs_with_entities(limit=limit)]

    async def whoami(self) -> dict[str, Any]:
        me = await self.call(lambda: self.client.get_me(), "get_me")
        if me is None:
            return {"authorized": False, "session_source": self.session_source}
        return {
            "authorized": True,
            "user_id": int(getattr(me, "id", 0) or 0),
            "is_bot": bool(getattr(me, "bot", False)),
            "session_source": self.session_source,
        }

    async def search_public(self, query: str, *, limit: int = 20) -> list[Any]:
        from telethon.tl import functions

        result = await self.paced_call(
            lambda: self.client(functions.contacts.SearchRequest(q=str(query), limit=max(1, int(limit)))),
            f"contacts.Search({str(query)[:30]})",
        )
        return list(getattr(result, "chats", None) or [])

    async def recommendations(self, entity: Any) -> list[Any]:
        from telethon.tl import functions

        result = await self.paced_call(
            lambda: self.client(functions.channels.GetChannelRecommendationsRequest(channel=entity)),
            "GetChannelRecommendations",
        )
        return list(getattr(result, "chats", None) or [])

    async def channel_about(self, entity: Any) -> str:
        from telethon.tl import functions

        try:
            full = await self.paced_call(
                lambda: self.client(functions.channels.GetFullChannelRequest(channel=entity)),
                "GetFullChannel",
            )
        except Exception as exc:  # noqa: BLE001
            if flood_wait_seconds(exc) is not None:
                raise
            return ""
        return str(getattr(getattr(full, "full_chat", None), "about", "") or "")

    async def download_document(
        self, message: TgMessage, dest: Path, *, entity: Any = None, album_ids: list[int] | None = None
    ) -> int:
        return await self._download(message, dest, "download_document", entity=entity, album_ids=album_ids)

    async def download_photo(
        self, message: TgMessage, dest: Path, *, entity: Any = None, album_ids: list[int] | None = None
    ) -> int:
        return await self._download(message, dest, "download_photo", entity=entity, album_ids=album_ids)

    async def _refresh_after_expired(
        self, raw: Any, entity: Any, album_ids: list[int] | None
    ) -> Any:
        raw_id = int(getattr(raw, "id", 0) or getattr(raw, "message_id", 0) or 0)
        ids = list(dict.fromkeys([*(int(i or 0) for i in (album_ids or [])), raw_id]))
        ids = [i for i in ids if i]
        if raw_id and raw_id in ids:
            ids.remove(raw_id)
            ids.insert(0, raw_id)
        if not ids:
            return None
        try:
            fresh = await self.refresh_messages(entity, ids)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось освежить сообщение(я) %s: %s", ids[:5], exc)
            return None
        for item in fresh:
            if int(getattr(item, "id", 0) or 0) == raw_id:
                return item
        return fresh[0] if len(ids) == 1 and fresh else None

    async def _download(
        self, message: Any, dest: Path, label: str, *, entity: Any = None, album_ids: list[int] | None = None
    ) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = getattr(message, "raw", message)
        attempts = 1 + max(0, int(DOWNLOAD_REFERENCE_RETRIES))
        for attempt in range(1, attempts + 1):
            try:
                path = await asyncio.wait_for(
                    self.call(lambda raw=raw: self.client.download_media(raw, file=str(dest)), label),
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                raise TelegramConfigError(
                    f"Telegram не отдал файл за {DOWNLOAD_TIMEOUT_SECONDS} c ({label})"
                ) from exc
            except Exception as exc:  # noqa: BLE001
                if not is_file_reference_expired(exc) or attempt >= attempts or entity is None:
                    raise
                fresh = await self._refresh_after_expired(raw, entity, album_ids)
                if fresh is None:
                    raise
                logger.info("%s: file reference истёк — освежено (%s/%s)", label, attempt + 1, attempts)
                raw = fresh
                if hasattr(message, "raw"):
                    try:
                        message.raw = fresh
                    except Exception:  # noqa: BLE001
                        pass
                continue
            if not path:
                raise TelegramConfigError("Telegram не отдал файл (media недоступно)")
            return int(Path(path).stat().st_size)
        raise TelegramConfigError(f"Telegram не отдал файл после {attempts} попыток ({label})")


__all__ = [
    "DOWNLOAD_REFERENCE_RETRIES", "DOWNLOAD_TIMEOUT_SECONDS", "FILE_REFERENCE_ERROR_NAMES",
    "INVITE_MARKERS", "PROXY_TYPES", "TelegramAuthError", "TelegramConfigError",
    "TelegramGateway", "TelegramReadOnlyError", "_make_session", "_remember_source",
    "_require_credentials", "build_client", "interactive_login", "interactive_login_to_file",
    "is_file_reference_expired", "parse_proxy", "session_file_parts", "session_file_path",
    "session_lock_path", "session_source_marker", "session_sources",
]
