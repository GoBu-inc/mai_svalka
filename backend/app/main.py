"""FastAPI-приложение «MAI Student Dump»: роутеры, CORS, TrustedHost, lifespan, /health, /metrics."""
from __future__ import annotations

import asyncio
import hmac
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import llm_budget, storage
from .config import settings
from .db import SessionLocal, engine
from .deps import is_admin_token
from .http_clients import close_async_http_clients, close_sync_http_clients
from .llm_client import llm_status
from .middleware_safety import NulAndSurrogateRejectMiddleware
from .ml_embed import shutdown_ml_executor
from .observability import (
    RequestIdMiddleware,
    configure_logging,
    init_sentry,
    render_prometheus_metrics,
)
from .redis_client import (
    close_async_redis,
    close_sync_redis,
    get_async_redis,
    get_cache_redis,
    resolve_cache_url,
)
from .routers import (
    admin_ops,
    admin_subjects,
    admin_takedowns,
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
    scraper_sources,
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
from .services import ml_client, tls_ca
from .services.alerts_service import get_outbox_counts
from .services.pow_service import PowRequiredError
from .services.takedown_service import TakedownBlockedError
from .worker_relay import close_outbox_producer, outbox_relay_loop

configure_logging(settings.effective_log_format, settings.log_level)
init_sentry(settings.sentry_dsn, settings.app_env)
tls_ca.configure_ca_env()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Жизненный цикл API: валидация prod-безопасности, CA, Outbox-relay и закрытие пулов."""
    tls_ca.configure_ca_env()
    settings.validate_prod_security()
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


_docs_enabled = settings.api_docs_enabled
app = FastAPI(
    title="MAI Student Dump API",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


@app.exception_handler(PowRequiredError)
async def handle_pow_required(_request, exc: PowRequiredError):
    """HTTP 428 с плоским JSON `{detail, code: "pow_required"}` для браузера."""
    return JSONResponse(
        status_code=428,
        content={"detail": exc.message, "code": exc.code},
        headers={"X-Pow-Required": "1"},
    )


@app.exception_handler(TakedownBlockedError)
async def handle_takedown_blocked(_request, exc: TakedownBlockedError):
    """HTTP 451 с плоским JSON `{detail, code: "takedown_blocked"}` (Трек B.4)."""
    return JSONResponse(
        status_code=451,
        content={"detail": exc.detail, "code": exc.code},
    )


def resolve_cors_config(origins: list[str]) -> tuple[list[str], bool]:
    """Запрещает опасную комбинацию allow_origins=['*'] при allow_credentials=True."""
    cleaned = [o.strip() for o in origins if o and o.strip()]
    if "*" in cleaned:
        explicit = [o for o in cleaned if o != "*"]
        if explicit:
            return explicit, True
        return ["*"], False
    return cleaned, True


app.add_middleware(NulAndSurrogateRejectMiddleware)
_cors_origins, _cors_credentials = resolve_cors_config(settings.cors_origin_list)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "Accept",
        "Authorization",
        "X-Admin-Token",
        "X-Bot-Token",
        "X-Ingest-Token",
        "X-TG-User-Id",
        "X-Request-ID",
        "X-Metrics-Token",
        "X-Pow-Solution",
    ],
    expose_headers=["Content-Disposition", "X-Total-Count", "X-Request-ID", "X-Pow-Required"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_host_list)
app.add_middleware(RequestIdMiddleware)

app.include_router(materials.router)
app.include_router(search.router)
app.include_router(votes.router)
app.include_router(auth.router)
app.include_router(auth.tma_router)
app.include_router(threads.router)
app.include_router(threads.moderation_router)
app.include_router(directory.router)
app.include_router(teachers.router)
app.include_router(scraper_admin.router)
app.include_router(scraper_sources.router)
app.include_router(ingest.router)
app.include_router(tree.router)
app.include_router(stats.router)
app.include_router(structure.router)
app.include_router(profile.router)
app.include_router(ugc.router)
app.include_router(ugc.internal_router)
app.include_router(bot_state.router)
app.include_router(bot_state.files_router)
app.include_router(moderation.router)
app.include_router(reports.router)
app.include_router(autocomplete.router)
app.include_router(autocomplete.internal_router)
app.include_router(admin_takedowns.router)
app.include_router(admin_ops.router)
app.include_router(admin_subjects.router)
app.include_router(og.router)


@app.get("/health", response_model=HealthOut)
async def health():
    """Liveness (совместимость)."""
    return HealthOut(ok=True)


@app.get("/health/live", response_model=HealthOut)
async def health_live():
    """Быстрый liveness: процесс жив (БД/сеть не трогаем)."""
    return HealthOut(ok=True)


@app.get("/health/ready", response_model=HealthReadyOut)
async def health_ready():
    """Readiness: БД + Redis + Redis-cache + MinIO + ML-service."""
    checks: dict[str, str] = {}
    is_prod = settings.is_prod

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["db"] = "fail" if is_prod else f"error: {type(exc).__name__}"

    try:
        await get_async_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = "fail" if is_prod else f"error: {type(exc).__name__}"

    if resolve_cache_url() != str(settings.redis_url or "").strip():
        try:
            await get_cache_redis().ping()
            checks["redis_cache"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["redis_cache"] = "fail" if is_prod else f"error: {type(exc).__name__}"

    try:
        exists = await asyncio.to_thread(
            storage.client().bucket_exists, settings.minio_bucket
        )
        checks["minio"] = "ok" if exists else ("fail" if is_prod else "error: bucket missing")
    except Exception as exc:  # noqa: BLE001
        checks["minio"] = "fail" if is_prod else f"error: {type(exc).__name__}"

    if ml_client.is_ml_service_enabled():
        ml_ok, ml_info = await ml_client.check_ml_health_async(timeout=2.5)
        if ml_ok:
            checks["ml_service"] = "ok"
        else:
            checks["ml_service"] = "fail" if is_prod else f"error: {ml_info}"

    ready = all(value == "ok" for value in checks.values())
    if is_prod:
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"ok": ready, "checks": checks},
        )
    try:
        llm = llm_status()
    except Exception as exc:  # noqa: BLE001
        llm = {"error": type(exc).__name__}
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"ok": ready, "checks": checks, "llm": llm},
    )


def _check_metrics_access(
    x_metrics_token: str | None,
    authorization: str | None,
    x_admin_token: str | None,
) -> bool:
    if is_admin_token(x_admin_token):
        return True
    configured = str(settings.metrics_token or "").strip()
    if configured:
        candidate = str(x_metrics_token or "").strip()
        if not candidate and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        return bool(candidate) and hmac.compare_digest(candidate, configured)
    return not settings.is_prod


@app.get(
    "/metrics",
    response_class=PlainTextResponse,
    response_model=None,
)
async def prometheus_metrics(
    x_metrics_token: str | None = Header(default=None, alias="X-Metrics-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Внутренние метрики Prometheus (снаружи закрыты Caddy `403`)."""
    if not _check_metrics_access(x_metrics_token, authorization, x_admin_token):
        raise HTTPException(status_code=403, detail="Forbidden")

    outbox_counts = {"pending": 0, "dead": 0}
    try:
        async with SessionLocal() as db:
            outbox_counts = await get_outbox_counts(db)
    except Exception:  # noqa: BLE001
        pass

    queue_depths = {"high": 0, "bulk": 0, "bulk-fast": 0, "celery": 0}
    try:
        r = get_async_redis()
        queue_depths["high"] = int(await r.llen("high") or 0)
        queue_depths["bulk"] = int(await r.llen("bulk") or 0)
        queue_depths["bulk-fast"] = int(await r.llen("bulk-fast") or 0)
        queue_depths["celery"] = int(await r.llen("celery") or 0)
    except Exception:  # noqa: BLE001
        pass

    llm_snap: dict = {}
    try:
        llm_snap = await asyncio.to_thread(llm_budget.snapshot, settings)
    except Exception:  # noqa: BLE001
        pass

    body = render_prometheus_metrics(
        outbox_counts=outbox_counts,
        queue_depths=queue_depths,
        llm_snap=llm_snap,
    )
    return PlainTextResponse(
        content=body,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
