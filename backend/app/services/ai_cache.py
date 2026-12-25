"""Кэш `/search/ai` v6: нормализация, версии в Redis, профиль и singleflight (W1-03 / B-4.4).

Чистый сервис без ML-импортов (`torch`/`sentence_transformers`). Использует единый
пул `app.redis_client` (`AsyncRedisProxy` / `get_sync_redis`).

Цели:
* 0 SQL-запросов на cache-hit (пара `(lib_ver, dossier_ver)` и счётчик эпохи
  живут в Redis; профиль студента кэшируется отдельно по `sha256(anon_token)`);
* мгновенная инвалидация через `bump_ai_cache_epoch()` / `bump_ai_cache_epoch_sync()`
  при реальном изменении публичного контента (просмотры и скачивания не сбрасывают кэш);
* нормализация ключа (`NFKC`, `lower`, `ё → е`, схлопывание пробелов, снятие
  внешней пунктуации с сохранением `+`, `#`, ведущей точки `.net`, цифр, `_`, `-`);
* защита от cache stampede: loop-aware in-process singleflight через
  `asyncio.create_task` + `asyncio.shield` и лёгкий межпроцессный Redis-замок.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from ..redis_client import AsyncRedisProxy, get_sync_cache_redis

logger = logging.getLogger(__name__)

AI_ANSWER_CACHE_VERSION = "v6"
AI_ANSWER_TTL_SECONDS = 86400

DB_VERSIONS_CACHE_KEY = "ai_cache:v6:db_versions"
DB_VERSIONS_TTL_SECONDS = 120
EPOCH_KEY = "ai_cache:v6:epoch"

PROFILE_CACHE_PREFIX = "ai_cache:v6:prof:"
PROFILE_TTL_SECONDS = 300

LOCK_PREFIX = "ai_cache:v6:lock:"
LOCK_TTL_SECONDS = 65
LOCK_WAIT_SECONDS = 15.0
LOCK_POLL_INTERVAL = 0.15

_EDGE_PUNCT_CHARS = "?!.,;:«»\"'()[]—–…"
_MULTISPACE_RE = re.compile(r"\s+")
_LEADING_DOT_WORD_RE = re.compile(r"^\.[a-zа-я0-9]")

_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) "
    "else return 0 end"
)

#: Общий loop-aware прокси кэш-Redis (`allkeys-lru`, fallback на основной `REDIS_URL`).
redis_client = AsyncRedisProxy(use_cache=True)

#: Активные задачи singleflight: `(id(running_loop), cache_key) -> Task`.
_inflight: dict[tuple[int, str], asyncio.Task[Any]] = {}
#: Коалесцирование чтения `(lib_ver, dossier_ver)` в рамках одного процесса.
_versions_inflight: dict[int, asyncio.Task[tuple[str, str]]] = {}


def normalize_query_for_cache(q: str) -> str:
    """Нормализует текст вопроса для ключа кэша без склейки тех. токенов.

    Сохраняет `+`, `#`, цифры, буквы, `_`, `-` и ведущую точку перед
    буквой/цифрой (`.net` ≠ `net`, `c++` ≠ `c`, `м8о-201` ≠ `м8о-202`,
    `w0_04_query_1` ≠ `w0_04_query_2`).
    """
    raw = unicodedata.normalize("NFKC", str(q or "")).lower().replace("ё", "е")
    collapsed = _MULTISPACE_RE.sub(" ", raw).strip()
    if not collapsed:
        return ""

    cleaned = collapsed
    while cleaned:
        updated = cleaned
        # Снимаем ведущие знаки пунктуации, кроме точки перед буквой/цифрой (`.net`).
        if updated[0] in _EDGE_PUNCT_CHARS:
            if updated[0] == "." and _LEADING_DOT_WORD_RE.match(updated):
                pass
            else:
                updated = updated[1:].lstrip()
        # Снимаем концевые знаки пунктуации.
        while updated and updated[-1] in _EDGE_PUNCT_CHARS:
            updated = updated[:-1].rstrip()
        if updated == cleaned:
            break
        cleaned = updated

    return cleaned if cleaned else collapsed


def query_cache_hash(q: str) -> str:
    """Стабильный md5-хэш нормализованного вопроса для ключа `ai_answer:*`."""
    return hashlib.md5(normalize_query_for_cache(q).encode("utf-8")).hexdigest()


def build_ai_cache_key(
    q: str,
    filters_key: str,
    *,
    epoch: str,
    library_ver: str,
    dossier_ver: str,
    profile_suffix: str,
) -> str:
    """Собирает канонический ключ кэша `ai_answer:v6:...`."""
    key = (
        f"ai_answer:{AI_ANSWER_CACHE_VERSION}:"
        f"{query_cache_hash(q)}:{filters_key}"
        f":e{epoch}:lib{library_ver}"
    )
    if dossier_ver:
        key += f":d{dossier_ver}"
    key += profile_suffix or ":p0"
    return key


def token_hash_for_cookie(anon_token: str | None) -> str | None:
    """sha256 от сырой cookie `anon_token` (совпадает с `app/auth.py`)."""
    raw = str(anon_token or "").strip()
    if not raw:
        return None
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _profile_cache_key(token_hash: str) -> str:
    return f"{PROFILE_CACHE_PREFIX}{token_hash[:24]}"


def _consume_task_exception(task: asyncio.Task[Any]) -> None:
    """Гасит `Task exception was never retrieved`, если никто не дождался лидера."""
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:  # noqa: BLE001
        pass


async def get_content_versions(
    *,
    fetch_db_versions: Callable[[], Awaitable[tuple[str, str]]],
    redis: Any | None = None,
    include_dossier: bool = True,
) -> tuple[str, str, str]:
    """Возвращает `(epoch, library_ver, dossier_ver)` с 0 SQL при прогретом Redis."""
    client = redis if redis is not None else redis_client
    epoch = "0"
    cached_versions: tuple[str, str] | None = None
    try:
        raw_epoch, raw_versions = await client.mget(EPOCH_KEY, DB_VERSIONS_CACHE_KEY)
        if raw_epoch is not None:
            epoch = str(raw_epoch)
        if raw_versions:
            parsed = json.loads(raw_versions)
            if isinstance(parsed, dict) and "lib" in parsed:
                cached_versions = (
                    str(parsed.get("lib") or "0:0"),
                    str(parsed.get("dossier") or ""),
                )
    except Exception as exc:  # noqa: BLE001
        logger.debug("ai_cache: ошибка чтения версий из Redis: %s", exc)

    if cached_versions is not None:
        lib_ver, dossier_ver = cached_versions
        return epoch, lib_ver, (dossier_ver if include_dossier else "")

    loop = asyncio.get_running_loop()
    loop_key = id(loop)
    task = _versions_inflight.get(loop_key)
    if task is None or task.done():
        async def _load() -> tuple[str, str]:
            try:
                lib_v, dos_v = await fetch_db_versions()
                try:
                    await client.set(
                        DB_VERSIONS_CACHE_KEY,
                        json.dumps({"lib": str(lib_v), "dossier": str(dos_v)}),
                        ex=DB_VERSIONS_TTL_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("ai_cache: ошибка записи версий в Redis: %s", exc)
                return str(lib_v), str(dos_v)
            finally:
                current = _versions_inflight.get(loop_key)
                if current is task:
                    _versions_inflight.pop(loop_key, None)

        task = loop.create_task(_load())
        task.add_done_callback(_consume_task_exception)
        _versions_inflight[loop_key] = task

    lib_ver, dossier_ver = await asyncio.shield(task)
    return epoch, lib_ver, (dossier_ver if include_dossier else "")


async def bump_ai_cache_epoch(redis: Any | None = None) -> int | None:
    """Асинхронная best-effort инвалидация кэша `/search/ai`."""
    client = redis if redis is not None else redis_client
    try:
        pipe = client.pipeline(transaction=True)
        pipe.incr(EPOCH_KEY)
        pipe.delete(DB_VERSIONS_CACHE_KEY)
        results = await pipe.execute()
        return int(results[0]) if results else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("ai_cache: не удалось инвалидировать epoch (async): %s", exc)
        return None


def bump_ai_cache_epoch_sync() -> int | None:
    """Синхронная best-effort инвалидация кэша `/search/ai` (для Celery-воркеров)."""
    try:
        client = get_sync_cache_redis()
        pipe = client.pipeline(transaction=True)
        pipe.incr(EPOCH_KEY)
        pipe.delete(DB_VERSIONS_CACHE_KEY)
        results = pipe.execute()
        return int(results[0]) if results else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("ai_cache: не удалось инвалидировать epoch (sync): %s", exc)
        return None


async def get_cached_student_profile(
    anon_token: str | None,
    *,
    fetch_profile: Callable[[str], Awaitable[dict | None]],
    redis: Any | None = None,
) -> dict | None:
    """Лёгкий срез профиля студента с кэшем в Redis (без SQL при отсутствии cookie)."""
    token_hash = token_hash_for_cookie(anon_token)
    if not token_hash:
        return None

    client = redis if redis is not None else redis_client
    key = _profile_cache_key(token_hash)
    try:
        raw = await client.get(key)
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                if parsed.get("empty"):
                    return None
                return {
                    "institute_id": parsed.get("institute_id"),
                    "course": parsed.get("course"),
                    "institute_number": parsed.get("institute_number"),
                }
    except Exception as exc:  # noqa: BLE001
        logger.debug("ai_cache: ошибка чтения профиля из Redis: %s", exc)

    profile = await fetch_profile(token_hash)
    compact: dict[str, Any]
    if not profile:
        compact = {"empty": True}
    else:
        compact = {
            "institute_id": profile.get("institute_id"),
            "course": profile.get("course"),
            "institute_number": profile.get("institute_number"),
        }
    try:
        await client.set(key, json.dumps(compact), ex=PROFILE_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ai_cache: ошибка записи профиля в Redis: %s", exc)
    return None if compact.get("empty") else compact


async def invalidate_student_profile_cache(
    token_hash: str | None,
    *,
    redis: Any | None = None,
) -> None:
    """Сбрасывает кэшированный профиль студента после `PUT`/`DELETE /me/profile`."""
    if not token_hash:
        return
    client = redis if redis is not None else redis_client
    try:
        await client.delete(_profile_cache_key(token_hash))
    except Exception as exc:  # noqa: BLE001
        logger.debug("ai_cache: ошибка сброса профиля в Redis: %s", exc)


async def _release_redis_lock(client: Any, lock_key: str, token: str) -> None:
    try:
        await client.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ai_cache: ошибка снятия Redis-замка %s: %s", lock_key, exc)


async def run_singleflight(
    cache_key: str,
    compute_fn: Callable[[], Awaitable[dict[str, Any]]],
    *,
    redis: Any | None = None,
    read_cache_fn: Callable[[], Awaitable[dict[str, Any] | None]] | None = None,
    lock_ttl_seconds: int = LOCK_TTL_SECONDS,
    lock_wait_seconds: float = LOCK_WAIT_SECONDS,
    poll_interval: float = LOCK_POLL_INTERVAL,
) -> dict[str, Any]:
    """Коалесцирует параллельные cache-miss вычисления на один и тот же ключ.

    * In-process: loop-aware таблица `_inflight`; ожидание через `asyncio.shield`,
      чтобы отмена одного клиента не срывала расчёт лидера для остальных.
    * Межпроцессно: `SET ai_cache:v6:lock:<hash> <token> NX EX 65` с polling-ожиданием
      кэша и освобождением строго владельцем через Lua-скрипт.
    """
    loop = asyncio.get_running_loop()
    sf_key = (id(loop), cache_key)
    existing = _inflight.get(sf_key)
    if existing is not None:
        result = await asyncio.shield(existing)
        return dict(result) if isinstance(result, dict) else result

    client = redis if redis is not None else redis_client
    lock_key = f"{LOCK_PREFIX}{hashlib.sha256(cache_key.encode('utf-8')).hexdigest()[:32]}"
    lock_token = uuid.uuid4().hex

    async def _leader() -> dict[str, Any]:
        acquired = False
        redis_available = True
        try:
            acquired = bool(
                await client.set(lock_key, lock_token, nx=True, ex=max(1, int(lock_ttl_seconds)))
            )
        except Exception as exc:  # noqa: BLE001
            redis_available = False
            logger.debug("ai_cache: Redis-замок недоступен для %s: %s", lock_key, exc)

        if acquired or not redis_available:
            try:
                if read_cache_fn is not None:
                    cached = await read_cache_fn()
                    if cached is not None:
                        return cached
                return await compute_fn()
            finally:
                if acquired:
                    await _release_redis_lock(client, lock_key, lock_token)

        # Замок удерживается другим воркером — короткий polling кэша.
        deadline = time.monotonic() + max(0.0, float(lock_wait_seconds))
        while time.monotonic() < deadline:
            await asyncio.sleep(max(0.01, float(poll_interval)))
            if read_cache_fn is not None:
                cached = await read_cache_fn()
                if cached is not None:
                    return cached
            try:
                still_locked = await client.exists(lock_key)
                if not still_locked:
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("ai_cache: ошибка проверки Redis-замка %s: %s", lock_key, exc)
                break

        if read_cache_fn is not None:
            cached = await read_cache_fn()
            if cached is not None:
                return cached
        return await compute_fn()

    task_ref: list[asyncio.Task[Any]] = []

    async def _wrapped() -> dict[str, Any]:
        try:
            return await _leader()
        finally:
            current = _inflight.get(sf_key)
            if task_ref and current is task_ref[0]:
                _inflight.pop(sf_key, None)

    task = loop.create_task(_wrapped())
    task_ref.append(task)
    task.add_done_callback(_consume_task_exception)
    _inflight[sf_key] = task

    result = await asyncio.shield(task)
    return dict(result) if isinstance(result, dict) else result


__all__ = [
    "AI_ANSWER_CACHE_VERSION",
    "AI_ANSWER_TTL_SECONDS",
    "DB_VERSIONS_CACHE_KEY",
    "DB_VERSIONS_TTL_SECONDS",
    "EPOCH_KEY",
    "LOCK_PREFIX",
    "LOCK_TTL_SECONDS",
    "PROFILE_CACHE_PREFIX",
    "PROFILE_TTL_SECONDS",
    "build_ai_cache_key",
    "bump_ai_cache_epoch",
    "bump_ai_cache_epoch_sync",
    "get_cached_student_profile",
    "get_content_versions",
    "invalidate_student_profile_cache",
    "normalize_query_for_cache",
    "query_cache_hash",
    "redis_client",
    "run_singleflight",
    "token_hash_for_cookie",
]
