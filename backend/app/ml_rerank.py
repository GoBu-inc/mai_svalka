"""Реранкер `DiTy/cross-encoder-russian-msmarco`: `ml-service` или локальный fallback.

W5-03 (B-6.1): при заданном `ML_SERVICE_URL` скоринг идёт по HTTP в `ml-service`
без импорта `torch`/`sentence_transformers` в процессе API.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from .ml_embed import run_ml_inference
from .services import ml_client

logger = logging.getLogger(__name__)

RERANK_MODEL_NAME = "DiTy/cross-encoder-russian-msmarco"
RERANK_MAX_LENGTH = 512

_reranker_lock = threading.Lock()
_reranker_model: Any = None


class _RemoteRerankerProxy:
    """Лёгкий прокси над `ml-service /rerank` без импорта PyTorch."""

    def predict(self, pairs: list[list[str]]) -> list[float]:
        return ml_client.rerank_pairs_sync(pairs)


def get_reranker_model():
    """Возвращает remote-прокси при `ML_SERVICE_URL`, иначе ленивый `CrossEncoder`."""
    if ml_client.is_ml_service_enabled():
        return _RemoteRerankerProxy()
    global _reranker_model
    if _reranker_model is None:
        with _reranker_lock:
            if _reranker_model is None:
                from sentence_transformers import CrossEncoder

                logger.info("Загрузка локального реранкера %s...", RERANK_MODEL_NAME)
                _reranker_model = CrossEncoder(RERANK_MODEL_NAME, max_length=RERANK_MAX_LENGTH)
    return _reranker_model


def predict_rerank(pairs: list[list[str]]):
    """Синхронный скоринг пар `[запрос, фрагмент]`."""
    if ml_client.is_ml_service_enabled():
        return ml_client.rerank_pairs_sync(pairs)
    return get_reranker_model().predict(pairs)


async def predict_rerank_async(pairs: list[list[str]]):
    """Асинхронный скоринг (HTTP к `ml-service` либо локальный `ml-infer` executor)."""
    if ml_client.is_ml_service_enabled():
        return await ml_client.rerank_pairs_async(pairs)
    return await run_ml_inference(predict_rerank, pairs)


__all__ = [
    "RERANK_MAX_LENGTH",
    "RERANK_MODEL_NAME",
    "get_reranker_model",
    "predict_rerank",
    "predict_rerank_async",
]
