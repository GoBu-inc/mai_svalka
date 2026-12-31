"""Регрессионные тесты Package A.4 (B4.1–B4.7) + И14 + budget.vision_yuan в scraper."""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

SCRAPER_DIR = Path(__file__).resolve().parents[1]
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from mai_common import ssrf_core  # noqa: E402
from scraper import crawler  # noqa: E402
from scraper.adapters import github_consts, mai_ppc, mai_structure_discovery, teacher_reviews  # noqa: E402
from scraper.ai import budget as ai_budget, prompts as ai_prompts, schemas as ai_schemas  # noqa: E402
from scraper.extract import urls as scraper_urls  # noqa: E402
from scraper.http import health as scraper_health  # noqa: E402
from scraper.adapters.base import ReviewItem  # noqa: E402
from scraper.pipeline import reviews as reviews_pipeline  # noqa: E402
from scraper.repository import schedule_repo, sources_repo, teachers_repo  # noqa: E402
from scraper.tg import collector as tg_collector, telethon as tg_telethon, telethon_io  # noqa: E402


def test_b4_1_schedule_repo_uuid_redirects_and_coalesce() -> None:
    assert schedule_repo._valid_uuid_str("not-a-uuid") is None
    assert schedule_repo._valid_uuid_str("12345678-1234-5678-1234-567812345678") == "12345678-1234-5678-1234-567812345678"

    sql_log: list[str] = []

    class _FakeDb:
        def execute(self, stmt, params=None):  # noqa: ANN001
            s = " ".join(str(stmt).split())
            sql_log.append(s)
            if "SELECT COALESCE(sr.canonical_subject_id, s.id)" in s:
                return SimpleNamespace(first=lambda: (77,))
            if "SELECT id FROM teachers WHERE schedule_guid" in s:
                return SimpleNamespace(first=lambda: None)
            if "SELECT id FROM teachers WHERE normalized_name = :n" in s:
                return SimpleNamespace(all=lambda: [])
            if "INSERT INTO teachers" in s:
                return SimpleNamespace(first=lambda: (501,))
            if "SELECT id FROM study_groups WHERE code = :code" in s:
                return SimpleNamespace(first=lambda: None)
            return SimpleNamespace(first=lambda: None, all=lambda: [])

    @contextmanager
    def _fake_session():
        yield _FakeDb()

    with patch.object(schedule_repo, "session", _fake_session):
        sid, created = schedule_repo.upsert_schedule_subject("Физика")
        assert sid == 77 and created is False
        assert "subject_redirects" in sql_log[0]

        tid, status = schedule_repo.resolve_schedule_teacher(
            full_name="Иванов Иван Иванович",
            guid="12345678-1234-5678-1234-567812345678",
            official_url="https://mai.ru/t/1",
        )
        assert tid == 501 and status == "created"
        assert any("COALESCE(teachers.schedule_guid, EXCLUDED.schedule_guid)" in s for s in sql_log)

        cnt = schedule_repo.merge_group_schedule_links("М8О-101Б-24", [{"subject_id": 1, "teacher_id": None}], count_new=True)
        assert cnt == 0


def test_b4_2_async_rwlock_cancellation_safe() -> None:
    async def _run() -> None:
        lock = telethon_io._AsyncRWLock()
        await lock.acquire_read()
        writer_task = asyncio.create_task(lock.acquire_write())
        await asyncio.sleep(0.02)
        writer_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer_task
        assert lock._writers_waiting == 0
        assert lock.writer_active is False
        # Новый читатель не должен зависнуть из-за отменённого писателя
        await asyncio.wait_for(lock.acquire_read(), timeout=1.0)
        assert lock.readers == 2
        lock.release_read_sync()
        lock.release_read_sync()
        assert lock.readers == 0

    asyncio.run(_run())


def test_b4_4_github_limits_due_sources_and_health_503() -> None:
    assert github_consts.DEFAULT_MAX_PER_REPO == 80

    captured: list[tuple[str, dict]] = []

    class _FakeDb:
        def execute(self, stmt, params=None):  # noqa: ANN001
            captured.append((" ".join(str(stmt).split()), dict(params or {})))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))

    @contextmanager
    def _fake_session():
        yield _FakeDb()

    with patch.object(sources_repo, "session", _fake_session):
        sources_repo.due_sources(limit=5, adapters=["gitlab_mai"])
    assert "lower(adapter_name) = ANY(CAST(:adapters AS text[]))" in captured[0][0]
    assert captured[0][1]["adapters"] == ["gitlab_mai"]

    # Health server возвращает HTTP 503 при dead loop
    srv = scraper_health.start_health_server(
        0,
        state_provider=lambda: {
            "loops_started": True,
            "tg_loop_alive": True,
            "github_loop_alive": False,
            "web_loop_alive": True,
        },
        ping_db=lambda: True,
    )
    try:
        port = srv.server_address[1]
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0)
        assert exc_info.value.code == 503
        body = json.loads(exc_info.value.read().decode("utf-8"))
        assert body["loops_ok"] is False and body["loops_error"] == "github_loop_dead"
    finally:
        srv.shutdown()
        srv.server_close()


def test_b4_5_telethon_receive_updates_and_partial_unlink(tmp_path: Path) -> None:
    from scraper.settings import get_settings

    gw_default = tg_telethon.TelegramGateway(get_settings())
    assert gw_default._receive_updates is False

    # collector.listen создаёт TelegramGateway с receive_updates=True
    assert "receive_updates=True" in Path(tg_collector.__file__).read_text(encoding="utf-8")

    # download_media_with_watchdog удаляет недокачанный partial файл при timeout даже при st_size > 0
    partial_path = tmp_path / "partial.bin"

    class _SlowClient:
        async def download_media(self, _raw, file=None, progress_callback=None):  # noqa: ANN001
            Path(file).write_bytes(b"partial-bytes")
            if progress_callback:
                progress_callback(13, 1000)
            await asyncio.sleep(5.0)
            return file

    async def _run_timeout() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await telethon_io.download_media_with_watchdog(
                _SlowClient(), object(), partial_path, total_timeout=0.05, zero_byte_timeout=1.0
            )

    asyncio.run(_run_timeout())
    assert not partial_path.exists()


def test_b4_6_signed_query_ctrl_and_nxdomain_base_host() -> None:
    assert ssrf_core.normalize_fetch_url("https://mai.ru/a\nb") == ""
    signed = "https://s3.example.com/file.pdf?X-Amz-Signature=AbC123%2B%2F&Expires=999"
    assert scraper_urls.fetch_url(signed) == signed
    assert scraper_urls.canonicalize_url(signed) == signed

    # NXDOMAIN внешнего домена (не base_host) НЕ морозит источник
    freeze_calls: list[str] = []
    source = {
        "id": 31,
        "name": "Кафедра 806",
        "base_url": "https://mai.ru/kaf806/",
        "source_type": "department",
        "adapter_name": "universal",
        "allowed_domains": ["mai.ru", "dead-external.invalid"],
        "config_json": {"respect_robots": False, "use_sitemap": False, "max_depth": 1},
    }

    class _FakeAdapter:
        name = "universal"
        config = source["config_json"]

        def seed_urls(self):
            return ["https://dead-external.invalid/files.html"]

        def should_follow(self, _u):
            return True

    def _fake_fetch(_client, url, _settings, **_kw):
        raise crawler.DnsResolutionError("nxdomain", host="dead-external.invalid", is_nxdomain=True)

    from scraper.settings import get_settings

    with (
        patch.object(crawler, "create_adapter", return_value=_FakeAdapter()),
        patch.object(crawler, "fetch_page", side_effect=_fake_fetch),
        patch.object(crawler, "_handle_nxdomain_freeze", side_effect=lambda *_a: freeze_calls.append("frozen")),
        patch.object(crawler.repository, "list_subjects", return_value=[]),
        patch.object(crawler.repository, "department_ids_by_code", return_value={}),
        patch.object(crawler.repository, "institute_ids_by_number", return_value={}),
        patch.object(crawler.repository, "subject_institute_ids", return_value={}),
        patch.object(crawler.repository, "create_run", return_value=1),
        patch.object(crawler.repository, "get_page", return_value=None),
        patch.object(crawler.repository, "finish_run"),
        patch.object(crawler.repository, "update_source_state"),
        patch("scraper.crawler_media.ingest_approved"),
    ):
        stats = crawler.run_source(get_settings(), source)
    assert freeze_calls == []
    assert stats.items_skipped == 1


def test_b4_7_reviews_inline_tags_and_structure_1201() -> None:
    html = (
        "<html><body>"
        "<h1><span>Иван</span> <span>Петр</span><b>ов</b></h1>"
        "<div class='rev'>Очень хороший преподаватель, всё понятно объясняет на лекциях!</div>"
        "<div class='rating'>Оценка: 4.5 из 5</div>"
        "<a href='#add'>добавить отзыв</a>"
        "</body></html>"
    )
    soup = BeautifulSoup(html, "lxml")
    adapter = teacher_reviews.TeacherReviewsAdapter(
        {
            "id": 1,
            "name": "Studzona",
            "base_url": "https://studzona.com/",
            "allowed_domains": ["studzona.com"],
            "config_json": {
                "page_teacher_selector": "h1",
                "page_teacher_name_order": "surname_last",
                "selectors": {"review_container": "body", "text": ".rev", "rating": ".rating"},
            },
        },
        SimpleNamespace(max_depth_default=2, default_crawl_interval=24, http_timeout=10),
    )
    assert not adapter._is_empty_reviews_card(soup)
    items = adapter.extract_reviews(soup, "https://studzona.com/teacher/1")
    assert len(items) == 1
    assert items[0].teacher_name == "Петров Иван"
    assert items[0].rating == 4.5

    m = mai_structure_discovery._DEPT_CODE_FROM_TEXT_RE.search("Кафедра 1206 Проектирование")
    assert m is not None and m.group(1) == "1206"


def test_i14_and_scraper_vision_yuan_budget(tmp_path: Path) -> None:
    assert mai_ppc._institute_by_department_code("1401") == 14
    assert mai_ppc._institute_by_department_code("1301") is None
    assert "1..12|14|null" in ai_prompts.CLASSIFIER_SCHEMA
    assert ai_schemas.MaterialClassification(institute_number=14).institute_number == 14
    assert ai_schemas.MaterialClassification(institute_number=13).institute_number is None

    # teachers_repo.ensure_department принимает 1401 и отклоняет 1301
    created_insts: list[int] = []

    class _DeptDb:
        def execute(self, stmt, params=None):  # noqa: ANN001
            s = " ".join(str(stmt).split())
            if "SELECT id FROM departments" in s:
                return SimpleNamespace(first=lambda: None)
            if "SELECT id FROM institutes WHERE number" in s:
                created_insts.append(int((params or {})["num"]))
                return SimpleNamespace(first=lambda: (14,))
            if "INSERT INTO departments" in s:
                return SimpleNamespace(first=lambda: (914,))
            return SimpleNamespace(first=lambda: None)

    @contextmanager
    def _dept_session():
        yield _DeptDb()

    with patch.object(teachers_repo, "session", _dept_session):
        assert teachers_repo.ensure_department("1301") is None
        assert teachers_repo.ensure_department("1401") == 914
    assert created_insts == [14]

    # scraper ai_budget.record_usage(..., kind="vision") пишет vision_yuan
    cfg = SimpleNamespace(
        redis_url="",
        llm_budget_state=str(tmp_path / "scraper_budget.json"),
        deepseek_price_cache_hit_per_m=0.1,
        deepseek_price_input_per_m=1.0,
        deepseek_price_output_per_m=4.0,
    )
    res = ai_budget.record_usage(cfg, {"prompt_tokens": 1000, "completion_tokens": 500}, kind="vision")
    assert res["vision_yuan"] > 0 and res["vision_yuan"] == res["yuan"]
    snap = ai_budget.snapshot(cfg)
    assert snap["vision_yuan"] == res["vision_yuan"]


def test_save_reviews_masks_contacts_before_upsert_and_hash() -> None:
    captured: list[dict] = []
    refreshed: list[int] = []
    item = ReviewItem(
        teacher_name="Иванов Иван Иванович",
        text=(
            "Хороший преподаватель, пишите мне на student@example.com, "
            "тел +7 (916) 123-45-67 или в тг @student_nick"
        ),
        url="https://mai-sten.online/prepods/08/ivanov",
        department_code="806",
    )
    with (
        patch.object(reviews_pipeline, "find_or_create_teacher", return_value=42),
        patch.object(
            reviews_pipeline.repository,
            "upsert_review",
            side_effect=lambda payload: captured.append(dict(payload)) or 1,
        ),
        patch.object(
            reviews_pipeline.repository,
            "refresh_review_stats",
            side_effect=lambda tid: refreshed.append(tid),
        ),
    ):
        saved = reviews_pipeline.save_reviews([item], source_id=10, department_map={"806": 8})

    assert saved == 1
    assert refreshed == [42]
    assert len(captured) == 1
    raw_text = captured[0]["raw_text"]
    assert "student@example.com" not in raw_text
    assert "916" not in raw_text and "123-45-67" not in raw_text
    assert "@student_nick" not in raw_text
    assert captured[0]["review_hash"] == reviews_pipeline.review_hash(
        source_url=item.url,
        teacher_name=item.teacher_name,
        text=raw_text,
        review_date=item.review_date,
        teacher_id=42,
    )


def test_meta_blocks_text_after_preserves_inline_spaces_and_review_hash_punct() -> None:
    from scraper.teachers.stats import normalize_review_text, review_hash

    html = (
        "<html><body>"
        "<h1>Иван Петрович Иванов</h1>"
        "<small><b>Автор:</b> студент, <b>Опубликовано:</b> 2024-05-10</small>"
        "Отличный курс по <i>Analog Devices </i>и<a href='/x'> Texas</a> Instruments! "
        "Разбирали <i>элемент </i>Якоби и вселенную <font>Гарри </font>Поттера "
        "на <font> «ПиКасе» </font>. <b>Петр</b><b>ов</b> тоже хвалил."
        "<p>Второй абзац без склейки.</p>"
        "<hr>"
        "</body></html>"
    )
    soup = BeautifulSoup(html, "lxml")
    adapter = teacher_reviews.TeacherReviewsAdapter(
        {
            "id": 2,
            "name": "MAI-Sten",
            "base_url": "https://mai-sten.online/",
            "allowed_domains": ["mai-sten.online"],
            "config_json": {
                "review_mode": "meta_blocks",
                "page_teacher_selector": "h1",
                "page_teacher_name_order": "surname_last",
            },
        },
        SimpleNamespace(max_depth_default=2, default_crawl_interval=24, http_timeout=10),
    )
    items = adapter.extract_reviews(soup, "https://mai-sten.online/prepods/08/ivanov")
    assert len(items) == 1
    txt = items[0].text
    assert "Analog Devices и Texas" in txt
    assert "DevicesиTexas" not in txt
    assert "элемент Якоби" in txt
    assert "элементЯкоби" not in txt
    assert "Гарри Поттера" in txt
    assert "ГарриПоттера" not in txt
    assert "на «ПиКасе»" in txt
    assert "Петров тоже хвалил." in txt
    assert "хвалил. Второй абзац" in txt

    # Форматирование пробелов вокруг знаков препинания и кавычек не должно менять review_hash
    t_old = "Карлсон . Вёл ( Курируемых. — ред. ) лабы на « ПиКасе » , ПЗ 1 , ПЗ 2 ."
    t_new = "Карлсон. Вёл (Курируемых. — ред.) лабы на «ПиКасе», ПЗ 1, ПЗ 2."
    assert normalize_review_text(t_old) == normalize_review_text(t_new)
    h_old = review_hash(source_url="https://mai-sten.online/t/1", teacher_name="Иванов", text=t_old, teacher_id=10)
    h_new = review_hash(source_url="https://mai-sten.online/t/1", teacher_name="Иванов", text=t_new, teacher_id=10)
    assert h_old == h_new
    assert normalize_review_text('«„ Ока “» и " тест " / vr -очки') == normalize_review_text('«„Ока“» и "тест"/vr-очки')
