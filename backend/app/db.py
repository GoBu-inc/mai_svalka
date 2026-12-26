"""Подключение к PostgreSQL (SQLAlchemy Async) с поддержкой PgBouncer (W5-03 / B-6.2)."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings


def is_pgbouncer_enabled(url: str | None = None, flag: bool | None = None) -> bool:
    """Определяет, идёт ли подключение через PgBouncer (`transaction` pool mode)."""
    use_flag = settings.db_use_pgbouncer if flag is None else bool(flag)
    if use_flag:
        return True
    target = str(url if url is not None else settings.database_url or "").lower()
    return ("pgbouncer" in target) or (":6432" in target)


def build_async_connect_args(*, use_pgbouncer: bool, statement_timeout_ms: int) -> dict:
    """Параметры `asyncpg`: через PgBouncer отключаем кэш prepared statements."""
    if use_pgbouncer:
        return {
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        }
    timeout_val = int(statement_timeout_ms)
    if timeout_val <= 0:
        return {}
    return {
        "server_settings": {
            "statement_timeout": str(max(1000, timeout_val)),
        }
    }


_USE_PGBOUNCER = is_pgbouncer_enabled()

engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=max(1, int(settings.db_pool_size)),
    max_overflow=max(0, int(settings.db_max_overflow)),
    pool_timeout=max(1, int(settings.db_pool_timeout)),
    pool_recycle=max(60, int(settings.db_pool_recycle)),
    connect_args=build_async_connect_args(
        use_pgbouncer=_USE_PGBOUNCER,
        statement_timeout_ms=settings.db_statement_timeout_ms,
    ),
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with SessionLocal() as session:
        yield session
