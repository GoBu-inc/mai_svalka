"""Тесты Трека A.1b: ONNX Runtime в `ml-service`, паритет vs PyTorch и `AI_RERANK_CANDIDATES`.

Работает в трёх средах:
1. Лёгкий CI (`SKIP_LIVE_ML=1`, без БД/сети/torch/onnxruntime): проверяет валидацию
   `AI_RERANK_CANDIDATES` (`10..60`), генерацию SQL `chunk_filters`, AST-запрет `onnxruntime`
   в `backend/app/` и `scraper/scraper/`, отсутствие `torch`/`onnxruntime` в `sys.modules`.
2. Контейнер `backend` (живой `ml-service` по HTTP): дополнительно проверяет `GET /health`
   (`embed_backend`, `rerank_backend`), L2-норму `/embed`, диапазон `[0, 1]` и gate `0.30`
   у `/rerank`.
3. Контейнер `ml-service` (где установлен `onnxruntime` и кэш HF): дополнительно проверяет
   математический паритет ONNX FP32 (`cos >= 0.995`) и ONNX INT8 (`cos >= 0.985`) против
   PyTorch FP32 на 20 русских запросах МАИ, паритет `CrossEncoder` и краевые случаи
   (`backends.py` length-bucketing, пустые списки, валидация env).

Запуск:
  docker compose exec -T backend python -m tests.test_ml_onnx_parity
  docker compose exec -T ml-service python - < backend/tests/test_ml_onnx_parity.py
"""
from __future__ import annotations

import ast
import asyncio
import json
import math
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pydantic import ValidationError  # noqa: E402

try:
    from app.config import Settings  # noqa: E402
    from app.services import chunk_filters, ml_client  # noqa: E402
    HAS_BACKEND_APP = True
except ImportError:
    Settings = None  # type: ignore[assignment]
    chunk_filters = None  # type: ignore[assignment]
    ml_client = None  # type: ignore[assignment]
    HAS_BACKEND_APP = False

VALID_ML_BACKENDS = frozenset({"onnx_int8", "onnx_fp32", "torch"})

MAI_PARITY_QUERIES: tuple[str, ...] = (
    "Определение предела функции по Коши в математическом анализе",
    "Ряд Тейлора и формула остаточного члена в форме Лагранжа",
    "Второй закон Ньютона и теорема об изменении импульса системы",
    "Уравнения Максвелла в дифференциальной и интегральной форме",
    "Третья нормальная форма и декомпозиция отношений в базах данных",
    "Алгоритм Дейкстры для поиска кратчайшего пути в графе",
    "Собственные значения и собственные векторы линейного оператора",
    "матан лабы и типовые расчеты 1 курс МАИ",
    "сопромат эпюры изгибающих моментов балки",
    "термех кинематика твердого тела угловая скорость",
    "теория вероятностей формула Байеса и полная вероятность",
    "дифференциальные уравнения второго порядка с постоянными коэффициентами",
    "институт 8 прикладная математика и информатика МАИ",
    "аэродинамика крыла подъемная сила формула Жуковского",
    "операционные системы планирование процессов и взаимные блокировки",
    "объектно-ориентированное программирование C++ виртуальные функции",
    "численные методы метод Симпсона и метод Рунге-Кутты",
    "электротехника законы Кирхгофа для разветвленной цепи",
    "Кто такой светлый джедай в МАИ отзывы о преподавателе",
    "Рецепт борща со сметаной и чесночными пампушками",
)

MAI_PARITY_PAIRS: tuple[tuple[str, str], ...] = (
    (
        "Определение предела функции по Коши",
        "Документ: Лекции по матанализу (стр. 3)\nЧисло A называется пределом функции f(x) при x->a, если для любого eps>0 существует delta>0.",
    ),
    (
        "Определение предела функции по Коши",
        "Документ: Расчет балки (стр. 2)\nИзгибающий момент в сечении определяется суммой моментов внешних сил.",
    ),
    (
        "Законы Кирхгофа",
        "Документ: ТОЭ Лекция 1\nПервый закон Кирхгофа: алгебраическая сумма токов в узле электрической цепи равна нулю.",
    ),
    (
        "Законы Кирхгофа",
        "Документ: Механика жидкости\nУравнение Бернулли связывает давление и скорость потока.",
    ),
    (
        "Рецепт борща",
        "Документ: Конспект по физике МАИ\nМеханика твердого тела, момент инерции и теорема Штейнера.",
    ),
    (
        "Формула Жуковского подъемная сила",
        "Документ: Аэродинамика крыла\nПодъемная сила крыла бесконечного размаха равна произведению плотности среды, скорости потока и циркуляции скорости.",
    ),
    (
        "Алгоритм Дейкстры граф",
        "Документ: Дискретная математика\nАлгоритм Дейкстры находит кратчайшие пути от одной вершины графа до всех остальных при неотрицательных весах ребер.",
    ),
    (
        "Алгоритм Дейкстры граф",
        "Документ: Линейная алгебра\nМатрица называется ортогональной, если произведение на транспонированную равно единичной.",
    ),
    (
        "Ряд Тейлора формула Лагранжа",
        "Документ: Матан 1 семестр\nФормула Тейлора с остаточным членом в форме Лагранжа и Пеано.",
    ),
    (
        "Ряд Тейлора формула Лагранжа",
        "Документ: Матан 1 семестр\nОпределенный интеграл Римана и формула Ньютона-Лейбница.",
    ),
    (
        "Третья нормальная форма БД",
        "Документ: Базы данных 8 институт\nОтношение находится в 3НФ, если оно во 2НФ и нет транзитивных зависимостей неключевых атрибутов от ключа.",
    ),
    (
        "Третья нормальная форма БД",
        "Документ: Операционные системы\nВзаимная блокировка (deadlock) возникает при циклическом ожидании ресурсов.",
    ),
)


def _base_settings_kwargs() -> dict[str, object]:
    return {
        "_env_file": None,
        "database_url": "postgresql+asyncpg://u:p@localhost:5432/db",
        "redis_url": "redis://localhost:6379/0",
        "minio_endpoint": "localhost:9000",
        "minio_access_key": "ak",
        "minio_secret_key": "sk",
    }


def test_ai_rerank_candidates_config_and_sql() -> None:
    if not HAS_BACKEND_APP:
        print("  SKIP ai_rerank_candidates_config_and_sql: пакет app отсутствует в ml-service")
        return

    cfg_default = Settings(**_base_settings_kwargs())
    assert 10 <= cfg_default.ai_rerank_candidates <= 60
    assert cfg_default.ai_rerank_candidates == 24

    for boundary in (10, 20, 24, 40, 60):
        cfg = Settings(**_base_settings_kwargs(), ai_rerank_candidates=boundary)
        assert cfg.ai_rerank_candidates == boundary

    for bad in (0, 9, 61, 100, -5):
        failed = False
        try:
            Settings(**_base_settings_kwargs(), ai_rerank_candidates=bad)
        except ValidationError:
            failed = True
        assert failed, f"ai_rerank_candidates={bad} должен отклоняться валидацией 10..60"

    # SQL chunk_filters: границы 10..60, сохранение RRF pool >= 40 и чистота params.
    sql_24, params_empty = chunk_filters.build_chunk_search_sql(
        chunk_filters.SearchFilters(),
        candidate_limit=24,
    )
    assert params_empty == {}
    assert sql_24.count("LIMIT 40") == 2, "RRF vector/text pool должен оставаться >= 40"
    assert sql_24.count("LIMIT 24") == 2, "Финальные candidates/SELECT должны брать LIMIT 24"

    sql_60, params_scoped = chunk_filters.build_chunk_search_sql(
        chunk_filters.SearchFilters(institute_id=8),
        candidate_limit=60,
    )
    assert set(params_scoped.keys()) == {"institute_id", "subject_id", "teacher_id", "material_type"}
    assert sql_60.count("LIMIT 60") == 4

    for bad in (0, 9, 61):
        raised = False
        try:
            chunk_filters.build_chunk_search_sql(chunk_filters.SearchFilters(), candidate_limit=bad)
        except ValueError:
            raised = True
        assert raised, f"candidate_limit={bad} должен вызывать ValueError"
        raised_norm = False
        try:
            chunk_filters.normalize_candidate_limit(bad)
        except ValueError:
            raised_norm = True
        assert raised_norm, f"normalize_candidate_limit({bad}) должен вызывать ValueError"


def test_no_torch_or_onnxruntime_in_backend_and_scraper() -> None:
    if not HAS_BACKEND_APP:
        print("  SKIP no_torch_or_onnxruntime_in_backend_and_scraper: пакет app отсутствует в ml-service")
        return

    assert "torch" not in sys.modules, "backend/worker не должны импортировать torch"
    assert "onnxruntime" not in sys.modules, "backend/worker не должны импортировать onnxruntime"

    def _scan_dir(root: Path) -> list[str]:
        bad: list[str] = []
        for py_file in sorted(root.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top == "onnxruntime":
                            bad.append(f"{py_file.as_posix()}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    top = (node.module or "").split(".")[0]
                    if top == "onnxruntime":
                        bad.append(f"{py_file.as_posix()}:{node.lineno}: from {node.module}")
        return bad

    app_violations = _scan_dir(BACKEND_DIR / "app")
    assert not app_violations, "Найдены импорты onnxruntime в backend/app:\n" + "\n".join(app_violations)

    scraper_dir = REPO_ROOT / "scraper" / "scraper"
    if scraper_dir.is_dir():
        scraper_violations = _scan_dir(scraper_dir)
        assert not scraper_violations, (
            "Найдены импорты onnxruntime в scraper:\n" + "\n".join(scraper_violations)
        )


def test_live_ml_service_health_and_contracts() -> None:
    if os.getenv("SKIP_LIVE_ML") == "1":
        print("  SKIP live_ml_service: SKIP_LIVE_ML=1")
        return
    if not HAS_BACKEND_APP or not ml_client.is_ml_service_enabled():
        print("  SKIP live_ml_service: пакет app или ML_SERVICE_URL не задан")
        return

    ok, payload = asyncio.run(ml_client.check_ml_health_async(timeout=5.0))
    assert ok and isinstance(payload, dict), f"ml-service /health failed: {payload}"
    assert payload.get("embed_backend") in VALID_ML_BACKENDS, payload
    assert payload.get("rerank_backend") in VALID_ML_BACKENDS, payload
    assert payload.get("embed_model") == "deepvk/USER-bge-m3", payload
    assert payload.get("rerank_model") == "DiTy/cross-encoder-russian-msmarco", payload

    # Проверка L2-нормы эмбеддингов и порядка при разной длине текстов.
    vecs = ml_client.embed_texts_sync(
        ["короткий", "значительно более длинный учебный запрос про уравнения Максвелла и физику МАИ"],
        batch_size=1,
        normalize_embeddings=True,
    )
    assert len(vecs) == 2 and all(len(v) == 1024 for v in vecs)
    for vec in vecs:
        norm = math.sqrt(sum(x * x for x in vec))
        assert abs(norm - 1.0) < 1e-4, f"эмбеддинг не L2-нормализован: norm={norm}"

    # Проверка реранкера: диапазон [0, 1], сохранение порядка, релевантный > 0.30, OOD < 0.30.
    scores = ml_client.rerank_pairs_sync(
        [
            ["Рецепт борща", "Документ: Механика твердого тела и теорема Штейнера."],
            [
                "Законы Кирхгофа",
                "Документ: ТОЭ Лекция 1\nПервый закон Кирхгофа: алгебраическая сумма токов в узле электрической цепи равна нулю.",
            ],
        ]
    )
    assert len(scores) == 2
    assert all(0.0 <= sc <= 1.0 for sc in scores), scores
    assert scores[0] < 0.30, f"OOD-пара пробила порог 0.30: {scores}"
    assert scores[1] >= 0.30, f"Релевантная пара не прошла порог 0.30: {scores}"
    print(
        f"  INFO ml-service live health={payload['embed_backend']}/{payload['rerank_backend']} "
        f"scores={[round(s, 4) for s in scores]}"
    )


def test_onnx_vs_pytorch_parity_in_ml_env() -> None:
    """Глубокий тест паритета ONNX FP32/INT8 vs PyTorch (запускается, если доступен пакет ml_service + onnxruntime)."""
    if os.getenv("SKIP_LIVE_ML") == "1":
        print("  SKIP onnx_vs_pytorch_parity: SKIP_LIVE_ML=1")
        return
    ml_root = Path("/app/ml_service")
    if not ml_root.is_dir():
        ml_root = REPO_ROOT / "ml_service"
    if not ml_root.is_dir():
        print("  SKIP onnx_vs_pytorch_parity: пакет ml_service не найден (норма для контейнера backend)")
        return

    try:
        import onnxruntime  # noqa: F401, PLC0415
    except ImportError:
        print("  SKIP onnx_vs_pytorch_parity: onnxruntime отсутствует в текущем окружении")
        return

    if str(ml_root.parent) not in sys.path:
        sys.path.insert(0, str(ml_root.parent))

    from ml_service import backends as ml_backends  # noqa: PLC0415
    from ml_service import onnx_exporter, onnx_quantizer  # noqa: PLC0415

    # Краевые случаи конфига бэкендов и reduce_range.
    assert ml_backends.parse_backend_name("ONNX_INT8") == "onnx_int8"
    assert ml_backends.parse_backend_name("") == "onnx_int8"
    bad_raised = False
    try:
        ml_backends.parse_backend_name("tensorrt_invalid")
    except ValueError:
        bad_raised = True
    assert bad_raised
    assert ml_backends.resolve_intra_threads("3") == 3
    assert 1 <= ml_backends.resolve_intra_threads("bad") <= 8
    assert onnx_quantizer.resolve_reduce_range("true") is True
    assert onnx_quantizer.resolve_reduce_range("false") is False
    assert isinstance(onnx_quantizer.resolve_reduce_range("auto"), bool)

    # Регрессия: runtime max_length=256 не должен занижать нативный max_seq_length модели в meta.json.
    rerank_snap = onnx_exporter.resolve_hf_snapshot_dir("DiTy/cross-encoder-russian-msmarco")
    rerank_meta = onnx_exporter.inspect_model_meta(
        "rerank",
        "DiTy/cross-encoder-russian-msmarco",
        rerank_snap,
        max_length=256,
    )
    assert rerank_meta.max_seq_length == 512, (
        f"Нативный max_seq_length CrossEncoder занижен runtime max_length: {rerank_meta.max_seq_length}"
    )

    # Вычисляем эталон PyTorch в дочернем процессе, чтобы не держать одновременно torch + ORT в RAM.
    ref_code = (
        "import json, sys; "
        "from ml_service.backends import TorchEmbedderBackend, TorchRerankerBackend; "
        "payload = json.loads(sys.stdin.read()); "
        "eb = TorchEmbedderBackend('deepvk/USER-bge-m3'); "
        "vecs = eb.encode(payload['queries'], batch_size=16, normalize_embeddings=True); del eb; "
        "rb = TorchRerankerBackend('DiTy/cross-encoder-russian-msmarco', max_length=512); "
        "scores = rb.predict(payload['pairs'], batch_size=16); del rb; "
        "print(json.dumps({'vecs': vecs, 'scores': scores}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", ref_code],
        input=json.dumps({"queries": list(MAI_PARITY_QUERIES), "pairs": [list(p) for p in MAI_PARITY_PAIRS]}),
        capture_output=True,
        text=True,
        check=True,
    )
    ref = json.loads(proc.stdout.splitlines()[-1])

    import numpy as np  # noqa: PLC0415

    ref_vecs = np.asarray(ref["vecs"], dtype=np.float64)
    ref_scores = np.asarray(ref["scores"], dtype=np.float64)

    for quantized, min_cos_req in ((False, 0.995), (True, 0.985)):
        eb = ml_backends.OnnxEmbedderBackend("deepvk/USER-bge-m3", quantized=quantized, intra_threads=4)
        assert eb.encode([]) == []
        vecs = np.asarray(
            eb.encode(list(MAI_PARITY_QUERIES), batch_size=8, normalize_embeddings=True),
            dtype=np.float64,
        )
        cos = np.sum(vecs * ref_vecs, axis=1) / (
            np.linalg.norm(vecs, axis=1) * np.linalg.norm(ref_vecs, axis=1)
        )
        min_cos = float(cos.min())
        mean_cos = float(cos.mean())
        assert min_cos >= min_cos_req, (
            f"USER-bge-m3 quantized={quantized}: min_cos={min_cos:.6f} < {min_cos_req}"
        )
        # Проверка сохранения порядка при length-bucketing vs batch_size=1.
        # Для INT8 dynamic activation scaling зависит от батча, поэтому допуск >= 0.985 и argmax == 0.
        single = np.asarray(eb.encode([MAI_PARITY_QUERIES[0]], batch_size=1)[0], dtype=np.float64)
        dots = vecs @ single
        assert int(np.argmax(dots)) == 0
        assert float(dots[0]) >= (0.985 if quantized else 0.9999)
        del eb
        print(f"  INFO embed quantized={quantized}: min_cos={min_cos:.6f} mean_cos={mean_cos:.6f}")

    for quantized, max_mae_req in ((False, 1e-4), (True, 0.05)):
        rb = ml_backends.OnnxRerankerBackend(
            "DiTy/cross-encoder-russian-msmarco",
            max_length=512,
            quantized=quantized,
            intra_threads=4,
        )
        assert rb.predict([]) == []
        scores = np.asarray(
            rb.predict([list(p) for p in MAI_PARITY_PAIRS], batch_size=8),
            dtype=np.float64,
        )
        mae = float(np.abs(scores - ref_scores).mean())
        ra = np.argsort(np.argsort(scores)).astype(np.float64)
        rb_rank = np.argsort(np.argsort(ref_scores)).astype(np.float64)
        spearman = float(np.corrcoef(ra, rb_rank)[0, 1])
        gate_eq = bool(np.all((scores >= 0.30) == (ref_scores >= 0.30)))
        assert mae <= max_mae_req, f"CrossEncoder quantized={quantized}: mae={mae:.5f} > {max_mae_req}"
        assert spearman >= 0.95, f"CrossEncoder quantized={quantized}: spearman={spearman:.5f} < 0.95"
        assert gate_eq, f"CrossEncoder quantized={quantized}: дрейф gate 0.30: {scores} vs {ref_scores}"
        del rb
        print(
            f"  INFO rerank quantized={quantized}: mae={mae:.5f} "
            f"spearman={spearman:.5f} gate_030=OK"
        )

    assert "torch" not in sys.modules, "ONNX-инференс из кэша не должен импортировать torch"


CHECKS = [
    ("ai_rerank_candidates_config_and_sql", test_ai_rerank_candidates_config_and_sql),
    ("no_torch_or_onnxruntime_in_backend_and_scraper", test_no_torch_or_onnxruntime_in_backend_and_scraper),
    ("live_ml_service_health_and_contracts", test_live_ml_service_health_and_contracts),
    ("onnx_vs_pytorch_parity_in_ml_env", test_onnx_vs_pytorch_parity_in_ml_env),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    if HAS_BACKEND_APP and not Path("/app/ml_service").is_dir():
        assert "onnxruntime" not in sys.modules, "backend-прогон не должен импортировать onnxruntime"
        assert "torch" not in sys.modules, "backend-прогон не должен импортировать torch"
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
