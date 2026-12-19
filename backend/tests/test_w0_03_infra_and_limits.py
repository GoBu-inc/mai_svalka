"""Пакет W0-03: тюнинг PG, Celery visibility/ignore_result, заголовки download и изоляция rl:*.

Запуск: `docker compose exec -T backend python -m tests.test_w0_03_infra_and_limits`

Проверяет (без повторной загрузки PyTorch/USER-bge-m3 в процессе теста):
1. Конфиг `app.worker`: `VISIBILITY_TIMEOUT == 900`, `INDEX_SOFT_TIME_LIMIT == 840`,
   `INDEX_TIME_LIMIT == 880`, `task_ignore_result is True`,
   `task_store_errors_even_if_ignored is False`, `worker_max_tasks_per_child == 100`,
   а также пересчёт `_resolve_visibility_timeout` из конфига и env-фолбэка.
2. Выполнение реальной задачи `health_ping` на живом `worker` создаёт `0` новых
   ключей `celery-task-meta-*` в Redis (`after_count <= before_count`).
3. Живые `SHOW`-параметры PostgreSQL (`shared_buffers`, `work_mem`,
   `maintenance_work_mem`, `effective_cache_size`, `random_page_cost`, `jit`,
   `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`).
4. `GET /materials/download/{approved_key}` отдаёт `X-Content-Type-Options: nosniff`
   и `Content-Disposition: attachment`; с `?inline=1` PDF отдаётся `inline`, а
   не-PDF (`.md`) даже с `?inline=1` остаётся `attachment`.
5. Изоляцию `_reset_rate_limits()` из `tests.test_packf2_bot_parity`: чужие ключи
   и `rl:ai:day:*` не удаляются и сохраняют значение и TTL; `daily_snapshot`
   откатывает дельту с `KEEPTTL`.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import time
import types
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import redis
import redis.asyncio as aioredis
from sqlalchemy import create_engine, text

from app.config import settings

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")


def _import_worker_light():
    """Импортирует `app.worker` без загрузки PyTorch (`USER-bge-m3`)."""
    stubbed = False
    if "app.ai_service" not in sys.modules:
        stub = types.ModuleType("app.ai_service")
        stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
        stub.get_embeddings = lambda *a, **k: []  # type: ignore[attr-defined]
        sys.modules["app.ai_service"] = stub
        stubbed = True
    try:
        import app.worker as worker_mod

        return worker_mod
    finally:
        if stubbed:
            # Оставляем заглушку только если её ещё никто не заменил, иначе ок.
            pass


def _sync_db_url() -> str:
    return settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")


def _count_celery_meta(client: redis.Redis) -> int:
    count = 0
    for _key in client.scan_iter(match="celery-task-meta-*"):
        count += 1
    return count


def _ping_total(stats: dict | None) -> int:
    total = 0
    for node in (stats or {}).values():
        totals = (node or {}).get("total") or {}
        total += int(totals.get("app.worker.health_ping", 0) or 0)
    return total


def test_celery_config_and_visibility_timeout() -> None:
    worker = _import_worker_light()
    assert worker.VISIBILITY_TIMEOUT == 900, worker.VISIBILITY_TIMEOUT
    assert worker.INDEX_SOFT_TIME_LIMIT == 840, worker.INDEX_SOFT_TIME_LIMIT
    assert worker.INDEX_TIME_LIMIT == 880, worker.INDEX_TIME_LIMIT
    assert worker.celery_app.conf.task_ignore_result is True
    assert worker.celery_app.conf.task_store_errors_even_if_ignored is False
    assert worker.celery_app.conf.worker_max_tasks_per_child == 100
    assert worker.celery_app.conf.broker_transport_options.get("visibility_timeout") == 900

    assert worker._resolve_visibility_timeout(SimpleNamespace(celery_visibility_timeout=1200)) == 1200
    assert worker._resolve_visibility_timeout(SimpleNamespace(celery_visibility_timeout=120)) == 300

    saved_c = os.environ.get("CELERY_VISIBILITY_TIMEOUT")
    saved_v = os.environ.get("VISIBILITY_TIMEOUT")
    try:
        os.environ.pop("CELERY_VISIBILITY_TIMEOUT", None)
        os.environ["VISIBILITY_TIMEOUT"] = "1500"
        assert worker._resolve_visibility_timeout(settings) == 1500
        os.environ["CELERY_VISIBILITY_TIMEOUT"] = "1100"
        assert worker._resolve_visibility_timeout(SimpleNamespace(celery_visibility_timeout=None)) == 1100
        os.environ.pop("VISIBILITY_TIMEOUT", None)
        assert worker._resolve_visibility_timeout(SimpleNamespace(celery_visibility_timeout="bad")) == 900
    finally:
        if saved_c is None:
            os.environ.pop("CELERY_VISIBILITY_TIMEOUT", None)
        else:
            os.environ["CELERY_VISIBILITY_TIMEOUT"] = saved_c
        if saved_v is None:
            os.environ.pop("VISIBILITY_TIMEOUT", None)
        else:
            os.environ["VISIBILITY_TIMEOUT"] = saved_v


def test_live_worker_ignore_result_zero_meta_keys() -> None:
    worker = _import_worker_light()
    r = redis.from_url(settings.redis_url, decode_responses=True)
    try:
        before_meta = _count_celery_meta(r)
        before_stats = worker.celery_app.control.inspect(timeout=5.0).stats()
        assert before_stats, "живой Celery worker не ответил на inspect.stats()"
        before_pings = _ping_total(before_stats)

        res = worker.health_ping.apply_async(queue="high")
        deadline = time.monotonic() + 25.0
        after_pings = before_pings
        while time.monotonic() < deadline:
            time.sleep(0.5)
            after_pings = _ping_total(worker.celery_app.control.inspect(timeout=3.0).stats())
            if after_pings > before_pings:
                break
        assert after_pings > before_pings, (
            f"health_ping не выполнился на живом worker (before={before_pings}, after={after_pings})"
        )
        assert int(r.exists(f"celery-task-meta-{res.id}")) == 0, (
            f"появился ключ celery-task-meta-{res.id}"
        )
        after_meta = _count_celery_meta(r)
        print(
            f"INFO celery-task-meta-*: before={before_meta} after={after_meta} "
            f"pings={before_pings}->{after_pings}"
        )
        assert after_meta <= before_meta, f"before={before_meta}, after={after_meta}"
    finally:
        r.close()


def test_postgres_show_parameters() -> None:
    expected = {
        "shared_buffers": "256MB",
        "work_mem": "8MB",
        "maintenance_work_mem": "128MB",
        "effective_cache_size": "512MB",
        "random_page_cost": "1.1",
        "jit": "off",
        "statement_timeout": "15s",
        "lock_timeout": "5s",
        "idle_in_transaction_session_timeout": "30s",
    }
    engine = create_engine(_sync_db_url())
    try:
        with engine.connect() as conn:
            actual = {}
            for param, want in expected.items():
                got = str(conn.execute(text(f"SHOW {param}")).scalar_one()).strip()
                actual[param] = got
                assert got == want, f"{param}: got {got!r}, want {want!r}"
            print(f"INFO PG SHOW: {actual}")
    finally:
        engine.dispose()


def test_download_headers_inline_and_nosniff() -> None:
    engine = create_engine(_sync_db_url())
    saved: list[tuple[int, int]] = []
    try:
        with engine.connect() as conn:
            pdf_row = conn.execute(
                text(
                    "SELECT m.id, m.downloads, mf.storage_key "
                    "FROM materials m JOIN material_files mf ON mf.material_id = m.id "
                    "WHERE m.moderation_status = 'approved' AND mf.mime_type = 'application/pdf' "
                    "ORDER BY mf.size ASC LIMIT 1"
                )
            ).first()
            md_row = conn.execute(
                text(
                    "SELECT m.id, m.downloads, mf.storage_key "
                    "FROM materials m JOIN material_files mf ON mf.material_id = m.id "
                    "WHERE m.moderation_status = 'approved' AND lower(mf.filename) LIKE '%.md' "
                    "ORDER BY mf.size ASC LIMIT 1"
                )
            ).first()
        assert pdf_row is not None, "в БД нет approved PDF"
        assert md_row is not None, "в БД нет approved .md"
        saved.append((int(pdf_row[0]), int(pdf_row[1] or 0)))
        saved.append((int(md_row[0]), int(md_row[1] or 0)))
        pdf_url = "/materials/download/" + quote(str(pdf_row[2]), safe="/")
        md_url = "/materials/download/" + quote(str(md_row[2]), safe="/")

        with httpx.Client(base_url=API_BASE, timeout=30.0) as client:
            r_pdf_def = client.get(pdf_url)
            assert r_pdf_def.status_code == 200, r_pdf_def.status_code
            assert r_pdf_def.headers.get("x-content-type-options") == "nosniff"
            assert r_pdf_def.headers.get("content-disposition", "").startswith("attachment;")

            r_pdf_inline = client.get(pdf_url, params={"inline": 1})
            assert r_pdf_inline.status_code == 200, r_pdf_inline.status_code
            assert r_pdf_inline.headers.get("x-content-type-options") == "nosniff"
            assert r_pdf_inline.headers.get("content-disposition", "").startswith("inline;")
            assert r_pdf_inline.headers.get("content-type", "").lower().startswith("application/pdf")

            r_pdf_force_dl = client.get(pdf_url, params={"inline": 1, "download": 1})
            assert r_pdf_force_dl.status_code == 200, r_pdf_force_dl.status_code
            assert r_pdf_force_dl.headers.get("x-content-type-options") == "nosniff"
            assert r_pdf_force_dl.headers.get("content-disposition", "").startswith("attachment;")

            for params in (None, {"inline": 1}):
                r_md = client.get(md_url, params=params)
                assert r_md.status_code == 200, r_md.status_code
                assert r_md.headers.get("x-content-type-options") == "nosniff"
                assert r_md.headers.get("content-disposition", "").startswith("attachment;"), (
                    f"params={params} disp={r_md.headers.get('content-disposition')!r}"
                )
    finally:
        if saved:
            with engine.begin() as conn:
                for mid, orig_dl in saved:
                    conn.execute(
                        text("UPDATE materials SET downloads = :d WHERE id = :id"),
                        {"d": orig_dl, "id": mid},
                    )
        engine.dispose()


async def _check_reset_rate_limits_isolation() -> None:
    from tests import test_packf2_bot_parity as parity

    raw_token = parity.bot_common.user_cookie_token(parity.USER_ID)
    tok16 = hashlib.sha256(raw_token.encode()).hexdigest()[:16]
    own_key = f"rl:forum:tok:{tok16}:999999"
    ai_day_sentinel = "rl:ai:day:20991231"
    foreign_sentinel = "rl:ai:tok:foreign_w003_sentinel:999999"
    daily_snapshot_sentinel = "rl:forum:day:20991230"

    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    try:
        await client.set(own_key, "3", ex=300)
        await client.set(ai_day_sentinel, "77", ex=300)
        await client.set(foreign_sentinel, "9", ex=300)

        await parity._reset_rate_limits()

        assert await client.get(own_key) is None, "тестовый ключ USER_ID должен удаляться"
        assert await client.get(ai_day_sentinel) == "77", "rl:ai:day:* затронут"
        assert int(await client.ttl(ai_day_sentinel)) > 0
        assert await client.get(foreign_sentinel) == "9", "чужой ключ затронут"
        assert int(await client.ttl(foreign_sentinel)) > 0

        await client.set(daily_snapshot_sentinel, "12", ex=300)
        await parity._reset_rate_limits(daily_snapshot={daily_snapshot_sentinel: 10})
        assert await client.get(daily_snapshot_sentinel) == "10", "дельта не откачена"
        assert int(await client.ttl(daily_snapshot_sentinel)) > 0, "TTL сброшен"
    finally:
        await client.delete(own_key, ai_day_sentinel, foreign_sentinel, daily_snapshot_sentinel)
        close = getattr(client, "aclose", None) or getattr(client, "close")
        await close()


def test_reset_rate_limits_isolation() -> None:
    asyncio.run(_check_reset_rate_limits_isolation())


CHECKS = [
    ("celery_config_and_visibility_timeout", test_celery_config_and_visibility_timeout),
    ("live_worker_ignore_result_zero_meta_keys", test_live_worker_ignore_result_zero_meta_keys),
    ("postgres_show_parameters", test_postgres_show_parameters),
    ("download_headers_inline_and_nosniff", test_download_headers_inline_and_nosniff),
    ("reset_rate_limits_isolation", test_reset_rate_limits_isolation),
]


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"OK   {name}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
