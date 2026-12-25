"""FastAPI-приложение «MAI Student Dump»: роутеры, CORS, lifespan, health-check.

CORS-источники вынесены в `CORS_ORIGINS` (через запятую, безопасный дефолт —
`http://localhost:5173`), а `expose_headers` нужны фронтенду, чтобы читать
`Content-Disposition` (имя файла при скачивании) и `X-Total-Count` (пагинация).
"""
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import storage
from .config import settings
from .db import engine
from .http_clients import close_async_http_clients, close_sync_http_clients
from .llm_client import llm_status
from .ml_embed import shutdown_ml_executor
from .redis_client import close_async_redis, close_sync_redis, get_async_redis
from .worker_relay import close_outbox_producer, outbox_relay_loop
from .routers import (
    auth,
    autocomplete,
    bot_state,
    directory,
    ingest,
    materials,
    moderation,
    og,
    profile,
    reports,
    scraper_admin,
    search,
    stats,
    structure,
    teachers,
    threads,
    tree,
    ugc,
    votes,
)
from .schemas_api import HealthOut, HealthReadyOut
from .services import tls_ca

# Пакет E: объединённый CA-бандл (certifi + Минцифры РФ) для внешних HTTPS-запросов.
tls_ca.configure_ca_env()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Жизненный цикл API: инициализация CA, Outbox-relay и корректное закрытие пулов."""
    tls_ca.configure_ca_env()
    relay_task: asyncio.Task[None] | None = None
    if settings.outbox_relay_enabled:
        relay_task = asyncio.create_task(outbox_relay_loop(), name="outbox-relay")
    try:
        yield
    finally:
        if relay_task is not None:
            relay_task.cancel()
            try:
                await relay_task
            except asyncio.CancelledError:
                pass
        close_outbox_producer()
        await close_async_http_clients()
        close_sync_http_clients()
        await close_async_redis()
        close_sync_redis()
        storage.close()
        shutdown_ml_executor()
        await engine.dispose()


app = FastAPI(title="MAI Student Dump API", lifespan=lifespan)


@app.middleware("http")
async def sanitize_nul_inputs(request, call_next):
    """Пакет E: вырезаем NUL-байты из query/JSON/form до валидации и БД.

    PostgreSQL не хранит `\\x00` в text (`DataError` → 500). Multipart-файлы
    не трогаем (бинарное содержимое), их метаданные санитайзятся в сервисах.
    """
    from .services import text_safety

    raw_qs = request.scope.get("query_string", b"")
    fixed_qs = text_safety.sanitize_query_string(raw_qs)
    if fixed_qs != raw_qs:
        request.scope["query_string"] = fixed_qs
    # JSON/form-тела санитайзят Pydantic-модели (`NulSafeModel`) и сервисы
    # (reports/ugc): BaseHTTPMiddleware не может подменить уже прочитанный body.
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-Total-Count"],
)

app.include_router(materials.router)
app.include_router(search.router)
app.include_router(votes.router)
app.include_router(auth.router)
app.include_router(auth.tma_router)  # W4-05: пилот Telegram Mini App (/auth/telegram-webapp)
app.include_router(threads.router)  # форум
app.include_router(threads.moderation_router)  # Пакет C: админ-модерация форума
app.include_router(directory.router)  # справочники МАИ
app.include_router(teachers.router)  # досье преподавателей
app.include_router(scraper_admin.router)  # управление парсером и модерация
app.include_router(ingest.router)  # внутренний приём файлов от scraper
app.include_router(tree.router)  # дерево знаний: институт → предмет → преподаватель
app.include_router(stats.router)  # публичные счётчики стенда для главной и дерева
app.include_router(structure.router)  # Фаза 7A: институт → курс → группа → предмет
app.include_router(profile.router)  # Фаза 7A: анонимный профиль и избранное
app.include_router(ugc.router)  # UGC: загрузка от студентов (web)
app.include_router(ugc.internal_router)  # UGC: загрузка из Telegram-бота
app.include_router(bot_state.router)  # W4-04: внутреннее FSM/курсор-хранилище бота → Redis
app.include_router(moderation.router)  # UGC: карантинная модерация
app.include_router(reports.router)  # Фаза 16: жалобы на материалы и баг-репорты
app.include_router(autocomplete.router)  # автодополнение + «больше не спрашивать»
app.include_router(autocomplete.internal_router)  # предпочтения для бота
app.include_router(og.router)  # Пакет G: OpenGraph-превью ссылок для мессенджеров


@app.get("/health", response_model=HealthOut)
async def health():
    """Liveness: процесс жив. БД/сеть не трогаем, чтобы мониторинг не мигал."""
    return HealthOut(ok=True)


@app.get("/health/ready", response_model=HealthReadyOut)
async def health_ready():
    """Readiness: БД + Redis + MinIO. 503, если хотя бы одна зависимость недоступна."""
    checks: dict[str, str] = {}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:  # noqa: BLE001 — диагностика, а не падение
        checks["db"] = f"error: {type(exc).__name__}"

    try:
        await get_async_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {type(exc).__name__}"

    try:
        # MinIO-клиент синхронный — уводим в поток, чтобы не блокировать event loop.
        exists = await asyncio.to_thread(
            storage.client().bucket_exists, settings.minio_bucket
        )
        checks["minio"] = "ok" if exists else "error: bucket missing"
    except Exception as exc:  # noqa: BLE001
        checks["minio"] = f"error: {type(exc).__name__}"

    ready = all(value == "ok" for value in checks.values())
    # Статус LLM (только имена провайдеров и булевы) — справочно, на readiness не влияет:
    # поиск по библиотеке работает и без модели, а деградация LLM видна в `/health/ready`.
    try:
        llm = llm_status()
    except Exception as exc:  # noqa: BLE001 — health не должен падать из-за LLM
        llm = {"error": type(exc).__name__}
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"ok": ready, "checks": checks, "llm": llm},
    )
