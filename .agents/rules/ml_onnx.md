---
trigger: model_decision
description: Инварианты экспорта, потоковой INT8-квантизации ONNX Runtime, паритета качества и read-only prod-запуска ml-service (Трек A.1b). Применять при правках ml_service/, Dockerfile/compose секции ml-service и ML-тестов.
---

# Инварианты ONNX Runtime в `ml-service` (Трек A.1b)

## 1. Экспорт и INT8-квантизация крупных моделей (`> 1 ГБ`, `USER-bge-m3`) в лимите `2.5 GiB`
- Экспорт FP32 (`torch.onnx.export(..., dynamo=True, external_data=True)`) и квантизацию INT8 выполнять строго в **раздельных subprocess-шагах** (`--step fp32`, `--step int8`) под межпроцессным `fcntl.flock` и с атомарной публикацией из staging-каталога, чтобы PyTorch и ORT не делили RSS одного процесса.
- Не вызывать монолитный `onnx.load(..., load_external_data=True)` и стандартный `onnxruntime.quantization.quantize_dynamic()` на моделях `> 1 ГБ` при загруженном реранкере (пик `~2.5 GiB` → OOM `SIGKILL rc=-9`). Для `MatMul`-квантизации использовать потоковый external-data квантизатор `ml_service/onnx_quantizer.py` (`load_external_data=False`, копирование неквантуемых весов чанками `4 MiB`, пик `~135 MiB`).
- В `meta.json` записывать только **нативный** `max_seq_length` модели (`sentence_bert_config.json` / `max_position_embeddings`), а не runtime-параметр `ML_RERANK_MAX_LENGTH`, чтобы изменение лимита не отравляло кэш.

## 2. Паритет INT8 и переносимость CPU
- Квантовать `MatMul` в `QInt8` с `per_channel=True` (`MatMulConstBOnly=True`).
- Для глубоких эмбеддеров (`>= 18` слоёв, `deepvk/USER-bge-m3`) обязательно исключать post-GELU FFN down-projection `MatMul` (`in_dim >= 2 * out_dim`), иначе cosine к PyTorch FP32 проседает ниже `0.985`.
- Не зашивать `reduce_range=False`: использовать `ML_ONNX_REDUCE_RANGE=auto` (детект `avx_vnni`/`avx512_vnni` из `/proc/cpuinfo`, на AVX2 без VNNI — `reduce_range=True` против 16-бит насыщения `vpaddsw`) и хранить `reduce_range` в `meta.json` для инвалидации INT8-кэша.
- Сохранять 1:1 постобработку с HF: `USER-bge-m3` — `CLS` pooling (`1_Pooling/config.json`) + L2-нормализация (`2_Normalize`); `CrossEncoder` (`num_labels=1`) — `Sigmoid` на логитах (не сбивать порог `AI_RERANK_MIN_SCORE=0.30`).
- На динамических NLP-длинах в `SessionOptions` отключать `enable_mem_pattern = False` и включать `memory.enable_memory_arena_shrinkage=cpu:0` на последнем батче запроса, чтобы арена ORT не раздувала RSS.

## 3. Prod `read_only` контейнер `ml-service` и 0 `torch` при cache-hit
- В `prod`-образе `ml_service/Dockerfile` обязательно задавать `XDG_CACHE_HOME=/tmp` (убирает ошибку записи ORT telemetry в read-only `$HOME/.cache`), а временный каталог `TMPDIR` subprocess-экспорта держать внутри persistent volume, а не в `tmpfs /tmp:256m`.
- ONNX-кэш хранить строго внутри persistent volume через `ML_ONNX_CACHE_DIR` (`/root/.cache/huggingface/onnx_cache` в dev, `/home/app/.cache/huggingface/onnx_cache` в prod).
- В рантайме при cache-hit использовать Rust `tokenizers.Tokenizer` (`tokenizer.json`) — **0 импортов `torch` и `transformers`** в рабочем процессе `ml-service`.
