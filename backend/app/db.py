from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=max(1, int(settings.db_pool_size)),
    max_overflow=max(0, int(settings.db_max_overflow)),
    pool_timeout=max(1, int(settings.db_pool_timeout)),
    pool_recycle=max(60, int(settings.db_pool_recycle)),
    connect_args={
        "server_settings": {
            "statement_timeout": str(max(1000, int(settings.db_statement_timeout_ms))),
        }
    },
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with SessionLocal() as session:
        yield session
