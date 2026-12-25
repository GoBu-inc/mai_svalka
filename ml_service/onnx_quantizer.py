"""Потоковая динамическая INT8-квантизация ONNX `MatMul` с минимальным пиком RAM.

Зачем отдельный потоковый квантизатор вместо прямого `quantize_dynamic`:
- Стандартный `onnxruntime.quantization.quantize_dynamic` вызывает `onnx.load(..., load_external_data=True)`
  и держит одновременно весь FP32-граф (`~1.37 GiB` для `USER-bge-m3`), квантованные тензоры и
  буфер сериализации — пик достигает `~2.49 GiB`, что приводит к OOM-kill (`rc=-9`) в лимите `2560m`,
  если в родительском процессе `ml-service` уже загружен реранкер (`~450 MiB`).
- Потоковый квантизатор грузит только структуру графа (`load_external_data=False`, `~80 MiB`),
  копирует неквантуемые веса (`word_embeddings`, `position_embeddings`, excluded FFN-down)
  напрямую с диска на диск чанками по `4 MiB`, а квантуемые `MatMul`-матрицы читает по одной
  (`4..16 MiB`), квантует по точной формуле `onnxruntime.quantization.quant_utils` (`QInt8`,
  `symmetric=True`, `per_channel=True`) и пишет результат сразу в `model_int8.onnx.data`.
- Пик RAM падает с `~2.5 GiB` до `< 200 MiB` при 100% численной эквивалентности `quantize_dynamic`.
"""
from __future__ import annotations

import logging
import os
import platform
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("ml_service.onnx_quantizer")

_COPY_CHUNK_BYTES = 4 * 1024 * 1024
_MIN_OPSET_MATMUL_INTEGER = 11


def detect_cpu_has_vnni() -> bool:
    """Определяет поддержку VNNI (`avx_vnni` / `avx512_vnni`) на x86-64 CPU.

    На x86 без VNNI инструкция AVX2 `vpmaddubsw` + `vpaddsw` использует 16-битный
    аккумулятор, который может насыщаться при полных 8-битных весах (`reduce_range=False`).
    На ARM64 (NEON/SDOT) проблема отсутствует, поэтому возвращается `True`.
    """
    machine = platform.machine().lower()
    if machine not in {"x86_64", "amd64", "i386", "i686"}:
        return True
    cpuinfo = Path("/proc/cpuinfo")
    if not cpuinfo.is_file():
        return False
    try:
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("flags"):
                tokens = set(line.split())
                return bool(tokens & {"avx_vnni", "avx512_vnni", "avx_vnni_int8"})
    except OSError:
        return False
    return False


def resolve_reduce_range(raw: str | None = None) -> bool:
    """Определяет флаг `reduce_range` (`ML_ONNX_REDUCE_RANGE=auto|true|false`)."""
    text = str(raw if raw is not None else os.getenv("ML_ONNX_REDUCE_RANGE", "auto")).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    if text not in {"", "auto"}:
        logger.warning("Некорректный ML_ONNX_REDUCE_RANGE=%r — используется auto", text)
    return not detect_cpu_has_vnni()


def detect_ffn_down_matmul_nodes(fp32_path: Path) -> list[str]:
    """Находит post-GELU FFN down-projection `MatMul` (`in_dim >= 2 * out_dim`)."""
    import onnx  # noqa: PLC0415

    model = onnx.load(str(fp32_path), load_external_data=False)
    init_shapes = {init.name: tuple(init.dims) for init in model.graph.initializer}
    return [
        node.name
        for node in model.graph.node
        if node.op_type == "MatMul"
        and len(node.input) >= 2
        and (sh := init_shapes.get(node.input[1])) is not None
        and len(sh) == 2
        and sh[0] >= 2 * sh[1]
    ]


def _get_external_info(tensor: Any) -> dict[str, str]:
    return {entry.key: entry.value for entry in tensor.external_data}


def _set_external_location(tensor: Any, *, filename: str, offset: int, length: int) -> None:
    import onnx  # noqa: PLC0415

    tensor.ClearField("raw_data")
    tensor.ClearField("float_data")
    tensor.ClearField("int32_data")
    tensor.ClearField("int64_data")
    tensor.ClearField("double_data")
    tensor.ClearField("uint64_data")
    tensor.ClearField("external_data")
    tensor.data_location = onnx.TensorProto.EXTERNAL
    for key, val in (("location", filename), ("offset", str(offset)), ("length", str(length))):
        kv = tensor.external_data.add()
        kv.key = key
        kv.value = val


def _read_float32_initializer(tensor: Any, base_dir: Path) -> np.ndarray:
    import onnx  # noqa: PLC0415

    dims = tuple(int(d) for d in tensor.dims)
    if tensor.data_location == onnx.TensorProto.EXTERNAL:
        info = _get_external_info(tensor)
        src_path = base_dir / info["location"]
        offset = int(info.get("offset", "0"))
        nbytes = int(info.get("length", "0"))
        if nbytes <= 0:
            nbytes = int(np.prod(dims)) * 4
        with src_path.open("rb") as fh:
            fh.seek(offset)
            buf = fh.read(nbytes)
        if len(buf) != nbytes:
            raise RuntimeError(f"Обрезан внешний тензор {tensor.name}: {len(buf)} != {nbytes}")
        return np.frombuffer(buf, dtype="<f4").reshape(dims).copy()
    return np.asarray(onnx.numpy_helper.to_array(tensor), dtype=np.float32).reshape(dims)


def _copy_initializer_to_data_file(
    tensor: Any,
    *,
    base_dir: Path,
    out_fh: Any,
    out_data_name: str,
) -> None:
    """Переносит данные одного инициализатора в выходной `.data` без накопления в RAM."""
    import onnx  # noqa: PLC0415

    offset = out_fh.tell()
    if tensor.data_location == onnx.TensorProto.EXTERNAL:
        info = _get_external_info(tensor)
        src_path = base_dir / info["location"]
        src_offset = int(info.get("offset", "0"))
        length = int(info.get("length", "0"))
        with src_path.open("rb") as src_fh:
            src_fh.seek(src_offset)
            remaining = length if length > 0 else (src_path.stat().st_size - src_offset)
            written = 0
            while remaining > 0:
                chunk = src_fh.read(min(_COPY_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                out_fh.write(chunk)
                written += len(chunk)
                remaining -= len(chunk)
        _set_external_location(tensor, filename=out_data_name, offset=offset, length=written)
        return

    raw = tensor.raw_data if tensor.HasField("raw_data") else onnx.numpy_helper.to_array(tensor).tobytes()
    if len(raw) >= 1024:
        out_fh.write(raw)
        _set_external_location(tensor, filename=out_data_name, offset=offset, length=len(raw))


def _quantize_weight_qint8_symmetric(
    weights: np.ndarray,
    *,
    per_channel: bool,
    reduce_range: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Симметричная квантизация `QInt8`, побитово эквивалентная `onnxruntime.quantization`."""
    import onnx  # noqa: PLC0415
    from onnxruntime.quantization.quant_utils import get_qmin_qmax_for_qType  # noqa: PLC0415

    qmin, qmax = get_qmin_qmax_for_qType(
        onnx.TensorProto.INT8,
        reduce_range=reduce_range,
        symmetric=True,
    )
    dq = float(qmax) - float(qmin)
    tiny = float(np.finfo(np.float32).tiny)

    if per_channel:
        rmin = np.minimum(weights.min(axis=0), np.float32(0.0))
        rmax = np.maximum(weights.max(axis=0), np.float32(0.0))
        absmax = np.maximum(np.abs(rmin), np.abs(rmax))
        scale_f64 = (absmax.astype(np.float64) * 2.0) / dq
        scale = np.where(scale_f64 < tiny, 1.0, scale_f64).astype(np.float32)
        zp = np.zeros(weights.shape[1], dtype=np.int8)
        q = np.rint(weights / scale[None, :])
        np.clip(q, -128.0, 127.0, out=q)
        return q.astype(np.int8), scale, zp

    rmin_s = float(min(float(weights.min()), 0.0))
    rmax_s = float(max(float(weights.max()), 0.0))
    absmax_s = max(abs(rmin_s), abs(rmax_s))
    scale_f64_s = (absmax_s * 2.0) / dq
    scale_val = np.float32(1.0 if scale_f64_s < tiny else scale_f64_s)
    zp_val = np.int8(0)
    q = np.rint(weights / scale_val)
    np.clip(q, -128.0, 127.0, out=q)
    return q.astype(np.int8), np.asarray(scale_val, dtype=np.float32), np.asarray(zp_val, dtype=np.int8)


def _ensure_min_opset(model: Any, min_version: int = _MIN_OPSET_MATMUL_INTEGER) -> None:
    for opset in model.opset_import:
        if opset.domain in {"", "ai.onnx"} and opset.version < min_version:
            opset.version = min_version


def quantize_matmul_dynamic_streaming(
    fp32_path: Path,
    output_path: Path,
    *,
    nodes_to_exclude: list[str] | None = None,
    per_channel: bool = True,
    reduce_range: bool = False,
) -> dict[str, int]:
    """Потоково квантует `MatMul` (const B) в `DynamicQuantizeLinear + MatMulInteger`.

    Возвращает статистику `{"quantized_matmuls": int, "excluded_matmuls": int, "dql_nodes": int}`.
    """
    import onnx  # noqa: PLC0415

    exclude_set = set(nodes_to_exclude or ())
    base_dir = fp32_path.parent
    out_data_name = f"{output_path.name}.data"
    out_data_path = output_path.with_name(out_data_name)

    model = onnx.load(str(fp32_path), load_external_data=False)
    _ensure_min_opset(model)

    init_map = {init.name: init for init in model.graph.initializer}
    quant_nodes: list[Any] = []
    quant_node_ids: set[int] = set()
    excluded_count = 0

    for node in model.graph.node:
        if node.op_type != "MatMul" or len(node.input) < 2:
            continue
        b_init = init_map.get(node.input[1])
        if b_init is None or b_init.data_type != onnx.TensorProto.FLOAT or len(b_init.dims) != 2:
            continue
        if node.name in exclude_set:
            excluded_count += 1
            continue
        quant_nodes.append(node)
        quant_node_ids.add(id(node))

    quant_weight_names = {node.input[1] for node in quant_nodes}
    # Если какой-то вес используется и вне квантуемых MatMul — сохраняем и FP32-копию.
    keep_fp32_weights: set[str] = set()
    for node in model.graph.node:
        if id(node) in quant_node_ids:
            continue
        for inp in node.input:
            if inp in quant_weight_names:
                keep_fp32_weights.add(inp)

    new_initializers: list[Any] = []
    weight_meta: dict[str, tuple[str, str, str]] = {}

    with out_data_path.open("wb") as out_fh:
        for init in model.graph.initializer:
            if init.name in quant_weight_names:
                weights = _read_float32_initializer(init, base_dir)
                q_arr, scale_arr, zp_arr = _quantize_weight_qint8_symmetric(
                    weights,
                    per_channel=per_channel,
                    reduce_range=reduce_range,
                )
                del weights

                q_name = f"{init.name}_quantized"
                scale_name = f"{init.name}_scale"
                zp_name = f"{init.name}_zero_point"
                weight_meta[init.name] = (q_name, scale_name, zp_name)

                q_bytes = q_arr.tobytes()
                q_offset = out_fh.tell()
                out_fh.write(q_bytes)
                q_tensor = onnx.TensorProto()
                q_tensor.name = q_name
                q_tensor.data_type = onnx.TensorProto.INT8
                q_tensor.dims.extend(q_arr.shape)
                _set_external_location(
                    q_tensor,
                    filename=out_data_name,
                    offset=q_offset,
                    length=len(q_bytes),
                )
                del q_arr, q_bytes

                scale_tensor = onnx.numpy_helper.from_array(scale_arr, name=scale_name)
                zp_tensor = onnx.numpy_helper.from_array(zp_arr, name=zp_name)
                new_initializers.extend((q_tensor, scale_tensor, zp_tensor))

                if init.name in keep_fp32_weights:
                    _copy_initializer_to_data_file(
                        init, base_dir=base_dir, out_fh=out_fh, out_data_name=out_data_name
                    )
                    new_initializers.append(init)
            else:
                _copy_initializer_to_data_file(
                    init, base_dir=base_dir, out_fh=out_fh, out_data_name=out_data_name
                )
                new_initializers.append(init)

    # Перестраиваем граф узлов с переиспользованием DynamicQuantizeLinear на общих активациях.
    dql_cache: dict[str, tuple[str, str, str]] = {}
    new_nodes: list[Any] = []
    seq = 0

    for node in model.graph.node:
        if id(node) not in quant_node_ids:
            new_nodes.append(node)
            continue

        seq += 1
        a_name, b_name = node.input[0], node.input[1]
        out_name = node.output[0]
        q_w_name, w_scale_name, w_zp_name = weight_meta[b_name]

        if a_name not in dql_cache:
            a_q = f"{a_name}_quantized"
            a_scale = f"{a_name}_scale"
            a_zp = f"{a_name}_zero_point"
            dql_cache[a_name] = (a_q, a_scale, a_zp)
            new_nodes.append(
                onnx.helper.make_node(
                    "DynamicQuantizeLinear",
                    [a_name],
                    [a_q, a_scale, a_zp],
                    name=f"{a_name}_QuantizeLinear",
                )
            )
        else:
            a_q, a_scale, a_zp = dql_cache[a_name]

        mm_name = f"{node.name}_quant" if node.name else f"MatMul_{seq}_quant"
        mm_out = f"{out_name}_output_quantized"
        cast_out = f"{mm_out}_cast_output"
        scales_mul_name = f"{mm_name}_scales_mul"
        scales_mul_out = f"{scales_mul_name}:0"

        new_nodes.extend(
            (
                onnx.helper.make_node(
                    "MatMulInteger",
                    [a_q, q_w_name, a_zp, w_zp_name],
                    [mm_out],
                    name=mm_name,
                ),
                onnx.helper.make_node(
                    "Cast",
                    [mm_out],
                    [cast_out],
                    name=f"{mm_out}_cast",
                    to=onnx.TensorProto.FLOAT,
                ),
                onnx.helper.make_node(
                    "Mul",
                    [a_scale, w_scale_name],
                    [scales_mul_out],
                    name=scales_mul_name,
                ),
                onnx.helper.make_node(
                    "Mul",
                    [cast_out, scales_mul_out],
                    [out_name],
                    name=f"{mm_name}_output_scale_mul",
                ),
            )
        )

    del model.graph.initializer[:]
    model.graph.initializer.extend(new_initializers)
    del model.graph.node[:]
    model.graph.node.extend(new_nodes)

    onnx.save_model(model, str(output_path))
    return {
        "quantized_matmuls": len(quant_nodes),
        "excluded_matmuls": excluded_count,
        "dql_nodes": len(dql_cache),
    }
