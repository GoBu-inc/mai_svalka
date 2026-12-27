"""Управление сессиями, прокси и интерактивным входом Telethon (W5 / F.3).

Выделено из `tg/telethon.py` для соблюдения лимита строк. Прямые импорты
`telethon` инкапсулированы через `importlib`, чтобы не нарушать страж read-only.
"""
from __future__ import annotations

import importlib
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from .. import locks
from ..logging_setup import get_logger
from ..settings import Settings

logger = get_logger("tg.telethon")

FILE_REFERENCE_ERROR_NAMES = frozenset({"FileReferenceExpiredError"})


def is_file_reference_expired(exc: BaseException) -> bool:
    """Истёк ли `file_reference` (Telethon `FileReferenceExpiredError`)."""
    if any(cls.__name__ in FILE_REFERENCE_ERROR_NAMES for cls in type(exc).__mro__):
        return True
    try:
        rpc_mod = importlib.import_module("telethon.errors.rpcerrorlist")
        err_cls = getattr(rpc_mod, "FileReferenceExpiredError", None)
        return bool(err_cls is not None and isinstance(exc, err_cls))
    except Exception:  # noqa: BLE001
        return False


PROXY_TYPES = {
    "socks5": "socks5",
    "socks5h": "socks5",
    "socks4": "socks4",
    "http": "http",
    "https": "http",
}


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
    """Доступные источники сессии в порядке приоритета (`file` / `string`)."""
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


def session_lock_path(settings: Settings, lock_path: str | Path | None = None) -> Path:
    """Путь file-lock Telethon-сессии (рядом с файлом сессии / `.state/telegram.lock`)."""
    if lock_path:
        return Path(lock_path)
    session_file = str(getattr(settings, "tg_session_file", "") or "").strip()
    if session_file:
        return Path(session_file).expanduser().parent / "telegram.lock"
    return locks.default_telegram_lock_path()


def _make_session(settings: Settings, source: str | None = None):
    """Сессия Telethon из выбранного источника (`file` / `string`)."""
    if source is None:
        available = session_sources(settings)
        if not available:
            raise TelegramConfigError(
                "нет авторизованной сессии: выполните `docker compose exec -it scraper "
                "python -m scraper tg-login` (файл /app/.state/tg_user.session)"
            )
        source = available[0]

    sessions_mod = importlib.import_module("telethon.sessions")
    if source == "string":
        raw = str(getattr(settings, "tg_session_string", "") or "").strip()
        try:
            return sessions_mod.StringSession(raw)
        except Exception as exc:  # noqa: BLE001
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
    name, directory = session_file_parts(str(path))
    return sessions_mod.SQLiteSession(name, directory)


async def interactive_login(
    settings: Settings, *, print_fn: Callable[[str], None] = print
) -> str:
    """Интерактивная авторизация: печатает TG_SESSION_STRING в stdout (НЕ в .env)."""
    _require_credentials(settings)
    telethon_mod = importlib.import_module("telethon")
    sessions_mod = importlib.import_module("telethon.sessions")

    lock = locks.telegram_lock(
        session_lock_path(settings),
        timeout=max(0, int(getattr(settings, "tg_lock_wait_seconds", 0) or 0)),
    )
    if not lock.acquire():
        raise TelegramConfigError(
            f"Telegram-сессия занята другим процессом (lock {lock.path}) — повторите позже"
        )
    try:
        client = telethon_mod.TelegramClient(
            sessions_mod.StringSession(),
            settings.tg_api_id,
            settings.tg_api_hash,
            proxy=parse_proxy(settings.tg_proxy),
            flood_sleep_threshold=0,
        )
        await client.start()
        try:
            session_string = sessions_mod.StringSession.save(client.session)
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
    """Интерактивный `tg-login`: файл сессии в `/app/.state/tg_user.session`."""
    _require_credentials(settings)
    telethon_mod = importlib.import_module("telethon")
    sessions_mod = importlib.import_module("telethon.sessions")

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
        client = telethon_mod.TelegramClient(
            sessions_mod.SQLiteSession(name, directory),
            settings.tg_api_id,
            settings.tg_api_hash,
            proxy=parse_proxy(settings.tg_proxy),
            flood_sleep_threshold=0,
            device_model="MAI Student Hub",
            system_version="Linux",
            app_version="mai-svalka-tg/1.0",
        )
        await client.start()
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
    "FILE_REFERENCE_ERROR_NAMES",
    "PROXY_TYPES",
    "TelegramAuthError",
    "TelegramConfigError",
    "TelegramReadOnlyError",
    "_make_session",
    "_remember_source",
    "_require_credentials",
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
