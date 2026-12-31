"""Тесты Milestone 4A (§4.1): 3 независимых цикла, backpressure, /staging и deadline."""
from __future__ import annotations

import asyncio
import inspect
import io
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx

from scraper import full_sync, harvest, locks, scheduler, scheduler_loops
from scraper.adapters import github_ingest, yandex_disk
from scraper.extract import attachments
from scraper.pipeline import materials as mat_pipeline
from scraper.settings import get_settings
from scraper.tg import harvester_publish, harvester_publish_file, merge, staging


def _settings(tmp_path: Path, **kwargs):
    base = replace(
        get_settings(),
        scheduler_state=str(tmp_path / "scheduler_state.json"),
        full_sync_log=str(tmp_path / "full_sync.log"),
        maintenance_log=str(tmp_path / "maintenance.log"),
        maintenance_state=str(tmp_path / "maintenance_state.json"),
        tg_staging_dir=str(tmp_path / "staging"),
        image_hash_path=str(tmp_path / "hashes.json"),
        tg_delay_min=0.0,
        tg_delay_max=0.0,
        tick_seconds=10,
    )
    return replace(base, **kwargs)


def test_wait_for_worker_slot_removed_from_pipeline_and_callers() -> None:
    assert not hasattr(mat_pipeline, "wait_for_worker_slot")
    for mod in (
        harvester_publish,
        harvester_publish_file,
        github_ingest,
        yandex_disk,
        harvest,
    ):
        src = inspect.getsource(mod)
        assert "wait_for_worker_slot" not in src, f"wait_for_worker_slot остался в {mod.__name__}"
    from scraper import crawler_media

    assert "wait_for_worker_slot" not in inspect.getsource(crawler_media)


def test_ingest_file_sends_m3_form_fields(monkeypatch, tmp_path: Path) -> None:
    captured: dict = {}

    class _Client:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def post(self, url, *, data=None, files=None, headers=None, **_kw):
            captured["url"] = url
            captured["data"] = dict(data or {})
            captured["files"] = files
            return SimpleNamespace(status_code=200, json=lambda: {"material_id": 77})

    monkeypatch.setattr(mat_pipeline.httpx, "Client", _Client)
    settings = _settings(tmp_path, ingest_url="http://backend:8000/internal/ingest/material")
    res = mat_pipeline.ingest_file(
        settings,
        fileobj=io.BytesIO(b"int main() { return 0; }"),
        filename="main.cpp",
        mime="text/x-c++src",
        title="ЛР1: Алгоритм на C++",
        description="Реализация",
        discipline="ООП",
        institute="Институт №8",
        course=2,
        teacher="",
        db_type="lab",
        sha256="a" * 64,
        semester=3,
        series_key="code:0123456789abcdef",
        variant_label="main.cpp",
        code_language="cpp",
    )
    assert res == {"material_id": 77}
    assert captured["data"]["semester"] == "3"
    assert captured["data"]["series_key"] == "code:0123456789abcdef"
    assert captured["data"]["variant_label"] == "main.cpp"
    assert captured["data"]["code_language"] == "cpp"


def test_batch_backpressure_redis_and_staging_free(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    (tmp_path / "staging").mkdir(parents=True, exist_ok=True)

    class _FakeRedis:
        def __init__(self, bulk: int, fast: int):
            self.counts = {"bulk": bulk, "bulk-fast": fast}

        def llen(self, key: str) -> int:
            return self.counts.get(key, 0)

    monkeypatch.setattr(
        scheduler_loops.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10**10, used=10**9, free=2 * 1024**3),
    )

    # Ниже порога 250 и достаточно места -> без паузы.
    triggered, _ = scheduler_loops.check_batch_backpressure(
        settings, redis_client=_FakeRedis(120, 100)
    )
    assert triggered is False

    # Сумма bulk + bulk-fast >= 250 -> backpressure срабатывает.
    triggered, reason = scheduler_loops.check_batch_backpressure(
        settings, redis_client=_FakeRedis(150, 100)
    )
    assert triggered is True and "celery_queue=250" in reason

    slept: list[float] = []
    ev = threading.Event()
    monkeypatch.setattr(ev, "wait", lambda secs=None: slept.append(float(secs or 0)) or False)
    assert (
        scheduler_loops.wait_batch_backpressure(
            settings, loop_name="tg_loop", stop_event=ev, redis_client=_FakeRedis(200, 60)
        )
        is True
    )
    assert slept == [scheduler_loops.BACKPRESSURE_SLEEP_SECONDS]

    # Мало свободного места на /staging (< 512 MiB) -> backpressure срабатывает.
    monkeypatch.setattr(
        scheduler_loops.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=10**10, used=9**10, free=256 * 1024 * 1024),
    )
    triggered_disk, reason_disk = scheduler_loops.check_batch_backpressure(
        settings, redis_client=_FakeRedis(0, 0)
    )
    assert triggered_disk is True and "staging_free_mb=256" in reason_disk


def test_temp_downloads_use_staging_dir_and_merge_semaphore(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    spool = staging.spool_dir(settings)
    assert spool == tmp_path / "staging" / "tmp"
    assert spool.is_dir()

    # attachments.download_attachment создаёт SpooledTemporaryFile в /staging/tmp.
    seen_dirs: list[str | None] = []
    real_spooled = tempfile.SpooledTemporaryFile

    def _spy_spooled(*args, **kwargs):
        seen_dirs.append(kwargs.get("dir"))
        return real_spooled(*args, **kwargs)

    monkeypatch.setattr(attachments.tempfile, "SpooledTemporaryFile", _spy_spooled)
    monkeypatch.setattr(attachments, "assert_public_url", lambda *a, **k: None)
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                content=b"%PDF-1.4 payload",
                headers={"content-type": "application/pdf"},
            )
        )
    )
    with client:
        with attachments.download_attachment(client, "https://mai.ru/doc.pdf", settings) as dl:
            assert dl.size == 16
    assert seen_dirs == [str(spool)]

    # yandex_disk создаёт временный каталог внутри /staging/tmp.
    mkdtemp_dirs: list[str | None] = []
    real_mkdtemp = tempfile.mkdtemp

    def _spy_mkdtemp(*args, **kwargs):
        mkdtemp_dirs.append(kwargs.get("dir"))
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(yandex_disk.tempfile, "mkdtemp", _spy_mkdtemp)
    monkeypatch.setattr("scraper.ssrf.assert_public_url", lambda *a, **k: None)
    monkeypatch.setattr("scraper.fetching.make_client", lambda *_a, **_k: httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404))))
    monkeypatch.setattr("scraper.tg.cloud.yandex.resolve_folder", lambda *_a, **_k: ([], {"total_files": 0}))
    monkeypatch.setattr("scraper.repository.list_subjects", lambda: [])
    yandex_disk.run_yandex_source(settings, {"id": 1, "base_url": "https://disk.yandex.ru/d/abc"}, dry_run=True)
    assert mkdtemp_dirs == [str(spool)]

    # merge._PDF_ASSEMBLE_SEM — BoundedSemaphore(1).
    assert isinstance(merge._PDF_ASSEMBLE_SEM, threading.BoundedSemaphore)
    assert merge._PDF_ASSEMBLE_SEM._initial_value == 1


def test_full_sync_stage_sync_tg_obeys_deadline_and_startup_skips_pipeline_lock(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SCRAPER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(locks, "overnight_pid", lambda *a, **k: None)
    settings = _settings(tmp_path, startup_sync_max_minutes=1)

    # 1. stage_sync_tg принимает и пробрасывает deadline без TypeError!
    sig = inspect.signature(full_sync.stage_sync_tg)
    assert "deadline" in sig.parameters
    captured_dl: list[float | None] = []

    async def _fake_sync(_s, **kw):
        captured_dl.append(kw.get("deadline"))
        return {"ready": True, "stats": {"channels_done": 1, "messages_scanned": 5}}

    from scraper.tg import harvester as harvester_mod

    monkeypatch.setattr(harvester_mod, "sync_tg_channels", _fake_sync)
    dl = time.monotonic() + 42.0
    full_sync.stage_sync_tg(settings, deadline=dl)
    assert captured_dl == [dl]

    # 2. startup trigger не захватывает pipeline.lock (pipeline_held остаётся False).
    held_during_startup: list[bool] = []

    def _stage_check(_s, **_kw):
        held_during_startup.append(locks.lock_is_held(kind="pipeline"))
        return {"returncode": 0}

    summary = full_sync.run_full_sync(
        settings,
        trigger="startup",
        stage_functions={name: _stage_check for name in full_sync.STAGES},
    )
    assert summary["ok"] is True
    assert held_during_startup == [False] * len(full_sync.STAGES)


def test_three_independent_loops_isolated_and_tg_adaptive_pause(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SCRAPER_STATE_DIR", str(tmp_path / "state"))
    settings = _settings(
        tmp_path,
        tg_auto_sync_enabled=True,
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="s",
    )
    monkeypatch.setattr(scheduler_loops, "dispatch_sync_requests", lambda *_a, **_k: 0)
    monkeypatch.setattr(scheduler_loops, "wait_batch_backpressure", lambda *_a, **_k: False)

    # Даже если github.lock и web.lock удерживаются, tg_loop работает с has_more -> 8s vs 15m!
    glock = locks.github_lock()
    wlock = locks.web_lock()
    assert glock.acquire(timeout=0.0) and wlock.acquire(timeout=0.0)
    try:
        from scraper.pipeline import staged as staged_mod

        monkeypatch.setattr(staged_mod, "ingest_approved_staged", lambda _s: 0)
        has_more_flag = {"val": True}
        monkeypatch.setattr(
            scheduler_loops,
            "auto_tg_sync",
            lambda _s, **_kw: {"ok": True, "has_more": has_more_flag["val"]},
        )
        res_more = scheduler_loops.run_tg_loop_step(settings)
        assert res_more["has_more"] is True
        assert res_more["next_pause"] == scheduler_loops.TG_CATCHUP_PAUSE_SECONDS
        assert 5.0 <= res_more["next_pause"] <= 10.0

        has_more_flag["val"] = False
        res_done = scheduler_loops.run_tg_loop_step(settings)
        assert res_done["has_more"] is False
        assert res_done["next_pause"] == scheduler_loops.TG_CAUGHT_UP_PAUSE_SECONDS
        assert res_done["next_pause"] == 900.0
    finally:
        glock.release()
        wlock.release()

    # github_loop работает независимо при удержанном web.lock и telegram.lock!
    tlock = locks.telegram_lock()
    wlock2 = locks.web_lock()
    assert tlock.acquire(timeout=0.0) and wlock2.acquire(timeout=0.0)
    try:
        gh_calls: list[str] = []
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_github_sync",
            lambda _s, **_kw: gh_calls.append("gh") or {"files_ingested": 1},
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_discovery",
            lambda _s: gh_calls.append("disc") or {"proposed_count": 0},
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_auto_decide",
            lambda _s: gh_calls.append("decide") or {"ok": True},
        )
        monkeypatch.setattr(scheduler_loops.repository, "due_sources", lambda **_kw: [])
        gh_res = scheduler_loops.run_github_loop_step(settings)
        assert gh_res["ok"] is True
        assert gh_calls == ["gh", "disc", "decide"]
    finally:
        tlock.release()
        wlock2.release()

    # web_discovery_loop работает независимо при удержанном github.lock и telegram.lock!
    glock2 = locks.github_lock()
    tlock2 = locks.telegram_lock()
    assert glock2.acquire(timeout=0.0) and tlock2.acquire(timeout=0.0)
    try:
        web_calls: list[str] = []
        monkeypatch.setattr(
            scheduler_loops,
            "_run_autoheal_tasks",
            lambda _s: web_calls.append("autoheal") or {},
        )
        from scraper import maintenance as maint_mod

        monkeypatch.setattr(maint_mod, "maybe_run_nightly", lambda *_a, **_kw: None)
        monkeypatch.setattr(
            scheduler_loops.repository,
            "due_sources",
            lambda **_kw: [{"id": 10, "adapter_name": "universal", "source_type": "department"}],
        )
        monkeypatch.setattr(
            scheduler,
            "run_source",
            lambda _s, src, **_kw: web_calls.append(f"site:{src['id']}"),
        )
        monkeypatch.setattr(scheduler_loops, "profile_pending", lambda _s: 0)
        monkeypatch.setattr(
            scheduler_loops,
            "_run_web_harvest_no_pipeline_lock",
            lambda _s, **_kw: web_calls.append("web_harvest") or None,
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_reviews",
            lambda _s, **_kw: web_calls.append("reviews") or None,
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_web_discovery",
            lambda _s: web_calls.append("web_disc") or None,
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_tg_discovery",
            lambda _s: web_calls.append("tg_disc") or None,
        )
        monkeypatch.setattr(
            scheduler_loops,
            "maybe_run_auto_decide",
            lambda _s: web_calls.append("decide") or None,
        )
        web_res = scheduler_loops.run_web_discovery_loop_step(settings)
        assert web_res["ok"] is True
        assert "autoheal" in web_calls and "site:10" in web_calls and "reviews" in web_calls
        assert "web_disc" in web_calls and "tg_disc" in web_calls
    finally:
        glock2.release()
        tlock2.release()
