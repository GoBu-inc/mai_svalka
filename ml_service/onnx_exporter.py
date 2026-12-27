"""Одноразовый кэшируемый экспорт HF-моделей в ONNX FP32 и динамический INT8.

Инварианты:
- При попадании в кэш `ML_ONNX_CACHE_DIR` функция `ensure_onnx_artifact`
  НЕ импортирует `torch` и НЕ запускает subprocess — холодный рестарт занимает ~1 с.
- Экспорт FP32 (`torch.onnx.export(..., dynamo=True, external_data=True)`) и
  динамическая per-channel INT8-квантизация выполняются в раздельных subprocess
  (`--step fp32` и `--step int8`), укладываясь в `2560m`.
- Для глубоких эмбеддеров (`>= 18` слоёв, `USER-bge-m3`) при INT8 исключаются
  post-GELU FFN down-projection `MatMul` (`in_dim >= 2 * out_dim`), сохраняя `cos >= 0.985`.
- Межпроцессный `fcntl.flock` + атомарная публикация из staging-каталога в persistent volume.
"""
from __future__ import annotations

import argparse
import gc
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .onnx_meta import (
    DEEP_EMBED_FFN_DOWN_MIN_LAYERS,
    DEFAULT_OPSET,
    DEFAULT_QUANT_OPS,
    EXPORTER_VERSION,
    OnnxModelMeta,
    _artifact_files_exist,
    _artifact_lock,
    _atomic_write_json,
    _load_valid_meta,
    _publish_staged_onnx,
    _read_json_optional,
    inspect_model_meta,
    model_slug,
    resolve_hf_snapshot_dir,
    resolve_onnx_cache_dir,
)
from .onnx_quantizer import (
    detect_ffn_down_matmul_nodes,
    quantize_matmul_dynamic_streaming,
    resolve_reduce_range,
)

logger = logging.getLogger("ml_service.onnx_exporter")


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


class OnnxArtifactExporter:
    """Оркестрирует раздельный FP32/INT8 ONNX-экспорт и cache-hit без импорта torch."""

    @staticmethod
    def export_fp32_step(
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

    @staticmethod
    def quantize_int8_step(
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
            meta,
            quant_ops=tuple(quant_ops),
            per_channel=True,
            reduce_range=bool(reduce_range),
            has_fp32=True,
            has_int8=True,
        )
        _atomic_write_json(meta_path, updated.to_dict())
        return updated

    @staticmethod
    def run_subprocess(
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

    @classmethod
    def ensure_artifact(
        cls,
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
                    cls.run_subprocess(
                        step="fp32", task=task, model_name=model_name, cache_dir=resolved_cache,
                        max_length=max_length, quant_ops=quant_ops, reduce_range=eff_reduce,
                    )
                else:
                    cls.export_fp32_step(
                        task=task, model_name=model_name, model_dir=model_dir,
                        max_length=max_length, quant_ops=quant_ops,
                    )

            if quantized:
                logger.info(
                    "Кэш ONNX INT8 отсутствует/устарел (reduce_range=%s) — квантизация (%s, %s)",
                    eff_reduce, task, model_name,
                )
                if use_subprocess:
                    cls.run_subprocess(
                        step="int8", task=task, model_name=model_name, cache_dir=resolved_cache,
                        max_length=max_length, quant_ops=quant_ops, reduce_range=eff_reduce,
                    )
                else:
                    cls.quantize_int8_step(model_dir=model_dir, quant_ops=quant_ops, reduce_range=eff_reduce)

        built = _valid(quantized)
        if built is None or not _artifact_files_exist(target_path):
            raise RuntimeError(f"ONNX-артефакт не найден после экспорта: {target_path}")
        return target_path, built


_export_fp32_step = OnnxArtifactExporter.export_fp32_step
_quantize_int8_step = OnnxArtifactExporter.quantize_int8_step
_run_exporter_subprocess = OnnxArtifactExporter.run_subprocess
ensure_onnx_artifact = OnnxArtifactExporter.ensure_artifact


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


__all__ = [
    "DEEP_EMBED_FFN_DOWN_MIN_LAYERS",
    "DEFAULT_OPSET",
    "DEFAULT_QUANT_OPS",
    "EXPORTER_VERSION",
    "OnnxArtifactExporter",
    "OnnxModelMeta",
    "_artifact_files_exist",
    "_artifact_lock",
    "_atomic_write_json",
    "_export_fp32_step",
    "_load_valid_meta",
    "_main",
    "_make_export_wrapper",
    "_publish_staged_onnx",
    "_quantize_int8_step",
    "_read_json_optional",
    "_run_exporter_subprocess",
    "ensure_onnx_artifact",
    "inspect_model_meta",
    "model_slug",
    "resolve_hf_snapshot_dir",
    "resolve_onnx_cache_dir",
]

if __name__ == "__main__":
    raise SystemExit(_main())
