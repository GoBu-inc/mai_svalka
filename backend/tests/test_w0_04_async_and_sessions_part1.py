"""Пакет W0-04 (часть 1/2): fail-closed цензура автопилота и неблокирующий event loop."""
from __future__ import annotations

import asyncio
import logging
import os
import statistics
import sys
import threading
import time
import types
import uuid
from types import SimpleNamespace

_STUB_STATE = {
    "keywords_delay": 0.4,
    "embed_delay": 0.05,
    "rerank_delay": 0.05,
    "llm_delay": 0.8,
    "target_in_llm": 20,
    "in_llm": 0,
    "max_in_llm": 0,
    "llm_calls": 0,
    "all_in_llm_event": None,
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
from sqlalchemy import text  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services import discovery_autopilot  # noqa: E402

IDLE_TX_SQL = (
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() "
    "AND pid <> pg_backend_pid() "
    "AND state = 'idle in transaction'"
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


async def _pg_idle_in_tx() -> int:
    return await asyncio.to_thread(_pg_scalar_sync, IDLE_TX_SQL)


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
                    idle_samples.append(await _pg_idle_in_tx())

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

            touched = 0
            idle_with_db: list[int] = []
            stop2 = asyncio.Event()

            async def _pg_loop2() -> None:
                await asyncio.sleep(0.25)
                if not stop2.is_set():
                    idle_with_db.append(await _pg_idle_in_tx())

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


async def _run_all_async() -> int:
    checks = [
        ("fail_closed_autopilot_censorship", test_fail_closed_autopilot_censorship, False),
        ("p0_02_autopilot_nonblocking_and_zero_idle_tx", _test_p0_02_autopilot_nonblocking, True),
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
    print(f"ИТОГ part1: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 1


def main() -> int:
    return asyncio.run(_run_all_async())


if __name__ == "__main__":
    raise SystemExit(main())
