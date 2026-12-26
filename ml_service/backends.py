"""Бэкенды ML-инференса (`Protocol` + реализации PyTorch и ONNX Runtime).

Каждый тип модели (эмбеддер и реранкер) конфигурируется независимо:
`onnx_int8` | `onnx_fp32` | `torch`.
В ONNX-режиме при наличии `tokenizer.json` и готового кэша `torch`/`transformers`
вообще НЕ импортируются в процесс (экономия ~250 MiB RAM и холодный старт за секунды).
"""
from __future__ import annotations

import logging
import math
import os
import time
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from .onnx_exporter import (
    OnnxModelMeta,
    ensure_onnx_artifact,
    resolve_hf_snapshot_dir,
    resolve_onnx_cache_dir,
)

logger = logging.getLogger("ml_service.backends")

VALID_BACKENDS: tuple[str, ...] = ("onnx_int8", "onnx_fp32", "torch")
# Мини-батч реранкера на CPU: сортировка по длине + размер 8 уменьшают padding и
# улучшают локальность L2/L3 кэша (~16% быстрее bs=16 при 1:1 идентичных скорах).
ONNX_RERANK_MINI_BATCH = 8


@runtime_checkable
class EmbedderBackend(Protocol):
    """Контракт бэкенда вычисления эмбеддингов текстов."""

    backend_name: str
    model_name: str

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
        normalize_embeddings: bool = True,
    ) -> list[list[float]]: ...


@runtime_checkable
class RerankerBackend(Protocol):
    """Контракт бэкенда скоринга пар `[запрос, фрагмент]`."""

    backend_name: str
    model_name: str

    def predict(
        self,
        pairs: list[list[str]],
        *,
        batch_size: int = 16,
    ) -> list[float]: ...


def parse_backend_name(raw: str | None, *, default: str = "onnx_int8") -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val not in VALID_BACKENDS:
        raise ValueError(
            f"Неизвестный ML-бэкенд {val!r}; допустимы: {', '.join(VALID_BACKENDS)}"
        )
    return val


def detect_container_cpus() -> int:
    """Определяет эффективное число CPU с учётом cgroup v2/v1 квот Docker."""
    host_cpus = max(1, int(os.cpu_count() or 1))
    cg2 = Path("/sys/fs/cgroup/cpu.max")
    if cg2.is_file():
        try:
            parts = cg2.read_text(encoding="utf-8").strip().split()
            if len(parts) >= 2 and parts[0] != "max":
                quota, period = int(parts[0]), int(parts[1])
                if quota > 0 and period > 0:
                    return max(1, min(host_cpus, math.ceil(quota / period)))
        except Exception:  # noqa: BLE001
            pass
    cg1_q = Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    cg1_p = Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if cg1_q.is_file() and cg1_p.is_file():
        try:
            quota = int(cg1_q.read_text(encoding="utf-8").strip())
            period = int(cg1_p.read_text(encoding="utf-8").strip())
            if quota > 0 and period > 0:
                return max(1, min(host_cpus, math.ceil(quota / period)))
        except Exception:  # noqa: BLE001
            pass
    return host_cpus


def resolve_intra_threads(raw: str | None = None, *, max_concurrent: int = 2) -> int:
    """Подбирает `intra_op_num_threads` для ONNX Runtime под CPU контейнера.

    Ограничение 4 потоками по умолчанию избегает деградации от E-cores/HT и
    конкуренции при `ML_MAX_CONCURRENT=2` (подтверждено бенчмарком 4 vs 6/8/12).
    """
    text = str(raw or "").strip()
    if text:
        try:
            parsed = int(text)
            if parsed > 0:
                return max(1, min(parsed, 64))
        except ValueError:
            logger.warning("Некорректный ML_ONNX_INTRA_THREADS=%r — автоопределение", text)
    cpus = detect_container_cpus()
    conc = max(1, int(max_concurrent or 1))
    if conc <= 1:
        return max(1, min(cpus, 8))
    return max(1, min(cpus, 4))


def build_ort_session_options(intra_threads: int) -> Any:
    """Создаёт `onnxruntime.SessionOptions` с `ORT_ENABLE_ALL`, `inter_op=1` и без раздувания памяти."""
    import onnxruntime as ort  # noqa: PLC0415

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, int(intra_threads))
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    # Для динамических NLP-длин (seq_len 16..512) отключаем mem_pattern и сжимаем
    # CPU-арену в конце запроса, чтобы RSS не раздувался под нагрузкой.
    opts.enable_mem_pattern = False
    opts.enable_cpu_mem_arena = True
    opts.add_session_config_entry("session.set_denormal_as_zero", "1")
    return opts


def _build_shrink_run_options() -> Any:
    import onnxruntime as ort  # noqa: PLC0415

    ropts = ort.RunOptions()
    ropts.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:0")
    return ropts


class _FastTokenizer:
    """Тонкая обёртка поверх Rust `tokenizers.Tokenizer` без импорта `torch`/`transformers`."""

    def __init__(
        self,
        model_name: str,
        *,
        max_length: int,
        pad_token_id: int,
        pad_token: str,
    ) -> None:
        self._max_length = max(32, int(max_length))
        self._rust_tok: Any = None
        self._hf_tok: Any = None

        snapshot_dir = resolve_hf_snapshot_dir(model_name)
        tok_json = snapshot_dir / "tokenizer.json"
        if tok_json.is_file():
            from tokenizers import Tokenizer  # noqa: PLC0415

            tok = Tokenizer.from_file(str(tok_json))
            tok.enable_truncation(max_length=self._max_length)
            tok.enable_padding(pad_id=int(pad_token_id), pad_token=str(pad_token))
            self._rust_tok = tok
        else:
            from transformers import AutoTokenizer  # noqa: PLC0415

            try:
                self._hf_tok = AutoTokenizer.from_pretrained(str(snapshot_dir), local_files_only=True)
            except Exception:  # noqa: BLE001
                self._hf_tok = AutoTokenizer.from_pretrained(model_name)

    def encode_texts(self, texts: list[str]) -> dict[str, np.ndarray]:
        if self._rust_tok is not None:
            encodings = self._rust_tok.encode_batch(texts)
            return {
                "input_ids": np.asarray([e.ids for e in encodings], dtype=np.int64),
                "attention_mask": np.asarray([e.attention_mask for e in encodings], dtype=np.int64),
                "token_type_ids": np.asarray([e.type_ids for e in encodings], dtype=np.int64),
            }
        encoded = self._hf_tok(
            texts,
            padding=True,
            truncation=True,
            max_length=self._max_length,
            return_tensors="np",
        )
        return {k: np.asarray(v, dtype=np.int64) for k, v in encoded.items()}

    def encode_pairs(self, queries: list[str], docs: list[str]) -> dict[str, np.ndarray]:
        if self._rust_tok is not None:
            encodings = self._rust_tok.encode_batch(list(zip(queries, docs)))
            return {
                "input_ids": np.asarray([e.ids for e in encodings], dtype=np.int64),
                "attention_mask": np.asarray([e.attention_mask for e in encodings], dtype=np.int64),
                "token_type_ids": np.asarray([e.type_ids for e in encodings], dtype=np.int64),
            }
        encoded = self._hf_tok(
            queries,
            docs,
            padding=True,
            truncation=True,
            max_length=self._max_length,
            return_tensors="np",
        )
        return {k: np.asarray(v, dtype=np.int64) for k, v in encoded.items()}


def _apply_pooling(
    last_hidden_state: np.ndarray,
    attention_mask: np.ndarray,
    pooling_mode: str,
) -> np.ndarray:
    if pooling_mode == "mean":
        mask = attention_mask.astype(np.float32)[:, :, None]
        summed = np.sum(last_hidden_state * mask, axis=1)
        denom = np.maximum(np.sum(mask, axis=1), 1e-9)
        return summed / denom
    # По умолчанию CLS-токен (для `deepvk/USER-bge-m3` согласно `1_Pooling/config.json`).
    return last_hidden_state[:, 0, :]


def _l2_normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)


def _sigmoid(logits: np.ndarray) -> np.ndarray:
    clipped = np.clip(logits.astype(np.float64), -80.0, 80.0)
    return 1.0 / (1.0 + np.exp(-clipped))


def _resolve_embed_max_length(native_max_seq_length: int) -> int:
    """Runtime-потолок токенов эмбеддера (не отравляя `meta.json` в кэше)."""
    raw = os.getenv("ML_EMBED_MAX_LENGTH", "512")
    try:
        limit = max(32, int(raw or 512))
    except ValueError:
        limit = 512
    return max(32, min(int(native_max_seq_length), limit))


class TorchEmbedderBackend:
    """PyTorch-реализация эмбеддера поверх `SentenceTransformer`."""

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415

        t0 = time.perf_counter()
        self.backend_name = "torch"
        self.model_name = model_name
        logger.info("Загрузка эмбеддера PyTorch %s...", model_name)
        self._model = SentenceTransformer(model_name)
        native_len = int(getattr(self._model, "max_seq_length", 512) or 512)
        self._model.max_seq_length = _resolve_embed_max_length(native_len)
        logger.info("Эмбеддер PyTorch %s готов за %.2f с", model_name, time.perf_counter() - t0)

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
        normalize_embeddings: bool = True,
    ) -> list[list[float]]:
        if not texts:
            return []
        effective_batch = max(1, int(batch_size))
        vectors: list[list[float]] = []
        for offset in range(0, len(texts), effective_batch):
            chunk = texts[offset : offset + effective_batch]
            encoded = self._model.encode(
                chunk,
                batch_size=effective_batch,
                normalize_embeddings=bool(normalize_embeddings),
            )
            vectors.extend(vec.tolist() if hasattr(vec, "tolist") else list(vec) for vec in encoded)
        return vectors


class TorchRerankerBackend:
    """PyTorch-реализация реранкера поверх `CrossEncoder`."""

    def __init__(self, model_name: str, *, max_length: int = 512) -> None:
        from sentence_transformers import CrossEncoder  # noqa: PLC0415

        t0 = time.perf_counter()
        self.backend_name = "torch"
        self.model_name = model_name
        logger.info("Загрузка реранкера PyTorch %s...", model_name)
        self._model = CrossEncoder(model_name, max_length=max_length)
        logger.info("Реранкер PyTorch %s готов за %.2f с", model_name, time.perf_counter() - t0)

    def predict(
        self,
        pairs: list[list[str]],
        *,
        batch_size: int = 16,
    ) -> list[float]:
        if not pairs:
            return []
        effective_batch = max(1, int(batch_size))
        scores: list[float] = []
        for offset in range(0, len(pairs), effective_batch):
            chunk = pairs[offset : offset + effective_batch]
            raw = self._model.predict(chunk)
            if hasattr(raw, "tolist"):
                raw = raw.tolist()
            scores.extend(float(val) for val in raw)
        return scores


class OnnxEmbedderBackend:
    """ONNX Runtime реализация эмбеддера (FP32 / INT8) без импорта PyTorch в рантайме."""

    def __init__(
        self,
        model_name: str,
        *,
        quantized: bool = True,
        intra_threads: int = 4,
        cache_dir: Path | None = None,
        reduce_range: bool | None = None,
    ) -> None:
        import onnxruntime as ort  # noqa: PLC0415

        t0 = time.perf_counter()
        self.backend_name = "onnx_int8" if quantized else "onnx_fp32"
        self.model_name = model_name
        self._onnx_path, self._meta = ensure_onnx_artifact(
            task="embed",
            model_name=model_name,
            cache_dir=resolve_onnx_cache_dir(cache_dir),
            quantized=quantized,
            reduce_range=reduce_range,
        )
        self._max_length = _resolve_embed_max_length(self._meta.max_seq_length)
        self._tokenizer = _FastTokenizer(
            model_name,
            max_length=self._max_length,
            pad_token_id=self._meta.pad_token_id,
            pad_token=self._meta.pad_token,
        )
        opts = build_ort_session_options(intra_threads)
        self._session = ort.InferenceSession(
            str(self._onnx_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._shrink_run_options = _build_shrink_run_options()
        self._input_names = {inp.name for inp in self._session.get_inputs()}
        logger.info(
            "Эмбеддер %s (%s) готов за %.2f с (pooling=%s, norm=%s, threads=%d)",
            self.backend_name,
            model_name,
            time.perf_counter() - t0,
            self._meta.pooling_mode,
            self._meta.has_normalize_module,
            intra_threads,
        )

    @property
    def meta(self) -> OnnxModelMeta:
        return self._meta

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
        normalize_embeddings: bool = True,
    ) -> list[list[float]]:
        if not texts:
            return []
        effective_batch = max(1, int(batch_size))
        n = len(texts)
        order = sorted(range(n), key=lambda idx: len(texts[idx])) if n > effective_batch else list(range(n))

        out: list[list[float] | None] = [None] * n
        do_norm = bool(normalize_embeddings) or self._meta.has_normalize_module

        for offset in range(0, n, effective_batch):
            batch_indices = order[offset : offset + effective_batch]
            batch_texts = [texts[idx] for idx in batch_indices]
            encoded = self._tokenizer.encode_texts(batch_texts)
            feed = {name: encoded[name] for name in self._input_names if name in encoded}
            is_last = (offset + effective_batch) >= n
            outputs = self._session.run(
                None,
                feed,
                run_options=self._shrink_run_options if is_last else None,
            )
            lhs = np.asarray(outputs[0], dtype=np.float32)
            pooled = _apply_pooling(lhs, encoded["attention_mask"], self._meta.pooling_mode)
            if do_norm:
                pooled = _l2_normalize(pooled)
            for idx, vec in zip(batch_indices, pooled):
                out[idx] = vec.tolist()

        return [vec for vec in out if vec is not None]


class OnnxRerankerBackend:
    """ONNX Runtime реализация CrossEncoder (FP32 / INT8) с length-bucketing."""

    def __init__(
        self,
        model_name: str,
        *,
        max_length: int = 512,
        quantized: bool = True,
        intra_threads: int = 4,
        cache_dir: Path | None = None,
        reduce_range: bool | None = None,
    ) -> None:
        import onnxruntime as ort  # noqa: PLC0415

        t0 = time.perf_counter()
        self.backend_name = "onnx_int8" if quantized else "onnx_fp32"
        self.model_name = model_name
        self._onnx_path, self._meta = ensure_onnx_artifact(
            task="rerank",
            model_name=model_name,
            cache_dir=resolve_onnx_cache_dir(cache_dir),
            quantized=quantized,
            max_length=max_length,
            reduce_range=reduce_range,
        )
        self._max_length = min(int(max_length), int(self._meta.max_seq_length))
        self._tokenizer = _FastTokenizer(
            model_name,
            max_length=self._max_length,
            pad_token_id=self._meta.pad_token_id,
            pad_token=self._meta.pad_token,
        )
        opts = build_ort_session_options(intra_threads)
        self._session = ort.InferenceSession(
            str(self._onnx_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._shrink_run_options = _build_shrink_run_options()
        self._input_names = {inp.name for inp in self._session.get_inputs()}
        logger.info(
            "Реранкер %s (%s) готов за %.2f с (act=%s, max_len=%d, threads=%d)",
            self.backend_name,
            model_name,
            time.perf_counter() - t0,
            self._meta.activation,
            self._max_length,
            intra_threads,
        )

    @property
    def meta(self) -> OnnxModelMeta:
        return self._meta

    def predict(
        self,
        pairs: list[list[str]],
        *,
        batch_size: int = 16,
    ) -> list[float]:
        if not pairs:
            return []
        effective_batch = max(1, min(int(batch_size), ONNX_RERANK_MINI_BATCH))
        n = len(pairs)
        order = (
            sorted(range(n), key=lambda idx: len(pairs[idx][0]) + len(pairs[idx][1]))
            if n > 1
            else [0]
        )

        out = [0.0] * n
        apply_sigmoid = self._meta.activation == "sigmoid"

        for offset in range(0, n, effective_batch):
            batch_indices = order[offset : offset + effective_batch]
            queries = [pairs[idx][0] for idx in batch_indices]
            docs = [pairs[idx][1] for idx in batch_indices]
            encoded = self._tokenizer.encode_pairs(queries, docs)
            feed = {name: encoded[name] for name in self._input_names if name in encoded}
            is_last = (offset + effective_batch) >= n
            outputs = self._session.run(
                None,
                feed,
                run_options=self._shrink_run_options if is_last else None,
            )
            logits = np.asarray(outputs[0], dtype=np.float32)
            flat = logits[:, 0] if (logits.ndim == 2 and logits.shape[1] == 1) else logits.reshape(-1)
            scores = _sigmoid(flat) if apply_sigmoid else flat.astype(np.float64)
            for idx, sc in zip(batch_indices, scores):
                out[idx] = float(sc)

        return out


def create_embedder_backend(
    backend_name: str,
    model_name: str,
    *,
    intra_threads: int,
    cache_dir: Path | None = None,
    reduce_range: bool | None = None,
) -> EmbedderBackend:
    kind = parse_backend_name(backend_name)
    if kind == "torch":
        return TorchEmbedderBackend(model_name)
    return OnnxEmbedderBackend(
        model_name,
        quantized=(kind == "onnx_int8"),
        intra_threads=intra_threads,
        cache_dir=cache_dir,
        reduce_range=reduce_range,
    )


def create_reranker_backend(
    backend_name: str,
    model_name: str,
    *,
    max_length: int = 512,
    intra_threads: int,
    cache_dir: Path | None = None,
    reduce_range: bool | None = None,
) -> RerankerBackend:
    kind = parse_backend_name(backend_name)
    if kind == "torch":
        return TorchRerankerBackend(model_name, max_length=max_length)
    return OnnxRerankerBackend(
        model_name,
        max_length=max_length,
        quantized=(kind == "onnx_int8"),
        intra_threads=intra_threads,
        cache_dir=cache_dir,
        reduce_range=reduce_range,
    )
