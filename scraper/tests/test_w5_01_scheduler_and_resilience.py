"""Тесты пакета W5-01 (`P1-34`, `P1-35`, `P2-29`, `P2-31` + фикс границы слова `памп`).

Проверяют:
1. Cooldown и экспоненциальный backoff для DuckDuckGo HTTP 202 (6 → 12 → 24 ч),
   сброс backoff при `status == "ok"` и независимость суточного GitLab.
2. Проверку `deadline` внутри `crawler.run_source` (без сжигания `empty_runs_count`),
   `github_mai.run_github_source`, `scheduler.maybe_run_reviews` (`max_pages <= 40`)
   и освобождение `telegram.lock` вне не-Telethon операций (`wait_for_worker_slot`,
   `ingest_file`, `scan_tg_posts`).
3. Устойчивость `autoheal`: транзиентные сбои `backend`/LLM не увеличивают
   `heal_retry_count` и не помечают материал ложным `dirty`.
4. Классификацию web-фото в `crawler._handle_page_images` (бесплатные правила
   `SubjectIndex` + `material_type_hint`, `quarantine_raw=True`, без `new_subject`
   и без `auto_approve=True`).
5. MTProto `TelegramGateway`: сериализация через `asyncio.Lock` и чистый `_reconnect`.
6. Баланс dev `mem_limit <= 7.6 GiB` (9 активных сервисов) и `shm_size: 256m` у `db`
   в `docker-compose.yml` и `docker-compose.prod.yml`.
7. Фикс границы слова `памп` в `mai_common.censorship`.
"""
from __future__ import annotations

import asyncio
import io
import pathlib
import re
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from mai_common import censorship as core_censor
from scraper import autoheal, crawler, scheduler, web_discovery
from scraper.adapters import github_mai
from scraper.tg import harvester, limiter, telethon as telethon_mod


def _repo_root() -> pathlib.Path | None:
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "docker-compose.yml").is_file() and (parent / "docker-compose.prod.yml").is_file():
            return parent
    return None


def _parse_mem_mib(raw: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)[iI]?[bB]?\s*", raw)
    assert m, f"Не удалось распарсить mem_limit: {raw!r}"
    val = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "g":
        return val * 1024.0
    if unit == "k":
        return val / 1024.0
    return val


def test_web_discovery_ddg_cooldown_backoff_and_gitlab_separation(monkeypatch, tmp_path) -> None:
    state_path = tmp_path / "scheduler_state.json"
    cfg = SimpleNamespace(
        web_discovery_enabled=True,
        web_discovery_interval_hours=24,
        web_discovery_cooldown_hours=6,
        web_discovery_max_queries=5,
        web_discovery_gitlab_enabled=True,
        scheduler_state=str(state_path),
    )
    calls: list[dict[str, bool]] = []
    mode = {"status": "rate_limited"}

    def _fake_run(_settings, *, run_ddg=True, gitlab=None):
        calls.append({"run_ddg": bool(run_ddg), "gitlab": bool(gitlab)})
        if run_ddg and mode["status"] == "rate_limited":
            return {"status": "rate_limited", "reason": "duckduckgo_rate_limited", "queries": 0, "gitlab_projects": 2, "proposed_count": 0}
        return {"status": "ok", "queries": 1 if run_ddg else 0, "gitlab_projects": 2 if gitlab else 0, "proposed_count": 0}

    monkeypatch.setattr(web_discovery, "run_web_discovery", _fake_run)
    t0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    # 1. Первый вызов: DDG возвращает 202 → cooldown 6 ч, backoff_level = 1, GitLab выполнен.
    r1 = scheduler.maybe_run_web_discovery(cfg, now=t0)
    assert r1 is not None and r1["status"] == "rate_limited"
    assert calls[-1] == {"run_ddg": True, "gitlab": True}
    st1 = scheduler.read_state(state_path)
    assert st1["web_discovery_backoff_level"] == 1
    assert st1["last_gitlab_discovery_at"] == t0.isoformat()
    cd1 = scheduler.parse_iso_datetime(st1["web_discovery_cooldown_until"])
    assert cd1 is not None and abs((cd1 - (t0 + timedelta(hours=6))).total_seconds()) < 2

    # 2. Через 1 минуту и через 5 ч: НИ DDG, НИ GitLab не вызываются!
    assert scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(minutes=1)) is None
    assert scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(hours=5)) is None
    assert len(calls) == 1

    # 3. Через 6 ч 1 мин: DDG просыпается (снова 202 → cooldown 12 ч, level=2), GitLab НЕ дёргается!
    r2 = scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(hours=6, minutes=1))
    assert r2 is not None and r2["status"] == "rate_limited"
    assert calls[-1] == {"run_ddg": True, "gitlab": False}
    st2 = scheduler.read_state(state_path)
    assert st2["web_discovery_backoff_level"] == 2
    cd2 = scheduler.parse_iso_datetime(st2["web_discovery_cooldown_until"])
    assert cd2 is not None and abs((cd2 - (t0 + timedelta(hours=18, minutes=1))).total_seconds()) < 2

    # 4. Через 19 ч: снова 202 → cooldown 24 ч, level=3 (потолок 24 ч).
    r3 = scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(hours=19))
    assert r3 is not None and r3["status"] == "rate_limited"
    st3 = scheduler.read_state(state_path)
    assert st3["web_discovery_backoff_level"] == 3
    cd3 = scheduler.parse_iso_datetime(st3["web_discovery_cooldown_until"])
    assert cd3 is not None and abs((cd3 - (t0 + timedelta(hours=43))).total_seconds()) < 2

    # 5. Через 25 ч (GitLab due, DDG ещё в cooldown): запускается ТОЛЬКО GitLab!
    r_gl = scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(hours=25))
    assert r_gl is not None and r_gl["status"] == "ok"
    assert calls[-1] == {"run_ddg": False, "gitlab": True}

    # 6. Через 44 ч: DDG наконец возвращает ok → cooldown и backoff_level сброшены в 0.
    mode["status"] = "ok"
    r_ok = scheduler.maybe_run_web_discovery(cfg, now=t0 + timedelta(hours=44))
    assert r_ok is not None and r_ok["status"] == "ok"
    assert calls[-1] == {"run_ddg": True, "gitlab": False}
    st_ok = scheduler.read_state(state_path)
    assert st_ok["web_discovery_cooldown_until"] is None
    assert st_ok["web_discovery_backoff_level"] == 0


def test_deadline_in_crawler_github_and_reviews(monkeypatch, tmp_path) -> None:
    # 1. crawler.run_source: истёкший deadline → budget_yield=True, empty_runs_count не сжигается.
    state_calls: list[dict] = []
    monkeypatch.setattr(crawler.repository, "create_run", lambda *a, **k: 1)
    monkeypatch.setattr(crawler.repository, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(
        crawler.repository,
        "update_source_state",
        lambda sid, **kw: state_calls.append({"sid": sid, **kw}),
    )
    monkeypatch.setattr(crawler.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(crawler.repository, "department_ids_by_code", lambda: {})
    monkeypatch.setattr(crawler.repository, "institute_ids_by_number", lambda: {})
    monkeypatch.setattr(crawler.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(crawler, "fetch_sitemap_urls", lambda *a, **k: [])
    monkeypatch.setattr(crawler, "fetch_page", lambda *a, **k: (_ for _ in ()).throw(AssertionError("fetch_page should not run past deadline")))

    source = {
        "id": 7,
        "name": "Test Site",
        "base_url": "https://example.edu/",
        "source_type": "department",
        "adapter_name": "universal",
        "config_json": {"respect_robots": False, "use_sitemap": False},
    }
    fake_settings = SimpleNamespace(
        max_pages_default=20,
        max_depth_default=2,
        delay_min=0.0,
        delay_max=0.0,
        verify_ssl=True,
        allow_insecure_tls=False,
        allow_local_domains=False,
        http_timeout=5.0,
        user_agent="test",
        image_hash_path=str(tmp_path / "phash.json"),
        image_phash_distance=6,
        max_ingest_per_run=5,
        llm_provider="stub",
        llm_fallback_provider="",
        llm_timeout=5.0,
        deepseek_api_key="",
    )
    stats = crawler.run_source(fake_settings, source, deadline=time.monotonic() - 1.0)
    assert stats.budget_yield is True
    assert state_calls and state_calls[-1]["budget_yield"] is True

    # 2. github_mai.run_github_source: истёкший deadline → budget_yield=True.
    gh_calls: list[dict] = []
    monkeypatch.setattr(github_mai.repository, "create_run", lambda *a, **k: 2)
    monkeypatch.setattr(github_mai.repository, "finish_run", lambda *a, **k: None)
    monkeypatch.setattr(
        github_mai.repository,
        "update_source_state",
        lambda sid, **kw: gh_calls.append(kw),
    )
    monkeypatch.setattr(github_mai.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(github_mai.repository, "institute_ids_by_number", lambda: {})
    monkeypatch.setattr(github_mai.repository, "teachers_surname_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "study_group_index", lambda: [])
    monkeypatch.setattr(github_mai.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(github_mai.repository, "material_counts_by_institute", lambda: {})
    monkeypatch.setattr(github_mai, "load_cache", lambda: {})
    monkeypatch.setattr(
        github_mai,
        "build_plan",
        lambda *a, **k: [
            github_mai.PlanEntry(
                full_name="org/repo1", owner="org", name="repo1", branch="main",
                description="МАИ", score=10.0, institute_number=8, course=1,
                files=[{"path": "lec.pdf", "kind": "doc"}],
            )
        ],
    )
    monkeypatch.setattr(
        github_mai,
        "_process_file",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("_process_file must yield before deadline")),
    )
    gh_stats = github_mai.run_github_source(
        SimpleNamespace(
            github_max_file_mb=50,
            max_ingest_per_run=10,
            tg_github_token="",
            image_hash_path=str(tmp_path / "gh_phash.json"),
            image_phash_distance=6,
            gh_max_images_per_group=4,
            gh_max_image_groups_per_repo=2,
            http_timeout=5.0,
            user_agent="test",
            verify_ssl=True,
            llm_provider="stub",
            llm_fallback_provider="",
            llm_timeout=5.0,
            deepseek_api_key="",
        ),
        {"id": 8, "adapter_name": "github_mai", "config_json": {}},
        checkpoint=str(tmp_path / "gh_ckpt.json"),
        deadline=time.monotonic() - 1.0,
    )
    assert gh_stats.budget_yield is True
    assert gh_calls and gh_calls[-1]["budget_yield"] is True

    # 3. scheduler.maybe_run_reviews: ограничивает max_pages и прокидывает deadline.
    captured_reviews: dict = {}
    from scraper import overnight as overnight_mod

    monkeypatch.setattr(
        overnight_mod,
        "run_overnight",
        lambda _s, **kw: captured_reviews.update(kw) or 0,
    )
    st_path = tmp_path / "rev_state.json"
    dl = time.monotonic() + 120.0
    scheduler.maybe_run_reviews(
        SimpleNamespace(
            reviews_sync_days=7,
            reviews_max_pages_per_tick=25,
            scheduler_state=str(st_path),
        ),
        deadline=dl,
    )
    assert captured_reviews.get("max_pages") == 25
    assert captured_reviews.get("deadline") == dl


def test_telegram_lock_released_before_publish_and_discovery(monkeypatch, tmp_path) -> None:
    lock_state = {"held": False}
    events: list[tuple[str, bool]] = []

    class _FakeGateway:
        def __init__(self, _settings):
            pass

        async def __aenter__(self):
            lock_state["held"] = True
            return self

        async def __aexit__(self, *_exc):
            lock_state["held"] = False

        async def resolve_chat(self, _ref):
            return SimpleNamespace(id=-1001234567890, megagroup=True, forum=False, title="MAI", username="mai_test")

        async def fetch_history(self, _entity, **_kw):
            from scraper.tg.types import KIND_TEXT, TgMessage

            return [
                TgMessage(
                    chat_id=-1001234567890,
                    chat_title="MAI",
                    chat_username="mai_test",
                    message_id=50,
                    text="Конспект лекции по общей физике " * 10,
                    kind=KIND_TEXT,
                )
            ]

    monkeypatch.setattr(telethon_mod, "TelegramGateway", _FakeGateway)
    monkeypatch.setattr(
        harvester,
        "TgIndexContext",
        lambda: SimpleNamespace(
            group_index=None, subject_index=None, teacher_index=None,
            subject_institute_map={}, institute_map={}, subject_map={},
        ),
    )
    monkeypatch.setattr(harvester, "ensure_tg_source", lambda *a, **k: 1)
    monkeypatch.setattr(
        harvester,
        "select_post",
        lambda *a, **k: (True, "", "guide"),
    )
    monkeypatch.setattr(
        harvester,
        "_publish",
        lambda *a, **k: events.append(("publish", lock_state["held"])) or "ingested",
    )
    from scraper import discovery as discovery_mod

    monkeypatch.setattr(
        discovery_mod,
        "scan_tg_posts",
        lambda *a, **k: events.append(("scan_tg_posts", lock_state["held"])) or [],
    )
    cfg = SimpleNamespace(
        tg_auth_problems=lambda: [],
        tg_max_file_bytes=10 * 1024 * 1024,
        tg_photo_series_minutes=12,
        tg_max_photo_pages=40,
        tg_staging_dir=str(tmp_path / "staging"),
        image_hash_path=str(tmp_path / "tg_phash.json"),
        image_phash_distance=6,
        tg_delay_min=0.0,
        tg_delay_max=0.0,
    )
    report = asyncio.run(
        harvester.sync_tg_channels(
            cfg,
            channels=["@mai_test"],
            dry_run=False,
            checkpoint_path=tmp_path / "tg_ckpt.json",
            chats_path=tmp_path / "tg_chats.txt",
        )
    )
    assert report["ready"] is True
    assert ("publish", False) in events, f"publish ran while telegram.lock was held: {events}"
    assert ("scan_tg_posts", False) in events, f"scan_tg_posts ran while telegram.lock was held: {events}"


def test_autoheal_transient_error_preserves_retry_and_cleanliness(monkeypatch) -> None:
    retried: list[int] = []
    marked_dirty: list[int] = []
    monkeypatch.setattr(autoheal.repository, "increment_heal_retry", lambda ids: retried.extend(ids) or len(ids))
    monkeypatch.setattr(autoheal.repository, "set_markup_quality", lambda ids, q: marked_dirty.extend(ids) if q == "dirty" else None)

    # 1. Watchdog: 503 от backend не инкрементирует retry и прерывает батч после 3 сбоев подряд.
    monkeypatch.setattr(autoheal.repository, "fail_exhausted_stuck_processing", lambda **_k: [])
    monkeypatch.setattr(
        autoheal.repository,
        "stuck_processing_materials",
        lambda **_k: [{"id": i} for i in range(1, 10)],
    )
    post_calls = {"n": 0}

    def _boom_503(_s, _mid):
        post_calls["n"] += 1
        raise httpx.ConnectError("backend down")

    monkeypatch.setattr(autoheal, "_post_reprocess", _boom_503)
    wd = autoheal.run_processing_watchdog(SimpleNamespace(ingest_url="http://x/internal/ingest/material", ingest_token="t"))
    assert wd["requeued"] == 0 and retried == [] and post_calls["n"] == 3

    # 2. autoheal_fast: транзиентный сбой LLM не сжигает retry и не помечает dirty.
    monkeypatch.setattr(
        autoheal.repository,
        "autoheal_candidates",
        lambda **_k: [{"id": 77, "title": "Непонятный документ", "subject_id": None, "heal_retry_count": 0}],
    )
    monkeypatch.setattr(autoheal.repository, "tree_reference_data", lambda: {"subjects": [], "groups": [], "teachers": []})
    monkeypatch.setattr(autoheal.repository, "material_chunk_heads", lambda _ids: {77: ""})
    monkeypatch.setattr(autoheal.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(autoheal, "run_processing_watchdog", lambda *a, **k: {"errors": 0})
    monkeypatch.setattr(autoheal, "run_vision_audit", lambda *a, **k: {"errors": 0})
    monkeypatch.setattr(autoheal, "run_ugc_pending_audit", lambda *a, **k: {"errors": 0})

    from scraper.ai import client as ai_client_mod
    from scraper.ai import budget as ai_budget_mod

    monkeypatch.setattr(ai_budget_mod, "snapshot", lambda _s: {})
    monkeypatch.setattr(ai_budget_mod, "log_cycle_summary", lambda *a, **k: None)

    class _TransientAI:
        def __init__(self, _s):
            self.last_call_transient = True
            self.last_call_ok = False

    monkeypatch.setattr(ai_client_mod, "DeepSeekJSON", _TransientAI)
    monkeypatch.setattr(autoheal, "_llm_repair_material", lambda *a, **k: {})

    fast = autoheal.run_autoheal_fast(SimpleNamespace(), dry_run=False)
    assert fast["processed"] == 0
    assert fast["transient_skipped"] == 1
    assert retried == []
    assert marked_dirty == []


def test_crawler_web_images_use_classifier_and_quarantine(monkeypatch, tmp_path) -> None:
    captured_ingest: dict = {}
    captured_queue: dict = {}
    monkeypatch.setattr(crawler, "collect_image_links", lambda *a, **k: ["https://mai.ru/phys/lec1.jpg"])
    monkeypatch.setattr(crawler, "has_edu_marker", lambda *a, **k: True)
    monkeypatch.setattr(crawler, "looks_like_edu_text", lambda *a, **k: True)

    from contextlib import contextmanager

    @contextmanager
    def _fake_download(*_a, **_k):
        yield SimpleNamespace(size=20000, tmp=io.BytesIO(b"\xff\xd8\xff" + b"0" * 20000))

    monkeypatch.setattr(crawler, "download_attachment", _fake_download)
    monkeypatch.setattr(crawler, "image_problem", lambda *a, **k: ({}, ""))
    monkeypatch.setattr(crawler, "photos_to_pdf", lambda *a, **k: b"%PDF-1.4 fake")
    monkeypatch.setattr(crawler.repository, "insert_queue_item", lambda row: captured_queue.update(row) or 55)
    monkeypatch.setattr(crawler.repository, "mark_item_ingested", lambda *a, **k: None)

    from scraper.pipeline import materials as mat_mod

    monkeypatch.setattr(mat_mod, "wait_for_worker_slot", lambda *a, **k: 0)
    monkeypatch.setattr(mat_mod, "ingest_file", lambda _s, **kw: captured_ingest.update(kw) or {"material_id": 99})

    class _FakeMatcher:
        def match_free(self, *_args):
            return {"subject_id": 12, "canonical_subject": "Общая физика", "confidence": 0.85, "mode": "exact"}

    ctx = SimpleNamespace(
        settings=SimpleNamespace(
            max_ingest_per_run=5,
            web_max_images_per_page=10,
            image_hash_path=str(tmp_path / "img.json"),
            image_phash_distance=6,
            image_min_bytes=1024,
            image_min_side=200,
        ),
        source_id=1,
        run_id=1,
        ingested=0,
        deadline=None,
        image_phash=None,
        anonymize_student=True,
        matcher=_FakeMatcher(),
        default_institute_id=8,
        institute_map={8: 8},
        subject_map={"Общая физика": 12},
        stats=crawler.RunStats(),
        resolve_institute_id=lambda cls: 8,
    )
    page = SimpleNamespace(final_url="https://mai.ru/phys/lections", title="Лекция по физике", soup=None)
    crawler._handle_page_images(ctx, None, page, "Лекция по общей физике " * 20, {"collect_images": True})

    assert captured_queue["moderation_status"] == "pending"
    assert captured_queue["ai_classification"]["canonical_subject"] != "new_subject"
    assert captured_queue["ai_classification"]["auto_approve"] is False
    assert captured_ingest["discipline"] == "Общая физика"
    assert captured_ingest["db_type"] == "lecture"
    assert captured_ingest["quarantine_raw"] is True
    assert "photo-material" in captured_ingest["tags"]


def test_telethon_rpc_lock_and_reconnect() -> None:
    calls: list[str] = []

    class _FakeClient:
        def __init__(self):
            self.n = 0

        async def disconnect(self):
            calls.append("disconnect")

        async def connect(self):
            calls.append("connect")

        async def is_user_authorized(self):
            calls.append("is_user_authorized")
            return True

    gw = telethon_mod.TelegramGateway(
        SimpleNamespace(tg_delay_min=0.0, tg_delay_max=0.0, tg_lock_wait_seconds=1),
        client=_FakeClient(),
    )
    assert isinstance(gw._rpc_lock, asyncio.Lock)
    assert limiter.is_transient(type("SecurityError", (Exception,), {})()) is True

    async def _run():
        await gw._reconnect()
        # Сериализация двух конкурентных RPC через _rpc_lock.
        overlap = {"active": 0, "max": 0}

        async def _op():
            overlap["active"] += 1
            overlap["max"] = max(overlap["max"], overlap["active"])
            await asyncio.sleep(0.02)
            overlap["active"] -= 1
            return "ok"

        await asyncio.gather(gw.call(_op, "a"), gw.call(_op, "b"))
        assert overlap["max"] == 1

    asyncio.run(_run())
    assert calls == ["disconnect", "connect", "is_user_authorized"]


def test_compose_ram_budget_and_db_shm_size() -> None:
    root = _repo_root()
    if root is None:
        return
    dev_text = (root / "docker-compose.yml").read_text(encoding="utf-8")
    prod_text = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "shm_size: 256m" in dev_text
    assert "shm_size: 256m" in prod_text

    active_services = ("db", "redis", "minio", "backend", "worker", "worker-bulk", "frontend", "bot", "scraper")
    total_mib = 0.0
    for svc in active_services:
        m = re.search(rf"\n  {re.escape(svc)}:\n(.*?)(?=\n  [a-zA-Z0-9_-]+:\n|\nvolumes:\n|\Z)", dev_text, re.DOTALL)
        assert m, f"Сервис {svc} не найден в docker-compose.yml"
        mem = re.search(r"^\s+mem_limit:\s*(\S+)", m.group(1), re.MULTILINE)
        assert mem, f"mem_limit не задан для {svc}"
        total_mib += _parse_mem_mib(mem.group(1))
    assert total_mib <= 7782.4, f"Сумма dev mem_limit превышает 7.6 GiB: {total_mib:.1f} MiB"


def test_censorship_pamp_word_boundary() -> None:
    assert core_censor.check_text("Рецепт борща с пампушками").action == "allow"
    assert core_censor.check_text("пампушка").action == "allow"
    for blocked in ("крипто памп сигнала", "памп и дамп", "пампинг монеты", "крипта памп сигнал x100"):
        assert core_censor.check_text(blocked).action == "reject", blocked
