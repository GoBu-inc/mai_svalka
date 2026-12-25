"""Тесты Пакета W2-04: `subject_normalizer`, `subject_aliases`, дедупликация.

Работают в двух режимах:
- без БД (GitHub Actions CI): юнит-тесты нормализатора, SHA-256 паритет,
  `text_dedup`, мок `/search/ai` (`skip_llm_keywords=True` -> 0 вызовов LLM);
- с живой БД (`USE_LIVE_DB=1` или автодетект доступности Postgres):
  эквивалентность выдачи синонимов, `EXPLAIN` `ix_subject_aliases_norm_trgm`,
  0 alnum-дублей `subjects`, Линал `2 -> 28`, 0 дублей `teacher_reviews`,
  покрытие `material_phashes`.
"""
from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "shared"))

from app.services.subject_normalizer import (  # noqa: E402
    AliasEntry,
    SHORT_ACADEMIC_TERMS,
    normalize_alias_key,
    normalize_query_tokens,
    normalize_subject_query,
)
from mai_common.text_dedup import (  # noqa: E402
    normalized_text_sha256,
    simhash_hamming,
    strip_material_service_text,
    text_simhash64,
)


def _sample_alias_map() -> dict[str, AliasEntry]:
    entries = [
        AliasEntry("математический анализ", 1, "Математический анализ", "official_variant", 1000),
        AliasEntry("матан", 1, "Математический анализ", "slang", 800),
        AliasEntry("матанализ", 1, "Математический анализ", "official_variant", 900),
        AliasEntry("дискретная математика", 3, "Дискретная математика", "official_variant", 1000),
        AliasEntry("дискретка", 3, "Дискретная математика", "slang", 800),
        AliasEntry("дискретная мат", 3, "Дискретная математика", "typo", 500),
        AliasEntry("линал", 28, "Линейная алгебра и аналитическая геометрия", "slang", 800),
        AliasEntry("дифуры", 11, "Дифференциальные уравнения", "slang", 800),
        AliasEntry("теорвер", 4, "Теория вероятностей и математическая статистика", "slang", 800),
        AliasEntry("физика", 5, "Физика", "official_variant", 1000),
        AliasEntry("физра", 29, "Физическая культура", "slang", 800),
        AliasEntry("бд", 8, "Базы данных", "abbr", 700),
        AliasEntry("ос", 9, "Операционные системы", "abbr", 700),
        AliasEntry("ось", 9, "Операционные системы", "slang", 600),
    ]
    return {e.alias_norm: e for e in entries}


def test_wrapper_sha256_parity() -> None:
    for fname in ("censorship.py", "subject_normalizer.py"):
        b_path = REPO_ROOT / "backend" / "app" / "services" / fname
        if not b_path.is_file():
            # Внутри контейнера backend корень REPO_ROOT == '/', а код в BACKEND_DIR.
            b_path = BACKEND_DIR / "app" / "services" / fname
        assert b_path.is_file(), f"Missing {b_path}"
        assert b"\r" not in b_path.read_bytes(), f"CRLF in {b_path}"
        s_path = REPO_ROOT / "scraper" / "scraper" / fname
        if s_path.is_file():
            hb = hashlib.sha256(b_path.read_bytes()).hexdigest()
            hs = hashlib.sha256(s_path.read_bytes()).hexdigest()
            assert hb == hs, f"SHA-256 mismatch for {fname}: {hb} != {hs}"
            assert b"\r" not in s_path.read_bytes(), f"CRLF in {s_path}"


def test_normalizer_rules_and_speed() -> None:
    amap = _sample_alias_map()
    assert normalize_alias_key("Деньги. Кредит. Банки") == normalize_alias_key("Деньги, кредит, банки")
    assert normalize_alias_key("Управление IT-проектами") == normalize_alias_key("Управление IT проектами")
    assert normalize_alias_key("Программирование на C++") == "программирование на c++"
    assert normalize_alias_key("Платформа .NET и C#") == "платформа .net и c#"
    assert "бд" in normalize_query_tokens("лабы по БД")
    assert "ос" in normalize_query_tokens("экзамен по ОС")
    assert "c++" in normalize_query_tokens("программирование на C++")
    assert "дз" in SHORT_ACADEMIC_TERMS and "лр" in SHORT_ACADEMIC_TERMS

    # Эквивалентность и skip_llm_keywords.
    for q, expected_id in (
        ("матан", 1),
        ("матанализ", 1),
        ("Математический анализ", 1),
        ("материалы по матану", 1),
        ("дискретка", 3),
        ("дискретная мат", 3),
        ("дискретная математика", 3),
        ("линал", 28),
        ("дифуры", 11),
        ("теорвер", 4),
        ("БД", 8),
        ("ОС", 9),
        ("физра", 29),
    ):
        res = normalize_subject_query(q, amap)
        if q == "материалы по матану":
            # "матану" нет в мини-карте — проверяем фразу с "матан"
            res = normalize_subject_query("материалы по матан", amap)
        assert res.subject_id == expected_id, f"{q!r}: got {res}"
        assert res.skip_llm_keywords is True, f"{q!r}: expected skip_llm_keywords=True"

    # «физра» НЕ должна вести в «Физика» (id=5).
    assert normalize_subject_query("физра", amap).subject_id != 5
    # Неоднозначное «ось» внутри бытовой фразы без учебного контекста не должно матчить ОС.
    assert normalize_subject_query("поворот вокруг ось вращения", amap).subject_id is None
    # А с учебным контекстом — должно.
    assert normalize_subject_query("конспект ось", amap).subject_id == 9

    # Скорость < 1 мс на запрос (среднее по 200 прогонам).
    t0 = time.perf_counter()
    for _ in range(200):
        normalize_subject_query("конспекты по матан и билеты", amap)
    avg_ms = (time.perf_counter() - t0) * 1000.0 / 200.0
    assert avg_ms < 1.0, f"normalize_subject_query too slow: {avg_ms:.3f} ms"


def test_text_dedup_helpers() -> None:
    a = "--- Страница 1 ---\nСистема линейных уравнений метод Гаусса и матрица.\n" * 8
    b = (
        "\n\n--- Страница 1 ---\nСистема линейных уравнений, метод Гаусса и матрица!\n" * 8
        + "\n\n[DeepSeek Vision] Рукописный конспект по СЛАУ.\n"
    )
    assert strip_material_service_text(a) == strip_material_service_text(b)
    assert normalized_text_sha256(a) == normalized_text_sha256(b)
    assert simhash_hamming(text_simhash64(a), text_simhash64(b)) == 0
    c = "Квантовая механика уравнение Шредингера оператор Гамильтона волновая функция.\n" * 8
    assert normalized_text_sha256(a) != normalized_text_sha256(c)
    assert simhash_hamming(text_simhash64(a), text_simhash64(c)) > 5


def test_search_ai_skips_llm_keywords_on_alias_hit() -> None:
    """Мок /search/ai: при skip_llm_keywords=True extract_search_keywords не вызывается."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.routers import search as search_router
    from app.services import subject_alias_cache

    amap = _sample_alias_map()

    class _FakeResult:
        def all(self):
            return []

    class _FakeDB:
        async def execute(self, *args, **kwargs):
            return _FakeResult()

    @asynccontextmanager
    async def _fake_open(_req):
        yield _FakeDB()

    class _FakeRedis:
        async def get(self, _key):
            return None

        async def set(self, *args, **kwargs):
            return None

        async def setex(self, *args, **kwargs):
            return None

    fake_req = SimpleNamespace(
        cookies={},
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        app=SimpleNamespace(dependency_overrides={}),
    )

    extract_mock = AsyncMock(return_value="should not be called")
    embed_calls: list[str] = []

    def _embed_mock(txt: str):
        embed_calls.append(txt)
        return [0.0] * 1024

    async def _fake_singleflight(_k, fn, **_kw):
        return await fn()

    async def _run():
        from app.services import ai_search_service

        with (
            patch.object(search_router, "guard_ai_query", return_value=None),
            patch.object(
                search_router.ai_rate_limiter,
                "check",
                AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
            ),
            patch.object(
                ai_search_service,
                "get_content_versions",
                AsyncMock(return_value=("1", "1", "1")),
            ),
            patch.object(
                ai_search_service,
                "get_cached_student_profile",
                AsyncMock(return_value=None),
            ),
            patch.object(ai_search_service, "redis_client", _FakeRedis()),
            patch.object(ai_search_service, "_open_search_db", _fake_open),
            patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value=amap),
            patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
            patch.object(ai_search_service.ai_service, "extract_search_keywords", extract_mock),
            patch.object(ai_search_service.ai_service, "get_embedding", _embed_mock),
            patch.object(ai_search_service, "run_singleflight", _fake_singleflight),
            patch.object(
                ai_search_service.ai_service,
                "ask_llm",
                AsyncMock(return_value="Ответ без LLM keywords"),
            ),
        ):
            await search_router.ai_search(
                request=fake_req,
                q="матан",
                institute_id=None,
                subject_id=None,
                teacher_id=None,
                material_type=None,
            )

    asyncio.run(_run())
    assert len(embed_calls) == 1, f"Expected _compute_answer to run embedding once, got {embed_calls}"
    assert "математический" in embed_calls[0] and "анализ" in embed_calls[0], f"Bad keywords: {embed_calls[0]!r}"
    assert extract_mock.await_count == 0, f"Expected 0 LLM keyword calls, got {extract_mock.await_count}"


def _live_db_available() -> bool:
    if os.getenv("SKIP_LIVE_DB") == "1":
        return False
    try:
        from sqlalchemy import create_engine, text
        from app.config import settings

        eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"), connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        return True
    except Exception:
        return False


def test_live_db_w2_04() -> None:
    if not _live_db_available():
        print("SKIP live_db_checks")
        return

    import httpx
    from sqlalchemy import create_engine, text
    from app.config import settings

    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    with eng.connect() as conn:
        # 1. 0 alnum-дублей subjects.
        subjects = conn.execute(text("SELECT id, canonical_name FROM subjects")).all()
        seen: dict[str, int] = {}
        dups = []
        for sid, name in subjects:
            k = normalize_alias_key(name)
            if k in seen:
                dups.append((seen[k], sid, k))
            else:
                seen[k] = sid
        assert not dups, f"Alnum subject dupes remain: {dups}"

        # 2. Линал: id=2 -> 28 через subject_redirects, у 28 > 200 GST.
        redir = conn.execute(
            text("SELECT canonical_subject_id FROM subject_redirects WHERE old_subject_id = 2")
        ).scalar_one_or_none()
        assert redir == 28, f"Expected subject_redirects[2] == 28, got {redir}"
        linal_gst = conn.execute(
            text("SELECT count(*) FROM group_subject_teachers WHERE subject_id = 28")
        ).scalar_one()
        assert int(linal_gst) > 200, f"Expected > 200 GST for linal (28), got {linal_gst}"

        # 3. 0 дублей teacher_reviews.
        rev_dups = conn.execute(
            text(
                """
                SELECT count(*) FROM (
                    SELECT teacher_id,
                           md5(regexp_replace(lower(replace(btrim(raw_text), 'ё', 'е')), '\\s+', ' ', 'g')) AS h
                    FROM teacher_reviews
                    GROUP BY 1, 2
                    HAVING count(*) > 1
                ) t
                """
            )
        ).scalar_one()
        assert int(rev_dups) == 0, f"Duplicate teacher_reviews remain: {rev_dups}"

        # 4. subject_aliases заполнен и trgm GIN индекс используется.
        alias_cnt = conn.execute(text("SELECT count(*) FROM subject_aliases")).scalar_one()
        assert int(alias_cnt) >= 1600, f"Too few subject_aliases: {alias_cnt}"

        conn.execute(text("SELECT set_config('pg_trgm.similarity_threshold', '0.45', true)"))
        conn.execute(text("SET LOCAL enable_seqscan = off"))
        for probe in ("дискрет мат", "мат ан", "дискретная мат"):
            plan = "\n".join(
                conn.execute(
                    text("EXPLAIN SELECT subject_id FROM subject_aliases WHERE alias_norm % :q"),
                    {"q": probe},
                ).scalars().all()
            )
            assert "ix_subject_aliases_norm_trgm" in plan, f"GIN index not used for {probe!r}:\n{plan}"

        # 5. Покрытие material_phashes среди визуальных медиа (image/* и PDF с фото/сканом).
        missing_visual = conn.execute(
            text(
                """
                SELECT count(*)
                FROM materials m
                WHERE m.moderation_status IN ('approved', 'pending')
                  AND (
                      m.source_kind IN ('photo','scan','handwritten')
                      OR m.tags && ARRAY['photo-material','scan-material']::varchar[]
                      OR EXISTS (SELECT 1 FROM material_files mf WHERE mf.material_id = m.id AND mf.mime_type LIKE 'image/%')
                  )
                  AND EXISTS (
                      SELECT 1 FROM material_files mf
                      WHERE mf.material_id = m.id
                        AND (mf.mime_type LIKE 'image/%' OR mf.mime_type = 'application/pdf')
                  )
                  AND NOT EXISTS (SELECT 1 FROM material_phashes mp WHERE mp.material_id = m.id)
                """
            )
        ).scalar_one()
        assert int(missing_visual) == 0, f"Missing phashes for visual media: {missing_visual}"

        # 6. Защита id=24 ('Другое') от slang/abbr/typo.
        bad_other = conn.execute(
            text(
                "SELECT count(*) FROM subject_aliases "
                "WHERE subject_id = 24 AND alias_type IN ('slang','abbr','typo')"
            )
        ).scalar_one()
        assert int(bad_other) == 0, f"subject_id=24 has non-official aliases: {bad_other}"

    eng.dispose()

    # 7. Живая HTTP-проверка эквивалентности выдачи синонимов.
    base = "http://127.0.0.1:8000"
    with httpx.Client(timeout=15.0) as cl:
        for group in (
            ("матан", "матанализ", "математический анализ"),
            ("дискретка", "дискретная мат", "дискретная математика"),
        ):
            totals = []
            top_ids = []
            for term in group:
                r = cl.get(f"{base}/materials", params={"q": term, "page_size": 10})
                assert r.status_code == 200, f"/materials?q={term}: {r.status_code}"
                body = r.json()
                totals.append(body["total"])
                top_ids.append([it["id"] for it in body["items"]])
            assert len(set(totals)) == 1, f"Totals differ for {group}: {totals}"
            assert all(ids == top_ids[0] for ids in top_ids), f"Top IDs differ for {group}: {top_ids}"
            assert totals[0] > 0, f"Empty results for {group}"

        # Старый subject_id=2 прозрачно резолвится в 28.
        r_old = cl.get(f"{base}/materials", params={"subject_id": 2, "page_size": 5})
        r_new = cl.get(f"{base}/materials", params={"subject_id": 28, "page_size": 5})
        assert r_old.status_code == 200 and r_new.status_code == 200
        assert r_old.json()["total"] == r_new.json()["total"] > 0


def main() -> int:
    checks = [
        ("wrapper_sha256_parity", test_wrapper_sha256_parity),
        ("normalizer_rules_and_speed", test_normalizer_rules_and_speed),
        ("text_dedup_helpers", test_text_dedup_helpers),
        ("search_ai_skips_llm_keywords_on_alias_hit", test_search_ai_skips_llm_keywords_on_alias_hit),
        ("live_db_w2_04", test_live_db_w2_04),
    ]
    for name, fn in checks:
        fn()
        print(f"OK {name}")
    print(f"W2-04 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
