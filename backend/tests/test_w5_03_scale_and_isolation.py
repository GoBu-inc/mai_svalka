"""Тесты Пакета W5-03 (B-6.1, B-6.2, B-6.3, P2-09): изоляция ML, Redis split,
PgBouncer, потоковая загрузка (SpooledTemporaryFile) и 7 band-индексов dHash.

Совместим и с лёгким CI (без БД/Redis/torch), и с живым dev-стендом.
Запуск: `docker compose exec -T backend python -m tests.test_w5_03_scale_and_isolation`
"""
from __future__ import annotations

import asyncio
import io
import os
import random
import sys
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import UploadFile
from sqlalchemy import text

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import db as db_mod, ml_embed, ml_rerank, redis_client  # noqa: E402
from app.config import settings  # noqa: E402
from app.services import ml_client, ugc_dedup, upload_stream  # noqa: E402


def _read_vmrss_mb() -> float | None:
    status_path = Path("/proc/self/status")
    if not status_path.is_file():
        return None
    for line in status_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) / 1024.0
    return None


def test_ml_client_retries_and_remote_mode_no_torch() -> None:
    orig_url = settings.ml_service_url
    orig_retries = settings.ml_service_retries
    calls = {"embed": 0, "rerank": 0}

    class _FakeSyncClient:
        def post(self, url: str, json=None, **kwargs):  # noqa: ANN001
            if url.endswith("/embed"):
                calls["embed"] += 1
                if calls["embed"] == 1:
                    return httpx.Response(502, text="bad gateway")
                texts = json["texts"]
                return httpx.Response(
                    200,
                    json={"embeddings": [[0.1] * 1024 for _ in texts], "dim": 1024, "model": "mock"},
                )
            calls["rerank"] += 1
            if json.get("pairs") == [["busy", "doc"]]:
                return httpx.Response(503, text="busy")
            pairs = json["pairs"]
            return httpx.Response(
                200,
                json={"scores": [0.75 for _ in pairs], "model": "mock"},
            )

    @contextmanager
    def _mock_sync(_name, **_kw):
        yield _FakeSyncClient(), True

    try:
        settings.ml_service_url = "http://ml-service.mock:8090"
        settings.ml_service_retries = 2
        with (
            patch.object(ml_client, "use_sync_http_client", _mock_sync),
            patch.object(ml_client.time, "sleep", lambda _s: None),
        ):
            vecs = ml_embed.get_embeddings(["hello", "world"], batch_size=2)
            assert len(vecs) == 2 and len(vecs[0]) == 1024
            assert calls["embed"] == 2, f"ожидался 1 retry на 502, calls={calls}"

            scores = ml_rerank.predict_rerank([["q", "doc"]])
            assert scores == [0.75] and calls["rerank"] == 1

            # F.1 INF-005: HTTP 503 (busy) не ретраится, сразу поднимает MLServiceError.
            raised_503 = False
            try:
                ml_rerank.predict_rerank([["busy", "doc"]])
            except ml_client.MLServiceError:
                raised_503 = True
            assert raised_503 and calls["rerank"] == 2, calls

            proxy_e = ml_embed.get_embed_model()
            proxy_r = ml_rerank.get_reranker_model()
            assert type(proxy_e).__name__ == "_RemoteEmbedProxy"
            assert type(proxy_r).__name__ == "_RemoteRerankerProxy"

        assert "torch" not in sys.modules, "ML_SERVICE_URL режим не должен импортировать torch"
        assert "sentence_transformers" not in sys.modules, "ML_SERVICE_URL не должен импортировать sentence_transformers"
        assert "onnxruntime" not in sys.modules, "ML_SERVICE_URL не должен импортировать onnxruntime"

        # Пустой ML_SERVICE_URL → локальный fallback (режим выключен).
        settings.ml_service_url = ""
        assert ml_client.is_ml_service_enabled() is False
    finally:
        settings.ml_service_url = orig_url
        settings.ml_service_retries = orig_retries


def test_redis_split_config_and_fallback() -> None:
    orig_cache = settings.redis_cache_url
    try:
        settings.redis_cache_url = ""
        assert redis_client.resolve_cache_url() == settings.redis_url

        settings.redis_cache_url = "redis://redis-cache:6379/0"
        assert redis_client.resolve_cache_url() == "redis://redis-cache:6379/0"
    finally:
        settings.redis_cache_url = orig_cache

    # Проверка живого разделения Redis (если запущены оба инстанса).
    if "redis-cache" not in str(settings.redis_cache_url or ""):
        print("  SKIP live_redis_split: REDIS_CACHE_URL не указывает на отдельный redis-cache")
        return

    r_main = redis_client.get_sync_redis()
    r_cache = redis_client.get_sync_cache_redis()
    main_policy = r_main.config_get("maxmemory-policy").get("maxmemory-policy")
    cache_policy = r_cache.config_get("maxmemory-policy").get("maxmemory-policy")
    assert main_policy == "noeviction", f"redis maxmemory-policy={main_policy}"
    assert cache_policy == "allkeys-lru", f"redis-cache maxmemory-policy={cache_policy}"

    probe_key = f"w503_probe:{uuid.uuid4().hex[:8]}"
    try:
        r_cache.set(probe_key, "1", ex=30)
        assert r_cache.get(probe_key) == "1"
        assert r_main.get(probe_key) is None, "кэш-ключ не должен попадать в основной redis"
    finally:
        r_cache.delete(probe_key)


class _ChunkedAsyncFile:
    """Генерирует синтетический файл 60 МБ чанками без выделения 60 МБ буфера в RAM."""

    def __init__(self, filename: str, total_bytes: int, content_type: str = "application/octet-stream") -> None:
        self.filename = filename
        self.content_type = content_type
        self._remaining = total_bytes
        self._chunk = b"A" * (1024 * 1024)

    async def read(self, size: int = 1024 * 1024) -> bytes:
        if self._remaining <= 0:
            return b""
        take = min(size, self._remaining, len(self._chunk))
        self._remaining -= take
        return self._chunk if take == len(self._chunk) else self._chunk[:take]


def test_streaming_upload_rss_bounded() -> None:
    target_bytes = 60 * 1024 * 1024
    fake_upload = _ChunkedAsyncFile("big_test.bin", target_bytes)

    rss_before = _read_vmrss_mb()

    async def _run() -> int:
        spooled = await upload_stream.spool_upload_file(
            fake_upload,  # type: ignore[arg-type]
            limit_bytes=100 * 1024 * 1024,
        )
        try:
            assert spooled.size == target_bytes
            assert len(spooled.sha256) == 64 and len(spooled.md5) == 32
            assert spooled.head_bytes[:4] == b"AAAA"
            # Имитируем потоковое чтение MinIO put_object чанками по 1 МБ.
            total_read = 0
            fobj = spooled.as_fileobj()
            while True:
                blk = fobj.read(1024 * 1024)
                if not blk:
                    break
                total_read += len(blk)
            assert total_read == target_bytes
            return spooled.size
        finally:
            spooled.close()

    size = asyncio.run(_run())
    rss_after = _read_vmrss_mb()
    assert size == target_bytes
    if rss_before is not None and rss_after is not None:
        delta = rss_after - rss_before
        print(f"  INFO streaming 60 MiB RSS: {rss_before:.1f} -> {rss_after:.1f} MiB (delta={delta:+.1f} MiB)")
        assert delta < 20.0, f"слишком большой прирост RSS при потоковой загрузке: {delta:.1f} MiB"

    # Проверка реального лимита 413.
    too_big = _ChunkedAsyncFile("too_big.bin", 3 * 1024 * 1024)
    got_413 = False
    try:
        asyncio.run(upload_stream.spool_upload_file(too_big, limit_bytes=2 * 1024 * 1024))  # type: ignore[arg-type]
    except Exception as exc:  # noqa: BLE001
        got_413 = getattr(exc, "status_code", None) == 413
    assert got_413, "превышение лимита обязано возвращать 413"


def test_dhash_7band_pigeonhole_recall() -> None:
    rng = random.Random(20261225)
    for dist in range(0, 7):
        for _ in range(40):
            a = rng.getrandbits(64)
            flip_bits = rng.sample(range(64), dist)
            b = a
            for bit in flip_bits:
                b ^= 1 << bit
            assert ugc_dedup.hamming_distance(a, b) == dist
            ba = ugc_dedup.dhash_bands(a)
            bb = ugc_dedup.dhash_bands(b)
            assert len(ba) == 7 and len(bb) == 7
            assert all(0 <= x <= 1023 for x in ba)
            assert any(x == y for x, y in zip(ba, bb)), (
                f"Нарушен принцип Дирихле для Hamming={dist}: a={a:#x} b={b:#x}"
            )


def _pg_available() -> bool:
    try:
        from sqlalchemy import create_engine

        url = (settings.database_direct_url or settings.database_url).replace(
            "postgresql+asyncpg://", "postgresql+psycopg2://"
        )
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        finally:
            eng.dispose()
    except Exception:  # noqa: BLE001
        return False


def test_live_pgbouncer_ml_and_dhash_explain() -> None:
    if not _pg_available():
        print("  SKIP live_pgbouncer_ml_and_dhash_explain: PostgreSQL недоступен")
        return

    # 1. PgBouncer: connect_args + серия повторных запросов без DuplicatePreparedStatementError.
    args = db_mod.build_async_connect_args(use_pgbouncer=True, statement_timeout_ms=15000)
    assert args == {"statement_cache_size": 0, "prepared_statement_cache_size": 0}

    async def _live_checks() -> None:
        try:
            # 1a. Запрос через боевой engine (pgbouncer:6432).
            for i in range(5):
                async with db_mod.SessionLocal() as s:
                    val = (await s.execute(text("SELECT CAST(:i AS int)"), {"i": i})).scalar_one()
                    assert val == i

            # 1b. Проверка b0..b6 NOT NULL и EXPLAIN с индексным сканом.
            async with db_mod.SessionLocal() as s:
                total_ph, null_b0 = (
                    await s.execute(
                        text(
                            "SELECT count(*), count(*) FILTER (WHERE b0 IS NULL) "
                            "FROM material_phashes"
                        )
                    )
                ).one()
                assert int(total_ph) > 0 and int(null_b0) == 0, f"total={total_ph}, null_b0={null_b0}"

                sample_hex = (
                    await s.execute(text("SELECT phash FROM material_phashes ORDER BY material_id DESC LIMIT 1"))
                ).scalar_one()
                sample_int = int(str(sample_hex), 16)
                b0, b1, b2, b3, b4, b5, b6 = ugc_dedup.dhash_bands(sample_int)

                await s.execute(text("SET LOCAL enable_seqscan = off"))
                plan_lines = (
                    await s.execute(
                        text(
                            "EXPLAIN (ANALYZE, BUFFERS) "
                            "SELECT mp.material_id, mp.phash "
                            "FROM material_phashes mp "
                            "JOIN materials m ON m.id = mp.material_id "
                            "WHERE m.moderation_status = 'approved' "
                            "  AND (mp.b0 = :b0 OR mp.b1 = :b1 OR mp.b2 = :b2 OR mp.b3 = :b3 "
                            "       OR mp.b4 = :b4 OR mp.b5 = :b5 OR mp.b6 = :b6) "
                            "ORDER BY mp.material_id DESC"
                        ),
                        {"b0": b0, "b1": b1, "b2": b2, "b3": b3, "b4": b4, "b5": b5, "b6": b6},
                    )
                ).scalars().all()
                plan_text = "\n".join(plan_lines)
                assert "ix_material_phashes_b" in plan_text, f"Нет индексного скана b0..b6:\n{plan_text}"
                print(f"  INFO material_phashes={total_ph}, EXPLAIN uses b0..b6 index OK")

                # Проверка реального find_phash_duplicate().
                found = await ugc_dedup.find_phash_duplicate(s, sample_int, max_distance=6)
                assert found is not None

            # 1c. Живой ml-service (/health, /embed, /rerank).
            if ml_client.is_ml_service_enabled():
                ok, info = await ml_client.check_ml_health_async(timeout=5.0)
                assert ok, f"ml-service /health failed: {info}"
                vecs = ml_embed.get_embeddings(["Тест эмбеддинга МАИ"], batch_size=1)
                assert len(vecs) == 1 and len(vecs[0]) == 1024
                scores = await ml_rerank.predict_rerank_async([["физика", "Механика и законы Ньютона"]])
                assert len(scores) == 1 and isinstance(scores[0], float)
                ok2, info2 = await ml_client.check_ml_health_async(timeout=5.0)
                assert ok2 and info2.get("embed_loaded") and info2.get("rerank_loaded")
                assert info2.get("embed_backend") in {"onnx_int8", "onnx_fp32", "torch"}, info2
                assert info2.get("rerank_backend") in {"onnx_int8", "onnx_fp32", "torch"}, info2
                print(f"  INFO ml-service live OK: {info2}")
        finally:
            await db_mod.engine.dispose()

    asyncio.run(_live_checks())


CHECKS = [
    ("ml_client_retries_and_remote_mode_no_torch", test_ml_client_retries_and_remote_mode_no_torch),
    ("redis_split_config_and_fallback", test_redis_split_config_and_fallback),
    ("streaming_upload_rss_bounded", test_streaming_upload_rss_bounded),
    ("dhash_7band_pigeonhole_recall", test_dhash_7band_pigeonhole_recall),
    ("live_pgbouncer_ml_and_dhash_explain", test_live_pgbouncer_ml_and_dhash_explain),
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
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
