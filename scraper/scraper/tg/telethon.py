"""Единственное место, где подключается Telethon.

Строго **read-only**: `get_entity` / `get_messages` / `download_media`.
Никаких вступлений в чаты по инвайтам, исходящих сообщений и реакций — за это
отвечает и код, и тест-страж `tests/test_tg_readonly_guard.py`.

Прокси: `TG_PROXY` (фолбэк на `ALL_PROXY`) в формате `socks5://user:pass@host:port`
— тот же приём, что у сервиса `bot` (`ALL_PROXY=socks5://host.docker.internal:10808`).
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from .. import locks
from ..logging_setup import get_logger
from ..settings import Settings
from .limiter import TgRateLimiter, call_with_floodwait, flood_wait_seconds
from .types import (
    TgDialog,
    TgMessage,
    TgTopic,
    dialog_view,
    message_view,
    normalized_entity_id,
    topic_view,
)

logger = get_logger("tg.telethon")

#: Предохранитель от «зависшего» скачивания: Telethon может ждать ответ DC
#: бесконечно, а обход не должен стоять на одном файле.
DOWNLOAD_TIMEOUT_SECONDS = 180
#: Сколько раз пробовать загрузку со свежим `file_reference`: `file_reference`
#: медиа живёт ~1 час, и при долгом обходе старые сообщения «протухают»
#: (`FileReferenceExpiredError: The file reference has expired`).
DOWNLOAD_REFERENCE_RETRIES = 2
FILE_REFERENCE_ERROR_NAMES = frozenset({"FileReferenceExpiredError"})

INVITE_MARKERS = ("t.me/+", "joinchat/", "t.me/joinchat")
PROXY_TYPES = {"socks5": "socks5", "socks5h": "socks5", "socks4": "socks4", "http": "http", "https": "http"}


class TelegramConfigError(RuntimeError):
    """Не хватает настроек (ключи/сессия/chat_ref)."""


class TelegramAuthError(RuntimeError):
    """Сессия не авторизована или истекла."""


class TelegramReadOnlyError(RuntimeError):
    """Попытка действия, запрещённого политикой read-only (инвайты и т.п.)."""


def is_file_reference_expired(exc: BaseException) -> bool:
    """Истёк ли `file_reference` (Telethon `FileReferenceExpiredError`).

    Тип определяется и по `telethon.errors.rpcerrorlist.FileReferenceExpiredError`,
    и по имени класса — в тестах без Telethon достаточно локального фейка.
    """
    if any(cls.__name__ in FILE_REFERENCE_ERROR_NAMES for cls in type(exc).__mro__):
        return True
    try:
        from telethon.errors.rpcerrorlist import FileReferenceExpiredError
    except Exception:  # noqa: BLE001 — Telethon не установлен/старая версия
        return False
    return isinstance(exc, FileReferenceExpiredError)


def parse_proxy(url: str | None) -> dict[str, Any] | None:
    """`socks5://user:pass@host:port` → dict для Telethon (None — без прокси)."""
    raw = (url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "socks5://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        logger.warning("TG_PROXY: не удалось разобрать URL, работаю без прокси")
        return None
    proxy_type = PROXY_TYPES.get((parts.scheme or "").lower())
    if not proxy_type or not parts.hostname or not port:
        logger.warning("TG_PROXY: неполный URL (%s), работаю без прокси", parts.scheme)
        return None
    proxy: dict[str, Any] = {
        "proxy_type": proxy_type,
        "addr": parts.hostname,
        "port": int(port),
        "rdns": True,
    }
    if parts.username:
        proxy["username"] = unquote(parts.username)
    if parts.password:
        proxy["password"] = unquote(parts.password)
    return proxy


def _require_credentials(settings: Settings) -> None:
    if settings.tg_api_id <= 0 or not settings.tg_api_hash:
        raise TelegramConfigError("TG_API_ID/TG_API_HASH не заданы (см. .env.example)")


def session_file_parts(path: str) -> tuple[str, str]:
    """`/app/.state/tg_user.session` → `("tg_user", "/app/.state")` для SQLiteSession."""
    target = Path(str(path or "")).expanduser()
    name = target.name
    if name.endswith(".session"):
        name = name[: -len(".session")]
    return (name or "tg_user"), str(target.parent or ".")


def session_file_path(settings: Settings) -> Path | None:
    """Существующий файл сессии из `TG_SESSION_FILE` (или None)."""
    raw = str(getattr(settings, "tg_session_file", "") or "").strip()
    if not raw:
        return None
    try:
        path = Path(raw).expanduser()
        return path if path.is_file() else None
    except OSError:
        return None


def session_sources(settings: Settings) -> list[str]:
    """Доступные источники сессии в порядке приоритета (`file` / `string`).

    Фаза 12: `tg-login` обновляет файл, поэтому по умолчанию он первый
    (`TG_SESSION_PREFER=string` меняет порядок). Неавторизованный источник
    не блокирует работу — `TelegramGateway` пробует следующий.
    """
    has_file = session_file_path(settings) is not None
    has_string = bool(str(getattr(settings, "tg_session_string", "") or "").strip())
    prefer = str(getattr(settings, "tg_session_prefer", "file") or "file").strip().lower()
    order = ("string", "file") if prefer in {"string", "env"} else ("file", "string")
    return [
        name
        for name in order
        if (name == "file" and has_file) or (name == "string" and has_string)
    ]


def session_source_marker(settings: Settings) -> Path:
    """Файл-маркер с фактически использованным источником сессии (диагностика)."""
    base = Path(str(getattr(settings, "tg_session_file", "") or "/app/.state/tg_user.session"))
    return base.parent / "tg_session_source.txt"


def _remember_source(settings: Settings, source: str) -> None:
    """Пишем `file|string` + время, чтобы утром было видно, чем шёл сбор."""
    try:
        marker = session_source_marker(settings)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{source} {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
    except Exception:  # noqa: BLE001 — маркер не должен ломать подключение
        logger.debug("не удалось записать маркер источника сессии")


def session_lock_path(
    settings: Settings, lock_path: str | Path | None = None
) -> Path:
    """Путь file-lock Telethon-сессии (рядом с файлом сессии / `.state/telegram.lock`)."""
    if lock_path:
        return Path(lock_path)
    session_file = str(getattr(settings, "tg_session_file", "") or "").strip()
    if session_file:
        # Рядом с файлом сессии: в контейнере это `/app/.state/telegram.lock`,
        # в тестах (tmp-сессия) — изолированный временный каталог.
        return Path(session_file).expanduser().parent / "telegram.lock"
    return locks.default_telegram_lock_path()


def _make_session(settings: Settings, source: str | None = None):
    """Сессия Telethon из выбранного источника (`file` / `string`).

    Фаза 12: источник выбирает `session_sources()` — по умолчанию **файл**
    (`tg-login` пишет `/app/.state/tg_user.session`), затем `TG_SESSION_STRING`.
    Это убирает `TelegramAuthError`, когда в `.env` лежит устаревшая строка,
    а рабочий вход сделан через `tg-login`.
    """
    if source is None:
        available = session_sources(settings)
        if not available:
            raise TelegramConfigError(
                "нет авторизованной сессии: выполните `docker compose exec -it scraper "
                "python -m scraper tg-login` (файл /app/.state/tg_user.session)"
            )
        source = available[0]

    if source == "string":
        from telethon.sessions import StringSession

        raw = str(getattr(settings, "tg_session_string", "") or "").strip()
        try:
            return StringSession(raw)
        except Exception as exc:  # noqa: BLE001 — битая строка не должна ронять прогон
            raise TelegramConfigError(
                "TG_SESSION_STRING повреждён/недействителен — выполните "
                "`python -m scraper tg-login` (файл сессии надёжнее строки)"
            ) from exc

    path = session_file_path(settings)
    if path is None:
        raise TelegramConfigError(
            f"файл сессии не найден: {getattr(settings, 'tg_session_file', '')} "
            "(выполните `python -m scraper tg-login`)"
        )
    from telethon.sessions import SQLiteSession

    name, directory = session_file_parts(str(path))
    return SQLiteSession(name, directory)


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
        # Все FloodWait обрабатываем сами: await asyncio.sleep(e.seconds + 5).
        flood_sleep_threshold=0,
        connection_retries=3,
        retry_delay=5,
        timeout=30,
        auto_reconnect=True,
    )


async def _safe_disconnect(client: Any) -> None:
    """Тихо отключает клиента (пробный источник сессии)."""
    try:
        if client is not None and client.is_connected():
            await client.disconnect()
    except Exception:  # noqa: BLE001 — отключение не должно мешать перебору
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
        #: Фактически использованный источник сессии (`file`/`string`) — для отчётов.
        self.session_source: str | None = None
        #: Межпроцессный lock сессии Telethon (`/app/.state/telegram.lock`).
        self._lock_path = lock_path
        self._tg_lock: locks.FileLock | None = None
        #: W5-01 (P2-31): сериализация RPC на одном MTProto-соединении.
        self._rpc_lock = asyncio.Lock()

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = build_client(self.settings)
        return self._client

    async def _acquire_telegram_lock(self) -> None:
        """Берёт file-lock сессии, чтобы два процесса не дёргали Telethon одновременно."""
        wait = max(0, int(getattr(self.settings, "tg_lock_wait_seconds", 0) or 0))
        lock_path = session_lock_path(self.settings, self._lock_path)
        lock = locks.telegram_lock(lock_path, timeout=wait)
        ok = await asyncio.to_thread(lock.acquire, wait)
        if not ok:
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
            except Exception:  # noqa: BLE001 — release не должен маскировать ошибку
                logger.debug("release telegram lock не удался")

    async def _connect_authorized(self) -> Any:
        """Подключает первый АВТОРИЗОВАННЫЙ источник сессии (file → string).

        Фаза 12: раньше `_make_session()` брала `TG_SESSION_STRING` из `.env`
        безусловно. Если строка устаревала (а рабочий вход делался через
        `tg-login` в файл), каждая TG-команда падала с `TelegramAuthError`.
        Теперь источники перебираются, неавторизованный отключается, а
        успешный запоминается в `tg_session_source.txt`.
        """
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
            except Exception as exc:  # noqa: BLE001 — AuthKeyUnregistered/битая строка/сеть
                tried.append(f"{source}:{type(exc).__name__}")
                await _safe_disconnect(client)
                continue
            if not authorized:
                tried.append(f"{source}:not_authorized")
                await _safe_disconnect(client)
                continue
            if source != sources[0]:
                logger.warning(
                    "Источник сессии %s не авторизован — использую %s", sources[0], source
                )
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
            # Внедрённый клиент (тесты/диагностика): поведение прежнее.
            client = self._client
            if not client.is_connected():
                await client.connect()
            if not await client.is_user_authorized():
                raise TelegramAuthError(
                    "сессия не авторизована — выполните: python -m scraper tg-login"
                )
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
        """Чистое переподключение MTProto после обрыва/SecurityError (W5-01 / P2-31)."""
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
            raise TelegramAuthError(
                "сессия не авторизована после переподключения — выполните tg-login"
            )

    async def call(self, factory: Callable[[], Any], label: str) -> Any:
        async with self._rpc_lock:
            return await call_with_floodwait(
                factory,
                limiter=self.limiter,
                on_reconnect=self._reconnect,
                label=label,
            )

    async def paced_call(self, factory: Callable[[], Any], label: str) -> Any:
        """Один запрос с паузой, БЕЗ обработки FloodWait (политику задаёт вызывающий).

        Нужно разведке (`tg-discover`): там `FloodWait > 120 c` — это штатная
        остановка с сохранением прогресса, а не бесконечное ожидание.
        """
        async with self._rpc_lock:
            await self.limiter.wait()
            try:
                return await factory()
            except Exception as exc:  # noqa: BLE001
                from .limiter import flood_wait_seconds, is_transient

                if flood_wait_seconds(exc) is None and is_transient(exc):
                    logger.warning("%s: сбой соединения %s — переподключение", label, type(exc).__name__)
                    await self._reconnect()
                raise

    async def resolve_chat_paced(self, chat_ref: str) -> Any:
        """Read-only резолв чата с паузой и без бесконечного FloodWait (W2-02b)."""
        ref = (chat_ref or "").strip()
        if not ref:
            raise TelegramConfigError("chat_ref пуст")
        if any(marker in ref for marker in INVITE_MARKERS):
            raise TelegramReadOnlyError(
                "приватные инвайт-ссылки запрещены: сборщик не вступает в чаты"
            )
        try:
            return await self.paced_call(
                lambda: self.client.get_entity(ref), f"get_entity({ref[:40]})"
            )
        except TelegramReadOnlyError:
            raise
        except Exception as exc:
            if flood_wait_seconds(exc) is not None or not re.fullmatch(r"-?\d{5,}", ref):
                raise
            cached = getattr(self, "_dialog_cache", None)
            if cached is None:
                raw = await self.paced_call(
                    lambda: self.client.get_dialogs(limit=None), "get_dialogs(paced)"
                )
                cached = list(raw or [])
                self._dialog_cache = cached
            target_id = int(ref)
            for dialog in cached:
                entity = getattr(dialog, "entity", None)
                if entity is not None and int(normalized_entity_id(entity)) == target_id:
                    return entity
            raise

    async def fetch_message_paced(self, entity: Any, message_id: int) -> Any:
        """Read-only получение одного сообщения по `message_id` (FloodWait наружу)."""
        raw = await self.paced_call(
            lambda: self.client.get_messages(entity, ids=int(message_id)),
            f"get_messages({message_id})",
        )
        if isinstance(raw, list):
            return raw[0] if raw else None
        return raw

    async def download_media_paced(self, raw_message: Any, dest: Path) -> int:
        """Read-only скачивание медиа в `dest` (FloodWait наружу)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        path = await asyncio.wait_for(
            self.paced_call(
                lambda: self.client.download_media(raw_message, file=str(dest)),
                "download_media(paced)",
            ),
            timeout=DOWNLOAD_TIMEOUT_SECONDS,
        )
        if not path:
            raise TelegramConfigError("Telegram не отдал файл (media недоступно)")
        return int(Path(path).stat().st_size)

    @staticmethod
    def _title_of(entity: Any) -> tuple[str, str]:
        title = str(getattr(entity, "title", "") or getattr(entity, "username", "") or "")
        username = str(getattr(entity, "username", "") or "")
        return title, username

    async def resolve_chat(self, chat_ref: str) -> Any:
        """Резолвит `@username` / ссылку / numeric id. Инвайты запрещены.

        Числовой `chat_id` (`-100…`) Telethon резолвит только если знает
        `access_hash` — у свежей сессии кэш сущностей может быть пуст. Тогда
        один раз читаем список диалогов (`get_dialogs`, read-only) и ищем id там.
        """
        ref = (chat_ref or "").strip()
        if not ref:
            raise TelegramConfigError("chat_ref пуст")
        if any(marker in ref for marker in INVITE_MARKERS):
            raise TelegramReadOnlyError(
                "приватные инвайт-ссылки запрещены: сборщик не вступает в чаты"
            )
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
        """`-100…` → entity из диалогов аккаунта (кэш `access_hash` без вступления).

        Список диалогов читается один раз на шлюз: прогон по нескольким приватным
        чатам не делает по `GetDialogs` на каждый id.
        """
        cached = getattr(self, "_dialog_cache", None)
        if cached is None:
            raw = await self.call(lambda: self.client.get_dialogs(limit=None), "get_dialogs")
            cached = list(raw or [])
            self._dialog_cache = cached
        for dialog in cached:
            entity = getattr(dialog, "entity", None)
            if entity is None:
                continue
            if int(normalized_entity_id(entity)) == int(chat_id):
                return entity
        return None

    async def refresh_messages(self, entity: Any, ids: list[int] | int) -> list[Any]:
        """Перечитывает сообщения с сервера — свежий `file_reference` для медиа.

        Read-only `get_messages(entity, ids=...)`: для альбома передаётся список
        всех `message_id`, чтобы освежить вложения целиком.
        """
        if entity is None:
            return []
        raw_ids = [ids] if isinstance(ids, int) else list(ids or [])
        wanted = [int(item) for item in raw_ids if int(item or 0)]
        if not wanted:
            return []
        payload: Any = wanted[0] if len(wanted) == 1 else wanted
        raw = await self.call(
            lambda: self.client.get_messages(entity, ids=payload),
            f"get_messages(refresh:{len(wanted)})",
        )
        if raw is None:
            return []
        if not isinstance(raw, list):
            raw = [raw]
        return [item for item in raw if item is not None]

    async def fetch_history(
        self,
        entity: Any,
        *,
        limit: int,
        min_id: int = 0,
        reverse: bool = False,
        reply_to: int | None = None,
    ) -> list[TgMessage]:
        """Сообщения чата (по возрастанию id).

        * `reverse=True` — от старых к новым от `min_id` (чекпоинт не перескакивает
          непрочитанную историю: каждый прогон продолжает с места остановки);
        * `reply_to=<topic_id>` — сообщения конкретной ветки форума;
        * без `reverse` — последние `limit` сообщений (для probe/разведки).
        """
        title, username = self._title_of(entity)
        raw = await self.call(
            lambda: self.client.get_messages(
                entity,
                limit=max(1, int(limit)),
                min_id=int(min_id or 0),
                reverse=bool(reverse),
                reply_to=reply_to,
            ),
            "get_messages",
        )
        views = [
            message_view(item, chat_title=title, chat_username=username) for item in (raw or [])
        ]
        return sorted(views, key=lambda view: view.message_id)

    async def fetch_topics(self, entity: Any, *, limit: int = 0) -> list[TgTopic]:
        """Топики форума (мегагруппы). Для обычного чата/канала — пустой список."""
        if not bool(getattr(entity, "forum", False)):
            return []
        from telethon.tl.functions.messages import GetForumTopicsRequest

        topics: list[TgTopic] = []
        seen: set[int] = set()
        offset_topic = 0
        page_size = 100
        max_pages = 10
        for _page in range(max_pages):
            result = await self.call(
                lambda offset_topic=offset_topic: self.client(
                    GetForumTopicsRequest(
                        peer=entity,
                        offset_date=None,
                        offset_id=0,
                        offset_topic=offset_topic,
                        limit=page_size,
                    )
                ),
                "GetForumTopics",
            )
            page: list[TgTopic] = []
            for item in getattr(result, "topics", None) or []:
                view = topic_view(item)
                if view is not None:
                    page.append(view)
            added = 0
            for topic in page:
                if topic.topic_id in seen:
                    continue
                seen.add(topic.topic_id)
                topics.append(topic)
                added += 1
            if limit and len(topics) >= int(limit):
                return topics[: int(limit)]
            if not page or added == 0 or len(page) < page_size:
                break
            offset_topic = page[-1].topic_id
        return topics

    async def list_dialogs(self, *, limit: int = 0) -> list[TgDialog]:
        """Группы/каналы аккаунта для `tg-list-chats` (личные переписки — нет).

        Read-only `get_dialogs`; `FloodWait` обрабатывает общий `call`
        (`e.seconds + 5`, Фаза 9A). В отчёт попадают только `channel`,
        `megagroup`, `group` — ни контактов, ни личных сообщений.
        """
        raw = await self.call(
            lambda: self.client.get_dialogs(limit=(int(limit) or None)),
            "get_dialogs",
        )
        return [view for item in (raw or []) if (view := dialog_view(item)) is not None]

    async def whoami(self) -> dict[str, Any]:
        """Кто авторизован — БЕЗ телефона и ника (только факты для отчёта)."""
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
        """Глобальный поиск публичных каналов (`contacts.Search`) — без вступления.

        Использует `paced_call`: политику `FloodWait` задаёт вызывающий (разведка
        ждёт до 120 с, затем штатно останавливается).
        """
        from telethon.tl import functions

        result = await self.paced_call(
            lambda: self.client(
                functions.contacts.SearchRequest(q=str(query), limit=max(1, int(limit)))
            ),
            f"contacts.Search({str(query)[:30]})",
        )
        return list(getattr(result, "chats", None) or [])

    async def recommendations(self, entity: Any) -> list[Any]:
        """«Похожие каналы» (`channels.GetChannelRecommendations`) для разведки."""
        from telethon.tl import functions

        result = await self.paced_call(
            lambda: self.client(
                functions.channels.GetChannelRecommendationsRequest(channel=entity)
            ),
            "GetChannelRecommendations",
        )
        return list(getattr(result, "chats", None) or [])

    async def channel_about(self, entity: Any) -> str:
        """Описание канала (`GetFullChannel`); прочие ошибки доступа → пустая строка."""
        from telethon.tl import functions

        try:
            full = await self.paced_call(
                lambda: self.client(
                    functions.channels.GetFullChannelRequest(channel=entity)
                ),
                "GetFullChannel",
            )
        except Exception as exc:  # noqa: BLE001 — описание не критично для оценки
            if flood_wait_seconds(exc) is not None:
                raise  # FloodWait обрабатывает вызывающий (политика Фазы 9A)
            return ""
        about = getattr(getattr(full, "full_chat", None), "about", "") or ""
        return str(about)

    async def download_document(
        self,
        message: TgMessage,
        dest: Path,
        *,
        entity: Any = None,
        album_ids: list[int] | None = None,
    ) -> int:
        return await self._download(
            message, dest, "download_document", entity=entity, album_ids=album_ids
        )

    async def download_photo(
        self,
        message: TgMessage,
        dest: Path,
        *,
        entity: Any = None,
        album_ids: list[int] | None = None,
    ) -> int:
        return await self._download(
            message, dest, "download_photo", entity=entity, album_ids=album_ids
        )

    async def _refresh_after_expired(
        self, raw: Any, entity: Any, album_ids: list[int] | None
    ) -> Any:
        """Освежает сообщение (и весь альбом) после `FileReferenceExpiredError`."""
        raw_id = int(getattr(raw, "id", 0) or getattr(raw, "message_id", 0) or 0)
        ids: list[int] = []
        for item in list(album_ids or []):
            value = int(item or 0)
            if value and value not in ids:
                ids.append(value)
        if raw_id and raw_id not in ids:
            ids.insert(0, raw_id)
        if not ids:
            return None
        try:
            fresh = await self.refresh_messages(entity, ids)
        except Exception as exc:  # noqa: BLE001 — не смогли освежить: вернётся исходная ошибка
            logger.warning("Не удалось освежить сообщение(я) %s: %s", ids[:5], exc)
            return None
        for item in fresh:
            if int(getattr(item, "id", 0) or 0) == raw_id:
                return item
        return fresh[0] if len(ids) == 1 and fresh else None

    async def _download(
        self,
        message: Any,
        dest: Path,
        label: str,
        *,
        entity: Any = None,
        album_ids: list[int] | None = None,
    ) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = getattr(message, "raw", message)
        attempts = 1 + max(0, int(DOWNLOAD_REFERENCE_RETRIES))
        for attempt in range(1, attempts + 1):
            try:
                path = await asyncio.wait_for(
                    self.call(
                        lambda raw=raw: self.client.download_media(raw, file=str(dest)),
                        label,
                    ),
                    timeout=DOWNLOAD_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                raise TelegramConfigError(
                    f"Telegram не отдал файл за {DOWNLOAD_TIMEOUT_SECONDS} c ({label})"
                ) from exc
            except Exception as exc:  # noqa: BLE001 — истёк file_reference: освежаем
                if not is_file_reference_expired(exc) or attempt >= attempts or entity is None:
                    raise
                fresh = await self._refresh_after_expired(raw, entity, album_ids)
                if fresh is None:
                    raise
                logger.info(
                    "%s: file reference истёк — сообщение освежено (попытка %s/%s)",
                    label,
                    attempt + 1,
                    attempts,
                )
                raw = fresh
                if hasattr(message, "raw"):
                    try:
                        message.raw = fresh
                    except Exception:  # noqa: BLE001 — неизменяемая обёртка
                        pass
                continue
            if not path:
                raise TelegramConfigError("Telegram не отдал файл (media недоступно)")
            return int(Path(path).stat().st_size)
        raise TelegramConfigError(f"Telegram не отдал файл после {attempts} попыток ({label})")


async def interactive_login(
    settings: Settings, *, print_fn: Callable[[str], None] = print
) -> str:
    """Интерактивная авторизация: печатает TG_SESSION_STRING в stdout (НЕ в .env)."""
    _require_credentials(settings)
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    lock = locks.telegram_lock(
        session_lock_path(settings),
        timeout=max(0, int(getattr(settings, "tg_lock_wait_seconds", 0) or 0)),
    )
    if not lock.acquire():
        raise TelegramConfigError(
            f"Telegram-сессия занята другим процессом (lock {lock.path}) — повторите позже"
        )
    try:
        client = TelegramClient(
            StringSession(),
            settings.tg_api_id,
            settings.tg_api_hash,
            proxy=parse_proxy(settings.tg_proxy),
            flood_sleep_threshold=0,
        )
        await client.start()  # телефон/код/2FA спрашивает сам Telethon
        try:
            session_string = StringSession.save(client.session)
        finally:
            await client.disconnect()
    finally:
        lock.release()

    print_fn("")
    print_fn("Сессия готова. Добавьте строку в локальный .env (НЕ коммитить!):")
    print_fn(f"TG_SESSION_STRING={session_string}")
    print_fn("")
    print_fn("Проверка: python -m scraper tg probe")
    return session_string


async def interactive_login_to_file(
    settings: Settings,
    session_path: str | None = None,
    *,
    print_fn: Callable[[str], None] = print,
) -> str:
    """Интерактивный `tg-login`: файл сессии в `/app/.state/tg_user.session` (Фаза 9A).

    Телефон/код/2FA спрашивает сам Telethon (нужен `docker compose exec -it`).
    В stdout НЕ печатаются ни телефон, ни ник, ни содержимое сессии — только путь.
    """
    _require_credentials(settings)
    from telethon import TelegramClient
    from telethon.sessions import SQLiteSession

    target = Path(str(session_path or settings.tg_session_file or "/app/.state/tg_user.session"))
    target.parent.mkdir(parents=True, exist_ok=True)
    name, directory = session_file_parts(str(target))
    lock = locks.telegram_lock(
        session_lock_path(settings),
        timeout=max(0, int(getattr(settings, "tg_lock_wait_seconds", 0) or 0)),
    )
    if not lock.acquire():
        raise TelegramConfigError(
            f"Telegram-сессия занята другим процессом (lock {lock.path}) — повторите позже"
        )
    try:
        client = TelegramClient(
            SQLiteSession(name, directory),
            settings.tg_api_id,
            settings.tg_api_hash,
            proxy=parse_proxy(settings.tg_proxy),
            flood_sleep_threshold=0,
            device_model="MAI Student Hub",
            system_version="Linux",
            app_version="mai-svalka-tg/1.0",
        )
        await client.start()  # телефон/код/2FA спрашивает сам Telethon
        try:
            authorized = bool(await client.is_user_authorized())
        finally:
            await client.disconnect()
    finally:
        lock.release()

    if not authorized:
        raise TelegramAuthError("Telethon не подтвердил авторизацию — повторите tg-login")

    print_fn("")
    print_fn(f"Сессия сохранена: {target} (каталог в .gitignore, в Git не попадёт).")
    print_fn(
        "Поиск источников сессии идёт по порядку: файл → TG_SESSION_STRING "
        "(если строка в .env устарела, она будет пропущена автоматически)."
    )
    print_fn("Дальше:")
    print_fn("  docker compose exec scraper python -m scraper tg-list-chats")
    print_fn("  docker compose exec scraper python -m scraper tg-discover --dry-run --limit-queries 3")
    print_fn("  docker compose exec scraper python -m scraper tg-discover")
    return str(target)


__all__ = [
    "INVITE_MARKERS",
    "TelegramAuthError",
    "TelegramConfigError",
    "TelegramGateway",
    "TelegramReadOnlyError",
    "build_client",
    "interactive_login",
    "interactive_login_to_file",
    "is_file_reference_expired",
    "parse_proxy",
    "session_file_parts",
    "session_file_path",
    "session_lock_path",
    "session_source_marker",
    "session_sources",
]

