"""Единственное место, где подключается Telethon.

Строго **read-only**: `get_entity` / `get_messages` / `download_media`.
Никаких вступлений в чаты по инвайтам, исходящих сообщений и реакций — за это
отвечает и код, и тест-страж `tests/test_tg_readonly_guard.py`.

Прокси: `TG_PROXY` (фолбэк на `ALL_PROXY`) в формате `socks5://user:pass@host:port`
— тот же приём, что у сервиса `bot` (`ALL_PROXY=socks5://host.docker.internal:10808`).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from ..logging_setup import get_logger
from ..settings import Settings
from .limiter import TgRateLimiter, call_with_floodwait, flood_wait_seconds
from .types import TgDialog, TgMessage, dialog_view, message_view, normalized_entity_id

logger = get_logger("tg.telethon")

INVITE_MARKERS = ("t.me/+", "joinchat/", "t.me/joinchat")
PROXY_TYPES = {"socks5": "socks5", "socks5h": "socks5", "socks4": "socks4", "http": "http", "https": "http"}


class TelegramConfigError(RuntimeError):
    """Не хватает настроек (ключи/сессия/chat_ref)."""


class TelegramAuthError(RuntimeError):
    """Сессия не авторизована или истекла."""


class TelegramReadOnlyError(RuntimeError):
    """Попытка действия, запрещённого политикой read-only (инвайты и т.п.)."""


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


def _make_session(settings: Settings):
    """Сессия Telethon: `TG_SESSION_STRING` важнее файла `TG_SESSION_FILE`.

    Файл создаёт интерактивный `python -m scraper tg-login`; в Docker это
    `/app/.state/tg_user.session` (каталог в `.gitignore`).
    """
    if settings.tg_session_string:
        from telethon.sessions import StringSession

        return StringSession(settings.tg_session_string)
    path = str(getattr(settings, "tg_session_file", "") or "").strip()
    if path and Path(path).is_file():
        from telethon.sessions import SQLiteSession

        name, directory = session_file_parts(path)
        return SQLiteSession(name, directory)
    raise TelegramConfigError(
        "нет авторизованной сессии: выполните `docker compose exec -it scraper "
        "python -m scraper tg-login` (файл /app/.state/tg_user.session)"
    )


def build_client(settings: Settings):
    """Создаёт TelegramClient: StringSession из `.env` или файл сессии (Фаза 9A)."""
    _require_credentials(settings)
    from telethon import TelegramClient

    return TelegramClient(
        _make_session(settings),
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


class TelegramGateway:
    """Тонкая обёртка над Telethon: паузы, FloodWait, read-only операции."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: Any = None,
        limiter: TgRateLimiter | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self.limiter = limiter or TgRateLimiter(settings.tg_delay_min, settings.tg_delay_max)

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = build_client(self.settings)
        return self._client

    async def __aenter__(self) -> "TelegramGateway":
        client = self.client
        if not client.is_connected():
            await client.connect()
        if not await client.is_user_authorized():
            raise TelegramAuthError(
                "сессия не авторизована — выполните: python -m scraper tg login"
            )
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            logger.debug("disconnect не удался (не критично)")

    async def call(self, factory: Callable[[], Any], label: str) -> Any:
        return await call_with_floodwait(factory, limiter=self.limiter, label=label)

    async def paced_call(self, factory: Callable[[], Any], label: str) -> Any:
        """Один запрос с паузой, БЕЗ обработки FloodWait (политику задаёт вызывающий).

        Нужно разведке (`tg-discover`): там `FloodWait > 120 c` — это штатная
        остановка с сохранением прогресса, а не бесконечное ожидание.
        """
        await self.limiter.wait()
        return await factory()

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


    async def fetch_history(self, entity: Any, *, limit: int, min_id: int = 0) -> list[TgMessage]:
        """Последние сообщения чата (по возрастанию id)."""
        title, username = self._title_of(entity)
        raw = await self.call(
            lambda: self.client.get_messages(
                entity, limit=max(1, int(limit)), min_id=int(min_id or 0)
            ),
            "get_messages",
        )
        views = [
            message_view(item, chat_title=title, chat_username=username) for item in (raw or [])
        ]
        return sorted(views, key=lambda view: view.message_id)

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
            return {"authorized": False}
        return {
            "authorized": True,
            "user_id": int(getattr(me, "id", 0) or 0),
            "is_bot": bool(getattr(me, "bot", False)),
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

    async def download_document(self, message: TgMessage, dest: Path) -> int:
        return await self._download(message.raw, dest, "download_document")

    async def download_photo(self, message: TgMessage, dest: Path) -> int:
        return await self._download(message.raw, dest, "download_photo")

    async def _download(self, raw: Any, dest: Path, label: str) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        path = await self.call(lambda: self.client.download_media(raw, file=str(dest)), label)
        if not path:
            raise TelegramConfigError("Telegram не отдал файл (media недоступно)")
        return int(Path(path).stat().st_size)


async def interactive_login(
    settings: Settings, *, print_fn: Callable[[str], None] = print
) -> str:
    """Интерактивная авторизация: печатает TG_SESSION_STRING в stdout (НЕ в .env)."""
    _require_credentials(settings)
    from telethon import TelegramClient
    from telethon.sessions import StringSession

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

    if not authorized:
        raise TelegramAuthError("Telethon не подтвердил авторизацию — повторите tg-login")

    print_fn("")
    print_fn(f"Сессия сохранена: {target} (каталог в .gitignore, в Git не попадёт).")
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
    "parse_proxy",
    "session_file_parts",
]

