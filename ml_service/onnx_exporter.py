"""Одноразовый кэшируемый экспорт HF-моделей в ONNX FP32 и динамический INT8.

Инварианты:
- При попадании в кэш `ML_ONNX_CACHE_DIR` функция `ensure_onnx_artifact`
  НЕ импортирует `torch` и НЕ запускает subprocess — холодный рестарт занимает ~1 с.
- Экспорт FP32 (`torch.onnx.export(..., dynamo=True, external_data=True)`) и
  динамическая per-channel INT8-квантизация (`quantize_dynamic`) выполняются
  в раздельных subprocess (`--step fp32` и `--step int8`), укладываясь в `2560m`.
- Для глубоких эмбеддеров (`>= 18` слоёв, `USER-bge-m3`) при INT8 исключаются
  post-GELU FFN down-projection `MatMul` (`in_dim >= 2 * out_dim`), сохраняя `cos >= 0.985`.
- Межпроцессный `fcntl.flock` + атомарная публикация из staging-каталога в persistent volume.
"""
from __future__ import annotations

import argparse
import contextlib
import gc
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .onnx_quantizer import (
    detect_ffn_down_matmul_nodes,
    quantize_matmul_dynamic_streaming,
    resolve_reduce_range,
)

logger = logging.getLogger("ml_service.onnx_exporter")

EXPORTER_VERSION = 3
DEFAULT_OPSET = 18
DEFAULT_QUANT_OPS: tuple[str, ...] = ("MatMul",)
DEEP_EMBED_FFN_DOWN_MIN_LAYERS = 18

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


@dataclass(frozen=True, slots=True)
class OnnxModelMeta:
    """Метаданные экспортированной ONNX-модели (pooling, активация, токенизатор)."""

    exporter_version: int
    task: str
    model_name: str
    snapshot_hash: str
    pooling_mode: str
    has_normalize_module: bool
    max_seq_length: int
    activation: str
    use_token_type_ids: bool
    pad_token_id: int
    pad_token: str
    opset_version: int
    quant_ops: tuple[str, ...]
    per_channel: bool = True
    reduce_range: bool = False
    has_fp32: bool = False
    has_int8: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["quant_ops"] = list(self.quant_ops)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OnnxModelMeta:
        return cls(
            exporter_version=int(data["exporter_version"]),
            task=str(data["task"]),
            model_name=str(data["model_name"]),
            snapshot_hash=str(data.get("snapshot_hash") or ""),
            pooling_mode=str(data.get("pooling_mode") or "cls"),
            has_normalize_module=bool(data.get("has_normalize_module", False)),
            max_seq_length=int(data.get("max_seq_length") or 512),
            activation=str(data.get("activation") or "identity"),
            use_token_type_ids=bool(data.get("use_token_type_ids", False)),
            pad_token_id=int(data.get("pad_token_id", 0)),
            pad_token=str(data.get("pad_token") or "[PAD]"),
            opset_version=int(data.get("opset_version") or DEFAULT_OPSET),
            quant_ops=tuple(str(x) for x in (data.get("quant_ops") or ())),
            per_channel=bool(data.get("per_channel", True)),
            reduce_range=bool(data.get("reduce_range", False)),
            has_fp32=bool(data.get("has_fp32", False)),
            has_int8=bool(data.get("has_int8", False)),
        )


def resolve_onnx_cache_dir(explicit: str | Path | None = None) -> Path:
    """Определяет каталог кэша ONNX внутри persistent volume HuggingFace."""
    if explicit is not None and str(explicit).strip():
        return Path(str(explicit).strip())
    env_dir = os.getenv("ML_ONNX_CACHE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    hf_home = os.getenv("HF_HOME", "").strip()
    if hf_home:
        return Path(hf_home) / "onnx_cache"
    return Path.home() / ".cache" / "huggingface" / "onnx_cache"


def model_slug(model_name: str) -> str:
    return _SLUG_RE.sub("__", str(model_name or "").strip()).strip("._") or "model"


@contextlib.contextmanager
def _artifact_lock(model_dir: Path):
    model_dir.mkdir(parents=True, exist_ok=True)
    key = str(model_dir.resolve())
    with _PROCESS_LOCKS_GUARD:
        tlock = _PROCESS_LOCKS.setdefault(key, threading.Lock())
    lock_path = model_dir / ".export.lock"
    with tlock:
        fh = None
        try:
            fh = lock_path.open("a+", encoding="utf-8")
            try:
                import fcntl  # noqa: PLC0415

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except ImportError:
                pass
            yield
        finally:
            if fh is not None:
                try:
                    import fcntl  # noqa: PLC0415

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:  # noqa: BLE001
                    pass
                fh.close()


def _read_json_optional(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def resolve_hf_snapshot_dir(model_name: str) -> Path:
    """Находит локальный каталог snapshot HF (без сети, если модель уже в кэше)."""
    as_path = Path(model_name)
    if as_path.is_dir():
        return as_path
    from huggingface_hub import snapshot_download  # noqa: PLC0415

    try:
        return Path(snapshot_download(model_name, local_files_only=True))
    except Exception:  # noqa: BLE001
        return Path(snapshot_download(model_name))


def inspect_model_meta(
    task: str,
    model_name: str,
    snapshot_dir: Path,
    *,
    max_length: int | None = None,
    quant_ops: tuple[str, ...] = DEFAULT_QUANT_OPS,
    reduce_range: bool = False,
) -> OnnxModelMeta:
    """Извлекает нативные pooling, normalize, activation, pad_token и max_seq_length из HF.

    Нативный `max_seq_length` модели НЕ урезается runtime-аргументом `max_length`, чтобы
    изменение `ML_RERANK_MAX_LENGTH` не требовало переэкспорта и не отравляло `meta.json`.
    """
    _ = max_length
    cfg = _read_json_optional(snapshot_dir / "config.json") or {}
    tok_cfg = _read_json_optional(snapshot_dir / "tokenizer_config.json") or {}
    use_token_type_ids = int(cfg.get("type_vocab_size") or 1) > 1
    pad_token_id = int(cfg.get("pad_token_id", 0))
    raw_pad = tok_cfg.get("pad_token")
    pad_token = str(raw_pad.get("content") or "[PAD]") if isinstance(raw_pad, dict) else str(raw_pad or "[PAD]")
    snapshot_hash = snapshot_dir.name if snapshot_dir.parent.name == "snapshots" else ""

    if task == "embed":
        p_cfg = _read_json_optional(snapshot_dir / "1_Pooling" / "config.json") or {}
        pooling_mode = "mean" if (not p_cfg.get("pooling_mode_cls_token") and p_cfg.get("pooling_mode_mean_tokens")) else "cls"
        modules = _read_json_optional(snapshot_dir / "modules.json") or []
        has_norm = any(isinstance(m, dict) and "Normalize" in str(m.get("type") or "") for m in modules)
        sb_cfg = _read_json_optional(snapshot_dir / "sentence_bert_config.json") or {}
        raw_max = int(sb_cfg.get("max_seq_length") or cfg.get("max_position_embeddings") or 512)
        return OnnxModelMeta(
            exporter_version=EXPORTER_VERSION,
            task="embed",
            model_name=model_name,
            snapshot_hash=snapshot_hash,
            pooling_mode=pooling_mode,
            has_normalize_module=has_norm,
            max_seq_length=max(32, raw_max),
            activation="identity",
            use_token_type_ids=use_token_type_ids,
            pad_token_id=pad_token_id,
            pad_token=pad_token,
            opset_version=DEFAULT_OPSET,
            quant_ops=tuple(quant_ops),
            reduce_range=bool(reduce_range),
        )

    if task == "rerank":
        num_labels = int(cfg.get("num_labels") or len(cfg.get("id2label") or {}) or 1)
        max_pos = int(cfg.get("max_position_embeddings") or 512)
        return OnnxModelMeta(
            exporter_version=EXPORTER_VERSION,
            task="rerank",
            model_name=model_name,
            snapshot_hash=snapshot_hash,
            pooling_mode="none",
            has_normalize_module=False,
            max_seq_length=max(32, max_pos),
            activation="sigmoid" if num_labels == 1 else "identity",
            use_token_type_ids=use_token_type_ids,
            pad_token_id=pad_token_id,
            pad_token=pad_token,
            opset_version=DEFAULT_OPSET,
            quant_ops=tuple(quant_ops),
            reduce_range=bool(reduce_range),
        )

    raise ValueError(f"Неизвестный тип задачи ONNX-экспорта: {task!r}")


def _artifact_files_exist(onnx_path: Path) -> bool:
    if not onnx_path.is_file() or onnx_path.stat().st_size <= 0:
        return False
    if onnx_path.stat().st_size < 10 * 1024 * 1024:
        data_path = onnx_path.with_name(f"{onnx_path.name}.data")
        return data_path.is_file() and data_path.stat().st_size > 0
    return True


def _load_valid_meta(
    meta_path: Path,
    *,
    task: str,
    model_name: str,
    quantized: bool,
    quant_ops: tuple[str, ...],
    reduce_range: bool = False,
) -> OnnxModelMeta | None:
    raw = _read_json_optional(meta_path)
    if not isinstance(raw, dict):
        return None
    try:
        meta = OnnxModelMeta.from_dict(raw)
    except Exception:  # noqa: BLE001
        return None
    if meta.exporter_version != EXPORTER_VERSION or meta.task != task or meta.model_name != model_name:
        return None
    if quantized:
        return (
            meta
            if (
                meta.has_int8
                and tuple(meta.quant_ops) == tuple(quant_ops)
                and bool(meta.reduce_range) == bool(reduce_range)
            )
            else None
        )
    return meta if meta.has_fp32 else None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _publish_staged_onnx(staging_dir: Path, model_dir: Path, filename: str) -> None:
    staged_data = staging_dir / f"{filename}.data"
    target_data = model_dir / f"{filename}.data"
    if staged_data.is_file():
        os.replace(staged_data, target_data)
    elif target_data.exists():
        target_data.unlink(missing_ok=True)
    os.replace(staging_dir / filename, model_dir / filename)


def _make_export_wrapper(base_model: Any, *, task: str, use_tt: bool) -> Any:
    import torch  # noqa: PLC0415

    attr = "last_hidden_state" if task == "embed" else "logits"

    if use_tt:
        class _WrapperWithTT(torch.nn.Module):
            def __init__(self, inner: torch.nn.Module) -> None:
                super().__init__()
                self.inner = inner

            def forward(
                self,
                input_ids: torch.Tensor,
                attention_mask: torch.Tensor,
                token_type_ids: torch.Tensor,
            ) -> torch.Tensor:
                out = self.inner(
                    input_ids=input_ids,
                    attention_mask=attention_mask,
                    token_type_ids=token_type_ids,
                    return_dict=True,
                )
                return getattr(out, attr)

        return _WrapperWithTT(base_model).eval()

    class _WrapperNoTT(torch.nn.Module):
        def __init__(self, inner: torch.nn.Module) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
            out = self.inner(
                input_ids=input_ids,
                attention_mask=attention_mask,
                return_dict=True,
            )
            return getattr(out, attr)

    return _WrapperNoTT(base_model).eval()


def _export_fp32_step(
    *,
    task: str,
    model_name: str,
    model_dir: Path,
    max_length: int | None,
    quant_ops: tuple[str, ...],
) -> OnnxModelMeta:
    import torch  # noqa: PLC0415
    from transformers import AutoModel, AutoModelForSequenceClassification  # noqa: PLC0415

    t0 = time.perf_counter()
    snapshot_dir = resolve_hf_snapshot_dir(model_name)
    meta = inspect_model_meta(task, model_name, snapshot_dir, max_length=max_length, quant_ops=quant_ops)
    logger.info("Экспорт ONNX FP32 (%s): %s -> %s", task, model_name, model_dir / "model_fp32.onnx")

    cls = AutoModel if task == "embed" else AutoModelForSequenceClassification
    base_model = cls.from_pretrained(str(snapshot_dir), local_files_only=True, attn_implementation="eager")
    base_model.eval()
    wrapper = _make_export_wrapper(base_model, task=task, use_tt=meta.use_token_type_ids)
    output_name = "last_hidden_state" if task == "embed" else "logits"

    b_dim = torch.export.Dim("batch_size", min=1, max=256)
    s_dim = torch.export.Dim("sequence_length", min=1, max=max(512, meta.max_seq_length))
    dummy_ids = torch.ones((2, 16), dtype=torch.long)
    dummy_mask = torch.ones((2, 16), dtype=torch.long)
    if meta.use_token_type_ids:
        dummy_args: tuple[torch.Tensor, ...] = (dummy_ids, dummy_mask, torch.zeros((2, 16), dtype=torch.long))
        input_names = ["input_ids", "attention_mask", "token_type_ids"]
    else:
        dummy_args = (dummy_ids, dummy_mask)
        input_names = ["input_ids", "attention_mask"]
    dynamic_shapes = {name: {0: b_dim, 1: s_dim} for name in input_names}

    staging_dir = model_dir / f".staging_fp32_{os.getpid()}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        with torch.no_grad():
            torch.onnx.export(
                wrapper,
                dummy_args,
                str(staging_dir / "model_fp32.onnx"),
                input_names=input_names,
                output_names=[output_name],
                dynamic_shapes=dynamic_shapes,
                opset_version=meta.opset_version,
                dynamo=True,
                external_data=True,
            )
        _publish_staged_onnx(staging_dir, model_dir, "model_fp32.onnx")
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        del wrapper, base_model, dummy_args, dummy_ids, dummy_mask
        gc.collect()

    fp32_path = model_dir / "model_fp32.onnx"
    data_path = model_dir / "model_fp32.onnx.data"
    total_mb = (fp32_path.stat().st_size + (data_path.stat().st_size if data_path.is_file() else 0)) / (1024 * 1024)
    logger.info("ONNX FP32 (%s) готов: %.1f MiB за %.1f с", task, total_mb, time.perf_counter() - t0)

    prev = _read_json_optional(model_dir / "meta.json")
    keep_int8 = bool(
        isinstance(prev, dict)
        and prev.get("exporter_version") == EXPORTER_VERSION
        and prev.get("snapshot_hash") == meta.snapshot_hash
        and prev.get("has_int8")
        and _artifact_files_exist(model_dir / "model_int8.onnx")
    )
    prev_reduce = bool(prev.get("reduce_range", False)) if (keep_int8 and isinstance(prev, dict)) else meta.reduce_range
    updated = replace(meta, has_fp32=True, has_int8=keep_int8, reduce_range=prev_reduce)
    _atomic_write_json(model_dir / "meta.json", updated.to_dict())
    return updated


def _quantize_int8_step(
    *,
    model_dir: Path,
    quant_ops: tuple[str, ...],
    reduce_range: bool = False,
) -> OnnxModelMeta:
    fp32_path = model_dir / "model_fp32.onnx"
    meta_path = model_dir / "meta.json"
    raw_meta = _read_json_optional(meta_path)
    if not isinstance(raw_meta, dict) or not _artifact_files_exist(fp32_path):
        raise RuntimeError(f"Невозможно квантовать без FP32-артефакта: {fp32_path}")
    meta = OnnxModelMeta.from_dict(raw_meta)

    nodes_to_exclude: list[str] = []
    if meta.task == "embed":
        down_nodes = detect_ffn_down_matmul_nodes(fp32_path)
        if len(down_nodes) >= DEEP_EMBED_FFN_DOWN_MIN_LAYERS:
            nodes_to_exclude = down_nodes

    t0 = time.perf_counter()
    logger.info(
        "Динамическая INT8-квантизация (%s, per_channel=True, reduce_range=%s, excl=%d): %s -> model_int8.onnx",
        ",".join(quant_ops),
        reduce_range,
        len(nodes_to_exclude),
        meta.model_name,
    )
    staging_dir = model_dir / f".staging_int8_{os.getpid()}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        staged_out = staging_dir / "model_int8.onnx"
        if tuple(quant_ops) == ("MatMul",):
            stats = quantize_matmul_dynamic_streaming(
                fp32_path,
                staged_out,
                nodes_to_exclude=nodes_to_exclude or None,
                per_channel=True,
                reduce_range=bool(reduce_range),
            )
            logger.info(
                "Потоковая INT8-квантизация MatMul: quantized=%d excluded=%d dql=%d",
                stats["quantized_matmuls"],
                stats["excluded_matmuls"],
                stats["dql_nodes"],
            )
        else:
            from onnxruntime.quantization import QuantType, quantize_dynamic  # noqa: PLC0415

            quantize_dynamic(
                model_input=str(fp32_path),
                model_output=str(staged_out),
                weight_type=QuantType.QInt8,
                per_channel=True,
                reduce_range=bool(reduce_range),
                nodes_to_exclude=nodes_to_exclude or None,
                op_types_to_quantize=list(quant_ops),
                use_external_data_format=True,
                extra_options={"MatMulConstBOnly": True},
            )
        _publish_staged_onnx(staging_dir, model_dir, "model_int8.onnx")
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
        gc.collect()

    int8_path = model_dir / "model_int8.onnx"
    data_path = model_dir / "model_int8.onnx.data"
    total_mb = (int8_path.stat().st_size + (data_path.stat().st_size if data_path.is_file() else 0)) / (1024 * 1024)
    logger.info("ONNX INT8 готов: %.1f MiB за %.1f с", total_mb, time.perf_counter() - t0)

    updated = replace(
        meta, quant_ops=tuple(quant_ops), per_channel=True,
        reduce_range=bool(reduce_range), has_fp32=True, has_int8=True,
    )
    _atomic_write_json(meta_path, updated.to_dict())
    return updated


def _run_exporter_subprocess(
    *,
    step: str,
    task: str,
    model_name: str,
    cache_dir: Path,
    max_length: int | None,
    quant_ops: tuple[str, ...],
    reduce_range: bool = False,
) -> None:
    cmd = [
        sys.executable, "-m", "ml_service.onnx_exporter",
        "--step", step, "--task", task, "--model", model_name,
        "--cache-dir", str(cache_dir), "--quant-ops", ",".join(quant_ops),
        "--reduce-range", "1" if reduce_range else "0",
    ]
    if max_length and max_length > 0:
        cmd.extend(["--max-length", str(int(max_length))])

    env = dict(os.environ)
    tmp_dir = cache_dir / model_slug(model_name) / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(tmp_dir)
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, env=env)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-1200:]
        raise RuntimeError(
            f"Ошибка ONNX-экспорта (step={step}, {task}, {model_name}, rc={proc.returncode}): {tail}"
        )


def ensure_onnx_artifact(
    *,
    task: str,
    model_name: str,
    cache_dir: Path | None = None,
    quantized: bool = True,
    max_length: int | None = None,
    quant_ops: tuple[str, ...] = DEFAULT_QUANT_OPS,
    reduce_range: bool | None = None,
    use_subprocess: bool = True,
) -> tuple[Path, OnnxModelMeta]:
    """Гарантирует наличие ONNX-артефакта в кэше (0 импортов `torch` при cache-hit)."""
    eff_reduce = resolve_reduce_range() if reduce_range is None else bool(reduce_range)
    resolved_cache = resolve_onnx_cache_dir(cache_dir)
    model_dir = resolved_cache / model_slug(model_name)
    meta_path = model_dir / "meta.json"
    fp32_path = model_dir / "model_fp32.onnx"
    target_path = model_dir / ("model_int8.onnx" if quantized else "model_fp32.onnx")

    def _valid(is_quant: bool) -> OnnxModelMeta | None:
        return _load_valid_meta(
            meta_path, task=task, model_name=model_name,
            quantized=is_quant, quant_ops=quant_ops, reduce_range=eff_reduce,
        )

    cached = _valid(quantized)
    if cached is not None and _artifact_files_exist(target_path):
        return target_path, cached

    with _artifact_lock(model_dir):
        cached = _valid(quantized)
        if cached is not None and _artifact_files_exist(target_path):
            return target_path, cached

        if _valid(False) is None or not _artifact_files_exist(fp32_path):
            logger.info("Кэш ONNX FP32 отсутствует — одноразовый экспорт (%s, %s)", task, model_name)
            if use_subprocess:
                _run_exporter_subprocess(
                    step="fp32", task=task, model_name=model_name, cache_dir=resolved_cache,
                    max_length=max_length, quant_ops=quant_ops, reduce_range=eff_reduce,
                )
            else:
                _export_fp32_step(
                    task=task, model_name=model_name, model_dir=model_dir,
                    max_length=max_length, quant_ops=quant_ops,
                )

        if quantized:
            logger.info(
                "Кэш ONNX INT8 отсутствует/устарел (reduce_range=%s) — квантизация (%s, %s)",
                eff_reduce, task, model_name,
            )
            if use_subprocess:
                _run_exporter_subprocess(
                    step="int8", task=task, model_name=model_name, cache_dir=resolved_cache,
                    max_length=max_length, quant_ops=quant_ops, reduce_range=eff_reduce,
                )
            else:
                _quantize_int8_step(model_dir=model_dir, quant_ops=quant_ops, reduce_range=eff_reduce)

    built = _valid(quantized)
    if built is None or not _artifact_files_exist(target_path):
        raise RuntimeError(f"ONNX-артефакт не найден после экспорта: {target_path}")
    return target_path, built


def _main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    parser = argparse.ArgumentParser(description="Одноразовый экспорт HF-модели в ONNX.")
    parser.add_argument("--step", choices=("fp32", "int8", "all"), default="all")
    parser.add_argument("--task", choices=("embed", "rerank"), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--cache-dir", default="")
    parser.add_argument("--quantized", action="store_true")
    parser.add_argument("--max-length", type=int, default=0)
    parser.add_argument("--quant-ops", default=",".join(DEFAULT_QUANT_OPS))
    parser.add_argument("--reduce-range", default="auto")
    args = parser.parse_args(argv)

    ops = tuple(x.strip() for x in str(args.quant_ops).split(",") if x.strip()) or DEFAULT_QUANT_OPS
    eff_reduce = resolve_reduce_range(args.reduce_range)
    cache_dir = resolve_onnx_cache_dir(args.cache_dir or None)
    model_dir = cache_dir / model_slug(args.model)
    model_dir.mkdir(parents=True, exist_ok=True)

    if args.step == "fp32":
        meta = _export_fp32_step(
            task=args.task, model_name=args.model, model_dir=model_dir,
            max_length=args.max_length or None, quant_ops=ops,
        )
        logger.info("Шаг fp32 готов: %s (pooling=%s, act=%s)", model_dir / "model_fp32.onnx", meta.pooling_mode, meta.activation)
        return 0
    if args.step == "int8":
        meta = _quantize_int8_step(model_dir=model_dir, quant_ops=ops, reduce_range=eff_reduce)
        logger.info("Шаг int8 готов: %s (quant_ops=%s, reduce_range=%s)", model_dir / "model_int8.onnx", meta.quant_ops, meta.reduce_range)
        return 0

    path, meta = ensure_onnx_artifact(
        task=args.task, model_name=args.model, cache_dir=cache_dir,
        quantized=bool(args.quantized), max_length=args.max_length or None,
        quant_ops=ops, reduce_range=eff_reduce, use_subprocess=True,
    )
    logger.info("Готово: %s (pooling=%s, act=%s)", path, meta.pooling_mode, meta.activation)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
