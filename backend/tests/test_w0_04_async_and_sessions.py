"""Пакет W0-04: неблокирующий event loop, короткие AsyncSession и fail-closed цензуры.

Запуск: `docker compose exec -T backend python -m tests.test_w0_04_async_and_sessions`

Критично по памяти (`mem_limit: 1536m` у контейнера `backend`):
перед импортом `app.main` / `app.routers.search` подставляется лёгкий стаб
`sys.modules["app.ai_service"]`, чтобы тестовый процесс не загружал второй
экземпляр PyTorch (`USER-bge-m3` + `CrossEncoder`) рядом с живым `uvicorn`.

Проверяет 5 обязательных критериев DoD:
1. `fail_closed_autopilot_censorship`: исключение в `check_text` → `reject`
   с причиной `censorship_error` и запись `WARNING` в лог.
2. `p0_02_autopilot_nonblocking_and_zero_idle_tx`: `run_auto_decide` выносит
   `evaluate_candidate` в `asyncio.to_thread`, не держит транзакцию БД во время
   `time.sleep(0.6)` и не тормозит `/health/ready` (`max < 50 ms`, `idle_in_tx == 0`).
3. `p0_03_20_concurrent_search_ai_plus_autopilot`: 20 параллельных `GET /search/ai`
   + `run_auto_decide` против реального пула PG (`5+10=15`), `0` токенов DeepSeek;
   `20/20` HTTP 200, `/health/ready` `max < 50 ms`, `idle_in_tx > 1s == 0`.
4. `b_0_2_download_file_early_db_close`: во время активного стриминга
   `GET /materials/download/{key}` (после первого чанка и ДО закрытия стрима)
   `engine.pool.checkedout() == 0` и `idle_in_tx == 0`.
5. `p1_03_live_95mb_upload_nonblocking`: потоковая загрузка 95 MiB `.zip` в живой
   `POST http://127.0.0.1:8000/internal/ingest/material` (`pending`, `KIND_OTHER`);
   соседние `GET /health/ready` имеют `median < 50 ms` и `p95 < 50 ms`.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import statistics
import sys
import threading
import time
import types
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

# ВАЖНО: лёгкий стаб `app.ai_service` ставится ДО любых импортов `app.main`/`search`,
# чтобы не загружать второй экземпляр PyTorch-моделей в RAM контейнера backend.
_STUB_STATE = {
    "keywords_delay": 0.4,
    "embed_delay": 0.05,
    "rerank_delay": 0.05,
    "llm_delay": 0.8,
    "target_in_llm": 20,
    "in_llm": 0,
    "max_in_llm": 0,
    "llm_calls": 0,
    "all_in_llm_event": None,  # asyncio.Event создаётся в активном loop
}


class _StubReranker:
    def predict(self, pairs):
        delay = float(_STUB_STATE["embed_delay"] if not pairs else _STUB_STATE["rerank_delay"])
        if delay > 0:
            time.sleep(delay)
        return [0.85] * len(pairs)


async def _stub_extract_search_keywords(question: str) -> str:
    delay = float(_STUB_STATE["keywords_delay"])
    if delay > 0:
        await asyncio.sleep(delay)
    return question


def _stub_get_embedding(_text: str) -> list[float]:
    delay = float(_STUB_STATE["embed_delay"])
    if delay > 0:
        time.sleep(delay)
    return [0.01] * 1024


async def _stub_ask_llm(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
) -> str:
    _STUB_STATE["llm_calls"] += 1
    _STUB_STATE["in_llm"] += 1
    if _STUB_STATE["in_llm"] > _STUB_STATE["max_in_llm"]:
        _STUB_STATE["max_in_llm"] = _STUB_STATE["in_llm"]
    event = _STUB_STATE["all_in_llm_event"]
    if event is not None and _STUB_STATE["in_llm"] >= _STUB_STATE["target_in_llm"]:
        event.set()
    try:
        delay = float(_STUB_STATE["llm_delay"])
        if delay > 0:
            await asyncio.sleep(delay)
        return f"Тестовый ответ W0-04 для: {question[:40]} (чанки={len(context_chunks)})"
    finally:
        _STUB_STATE["in_llm"] -= 1


_ai_stub = types.ModuleType("app.ai_service")
_ai_stub.extract_search_keywords = _stub_extract_search_keywords  # type: ignore[attr-defined]
_ai_stub.get_embedding = _stub_get_embedding  # type: ignore[attr-defined]
_ai_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
_ai_stub.ask_llm = _stub_ask_llm  # type: ignore[attr-defined]
_ai_stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
_ai_stub.reranker_model = _StubReranker()  # type: ignore[attr-defined]
sys.modules["app.ai_service"] = _ai_stub

import httpx  # noqa: E402
import psycopg2  # noqa: E402
import redis.asyncio as aioredis  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import storage  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import search as search_router  # noqa: E402
from app.services import discovery_autopilot  # noqa: E402
from app.services.rate_limit import HOUR_SECONDS  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
TEMP_ZIP_PATH = Path("/tmp/w0_04_95mb.zip")
IDLE_TX_SQL = (
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() "
    "AND pid <> pg_backend_pid() "
    "AND state = 'idle in transaction'"
)
IDLE_TX_OVER_1S_SQL = (
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() "
    "AND pid <> pg_backend_pid() "
    "AND state = 'idle in transaction' "
    "AND (now() - state_change) > interval '1 second'"
)


def _sync_dsn() -> str:
    return settings.database_url.replace("postgresql+asyncpg://", "postgresql://")


def _pg_scalar_sync(sql: str) -> int:
    conn = psycopg2.connect(_sync_dsn())
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql)
            return int(cur.fetchone()[0])
    finally:
        conn.close()


async def _pg_idle_in_tx(*, over_1s: bool = False) -> int:
    sql = IDLE_TX_OVER_1S_SQL if over_1s else IDLE_TX_SQL
    return await asyncio.to_thread(_pg_scalar_sync, sql)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    idx = (pct / 100.0) * (len(ordered) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_fail_closed_autopilot_censorship() -> None:
    original_check = discovery_autopilot.check_text
    handler = _ListLogHandler()
    discovery_autopilot.logger.addHandler(handler)

    def _boom(_value: str):
        raise RuntimeError("censorship boom")

    try:
        discovery_autopilot.check_text = _boom  # type: ignore[assignment]
        item = SimpleNamespace(
            id=999999,
            source_type="github",
            identifier="student/MAI-M8O-labs",
            title="student/MAI-M8O-labs",
            url="https://github.com/student/MAI-M8O-labs",
            score=80,
            preview_meta={
                "description": "Лабораторные работы МАИ, 8 институт",
                "size_kb": 120,
            },
        )
        signals = discovery_autopilot.candidate_signals(item)
        assert signals["spam"] is True, signals
        assert signals["censorship_error"] is True, signals
        verdict = discovery_autopilot.evaluate_candidate(item, allow_ai=False)
        assert verdict["decision"] == "reject", verdict
        assert verdict["decided_by"] == "auto:filter", verdict
        assert verdict["reason"] == "censorship_error", verdict
        messages = [rec.getMessage() for rec in handler.records]
        assert any("сбой check_text" in msg for msg in messages), messages
    finally:
        discovery_autopilot.check_text = original_check  # type: ignore[assignment]
        discovery_autopilot.logger.removeHandler(handler)


async def _insert_temp_candidates(run_id: str, count: int = 3) -> tuple[list[int], int]:
    prefix = f"w0_04_test/{run_id}"
    ids: list[int] = []
    async with SessionLocal() as db:
        existing_cnt = int(
            (
                await db.execute(
                    text("SELECT count(*) FROM discovered_sources WHERE status = 'candidate'")
                )
            ).scalar_one()
        )
        for idx in range(count):
            row = await db.execute(
                text(
                    "INSERT INTO discovered_sources "
                    "(source_type, identifier, title, url, discovered_from, preview_meta, score, status) "
                    "VALUES ('github', :ident, :title, :url, 'w0_04_test', CAST(:meta AS jsonb), 100, 'candidate') "
                    "RETURNING id"
                ),
                {
                    "ident": f"{prefix}-{idx}",
                    "title": f"W0-04 temp candidate {idx}",
                    "url": f"https://github.com/{prefix}-{idx}",
                    "meta": '{"size_kb": 100, "description": "МАИ лабораторные"}',
                },
            )
            ids.append(int(row.scalar_one()))
        await db.commit()
    return ids, existing_cnt


async def _delete_temp_candidates(ids: list[int]) -> None:
    if not ids:
        return
    async with SessionLocal() as db:
        await db.execute(
            text("DELETE FROM discovered_sources WHERE id = ANY(CAST(:ids AS integer[]))"),
            {"ids": ids},
        )
        await db.commit()


async def _test_p0_02_autopilot_nonblocking() -> None:
    run_id = uuid.uuid4().hex[:8]
    prefix = f"w0_04_test/{run_id}"
    ids, existing_cnt = await _insert_temp_candidates(run_id, count=3)
    original_eval = discovery_autopilot.evaluate_candidate
    touched = 0
    touched_lock = threading.Lock()
    in_sleep = threading.Event()

    def _slow_eval(item, *, allow_ai: bool = True):
        nonlocal touched
        if str(getattr(item, "identifier", "")).startswith(prefix):
            with touched_lock:
                touched += 1
            in_sleep.set()
            time.sleep(0.6)
            return {"decision": "wait", "decided_by": "", "reason": "w0_04_test_sleep"}
        return {"decision": "wait", "decided_by": "", "reason": "w0_04_skip_other"}

    try:
        discovery_autopilot.evaluate_candidate = _slow_eval  # type: ignore[assignment]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for _ in range(2):
                warm = await client.get("/health/ready")
                assert warm.status_code == 200, warm.text

            latencies_ms: list[float] = []
            idle_samples: list[int] = []
            stop = asyncio.Event()

            async def _probe_loop() -> None:
                while not stop.is_set():
                    t0 = time.perf_counter()
                    resp = await client.get("/health/ready")
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    assert resp.status_code == 200, resp.text
                    latencies_ms.append(elapsed)
                    await asyncio.sleep(0.04)

            async def _pg_loop() -> None:
                for _ in range(3):
                    await asyncio.sleep(0.25)
                    if stop.is_set():
                        break
                    idle_samples.append(await _pg_idle_in_tx(over_1s=False))

            async def _run_autopilot_none() -> dict:
                try:
                    return await discovery_autopilot.run_auto_decide(
                        None, dry_run=True, limit=max(10, existing_cnt + 3), allow_ai=False
                    )
                finally:
                    stop.set()

            report, _, _ = await asyncio.gather(_run_autopilot_none(), _probe_loop(), _pg_loop())
            assert report["scanned"] >= 3, report
            assert touched == 3, f"expected 3 slow candidates, got {touched}"
            assert latencies_ms, "no /health/ready probes recorded"
            max_ms = max(latencies_ms)
            med_ms = statistics.median(latencies_ms)
            max_idle = max(idle_samples) if idle_samples else 0
            print(
                f"INFO P0-02(db=None): probes={len(latencies_ms)} med={med_ms:.2f}ms "
                f"max={max_ms:.2f}ms idle_in_tx_samples={idle_samples}"
            )
            assert max_ms < 50.0, f"/health/ready max={max_ms:.2f}ms >= 50ms"
            assert max_idle == 0, f"idle in transaction во время sleep: {idle_samples}"

            # Проверка обратной совместимости с переданной сессией `db`.
            touched = 0
            idle_with_db: list[int] = []
            stop2 = asyncio.Event()

            async def _pg_loop2() -> None:
                await asyncio.sleep(0.25)
                if not stop2.is_set():
                    idle_with_db.append(await _pg_idle_in_tx(over_1s=False))

            async def _run_autopilot_with_db() -> dict:
                async with SessionLocal() as db:
                    try:
                        return await discovery_autopilot.run_auto_decide(
                            db, dry_run=True, limit=max(10, existing_cnt + 3), allow_ai=False
                        )
                    finally:
                        stop2.set()

            await asyncio.gather(_run_autopilot_with_db(), _pg_loop2())
            assert touched == 3, f"with_db touched={touched}"
            print(f"INFO P0-02(db=session): idle_in_tx_samples={idle_with_db}")
            assert max(idle_with_db or [0]) == 0, f"idle in transaction при db!=None: {idle_with_db}"
    finally:
        discovery_autopilot.evaluate_candidate = original_eval  # type: ignore[assignment]
        await _delete_temp_candidates(ids)


async def _test_p0_03_20_concurrent_search_ai() -> None:
    run_id = uuid.uuid4().hex[:8]
    prefix = f"w0_04_test/{run_id}"
    ids, existing_cnt = await _insert_temp_candidates(run_id, count=3)
    original_eval = discovery_autopilot.evaluate_candidate

    def _slow_eval(item, *, allow_ai: bool = True):
        if str(getattr(item, "identifier", "")).startswith(prefix):
            time.sleep(0.6)
            return {"decision": "wait", "decided_by": "", "reason": "w0_04_test_sleep"}
        return {"decision": "wait", "decided_by": "", "reason": "w0_04_skip_other"}

    r = aioredis.from_url(settings.redis_url, decode_responses=True)
    day_bucket = datetime.now(timezone.utc).strftime("%Y%m%d")
    day_key = f"rl:ai:day:{day_bucket}"
    hb_before = int(time.time() // HOUR_SECONDS)
    day_existed = bool(await r.exists(day_key))
    day_before = int(await r.get(day_key) or 0)
    questions = [
        f"w0_04_probe_{run_id}_{i} математический анализ предел функции" for i in range(1, 21)
    ]
    md5s = [hashlib.md5(q.lower().encode()).hexdigest() for q in questions]
    ips = [f"198.19.0.{i}" for i in range(1, 21)]

    _STUB_STATE["in_llm"] = 0
    _STUB_STATE["max_in_llm"] = 0
    _STUB_STATE["llm_calls"] = 0
    _STUB_STATE["target_in_llm"] = 20
    _STUB_STATE["all_in_llm_event"] = asyncio.Event()

    try:
        discovery_autopilot.evaluate_candidate = _slow_eval  # type: ignore[assignment]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for _ in range(2):
                warm = await client.get("/health/ready")
                assert warm.status_code == 200, warm.text

            observed_latencies: list[float] = []
            observed_idle_any: list[int] = []
            observed_idle_over_1s: list[int] = []

            async def _do_search(q: str, ip: str) -> httpx.Response:
                return await client.get(
                    "/search/ai",
                    params={"q": q},
                    headers={"X-Forwarded-For": ip},
                )

            async def _observer() -> None:
                try:
                    await asyncio.wait_for(_STUB_STATE["all_in_llm_event"].wait(), timeout=15.0)
                except asyncio.TimeoutError:
                    pass
                for _ in range(6):
                    t0 = time.perf_counter()
                    resp = await client.get("/health/ready")
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    assert resp.status_code == 200, resp.text
                    observed_latencies.append(elapsed)
                    observed_idle_any.append(await _pg_idle_in_tx(over_1s=False))
                    observed_idle_over_1s.append(await _pg_idle_in_tx(over_1s=True))
                    await asyncio.sleep(0.05)

            search_tasks = [_do_search(q, ip) for q, ip in zip(questions, ips)]
            autopilot_task = discovery_autopilot.run_auto_decide(
                None, dry_run=True, limit=max(10, existing_cnt + 3), allow_ai=False
            )
            results = await asyncio.gather(*search_tasks, autopilot_task, _observer())
            responses = results[:20]

            statuses = [resp.status_code for resp in responses]
            assert all(code == 200 for code in statuses), f"statuses={statuses}"
            after_idle = await _pg_idle_in_tx(over_1s=False)
            max_ms = max(observed_latencies)
            med_ms = statistics.median(observed_latencies)
            print(
                f"INFO P0-03: 20/20=200 max_in_llm={_STUB_STATE['max_in_llm']} "
                f"probes={len(observed_latencies)} med={med_ms:.2f}ms max={max_ms:.2f}ms "
                f"idle_any={observed_idle_any} idle_over_1s={observed_idle_over_1s} "
                f"after_idle={after_idle}"
            )
            assert _STUB_STATE["max_in_llm"] >= 15, (
                f"недостаточная параллельность в LLM: {_STUB_STATE['max_in_llm']}"
            )
            assert max_ms < 50.0, f"/health/ready max={max_ms:.2f}ms >= 50ms"
            assert max(observed_idle_over_1s) == 0, (
                f"idle in transaction > 1s: {observed_idle_over_1s}"
            )
            assert max(observed_idle_any) == 0, f"idle in transaction в полёте: {observed_idle_any}"
            assert after_idle == 0, f"зависшие транзакции после завершения: {after_idle}"
    finally:
        discovery_autopilot.evaluate_candidate = original_eval  # type: ignore[assignment]
        _STUB_STATE["all_in_llm_event"] = None
        await _delete_temp_candidates(ids)

        # Откатываем только дельту `rl:ai:day:*` и удаляем строго тестовые ключи.
        try:
            day_after = int(await r.get(day_key) or 0)
            delta = day_after - day_before
            if delta > 0:
                if day_existed:
                    await r.decrby(day_key, delta)
                else:
                    remaining = int(await r.decrby(day_key, delta))
                    if remaining <= 0:
                        await r.delete(day_key)
            hb_after = int(time.time() // HOUR_SECONDS)
            ip_keys = [
                f"rl:ai:ip:{ip}:{hb}"
                for ip in ips
                for hb in {hb_before, hb_after}
            ]
            if ip_keys:
                await r.delete(*ip_keys)
            for digest in md5s:
                keys = [k async for k in r.scan_iter(match=f"ai_answer:*:{digest}:*")]
                if keys:
                    await r.delete(*keys)
        finally:
            await r.aclose()


async def _test_b_0_2_download_file_early_db_close() -> None:
    async with SessionLocal() as db:
        row = (
            await db.execute(
                text(
                    "SELECT m.id, m.downloads, mf.storage_key, mf.size "
                    "FROM materials m JOIN material_files mf ON mf.material_id = m.id "
                    "WHERE m.moderation_status = 'approved' AND mf.size > 65536 "
                    "ORDER BY mf.size ASC LIMIT 1"
                )
            )
        ).first()
        if row is None:
            row = (
                await db.execute(
                    text(
                        "SELECT m.id, m.downloads, mf.storage_key, mf.size "
                        "FROM materials m JOIN material_files mf ON mf.material_id = m.id "
                        "WHERE m.moderation_status = 'approved' "
                        "ORDER BY mf.size DESC LIMIT 1"
                    )
                )
            ).first()
    assert row is not None, "в БД нет approved материала с файлом"
    material_id, orig_downloads, storage_key, file_size = (
        int(row[0]),
        int(row[1] or 0),
        str(row[2]),
        int(row[3] or 0),
    )

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            url = "/materials/download/" + quote(storage_key, safe="/")
            async with client.stream("GET", url) as resp:
                assert resp.status_code == 200, resp.status_code
                iterator = resp.aiter_bytes()
                first_chunk = await iterator.__anext__()
                assert len(first_chunk) > 0
                checkedout = int(engine.pool.checkedout())
                idle_tx = await _pg_idle_in_tx(over_1s=False)
                print(
                    f"INFO B-0.2(download): mid={material_id} size={file_size} "
                    f"first_chunk={len(first_chunk)} checkedout={checkedout} idle_in_tx={idle_tx}"
                )
                assert checkedout == 0, f"соединение БД не возвращено в пул: checkedout={checkedout}"
                assert idle_tx == 0, f"idle in transaction во время стриминга: {idle_tx}"
                async for _ in iterator:
                    pass
        await asyncio.sleep(0.2)
    finally:
        async with SessionLocal() as db:
            await db.execute(
                text("UPDATE materials SET downloads = :d WHERE id = :id"),
                {"d": orig_downloads, "id": material_id},
            )
            await db.commit()


def _create_95mb_zip(path: Path) -> None:
    target_mib = 95
    with zipfile.ZipFile(path, mode="w", compression=zipfile.ZIP_STORED) as zf:
        with zf.open("payload.bin", mode="w") as member:
            for _ in range(target_mib):
                member.write(os.urandom(1024 * 1024))


async def _test_p1_03_live_95mb_upload() -> None:
    run_id = uuid.uuid4().hex[:8]
    _create_95mb_zip(TEMP_ZIP_PATH)
    size_mb = TEMP_ZIP_PATH.stat().st_size / (1024 * 1024)
    material_id = 0
    storage_key = ""
    latencies_ms: list[float] = []
    probe_errors: list[str] = []
    stop_event = threading.Event()

    def _poll_ready() -> None:
        with httpx.Client(base_url=API_BASE, timeout=10.0) as client:
            for _ in range(2):
                warm = client.get("/health/ready")
                if warm.status_code != 200:
                    probe_errors.append(f"warm:{warm.status_code}")
            while not stop_event.is_set():
                t0 = time.perf_counter()
                try:
                    resp = client.get("/health/ready")
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    if resp.status_code != 200:
                        probe_errors.append(f"http:{resp.status_code}")
                    latencies_ms.append(elapsed)
                except Exception as exc:  # noqa: BLE001
                    probe_errors.append(f"{type(exc).__name__}:{exc}")
                stop_event.wait(0.03)

    poll_thread = threading.Thread(target=_poll_ready, daemon=True)
    try:
        # Небольшой прогрев и запуск опроса до старта заливки.
        poll_thread.start()
        time.sleep(0.15)
        t_upload = time.perf_counter()

        def _do_upload() -> httpx.Response:
            with TEMP_ZIP_PATH.open("rb") as fh, httpx.Client(
                base_url=API_BASE, timeout=120.0
            ) as client:
                return client.post(
                    "/internal/ingest/material",
                    headers={"X-Ingest-Token": settings.scraper_ingest_token},
                    data={
                        "title": f"W0-04 load probe {run_id}",
                        "description": "Временный тест P1-03",
                        "type": "other",
                        # `scan-material` из MEDIA_TAGS гарантирует `moderation_status='pending'`,
                        # а `.zip` определяется как `KIND_OTHER` → `status='ready'` без OCR/LLM.
                        "tags": "scan-material",
                    },
                    files={"file": (f"w0_04_{run_id}.zip", fh, "application/zip")},
                )

        resp = await asyncio.to_thread(_do_upload)
        upload_s = time.perf_counter() - t_upload
        stop_event.set()
        poll_thread.join(timeout=5.0)

        assert resp.status_code in (200, 201), f"{resp.status_code}: {resp.text[:300]}"
        body = resp.json()
        material_id = int(body.get("material_id") or 0)
        assert material_id > 0, body

        # Проверяем статус/карантин в БД (ждём до 15 с, если вдруг ушёл в processing).
        deadline = time.monotonic() + 15.0
        status_val = ""
        mod_status = ""
        while time.monotonic() < deadline:
            async with SessionLocal() as db:
                row = (
                    await db.execute(
                        text(
                            "SELECT m.status, m.moderation_status, mf.storage_key "
                            "FROM materials m LEFT JOIN material_files mf ON mf.material_id = m.id "
                            "WHERE m.id = :mid LIMIT 1"
                        ),
                        {"mid": material_id},
                    )
                ).first()
            assert row is not None, f"material {material_id} не найден"
            status_val = str(row[0] or "")
            mod_status = str(row[1] or "")
            storage_key = str(row[2] or "")
            if status_val != "processing":
                break
            await asyncio.sleep(0.5)

        assert mod_status == "pending", f"ожидался pending, получен {mod_status!r}"
        assert status_val == "ready", f"ожидался ready, получен {status_val!r}"
        assert not probe_errors, f"ошибки /health/ready: {probe_errors[:5]}"
        assert latencies_ms, "не собраны пробы /health/ready"
        med_ms = statistics.median(latencies_ms)
        p95_ms = _percentile(latencies_ms, 95.0)
        max_ms = max(latencies_ms)
        min_ms = min(latencies_ms)
        print(
            f"INFO P1-03(95MiB): size={size_mb:.1f}MiB upload={upload_s:.2f}s "
            f"probes={len(latencies_ms)} min={min_ms:.2f}ms med={med_ms:.2f}ms "
            f"p95={p95_ms:.2f}ms max={max_ms:.2f}ms"
        )
        assert med_ms < 50.0, f"/health/ready median={med_ms:.2f}ms >= 50ms"
        assert p95_ms < 50.0, f"/health/ready p95={p95_ms:.2f}ms >= 50ms"
    finally:
        stop_event.set()
        if poll_thread.is_alive():
            poll_thread.join(timeout=5.0)
        if material_id:
            async with SessionLocal() as db:
                if not storage_key:
                    key_row = (
                        await db.execute(
                            text("SELECT storage_key FROM material_files WHERE material_id = :mid"),
                            {"mid": material_id},
                        )
                    ).scalar_one_or_none()
                    storage_key = str(key_row or "")
                await db.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :mid"),
                    {"mid": material_id},
                )
                await db.execute(
                    text("DELETE FROM material_files WHERE material_id = :mid"),
                    {"mid": material_id},
                )
                await db.execute(
                    text("DELETE FROM materials WHERE id = :mid"),
                    {"mid": material_id},
                )
                await db.commit()
        if storage_key:
            await asyncio.to_thread(storage.remove, storage_key)
        try:
            TEMP_ZIP_PATH.unlink(missing_ok=True)
        except OSError:
            pass


async def _run_all_async() -> int:
    checks = [
        ("fail_closed_autopilot_censorship", test_fail_closed_autopilot_censorship, False),
        ("p0_02_autopilot_nonblocking_and_zero_idle_tx", _test_p0_02_autopilot_nonblocking, True),
        ("p0_03_20_concurrent_search_ai_plus_autopilot", _test_p0_03_20_concurrent_search_ai, True),
        ("b_0_2_download_file_early_db_close", _test_b_0_2_download_file_early_db_close, True),
        ("p1_03_live_95mb_upload_nonblocking", _test_p1_03_live_95mb_upload, True),
    ]
    failed = 0
    try:
        for name, fn, is_async in checks:
            try:
                if is_async:
                    await fn()
                else:
                    fn()
            except AssertionError as exc:
                failed += 1
                print(f"FAIL {name}: {exc}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            else:
                print(f"OK   {name}")
    finally:
        await engine.dispose()
        try:
            from app.services import ai_search_service

            await ai_search_service.redis_client.aclose()
        except Exception:  # noqa: BLE001
            pass
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 1


def main() -> int:
    return asyncio.run(_run_all_async())


if __name__ == "__main__":
    raise SystemExit(main())
