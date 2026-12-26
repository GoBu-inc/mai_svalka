"""Тесты Фазы F.1 для `ml_service` (INF-005, INF-006): лимиты схем, runtime max_length и единый _export_lock.

Совместимо с pipe-запуском (`Get-Content ml_service/tests/test_f1_ml_limits.py -Raw | docker compose exec -T ml-service python -`)
и с `pytest` в CI (без сторонних зависимостей тест-раннера).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from pydantic import ValidationError

if Path("/app/ml_service").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")
elif "__file__" in globals() and Path(__file__).name != "<stdin>":
    _repo = Path(__file__).resolve().parents[2]
    if (_repo / "ml_service").is_dir() and str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))

from ml_service import backends, models, schemas  # noqa: E402


def test_embed_request_limits() -> None:
    ok_req = schemas.EmbedRequest(texts=["математический анализ", "физика"], batch_size=2)
    assert len(ok_req.texts) == 2

    # Пустой текст или превышение MAX_EMBED_ITEM_CHARS (8192) -> ValidationError (422 в FastAPI).
    for bad_texts in ([], [""], ["a" * (schemas.MAX_EMBED_ITEM_CHARS + 1)], ["x"] * (schemas.MAX_EMBED_TEXTS + 1)):
        raised = False
        try:
            schemas.EmbedRequest(texts=bad_texts)
        except ValidationError:
            raised = True
        assert raised, f"EmbedRequest должен отклонять {len(bad_texts)} элементов"

    # Суммарная длина > MAX_EMBED_TOTAL_CHARS (131_072) -> ValidationError.
    over_total = ["x" * 8000 for _ in range(17)]  # 136_000 > 131_072
    raised_total = False
    try:
        schemas.EmbedRequest(texts=over_total)
    except ValidationError:
        raised_total = True
    assert raised_total, "EmbedRequest должен отклонять превышение MAX_EMBED_TOTAL_CHARS"


def test_rerank_request_limits() -> None:
    ok_req = schemas.RerankRequest(pairs=[["запрос", "документ"]])
    assert len(ok_req.pairs) == 1

    # Неверная арность пары, длина строки > 8192, количество пар > 100 -> ValidationError.
    for bad_pairs in (
        [],
        [["only_one"]],
        [["a", "b", "c"]],
        [["q", "d" * (schemas.MAX_RERANK_ITEM_CHARS + 1)]],
        [["q", "d"]] * (schemas.MAX_RERANK_PAIRS + 1),
    ):
        raised = False
        try:
            schemas.RerankRequest(pairs=bad_pairs)
        except ValidationError:
            raised = True
        assert raised, f"RerankRequest должен отклонять {len(bad_pairs)} пар"

    # Суммарная длина > MAX_RERANK_TOTAL_CHARS (200_000) -> ValidationError.
    over_total = [["q" * 5000, "d" * 5000] for _ in range(21)]  # 210_000 > 200_000
    raised_total = False
    try:
        schemas.RerankRequest(pairs=over_total)
    except ValidationError:
        raised_total = True
    assert raised_total, "RerankRequest должен отклонять превышение MAX_RERANK_TOTAL_CHARS"


def test_runtime_embed_max_length_truncation() -> None:
    orig = os.environ.get("ML_EMBED_MAX_LENGTH")
    try:
        os.environ["ML_EMBED_MAX_LENGTH"] = "512"
        assert backends._resolve_embed_max_length(8192) == 512
        assert backends._resolve_embed_max_length(256) == 256
        os.environ["ML_EMBED_MAX_LENGTH"] = "bad-value"
        assert backends._resolve_embed_max_length(8192) == 512
    finally:
        if orig is None:
            os.environ.pop("ML_EMBED_MAX_LENGTH", None)
        else:
            os.environ["ML_EMBED_MAX_LENGTH"] = orig


def test_single_export_lock_and_http_422_contracts() -> None:
    assert hasattr(models, "_export_lock")
    assert not hasattr(models, "_embed_lock") and not hasattr(models, "_rerank_lock")

    # Проверяем FastAPI TestClient/ASGITransport на 422 при наличии fastapi + app.
    try:
        from fastapi.testclient import TestClient  # noqa: PLC0415
        from ml_service import app as ml_app  # noqa: PLC0415
    except Exception:
        return

    with TestClient(ml_app.app) as client:
        r_item = client.post("/embed", json={"texts": ["x" * (schemas.MAX_EMBED_ITEM_CHARS + 1)]})
        assert r_item.status_code == 422, r_item.status_code
        r_batch = client.post("/embed", json={"texts": ["x"] * (schemas.MAX_EMBED_TEXTS + 1)})
        assert r_batch.status_code == 422, r_batch.status_code
        r_total = client.post("/embed", json={"texts": ["x" * 8000 for _ in range(17)]})
        assert r_total.status_code == 422, r_total.status_code
        r_rerank = client.post("/rerank", json={"pairs": [["q", "d"]] * (schemas.MAX_RERANK_PAIRS + 1)})
        assert r_rerank.status_code == 422, r_rerank.status_code


CHECKS = [
    ("embed_request_limits", test_embed_request_limits),
    ("rerank_request_limits", test_rerank_request_limits),
    ("runtime_embed_max_length_truncation", test_runtime_embed_max_length_truncation),
    ("single_export_lock_and_http_422_contracts", test_single_export_lock_and_http_422_contracts),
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
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
