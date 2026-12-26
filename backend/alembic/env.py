import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# Импортируем наши модели и настройки
from app.db import Base, build_async_connect_args, is_pgbouncer_enabled
from app import models  # noqa
from app.config import settings

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Для миграций предпочитаем прямое соединение DATABASE_DIRECT_URL (мимо PgBouncer).
_direct_url = str(settings.database_direct_url or "").strip()
_migration_url = _direct_url or settings.database_url
config.set_main_option("sqlalchemy.url", _migration_url)


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    use_pgbouncer = is_pgbouncer_enabled(
        url=_migration_url,
        flag=False if _direct_url else None,
    )
    migration_timeout_ms = max(int(settings.db_statement_timeout_ms), 120000)
    connect_args = build_async_connect_args(
        use_pgbouncer=use_pgbouncer,
        statement_timeout_ms=migration_timeout_ms,
    )
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
