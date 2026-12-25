"""FastAPI-приложение изолированного `ml-service` (W5-03 / B-6.1)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from . import models
from .schemas import (
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    RerankRequest,
    RerankResponse,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO") if (os := __import__("os")) else "INFO",
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("ml_service.main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if models.PRELOAD_MODE in {"embed", "all"}:
        try:
            await models.run_with_backpressure(models.preload_models)
        except Exception as exc:  # noqa: BLE001 — не роняем контейнер при временном сбое HF
            logger.warning("Предзагрузка ML-моделей пропущена: %s", exc)
    try:
        yield
    finally:
        models.shutdown()


app = FastAPI(title="MAI ML Inference Service", lifespan=lifespan)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Быстрый healthcheck без триггера загрузки моделей."""
    return HealthResponse(**models.status())


@app.post("/embed", response_model=EmbedResponse)
async def embed(req: EmbedRequest) -> EmbedResponse:
    try:
        vectors = await models.run_with_backpressure(
            models.encode_texts,
            req.texts,
            batch_size=req.batch_size,
            normalize_embeddings=req.normalize_embeddings,
        )
    except models.QueueTimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    dim = len(vectors[0]) if vectors else 0
    return EmbedResponse(embeddings=vectors, dim=dim, model=models.EMBED_MODEL_NAME)


@app.post("/rerank", response_model=RerankResponse)
async def rerank(req: RerankRequest) -> RerankResponse:
    try:
        scores = await models.run_with_backpressure(
            models.score_pairs,
            req.pairs,
            batch_size=req.batch_size,
        )
    except models.QueueTimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return RerankResponse(scores=scores, model=models.RERANK_MODEL_NAME)
