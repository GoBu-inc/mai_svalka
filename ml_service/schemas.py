"""Pydantic v2 схемы контрактов `ml-service` (W5-03 / B-6.1)."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class HealthResponse(BaseModel):
    ok: bool = True
    embed_loaded: bool = False
    rerank_loaded: bool = False
    embed_model: str
    rerank_model: str
    embed_backend: str = "torch"
    rerank_backend: str = "torch"
    max_concurrent: int
    max_batch_size: int


class EmbedRequest(BaseModel):
    texts: list[str] = Field(..., min_length=1, max_length=256)
    batch_size: int = Field(default=16, ge=1, le=256)
    normalize_embeddings: bool = True


class EmbedResponse(BaseModel):
    embeddings: list[list[float]]
    dim: int
    model: str


class RerankRequest(BaseModel):
    pairs: list[list[str]] = Field(..., min_length=1, max_length=256)
    batch_size: int = Field(default=16, ge=1, le=256)

    @field_validator("pairs")
    @classmethod
    def _validate_pairs(cls, value: list[list[str]]) -> list[list[str]]:
        for idx, pair in enumerate(value):
            if len(pair) != 2:
                raise ValueError(f"Пара #{idx} должна содержать ровно 2 строки")
        return value


class RerankResponse(BaseModel):
    scores: list[float]
    model: str
