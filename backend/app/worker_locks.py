"""Файловые Redis-локи, lease и короткие xact-локи воркера (Milestone 1B / B1.2, B1.4)."""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from contextlib import contextmanager

from sqlalchemy import text

from .redis_client import get_sync_redis
from .services.outbox import stage_delete_minio_object_sync
from .worker_consts import VISIBILITY_TIMEOUT, _RELEASE_LOCK_LUA
from .worker_relay import drain_outbox_sync_best_effort

logger = logging.getLogger(__name__)

FILE_LOCK_PREFIX = "lock:index_file:"
MAT_LOCK_PREFIX = "lock:mat:"
MAT_META_LOCK_PREFIX = "lock:mat_meta:"
FILE_LEASE_PREFIX = "lease:index_file:"
MAT_LEASE_PREFIX = "lease:mat:"
FILE_LEASE_TTL = 180
MAT_META_LOCK_TTL = 15

ADVISORY_NS_FILE = 1
ADVISORY_NS_SERIES = 2
ADVISORY_NS_MATERIAL = 3

_LEASE_COLS_BY_URL: dict[str, bool] = {}
_PRE_M4_LEASES: dict[str, tuple[str, float]] = {}
_PRE_M4_LOCK = threading.Lock()

_ACQUIRE_LOCK_AND_LEASE_LUA = (
    'if redis.call("exists", KEYS[1]) == 1 or redis.call("exists", KEYS[2]) == 1 then '
    'return 0 end '
    'redis.call("set", KEYS[1], ARGV[1], "EX", tonumber(ARGV[2])) '
    'redis.call("set", KEYS[2], ARGV[1], "EX", tonumber(ARGV[3])) '
    'return 1'
)

_EXTEND_LEASE_LUA = (
    'if redis.call("get", KEYS[1]) == ARGV[1] then '
    'return redis.call("expire", KEYS[1], tonumber(ARGV[2])) else return 0 end'
)


def clear_lease_schema_cache() -> None:
    """Сбрасывает кэш проверки колонок `processing_lease_*` (тесты / пост-M4)."""
    _LEASE_COLS_BY_URL.clear()


def _has_lease_cols(engine) -> bool:  # noqa: ANN001
    """Кэшированная проверка наличия `processing_lease_until`/`processing_lease_token` до рабочей транзакции."""
    url_key = str(getattr(engine, "url", "") or "")
    if url_key and url_key in _LEASE_COLS_BY_URL:
        return _LEASE_COLS_BY_URL[url_key]
    has_cols = False
    query_ok = False
    try:
        ctx = engine.connect() if hasattr(engine, "connect") else engine.begin()
        with ctx as conn:
            cnt = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_schema = 'public' "
                    "  AND table_name = 'material_files' "
                    "  AND column_name IN ('processing_lease_until', 'processing_lease_token')"
                )
            ).scalar()
            if isinstance(cnt, (int, float)) and not isinstance(cnt, bool):
                has_cols = int(cnt) == 2
                query_ok = True
    except Exception as exc:  # noqa: BLE001
        logger.debug("worker_locks: не удалось проверить schema processing_lease_*: %s", exc)
    if url_key and query_ok:
        _LEASE_COLS_BY_URL[url_key] = has_cols
    return has_cols


def _pre_m4_try_acquire(scope_key: str, token: str, ttl: int = FILE_LEASE_TTL) -> bool:
    now_mono = time.monotonic()
    with _PRE_M4_LOCK:
        existing = _PRE_M4_LEASES.get(scope_key)
        if existing and existing[1] > now_mono and existing[0] != token:
            return False
        _PRE_M4_LEASES[scope_key] = (token, now_mono + max(1, int(ttl)))
        return True


def _pre_m4_extend(scope_key: str, token: str, ttl: int = FILE_LEASE_TTL) -> bool:
    now_mono = time.monotonic()
    with _PRE_M4_LOCK:
        existing = _PRE_M4_LEASES.get(scope_key)
        if not existing or existing[0] != token:
            return False
        _PRE_M4_LEASES[scope_key] = (token, now_mono + max(1, int(ttl)))
        return True


def _pre_m4_release(scope_key: str, token: str) -> None:
    with _PRE_M4_LOCK:
        existing = _PRE_M4_LEASES.get(scope_key)
        if existing and existing[0] == token:
            _PRE_M4_LEASES.pop(scope_key, None)


def file_lock_key(material_id: int, file_id: int | None, storage_key: str = "") -> str:
    """Формирует файловый ключ лока `lock:index_file:{material_id}:{file_id}` или `lock:mat:{material_id}`."""
    if file_id is not None:
        return f"{FILE_LOCK_PREFIX}{int(material_id)}:{int(file_id)}"
    return f"{MAT_LOCK_PREFIX}{int(material_id)}"


def file_lease_key(
    file_id: int | None,
    storage_key: str = "",
    *,
    material_id: int | None = None,
) -> str:
    """Формирует ключ Redis lease `lease:index_file:{file_id}` или `lease:mat:{material_id}`."""
    if file_id is not None:
        return f"{FILE_LEASE_PREFIX}{int(file_id)}"
    if material_id is not None:
        return f"{MAT_LEASE_PREFIX}{int(material_id)}"
    digest = hashlib.sha256(str(storage_key or "").encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"{FILE_LEASE_PREFIX}k:{digest}"


def _active_pg_lease_token(engine, file_id: int | None) -> str | None:  # noqa: ANN001
    """Проверяет активный PG-lease при восстановлении Redis (защита от split-brain)."""
    if file_id is None or not _has_lease_cols(engine):
        return None
    try:
        ctx = engine.connect() if hasattr(engine, "connect") else engine.begin()
        with ctx as conn:
            row = conn.execute(
                text(
                    "SELECT processing_lease_token FROM material_files "
                    "WHERE id = :fid "
                    "  AND processing_lease_until IS NOT NULL "
                    "  AND processing_lease_until > now()"
                ),
                {"fid": int(file_id)},
            ).fetchone()
            if row and row[0]:
                return str(row[0])
    except Exception as exc:  # noqa: BLE001
        logger.debug("worker_locks: ошибка проверки PG lease для file=%s: %s", file_id, exc)
    return None


def _acquire_pg_fallback_lease(
    material_id: int, file_id: int | None, token: str, lock_key: str
) -> tuple[bool, str | None, str]:
    """Короткий PG CAS-lease под 2-арг. `pg_try_advisory_xact_lock(ns, lid)` без open session."""
    from .worker_helpers import _db_engine

    engine = _db_engine()
    has_cols = _has_lease_cols(engine) if file_id is not None else False
    ns = ADVISORY_NS_FILE if file_id is not None else ADVISORY_NS_MATERIAL
    lock_id = int(file_id) if file_id is not None else int(material_id)
    pg_token = f"pg:{token}"
    try:
        with short_file_xact_lock(engine, lock_id, namespace=ns) as (conn, acquired):
            if not acquired:
                return False, None, lock_key
            if file_id is None:
                m_row = conn.execute(
                    text(
                        "SELECT status, EXTRACT(EPOCH FROM (now() - updated_at)) "
                        "FROM materials WHERE id = :mid"
                    ),
                    {"mid": int(material_id)},
                ).fetchone()
                if (
                    m_row is not None
                    and len(m_row) >= 2
                    and str(m_row[0] or "") == "processing"
                    and m_row[1] is not None
                    and float(m_row[1]) < FILE_LEASE_TTL
                ):
                    return False, None, lock_key
                if not _pre_m4_try_acquire(f"mat:{int(material_id)}", token):
                    return False, None, lock_key
                return True, pg_token, lock_key

            if has_cols:
                res = conn.execute(
                    text(
                        "UPDATE material_files "
                        "SET processing_lease_until = now() + make_interval(secs => :ttl), "
                        "    processing_lease_token = :tok "
                        "WHERE id = :fid "
                        "  AND ("
                        "    processing_lease_until IS NULL "
                        "    OR processing_lease_until <= now() "
                        "    OR processing_lease_token = :tok"
                        "  )"
                    ),
                    {"ttl": int(FILE_LEASE_TTL), "tok": token, "fid": int(file_id)},
                )
                if int(getattr(res, "rowcount", 0) or 0) != 1:
                    return False, None, lock_key
                return True, pg_token, lock_key

            # Pre-M4 fallback без записи в business-колонку sanitization_note
            m_row = conn.execute(
                text(
                    "SELECT m.status, EXTRACT(EPOCH FROM (now() - m.updated_at)) "
                    "FROM material_files mf JOIN materials m ON m.id = mf.material_id "
                    "WHERE mf.id = :fid"
                ),
                {"fid": int(file_id)},
            ).fetchone()
            if (
                m_row is not None
                and len(m_row) >= 2
                and str(m_row[0] or "") == "processing"
                and m_row[1] is not None
                and float(m_row[1]) < FILE_LEASE_TTL
            ):
                return False, None, lock_key
            if not _pre_m4_try_acquire(f"file:{int(file_id)}", token):
                return False, None, lock_key
            return True, pg_token, lock_key
    except Exception as exc:  # noqa: BLE001
        logger.warning("worker_locks: ошибка PG fallback lease для file=%s: %s", file_id, exc)
        return False, None, lock_key


def acquire_file_lock(
    material_id: int,
    file_id: int | None,
    storage_key: str = "",
) -> tuple[bool, str | None, str]:
    """Берёт файловый Redis-лок + lease `180s` атомарно (с проверкой split-brain в PG)."""
    token = uuid.uuid4().hex
    lock_key = file_lock_key(material_id, file_id, storage_key)
    lease_key = file_lease_key(file_id, storage_key, material_id=material_id)
    try:
        redis_cli = get_sync_redis()
        if redis_cli is None:
            raise ConnectionError("redis client is None")
        acquired = int(
            redis_cli.eval(
                _ACQUIRE_LOCK_AND_LEASE_LUA,
                2,
                lock_key,
                lease_key,
                token,
                int(VISIBILITY_TIMEOUT),
                int(FILE_LEASE_TTL),
            )
            or 0
        )
        if acquired != 1:
            return False, None, lock_key
        from .worker_helpers import _db_engine

        pg_tok = _active_pg_lease_token(_db_engine(), file_id)
        if pg_tok is not None and pg_tok != token:
            try:
                redis_cli.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
                redis_cli.eval(_RELEASE_LOCK_LUA, 1, lease_key, token)
            except Exception:  # noqa: BLE001
                pass
            logger.info(
                "Материал %s (file=%s): найден активный PG-lease при восстановлении Redis — пропуск",
                material_id,
                file_id,
            )
            return False, None, lock_key
        return True, token, lock_key
    except Exception as exc:  # noqa: BLE001 — короткий CAS fallback в PG без open session
        logger.warning(
            "Материал %s (file=%s): Redis недоступен при взятии %s (%s) — PG CAS fallback",
            material_id,
            file_id,
            lock_key,
            exc,
        )
        return _acquire_pg_fallback_lease(material_id, file_id, token, lock_key)


def extend_file_lease(
    file_id: int | None,
    token: str | None,
    storage_key: str = "",
    *,
    ttl: int = FILE_LEASE_TTL,
    material_id: int | None = None,
) -> bool:
    """Продлевает Redis lease `lease:index_file:{file_id}` (или PG fallback lease)."""
    if not token:
        return False
    if token.startswith("pg:"):
        raw_tok = token[3:]
        if file_id is None:
            if material_id is not None:
                return _pre_m4_extend(f"mat:{int(material_id)}", raw_tok, ttl)
            return True
        from .worker_helpers import _db_engine

        engine = _db_engine()
        if not _has_lease_cols(engine):
            return _pre_m4_extend(f"file:{int(file_id)}", raw_tok, ttl)
        try:
            with engine.begin() as conn:
                res = conn.execute(
                    text(
                        "UPDATE material_files "
                        "SET processing_lease_until = now() + make_interval(secs => :ttl) "
                        "WHERE id = :fid AND processing_lease_token = :tok"
                    ),
                    {"ttl": int(ttl), "fid": int(file_id), "tok": raw_tok},
                )
            return int(getattr(res, "rowcount", 0) or 0) == 1
        except Exception as exc:  # noqa: BLE001
            logger.debug("worker_locks: не удалось продлить PG lease file=%s: %s", file_id, exc)
            return False
    lease_key = file_lease_key(file_id, storage_key, material_id=material_id)
    try:
        res = get_sync_redis().eval(_EXTEND_LEASE_LUA, 1, lease_key, token, int(ttl))
        if not res:
            get_sync_redis().set(lease_key, token, nx=True, ex=int(ttl))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("worker_locks: не удалось продлить lease %s: %s", lease_key, exc)
        return False


def release_file_lock(
    lock_key: str,
    token: str | None,
    file_id: int | None = None,
    storage_key: str = "",
    *,
    material_id: int | None = None,
) -> None:
    """Атомарно освобождает файловый Redis-лок и lease (или PG fallback lease)."""
    if not token:
        return
    if token.startswith("pg:"):
        raw_tok = token[3:]
        if file_id is None:
            if material_id is not None:
                _pre_m4_release(f"mat:{int(material_id)}", raw_tok)
            return
        from .worker_helpers import _db_engine

        engine = _db_engine()
        if not _has_lease_cols(engine):
            _pre_m4_release(f"file:{int(file_id)}", raw_tok)
            return
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE material_files "
                        "SET processing_lease_until = NULL, processing_lease_token = NULL "
                        "WHERE id = :fid AND processing_lease_token = :tok"
                    ),
                    {"fid": int(file_id), "tok": raw_tok},
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("worker_locks: не удалось снять PG lease file=%s: %s", file_id, exc)
        return
    try:
        redis_cli = get_sync_redis()
        redis_cli.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
        lease_key = file_lease_key(file_id, storage_key, material_id=material_id)
        redis_cli.eval(_RELEASE_LOCK_LUA, 1, lease_key, token)
    except Exception as exc:  # noqa: BLE001
        logger.warning("worker_locks: не удалось снять %s: %s", lock_key, exc)


def acquire_material_meta_lock(material_id: int) -> tuple[bool, str | None]:
    """Короткий Redis-лок `lock:mat_meta:{material_id}` (TTL 15s) на обновление метаданных."""
    token = uuid.uuid4().hex
    key = f"{MAT_META_LOCK_PREFIX}{int(material_id)}"
    try:
        acquired = bool(get_sync_redis().set(key, token, nx=True, ex=MAT_META_LOCK_TTL))
        return (True, token) if acquired else (False, None)
    except Exception as exc:  # noqa: BLE001
        logger.debug("worker_locks: Redis недоступен для %s: %s", key, exc)
        return True, None


def release_material_meta_lock(material_id: int, token: str | None) -> None:
    """Снимает короткий мета-лок `lock:mat_meta:{material_id}`."""
    if not token:
        return
    key = f"{MAT_META_LOCK_PREFIX}{int(material_id)}"
    try:
        get_sync_redis().eval(_RELEASE_LOCK_LUA, 1, key, token)
    except Exception as exc:  # noqa: BLE001
        logger.debug("worker_locks: не удалось снять %s: %s", key, exc)


@contextmanager
def short_file_xact_lock(engine, lock_id: int, *, namespace: int = ADVISORY_NS_FILE):
    """Короткая транзакция с 2-арг. `pg_try_advisory_xact_lock(ns, lid)` (`1`=file, `2`=series, `3`=material)."""
    with engine.begin() as conn:
        acquired = bool(
            conn.execute(
                text("SELECT pg_try_advisory_xact_lock(:ns, :lid)"),
                {"ns": int(namespace), "lid": int(lock_id)},
            ).scalar()
        )
        yield conn, acquired


def cleanup_raw_storage_keys_sync(
    conn,  # noqa: ANN001
    material_id: int,
    *,
    file_id: int | None = None,
    reason: str = "terminal_cleanup",
    allow_all_files: bool = False,
) -> list[str]:
    """Очищает `raw_storage_key` в `material_files` и ставит удаление в Outbox (строго на терминале)."""
    if file_id is not None:
        res = conn.execute(
            text(
                "SELECT id, storage_key, raw_storage_key FROM material_files "
                "WHERE material_id = :mid AND id = :fid "
                "AND raw_storage_key IS NOT NULL AND raw_storage_key <> ''"
            ),
            {"mid": int(material_id), "fid": int(file_id)},
        )
    elif allow_all_files:
        res = conn.execute(
            text(
                "SELECT id, storage_key, raw_storage_key FROM material_files "
                "WHERE material_id = :mid "
                "AND raw_storage_key IS NOT NULL AND raw_storage_key <> ''"
            ),
            {"mid": int(material_id)},
        )
    else:
        cnt = conn.execute(
            text("SELECT count(*) FROM material_files WHERE material_id = :mid"),
            {"mid": int(material_id)},
        ).scalar()
        if not isinstance(cnt, int) or isinstance(cnt, bool) or cnt != 1:
            return []
        res = conn.execute(
            text(
                "SELECT id, storage_key, raw_storage_key FROM material_files "
                "WHERE material_id = :mid "
                "AND raw_storage_key IS NOT NULL AND raw_storage_key <> ''"
            ),
            {"mid": int(material_id)},
        )
    rows = res.fetchall() if hasattr(res, "fetchall") else []
    staged: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            fid_val = int(row["id"])
            cur_key = str(row.get("storage_key") or "")
            raw_key = str(row.get("raw_storage_key") or "").strip()
        else:
            fid_val = int(row[0])
            cur_key = str(row[1] or "")
            raw_key = str(row[2] or "").strip()
        if raw_key and raw_key != cur_key:
            conn.execute(
                text("UPDATE material_files SET raw_storage_key = NULL WHERE id = :fid"),
                {"fid": fid_val},
            )
            stage_delete_minio_object_sync(
                conn,
                storage_key=raw_key,
                material_id=int(material_id),
                reason=reason,
            )
            staged.append(raw_key)
    return staged


def finalize_terminal_raw_cleanup(
    material_id: int,
    file_id: int | None = None,
    *,
    reason: str = "terminal_cleanup",
    engine=None,  # noqa: ANN001
) -> list[str]:
    """Короткая транзакция терминальной зачистки `raw_storage_key` + best-effort drain Outbox."""
    if engine is None:
        from .worker_helpers import _db_engine

        engine = _db_engine()
    staged: list[str] = []
    try:
        with engine.begin() as conn:
            staged = cleanup_raw_storage_keys_sync(
                conn, int(material_id), file_id=file_id, reason=reason
            )
        if staged:
            drain_outbox_sync_best_effort(limit=max(20, len(staged)), engine=engine)
    except Exception as exc:  # noqa: BLE001 — не роняем терминальный исход при сбое cleanup
        logger.error(
            "worker_locks: ошибка cleanup_raw_storage_keys(%s, file=%s): %s",
            material_id,
            file_id,
            exc,
        )
    return staged


__all__ = [
    "ADVISORY_NS_FILE",
    "ADVISORY_NS_MATERIAL",
    "ADVISORY_NS_SERIES",
    "FILE_LEASE_PREFIX",
    "FILE_LEASE_TTL",
    "FILE_LOCK_PREFIX",
    "MAT_LEASE_PREFIX",
    "MAT_LOCK_PREFIX",
    "MAT_META_LOCK_PREFIX",
    "MAT_META_LOCK_TTL",
    "acquire_file_lock",
    "acquire_material_meta_lock",
    "cleanup_raw_storage_keys_sync",
    "clear_lease_schema_cache",
    "extend_file_lease",
    "file_lease_key",
    "file_lock_key",
    "finalize_terminal_raw_cleanup",
    "release_file_lock",
    "release_material_meta_lock",
    "short_file_xact_lock",
]
