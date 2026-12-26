"""Pydantic v2 схемы контрактов `ml-service` (W5-03 / B-6.1, F.1 INF-005)."""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_EMBED_TEXTS = 64
MAX_EMBED_ITEM_CHARS = 8192
MAX_EMBED_TOTAL_CHARS = 131_072

MAX_RERANK_PAIRS = 100
MAX_RERANK_ITEM_CHARS = 8192
MAX_RERANK_TOTAL_CHARS = 200_000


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
    texts: list[Annotated[str, Field(min_length=1, max_length=MAX_EMBED_ITEM_CHARS)]] = Field(
        ...,
        min_length=1,
        max_length=MAX_EMBED_TEXTS,
    )
    batch_size: int = Field(default=16, ge=1, le=MAX_EMBED_TEXTS)
    normalize_embeddings: bool = True

    @model_validator(mode="after")
    def _validate_total_chars(self) -> EmbedRequest:
        total = sum(len(item) for item in self.texts)
        if total > MAX_EMBED_TOTAL_CHARS:
            raise ValueError(
                f"Суммарная длина текстов ({total}) превышает лимит {MAX_EMBED_TOTAL_CHARS} символов"
            )
        return self


class EmbedResponse(BaseModel):
    embeddings: list[list[float]]
    dim: int
    model: str


class RerankRequest(BaseModel):
    pairs: list[list[Annotated[str, Field(min_length=1, max_length=MAX_RERANK_ITEM_CHARS)]]] = Field(
        ...,
        min_length=1,
        max_length=MAX_RERANK_PAIRS,
    )
    batch_size: int = Field(default=16, ge=1, le=MAX_RERANK_PAIRS)

    @field_validator("pairs")
    @classmethod
    def _validate_pairs(cls, value: list[list[str]]) -> list[list[str]]:
        for idx, pair in enumerate(value):
            if len(pair) != 2:
                raise ValueError(f"Пара #{idx} должна содержать ровно 2 строки")
        return value

    @model_validator(mode="after")
    def _validate_total_chars(self) -> RerankRequest:
        total = sum(len(pair[0]) + len(pair[1]) for pair in self.pairs)
        if total > MAX_RERANK_TOTAL_CHARS:
            raise ValueError(
                f"Суммарная длина пар ({total}) превышает лимит {MAX_RERANK_TOTAL_CHARS} символов"
            )
        return self


class RerankResponse(BaseModel):
    scores: list[float]
    model: str
