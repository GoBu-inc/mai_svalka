"""Тесты Фазы F.3: устойчивость ядра scraper (SCR-002..011).

Офлайн: без сети, БД и без траты DeepSeek-бюджета.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

from scraper import classify_index, fetching, locks, maintenance, ssrf
from scraper.ai import classifier, profiler
from scraper.ai.prompts import build_classifier_system, build_profiler_system
from scraper.pipeline import staged
from scraper.settings import get_settings
from scraper.teachers.normalize import normalize_fio


# --- 1. SCR-002: SubjectMatcher (1654+ предметов), classify_material, profiler ---


def test_subject_matcher_compact_prompt_classify_and_profiler_bio() -> None:
    subjects = [
        {
            "id": idx,
            "canonical_name": f"Абстрактная дисциплина {idx:04d}",
            "aliases": [f"алиас {idx:04d}", f"курс_{idx}"],
        }
        for idx in range(1, 1655)
    ]
    subjects[1600] = {
        "id": 1601,
        "canonical_name": "Ядерные ракетные двигатели",
        "aliases": ["ярд", "ядерные двигатели"],
    }

    matcher = classifier.SubjectMatcher(subjects)
    assert len(matcher.reference) <= 25
    sys_prompt = build_classifier_system(matcher.reference)
    assert len(sys_prompt) < 5000

    settings = replace(get_settings(), llm_provider="stub")
    # 1) Бесплатные правила: subject_id должен заполниться.
    res_free = classifier.classify_material(
        ai=SimpleNamespace(last_call_ok=True),  # type: ignore[arg-type]
        settings=settings,
        matcher=matcher,
        url="https://mai.ru/files/yard.pdf",
        page_title="Ядерные ракетные двигатели",
        anchor_text="Конспект по ЯРД",
        filename="yard_lecture.pdf",
        mime="application/pdf",
        size_bytes=50_000,
        page_markdown="Лекция по курсу ядерные ракетные двигатели.",
    )
    assert res_free["subject_id"] == 1601
    assert res_free["classification_source"] == "rules"

    # 2) Через мок DeepSeek: subject_id должен резолвиться через matcher.subject_id_for.
    class _FakeAI:
        last_call_ok = True

        def complete_json(self, system_prompt: str, user_prompt: str, stub: dict) -> dict:
            assert len(system_prompt) < 5000
            return {
                "is_educational": True,
                "confidence": 0.88,
                "material_type": "конспект",
                "canonical_subject": "Абстрактная дисциплина 1200",
                "new_subject_suggestion": None,
                "course": 3,
                "institute_number": 8,
                "teacher_name": None,
                "clean_title": "Конспект по редкой дисциплине",
            }

    res_llm = classifier.classify_material(
        ai=_FakeAI(),  # type: ignore[arg-type]
        settings=settings,
        matcher=matcher,
        url="https://example.org/unknown_file.pdf",
        page_title="Неизвестный файл",
        anchor_text="материал",
        filename="file_123.pdf",
        mime="application/pdf",
        size_bytes=30_000,
        page_markdown="Специальный текст без названия предмета в имени файла.",
    )
    assert res_llm["subject_id"] == 1200
    assert res_llm["classification_source"] == "deepseek"

    # 3) Профилировщик учитывает релевантность bio, а не алфавитный срез [:40] на «А».
    captured_prompts: dict[str, str] = {}

    class _ProfilerAI:
        available = False
        last_call_ok = True
        settings = get_settings()

        def complete_json(self, system_prompt: str, user_prompt: str, stub: dict) -> dict:
            captured_prompts["system"] = system_prompt
            captured_prompts["user"] = user_prompt
            return {
                "teaching_style": "практик",
                "strictness_score": 3.5,
                "requirements_summary": "Сдавать лабы вовремя.",
                "exam_tips": "Выучить теорию ЯРД.",
                "ai_assistant_instructions": ["Поясняй формулы."],
                "nicknames": [],
                "subjects": ["Ядерные ракетные двигатели"],
                "confidence": 0.8,
            }

    prof = profiler.build_profile(
        _ProfilerAI(),  # type: ignore[arg-type]
        full_name="Тестов Тест Тестович",
        department_code="202",
        academic_degree="доцент",
        bio="Ведёт курс Ядерные ракетные двигатели и проектирование энергетических установок.",
        reviews=[{"raw_text": "Хорошо объясняет ядерные ракетные двигатели.", "rating": 5}],
        subjects=[s["canonical_name"] for s in subjects],
    )
    assert prof is not None
    assert "Ядерные ракетные двигатели" in captured_prompts["user"]
    assert len(build_profiler_system(matcher.reference)) < 5000


# --- 2. SCR-005: staged.py backoff 5 попыток + allow_profanity_override --------


def test_staged_backoff_five_failures_and_profanity_override(monkeypatch, tmp_path: Path) -> None:
    rel = "incoming/retry/doc.txt"
    fpath = tmp_path / rel
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text("Лекция по дифференциальным уравнениям, задача Коши.", encoding="utf-8")

    state_item = {
        "id": 404,
        "title": "Лекция по матану",
        "filename": "doc.txt",
        "mime_type": "text/plain",
        "file_sha256": "c" * 64,
        "payload_json": {"staging_path": rel},
        "ai_classification": {"manual_override": {"canonical_subject": "Математический анализ"}},
    }
    retries: list[dict] = []
    failed_marks: list[tuple[int, str]] = []
    ingest_flags: list[tuple[bool, bool]] = []

    monkeypatch.setattr(staged.repository, "approved_staged_items", lambda limit=3: [state_item])
    monkeypatch.setattr(
        staged.repository,
        "record_staged_retry",
        lambda iid, *, attempts, next_retry_at, note=None: (
            retries.append({"attempts": attempts, "next_retry_at": next_retry_at, "note": note}),
            state_item["payload_json"].update(
                {"ingest_attempts": attempts, "next_retry_at": next_retry_at.isoformat()}
            ),
        ),
    )
    monkeypatch.setattr(
        staged.repository,
        "mark_item_failed",
        lambda iid, note: failed_marks.append((iid, note)),
    )
    monkeypatch.setattr(staged.repository, "set_moderation_status", lambda *a, **k: None)

    def _fail_ingest(*_a, **kwargs):
        ingest_flags.append(
            (bool(kwargs.get("allow_profanity_override")), bool(kwargs.get("manual_override")))
        )
        return None

    monkeypatch.setattr(staged, "ingest_file", _fail_ingest)
    settings = replace(get_settings(), tg_staging_dir=str(tmp_path), tg_staging_max_mb=100)

    for attempt_no in range(1, 5):
        before = datetime.now(timezone.utc)
        done = staged.ingest_approved_staged(settings, limit=5)
        assert done == 0
        assert len(retries) == attempt_no
        assert retries[-1]["attempts"] == attempt_no
        assert retries[-1]["next_retry_at"] > before
        assert fpath.exists()
        assert failed_marks == []

    # 5-я ошибка переводит элемент в failed и удаляет staging-файл.
    done5 = staged.ingest_approved_staged(settings, limit=5)
    assert done5 == 0
    assert len(retries) == 4
    assert len(failed_marks) == 1 and failed_marks[0][0] == 404
    assert "5 попыток" in failed_marks[0][1]
    assert not fpath.exists()
    assert ingest_flags == [(True, True)] * 5


# --- 3. SCR-006: classify_index (_INSTITUTE_FOLDER_RE) & normalize_fio --------


def test_classify_index_and_normalize_fio() -> None:
    for false_positive in (
        "упражнения 4.1.1 и 4.1.2",
        "проекций и 3D",
        "билеты 14 и 6",
        "главы 1 и 2.pdf",
    ):
        assert classify_index.detect_institute_number(false_positive) is None, false_positive

    assert classify_index.detect_institute_number("И-8/labs/lr1.pdf") == 8
    assert classify_index.detect_institute_number("Институт №3/матан.pdf") == 3

    assert normalize_fio("Республика Бурятия") is None
    assert normalize_fio("Алексея Аркадьевича") is None
    valid = normalize_fio("Чечиков А.Б.")
    assert valid is not None and valid.normalized_name == "чечиков аб"


# --- 4. SCR-007: FileLock(reentrant=True) из 2 потоков & update_state из 4 потоков


def test_file_lock_thread_safety_and_concurrent_update_state(tmp_path: Path) -> None:
    lock_file = tmp_path / "pipeline.lock"
    barrier = threading.Event()
    release_event = threading.Event()
    results: dict[str, bool] = {}

    def _holder():
        outer = locks.FileLock(lock_file, reentrant=True, timeout=0.0)
        assert outer.acquire() is True
        inner = locks.FileLock(lock_file, reentrant=True, timeout=0.0)
        assert inner.acquire() is True  # реентрантный внутри того же потока
        barrier.set()
        release_event.wait(timeout=3.0)
        inner.release()
        # После внутреннего release лок всё ещё удерживается этим потоком.
        probe = locks.FileLock(lock_file, reentrant=False, timeout=0.0)
        assert probe.acquire() is False
        outer.release()

    def _contender():
        assert barrier.wait(timeout=3.0)
        other = locks.FileLock(lock_file, reentrant=True, timeout=0.0)
        results["while_held"] = other.acquire()
        release_event.set()
        deadline = time.monotonic() + 3.0
        acquired_after = False
        while time.monotonic() < deadline:
            if other.acquire(timeout=0.05):
                acquired_after = True
                other.release()
                break
            time.sleep(0.02)
        results["after_release"] = acquired_after

    t1 = threading.Thread(target=_holder)
    t2 = threading.Thread(target=_contender)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert results == {"while_held": False, "after_release": True}

    # Конкурентный maintenance.update_state из 4 потоков без потери ключей и FileNotFoundError.
    state_file = tmp_path / "scheduler_state.json"
    errors: list[Exception] = []

    def _worker(idx: int):
        try:
            for step in range(8):
                maintenance.update_state(
                    state_file,
                    lambda st, i=idx, s=step: {**st, f"k_{i}_{s}": i * 100 + s},
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors, f"Ошибки при конкурентном update_state: {errors}"
    final_state = maintenance.read_state(state_file)
    assert len(final_state) == 32
    for i in range(4):
        for s in range(8):
            assert final_state[f"k_{i}_{s}"] == i * 100 + s


# --- 5. SCR-011: RobotsCache fail-closed, stream=True, SSRF FORBIDDEN_HOSTS, trust_env


def test_fetching_and_ssrf_hardening(monkeypatch) -> None:
    for forbidden in ("pgbouncer", "ml-service", "redis-cache"):
        assert forbidden in ssrf.FORBIDDEN_HOSTS
        assert ssrf.url_is_forbidden(f"http://{forbidden}:8000/ping", resolve_dns=False) is True

    settings = replace(get_settings(), verify_ssl=False, allow_local_domains=False)
    with fetching.make_client(settings) as cli:
        assert cli.trust_env is False

    # RobotsCache: > 3 редиректов -> fail-closed (allowed == False).
    monkeypatch.setattr(fetching, "assert_public_url", lambda *a, **k: "https://example.edu/robots.txt")

    def _robots_redirect(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.params.get("hop", "0"))
        return httpx.Response(
            302,
            headers={"Location": f"https://example.edu/robots.txt?hop={hop + 1}"},
        )

    with httpx.Client(transport=httpx.MockTransport(_robots_redirect)) as rc_client:
        robots = fetching.RobotsCache(rc_client, "TestBot", ttl_seconds=60.0)
        assert robots.allowed("https://example.edu/materials/1.pdf") is False
        # Повторный запрос берёт закэшированный Disallow: /
        assert robots.allowed("https://example.edu/other") is False

    # stream=True: ответ > MAX_PAGE_BYTES обрывается до чтения всего тела.
    chunks_pulled = {"count": 0}

    class _OversizedStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(100):
                chunks_pulled["count"] += 1
                yield b"X" * 100_000

    def _huge_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            stream=_OversizedStream(),
        )

    with httpx.Client(transport=httpx.MockTransport(_huge_handler)) as big_client:
        page = fetching.fetch_page(
            big_client,
            "https://example.edu/huge.html",
            replace(get_settings(), allow_local_domains=True),
            retries=1,
        )
    assert page is None
    # MAX_PAGE_BYTES = 5 MiB => 53 чанка по 100 KB достаточно для прерывания (< 100).
    assert chunks_pulled["count"] < 100
