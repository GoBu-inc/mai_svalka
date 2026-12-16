"""Пакет E: воспроизводимый стресс-тест нагрузки и конкурентности API + БД + MinIO.

Запуск:
  docker compose exec -T backend python -m tests.stress_qa_suite
  docker compose exec -T backend python -m tests.stress_qa_suite --clients 25 --rounds 3

Что делает:
* 25–30 одновременных async-клиентов бьют по публичным эндпоинтам (`/search` с
  разными запросами/фильтрами/FTS-спецсимволами, `/tree/*`, `/stats`, `/teachers*`,
  `/materials*`, `/autocomplete`, `/threads`);
* параллельно 10 потоков качают самый крупный файл через `/materials/download/{key}`,
  половина соединений принудительно обрывается на середине, а отдельный клиент
  в это же время меряет `/health/ready` и `/search` (доказываем, что event loop
  не блокируется и MinIO-соединения не текут);
* снимает `pg_stat_activity` (active/idle) ДО/ВО ВРЕМЯ/ПОСЛЕ, память контейнера
  backend (cgroup) и сводные метрики latency (p50/p95/p99/max), RPS, 5xx;
* каждый виртуальный клиент получает свой `X-Forwarded-For` (peer — loopback,
  доверенный прокси) — поминутный лимит 120/мин на IP не мешает замеру;
* в конце удаляет созданные тестом rate-limit ключи Redis.

Только чтение: в БД/MinIO ничего не пишется. Код возврата 2 — были 5xx/ошибки.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import httpx
from sqlalchemy import text

BASE_URL = "http://127.0.0.1:8000"
TEST_IP_PREFIX = "10.0.0."

SEARCH_CASES = [
    {"q": "физика"},
    {"q": "матан"},
    {"q": "термех"},
    {"q": "сопромат"},
    {"q": ""},
    {"q": "а" * 500},
    {"q": "()&|!':*<>%_\\"},
    {"q": "физика", "page": 2, "page_size": 10},
    {"q": "лаба", "type": "lab", "course": 3, "page": 1, "page_size": 20},
    {"q": "лекция", "discipline": "Физика"},
]


def _container_memory_mb() -> float | None:
    for raw in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        path = Path(raw)
        if path.is_file():
            try:
                return round(int(path.read_text().strip()) / (1024 * 1024), 1)
            except (OSError, ValueError):
                continue
    return None


async def _pg_activity() -> dict[str, int]:
    from app.db import engine

    sql = text(
        "select "
        "count(*) filter (where state = 'active') as active, "
        "count(*) filter (where state = 'idle') as idle, "
        "count(*) as total "
        "from pg_stat_activity where datname = current_database()"
    )
    async with engine.connect() as conn:
        row = (await conn.execute(sql)).one()
    return {"active": int(row[0]), "idle": int(row[1]), "total": int(row[2])}


async def _db_ids() -> dict[str, object]:
    from app.db import engine

    out: dict[str, object] = {}
    async with engine.connect() as conn:
        file_row = (
            await conn.execute(
                text(
                    "select storage_key, size from material_files "
                    "where storage_key is not null and size > 0 order by size desc limit 1"
                )
            )
        ).first()
        if file_row:
            out["storage_key"] = str(file_row[0])
            out["file_size"] = int(file_row[1] or 0)
        out["material_id"] = int(
            (
                await conn.execute(
                    text(
                        "select id from materials where moderation_status = 'approved' "
                        "order by id limit 1"
                    )
                )
            ).scalar()
            or 0
        )
        out["teacher_id"] = int(
            (await conn.execute(text("select id from teachers order by id limit 1"))).scalar()
            or 0
        )
        out["institute_id"] = int(
            (await conn.execute(text("select id from institutes order by id limit 1"))).scalar()
            or 0
        )
        out["subject_id"] = int(
            (await conn.execute(text("select id from subjects order by id limit 1"))).scalar()
            or 0
        )
    return out


@dataclass
class Metrics:
    rows: list[tuple[str, int, float, str | None]] = field(default_factory=list)
    download_rows: list[tuple[str, int, float, int, str | None]] = field(default_factory=list)
    probe_rows: list[tuple[str, int, float, str | None]] = field(default_factory=list)

    def record(self, label: str, status: int, ms: float, error: str | None) -> None:
        self.rows.append((label, int(status), float(ms), error))

    @staticmethod
    def percentiles(values: list[float]) -> dict[str, float]:
        if not values:
            return {"p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
        ordered = sorted(values)

        def pick(q: float) -> float:
            index = min(len(ordered) - 1, max(0, int(math.ceil(q * len(ordered))) - 1))
            return round(ordered[index], 2)

        return {
            "p50": pick(0.50),
            "p95": pick(0.95),
            "p99": pick(0.99),
            "max": round(ordered[-1], 2),
        }

    def api_summary(self, elapsed_s: float) -> dict:
        latencies = [row[2] for row in self.rows]
        statuses: dict[str, int] = {}
        for _label, status, _ms, _err in self.rows:
            key = str(status)
            statuses[key] = statuses.get(key, 0) + 1
        errors = [
            {"label": label, "error": err}
            for label, _status, _ms, err in self.rows
            if err
        ]
        by_label: dict[str, int] = {}
        for label, *_ in self.rows:
            by_label[label] = by_label.get(label, 0) + 1
        total = len(self.rows)
        return {
            "total_requests": total,
            "elapsed_s": round(elapsed_s, 2),
            "rps": round(total / elapsed_s, 1) if elapsed_s > 0 else 0.0,
            "latency_ms": self.percentiles(latencies),
            "status_counts": dict(sorted(statuses.items())),
            "count_5xx": sum(v for k, v in statuses.items() if k.startswith("5")),
            "count_429": statuses.get("429", 0),
            "network_errors": len(errors),
            "errors_sample": errors[:10],
            "by_endpoint": dict(sorted(by_label.items())),
        }


def _requests_matrix(ids: dict[str, object], client_idx: int, total: int) -> list[tuple[str, str, dict]]:
    fixed = [
        ("tree_institutes", "/tree/institutes", {}),
        ("tree_subjects", f"/tree/institutes/{ids['institute_id']}/subjects", {}),
        ("tree_teachers", f"/tree/subjects/{ids['subject_id']}/teachers", {}),
        ("stats", "/stats", {}),
        ("teachers_list", "/teachers", {"q": "Иванов", "page": 1, "page_size": 20}),
        ("teacher_card", f"/teachers/{ids['teacher_id']}", {}),
        ("material_card", f"/materials/{ids['material_id']}", {}),
        ("materials_list", "/materials", {"page": 1, "page_size": 20}),
        ("autocomplete", "/autocomplete", {"kind": "subjects", "q": "фи", "limit": 10}),
        ("threads", "/threads", {}),
    ]
    items: list[tuple[str, str, dict]] = []
    for index in range(total):
        if index % 3 == 0:
            params = SEARCH_CASES[(client_idx + index) % len(SEARCH_CASES)]
            items.append(("search", "/search", params))
        else:
            label, path, params = fixed[(client_idx + index) % len(fixed)]
            items.append((label, path, dict(params)))
    return items


async def _api_worker(idx: int, spec: list[tuple[str, str, dict]], metrics: Metrics) -> None:
    headers = {
        "X-Forwarded-For": f"{TEST_IP_PREFIX}{idx + 1}",
        "User-Agent": "stress-qa-packe",
    }
    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=30.0,
        headers=headers,
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
    ) as client:
        for label, path, params in spec:
            started = time.perf_counter()
            try:
                response = await client.get(path, params=params)
                metrics.record(label, response.status_code, (time.perf_counter() - started) * 1000, None)
            except Exception as exc:  # noqa: BLE001
                metrics.record(
                    label, 0, (time.perf_counter() - started) * 1000, f"{type(exc).__name__}: {exc}"
                )


async def _pg_sampler(samples: list[dict], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            samples.append(await _pg_activity())
        except Exception as exc:  # noqa: BLE001
            samples.append({"error": f"{type(exc).__name__}: {exc}"})
        await asyncio.sleep(0.2)


async def _memory_sampler(values: list[float], stop: asyncio.Event) -> None:
    while not stop.is_set():
        value = _container_memory_mb()
        if value is not None:
            values.append(value)
        await asyncio.sleep(0.1)


async def _download_full(client: httpx.AsyncClient, url: str) -> tuple[int, int, float]:
    started = time.perf_counter()
    total = 0
    async with client.stream("GET", url) as response:
        status = response.status_code
        async for chunk in response.aiter_bytes(65536):
            total += len(chunk)
    return status, total, (time.perf_counter() - started) * 1000


async def _download_abort(client: httpx.AsyncClient, url: str) -> tuple[int, int, float]:
    """Читает только первый блок и рвёт соединение на середине файла."""
    started = time.perf_counter()
    received = 0
    status = 0
    async with client.stream("GET", url) as response:
        status = response.status_code
        async for chunk in response.aiter_bytes(65536):
            received += len(chunk)
            if received >= 32768:
                break
    return status, received, (time.perf_counter() - started) * 1000


async def _probe_loop(metrics: Metrics, stop: asyncio.Event) -> None:
    headers = {"X-Forwarded-For": f"{TEST_IP_PREFIX}250", "User-Agent": "stress-qa-probe"}
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=15.0, headers=headers) as client:
        while not stop.is_set():
            for label, path, params in (
                ("health", "/health/ready", None),
                ("search", "/search", {"q": "физика"}),
            ):
                started = time.perf_counter()
                try:
                    response = await client.get(path, params=params)
                    metrics.probe_rows.append(
                        (label, response.status_code, (time.perf_counter() - started) * 1000, None)
                    )
                except Exception as exc:  # noqa: BLE001
                    metrics.probe_rows.append(
                        (
                            label,
                            0,
                            (time.perf_counter() - started) * 1000,
                            f"{type(exc).__name__}: {exc}",
                        )
                    )
            await asyncio.sleep(0.05)


def _probe_summary(metrics: Metrics) -> dict:
    summary: dict[str, object] = {}
    for label in ("health", "search"):
        rows = [row for row in metrics.probe_rows if row[0] == label]
        summary[label] = {
            "count": len(rows),
            "latency_ms": Metrics.percentiles([row[2] for row in rows]),
            "non_200": sum(1 for row in rows if row[1] != 200),
            "errors": sum(1 for row in rows if row[3]),
        }
    return summary


async def _download_phase(
    ids: dict[str, object], metrics: Metrics, waves: int, streams: int
) -> dict:
    key = str(ids.get("storage_key") or "")
    if not key:
        return {"skipped": "no material_files"}
    url = "/materials/download/" + quote(key, safe="/")
    stop = asyncio.Event()
    probe = asyncio.create_task(_probe_loop(metrics, stop))
    async with httpx.AsyncClient(
        base_url=BASE_URL, timeout=120.0, limits=httpx.Limits(max_connections=24)
    ) as client:
        for _wave in range(waves):
            tasks = [
                _download_full(client, url) if index % 2 == 0 else _download_abort(client, url)
                for index in range(streams)
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for index, result in enumerate(results):
                kind = "full" if index % 2 == 0 else "abort"
                if isinstance(result, Exception):
                    metrics.download_rows.append(
                        (kind, 0, 0.0, 0, f"{type(result).__name__}: {result}")
                    )
                else:
                    status, bytes_read, ms = result
                    metrics.download_rows.append((kind, status, ms, bytes_read, None))
    stop.set()
    await probe
    full = [row for row in metrics.download_rows if row[0] == "full"]
    aborted = [row for row in metrics.download_rows if row[0] == "abort"]
    return {
        "file_size": int(ids.get("file_size") or 0),
        "waves": waves,
        "streams_per_wave": streams,
        "full_ok": sum(1 for row in full if row[1] == 200 and not row[4]),
        "full_bytes": sum(row[3] for row in full),
        "full_latency_ms": Metrics.percentiles([row[2] for row in full]),
        "aborted_ok": sum(1 for row in aborted if row[1] == 200 and not row[4]),
        "aborted_bytes": sum(row[3] for row in aborted),
        "errors": [row[4] for row in metrics.download_rows if row[4]][:10],
        "probe_during_download": _probe_summary(metrics),
    }


async def _cleanup_rate_limits() -> int:
    from app.config import settings
    import redis.asyncio as aioredis

    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    patterns = (
        "rl:search:ipm:10.0.0.*",
        "rl:autocomplete:ipm:10.0.0.*",
        "rl:search:ipm:127.0.0.1:*",
        "rl:autocomplete:ipm:127.0.0.1:*",
    )
    keys: set[str] = set()
    for pattern in patterns:
        async for name in client.scan_iter(match=pattern):
            keys.add(name)
    removed = 0
    for name in sorted(keys):
        removed += int(await client.delete(name))
    close = getattr(client, "aclose", None) or getattr(client, "close")
    await close()
    return removed


async def run_suite(args: argparse.Namespace) -> dict:
    ids = await _db_ids()
    metrics = Metrics()
    memory_before = _container_memory_mb()
    pg_before = await _pg_activity()

    # --- Фаза 1: конкурентные API-запросы ---
    pg_samples: list[dict] = []
    stop_api = asyncio.Event()
    pg_task = asyncio.create_task(_pg_sampler(pg_samples, stop_api))
    started = time.perf_counter()
    for _round in range(max(1, int(args.rounds))):
        workers = [
            _api_worker(
                idx,
                _requests_matrix(ids, idx, max(1, int(args.requests_per_client))),
                metrics,
            )
            for idx in range(max(1, int(args.clients)))
        ]
        await asyncio.gather(*workers)
    api_elapsed = time.perf_counter() - started
    stop_api.set()
    await pg_task

    active_values = [item["active"] for item in pg_samples if "active" in item]
    idle_values = [item["idle"] for item in pg_samples if "idle" in item]
    pg_api = {
        "before": pg_before,
        "peak_active": max(active_values) if active_values else None,
        "peak_idle": max(idle_values) if idle_values else None,
        "samples": len(pg_samples),
    }

    # --- Фаза 2: параллельные скачивания + обрывы + пробы ---
    memory_during: list[float] = []
    pg_download: list[dict] = []
    stop_dl = asyncio.Event()
    mem_task = asyncio.create_task(_memory_sampler(memory_during, stop_dl))
    pg_dl_task = asyncio.create_task(_pg_sampler(pg_download, stop_dl))
    download_stats = await _download_phase(
        ids, metrics, waves=max(1, int(args.download_waves)), streams=max(2, int(args.download_streams))
    )
    stop_dl.set()
    await mem_task
    await pg_dl_task

    memory_after = _container_memory_mb()
    pg_after = await _pg_activity()
    removed_keys = await _cleanup_rate_limits()

    api_summary = metrics.api_summary(api_elapsed)
    download_errors = list(download_stats.get("errors") or [])
    probe = download_stats.get("probe_during_download") or {}
    probe_problems = sum(
        int(probe.get(label, {}).get("non_200", 0)) + int(probe.get(label, {}).get("errors", 0))
        for label in ("health", "search")
    )
    ok = (
        api_summary["count_5xx"] == 0
        and api_summary["network_errors"] == 0
        and not download_errors
        and probe_problems == 0
    )
    return {
        "ok": ok,
        "config": {
            "clients": args.clients,
            "rounds": args.rounds,
            "requests_per_client": args.requests_per_client,
            "download_waves": args.download_waves,
            "download_streams": args.download_streams,
        },
        "api": api_summary,
        "download": download_stats,
        "pg_stat_activity": {
            "before": pg_before,
            "api_phase": pg_api,
            "download_phase": {
                "peak_active": max([x.get("active", 0) for x in pg_download] or [0]),
                "peak_idle": max([x.get("idle", 0) for x in pg_download] or [0]),
                "samples": len(pg_download),
            },
            "after": pg_after,
        },
        "memory_mb": {
            "before": memory_before,
            "peak_during_download": max(memory_during) if memory_during else None,
            "after": memory_after,
            "samples": len(memory_during),
        },
        "redis_test_keys_removed": removed_keys,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Пакет E: стресс-тест API/БД/MinIO")
    parser.add_argument("--clients", type=int, default=25)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--requests-per-client", dest="requests_per_client", type=int, default=12)
    parser.add_argument("--download-waves", dest="download_waves", type=int, default=3)
    parser.add_argument("--download-streams", dest="download_streams", type=int, default=10)
    args = parser.parse_args(argv)
    report = asyncio.run(run_suite(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"ИТОГ: {'OK' if report['ok'] else 'FAIL'} "
          f"(5xx={report['api']['count_5xx']}, errors={report['api']['network_errors']})")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())




