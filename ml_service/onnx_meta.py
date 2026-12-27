"""Метаданные, локи, кэш-резолв и staging-хелперы ONNX-экспорта (Трек A.1b + C)."""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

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
    pad_token = (
        str(raw_pad.get("content") or "[PAD]")
        if isinstance(raw_pad, dict)
        else str(raw_pad or "[PAD]")
    )
    snapshot_hash = snapshot_dir.name if snapshot_dir.parent.name == "snapshots" else ""

    if task == "embed":
        p_cfg = _read_json_optional(snapshot_dir / "1_Pooling" / "config.json") or {}
        pooling_mode = (
            "mean"
            if (not p_cfg.get("pooling_mode_cls_token") and p_cfg.get("pooling_mode_mean_tokens"))
            else "cls"
        )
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


__all__ = [
    "DEEP_EMBED_FFN_DOWN_MIN_LAYERS",
    "DEFAULT_OPSET",
    "DEFAULT_QUANT_OPS",
    "EXPORTER_VERSION",
    "OnnxModelMeta",
    "_artifact_files_exist",
    "_artifact_lock",
    "_atomic_write_json",
    "_load_valid_meta",
    "_publish_staged_onnx",
    "_read_json_optional",
    "inspect_model_meta",
    "model_slug",
    "resolve_hf_snapshot_dir",
    "resolve_onnx_cache_dir",
]
