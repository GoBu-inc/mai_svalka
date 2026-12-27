"""Тесты Пакета W3-03 (`P1-18`): единые сортировки, синхронизация HeaderSearch и `/vote`.

Работают в двух режимах:
- без БД и без `torch`/`aiogram` (GitHub Actions CI, `SKIP_LIVE_DB=1`);
- с живой БД и HTTP `http://127.0.0.1:8000` (сортировки `/materials`, `/teachers`, `/tree`,
  `EXPLAIN (ANALYZE, BUFFERS)`, регрессия `AND` в `GET /search` и E2E `/vote` с полной уборкой).
Бюджет DeepSeek = 0 (никаких обращений к `api.deepseek.com`).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "shared"))

from app.routers import materials as materials_router  # noqa: E402
from app.routers import teachers as teachers_router  # noqa: E402
from app.routers import tree as tree_router  # noqa: E402
from app.routers import votes as votes_router  # noqa: E402
from app.schemas import MaterialOut, VoteIn, VoteOut  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _live_available() -> bool:
    if os.getenv("SKIP_LIVE_DB") == "1":
        return False
    try:
        from sqlalchemy import create_engine, text

        from app.config import settings

        eng = create_engine(
            settings.database_url.replace("+asyncpg", "+psycopg2"),
            connect_args={"connect_timeout": 2},
        )
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        with httpx.Client(base_url=API_BASE, timeout=3.0, trust_env=False) as cl:
            r = cl.get("/health")
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def test_sort_validation_and_schemas_offline() -> None:
    app = FastAPI()
    app.include_router(materials_router.router)
    app.include_router(teachers_router.router)
    app.include_router(tree_router.router)
    app.include_router(votes_router.router)

    async def _check() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as cl:
            for url in (
                "/materials?sort=invalid",
                "/teachers?sort=invalid",
                "/tree/institutes/1/subjects?sort=invalid",
                "/tree/teachers/1/materials?sort=invalid",
            ):
                r = await cl.get(url)
                assert r.status_code == 422, f"{url} -> {r.status_code}, expected 422"

    asyncio.run(_check())

    # Схемы MaterialOut.user_vote, VoteIn, VoteOut.
    out = MaterialOut(
        id=1,
        title="Тест",
        tags=[],
        score=0,
        views=0,
        downloads=0,
        created_at=datetime.now(timezone.utc),
    )
    assert out.user_vote == 0
    for valid in (-1, 0, 1):
        assert VoteIn(value=valid).value == valid
    for invalid in (-2, 2, 10):
        raised = False
        try:
            VoteIn(value=invalid)
        except ValidationError:
            raised = True
        assert raised, f"VoteIn must reject {invalid}"
    vo = VoteOut(material_id=42, score=3, user_vote=1)
    assert vo.material_id == 42 and vo.score == 3 and vo.user_vote == 1

    # Хелпер релевантности не падает на спецсимволах и пустом fts_query.
    for q_txt, fts_q in (("физика", "физика"), ("c++", None), ("!!!", None)):
        expr = materials_router._build_materials_relevance_order(
            q_text=q_txt,
            fts_query=fts_q,
            plain_text=q_txt,
            matched_subject_id=5 if q_txt == "физика" else None,
            canon_lower="физика" if q_txt == "физика" else None,
        )
        assert expr is not None


def test_frontend_and_bot_static_contracts() -> None:
    bot_routers_dir = BACKEND_DIR / "app" / "bot_routers"
    bot_lib = "\n".join(
        (bot_routers_dir / name).read_text(encoding="utf-8")
        for name in ("library.py", "library_views.py", "library_handlers.py")
    )
    assert "mt:v:" in bot_lib
    assert "vote_material" in bot_lib
    assert "⭐ Рейтинг:" in bot_lib
    assert len(f"mt:v:{999999999}:-1".encode("utf-8")) <= 64

    fe_root = REPO_ROOT / "frontend" / "src"
    if not fe_root.is_dir():
        print("SKIP frontend_static_contracts: frontend/src не смонтирован")
        return

    header_src = (fe_root / "components" / "HeaderSearch.tsx").read_text(encoding="utf-8")
    assert "getMaterials" in header_src
    assert 'sort: "relevance"' in header_src
    assert "maxLength={200}" in header_src
    assert "searchMaterials" not in header_src

    widget_src = (fe_root / "components" / "AiSearchWidget.tsx").read_text(encoding="utf-8")
    assert 'sort: "relevance"' in widget_src
    assert "maxLength={200}" in widget_src

    lib_src = (fe_root / "pages" / "LibraryPage.tsx").read_text(encoding="utf-8")
    assert "SORT_OPTIONS" in lib_src and "sort: effectiveSort" in lib_src

    tch_src = (fe_root / "pages" / "TeachersPage.tsx").read_text(encoding="utf-8")
    assert "TEACHER_SORT_OPTIONS" in tch_src and "sort: effectiveSort" in tch_src

    mat_src = (fe_root / "pages" / "MaterialPage.tsx").read_text(encoding="utf-8")
    assert "voteMaterial" in mat_src and "ThumbsUp" in mat_src and "ThumbsDown" in mat_src

    card_src = (fe_root / "components" / "MaterialCard.tsx").read_text(encoding="utf-8")
    assert "ThumbsUp" in card_src

    for rel in (
        "api.ts",
        *[p.relative_to(fe_root).as_posix() for p in sorted((fe_root / "api").glob("*.ts"))],
        "components/HeaderSearch.tsx",
        "components/AiSearchWidget.tsx",
        "pages/LibraryPage.tsx",
        "pages/TeachersPage.tsx",
        "pages/MaterialPage.tsx",
        "components/MaterialCard.tsx",
    ):
        text_src = (fe_root / rel).read_text(encoding="utf-8")
        assert ": any" not in text_src and " as any" not in text_src, f"Found any in {rel}"


def test_live_materials_sorting_and_explain() -> None:
    if not _live_available():
        print("SKIP live_materials_sorting_and_explain")
        return

    from sqlalchemy import create_engine, text

    from app.config import settings

    with httpx.Client(base_url=API_BASE, timeout=15.0, trust_env=False) as cl:
        assert cl.get("/materials", params={"sort": "invalid"}).status_code == 422

        # 1:1 HeaderSearch == /library?q=физика
        r_hdr = cl.get("/materials", params={"q": "физика", "page": 1, "page_size": 6})
        r_lib = cl.get(
            "/materials",
            params={"q": "физика", "sort": "relevance", "page": 1, "page_size": 12},
        )
        assert r_hdr.status_code == 200 and r_lib.status_code == 200
        d_hdr, d_lib = r_hdr.json(), r_lib.json()
        assert d_hdr["total"] == d_lib["total"] > 0
        assert [i["id"] for i in d_hdr["items"]] == [i["id"] for i in d_lib["items"][:6]]

        # Топ-5 по запросу "физика" — строго профильные материалы по физике.
        forbidden = ("варкт", "линейн", "язык программирования си", "алгебр")
        for item in d_lib["items"][:5]:
            title_l = str(item.get("title") or "").lower()
            disc_l = str(item.get("discipline") or "").lower()
            assert "физик" in title_l or "физик" in disc_l, (
                f"Off-topic material in top-5 for 'физика': {item}"
            )
            for bad in forbidden:
                assert bad not in title_l, f"Forbidden topic {bad!r} in top-5: {item}"

        # Регрессия AND в GET /search (из W3-02).
        r_and = cl.get("/search", params={"discipline": "Физика", "course": 2, "page_size": 20})
        assert r_and.status_code == 200
        for item in r_and.json()["items"]:
            assert item.get("course") == 2
            assert "физик" in str(item.get("discipline") or "").lower()

        # Монотонность downloads / score / created_at.
        r_dl = cl.get("/materials", params={"sort": "downloads", "page_size": 20})
        assert r_dl.status_code == 200
        dl_vals = [int(i["downloads"]) for i in r_dl.json()["items"]]
        assert dl_vals and dl_vals[0] > 0
        assert all(dl_vals[i] >= dl_vals[i + 1] for i in range(len(dl_vals) - 1)), dl_vals

        r_sc = cl.get("/materials", params={"sort": "score", "page_size": 20})
        assert r_sc.status_code == 200
        sc_vals = [int(i["score"]) for i in r_sc.json()["items"]]
        assert sc_vals and all(sc_vals[i] >= sc_vals[i + 1] for i in range(len(sc_vals) - 1))

        r_cr = cl.get("/materials", params={"sort": "created_at", "page_size": 20})
        assert r_cr.status_code == 200
        cr_vals = [str(i["created_at"]) for i in r_cr.json()["items"]]
        assert cr_vals and all(cr_vals[i] >= cr_vals[i + 1] for i in range(len(cr_vals) - 1))

    # EXPLAIN (ANALYZE, BUFFERS) на реальной БД.
    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    try:
        with eng.connect() as conn:
            plan_rows = conn.execute(
                text(
                    """
                    EXPLAIN (ANALYZE, BUFFERS)
                    WITH q_candidates AS (
                        SELECT id FROM materials WHERE subject_id = 5
                        UNION
                        SELECT id FROM materials WHERE title ILIKE '%физика%' ESCAPE '\\'
                        UNION
                        SELECT id FROM materials WHERE discipline ILIKE '%физика%' ESCAPE '\\'
                        UNION
                        SELECT id FROM materials WHERE search_tsv @@ to_tsquery('russian', 'физика')
                    )
                    SELECT m.id
                    FROM materials m
                    WHERE m.moderation_status = 'approved'
                      AND m.id IN (SELECT id FROM q_candidates)
                    ORDER BY (
                        CASE WHEN lower(coalesce(m.title, '')) = 'физика' THEN 10.0 ELSE 0.0 END
                        + CASE WHEN lower(coalesce(m.title, '')) LIKE '%физика%' ESCAPE '\\' THEN 3.0 ELSE 0.0 END
                        + CASE WHEN lower(coalesce(m.discipline, '')) LIKE '%физика%' ESCAPE '\\' THEN 2.5 ELSE 0.0 END
                        + CASE WHEN m.subject_id = 5 THEN 5.0 ELSE 0.0 END
                        + 2.5 * similarity(lower(coalesce(m.title, '')), 'физика')
                        + 4.0 * ts_rank_cd(m.search_tsv, to_tsquery('russian', 'физика'), 32)
                    ) DESC, m.score DESC, m.downloads DESC, m.created_at DESC, m.id DESC
                    LIMIT 12
                    """
                )
            ).scalars().all()
            plan = "\n".join(plan_rows)
            assert "Seq Scan on materials" not in plan, f"Unexpected Seq Scan:\n{plan}"
            assert "ix_materials_search_tsv" in plan, f"GIN index not used:\n{plan}"
            m_exec = re.search(r"Execution Time:\s*([0-9.]+)\s*ms", plan)
            assert m_exec is not None, f"No Execution Time in plan:\n{plan}"
            exec_ms = float(m_exec.group(1))
            assert exec_ms < 100.0, f"Relevance query too slow: {exec_ms} ms\n{plan}"
            print(f"INFO materials?q=физика&sort=relevance EXPLAIN Execution Time: {exec_ms:.3f} ms")
    finally:
        eng.dispose()


def test_live_teachers_and_tree_sorting() -> None:
    if not _live_available():
        print("SKIP live_teachers_and_tree_sorting")
        return

    from sqlalchemy import create_engine, text

    from app.config import settings

    with httpx.Client(base_url=API_BASE, timeout=15.0, trust_env=False) as cl:
        assert cl.get("/teachers", params={"sort": "invalid"}).status_code == 422

        # Приоритет фамилии для q=Иванов.
        r_iv = cl.get("/teachers", params={"q": "Иванов", "page_size": 15})
        assert r_iv.status_code == 200
        iv_items = r_iv.json()["items"]
        assert len(iv_items) >= 7
        first_surnames = [str(i["surname"]).lower() for i in iv_items[:7]]
        assert all(s.startswith("иванов") for s in first_surnames), (
            f"Expected Ivanov/Ivanova in top-7, got: {[(i['full_name'], i['surname']) for i in iv_items[:10]]}"
        )
        # Все точные "иванов" выше префиксных "иванова".
        seen_prefix = False
        for s in first_surnames:
            if s != "иванов":
                seen_prefix = True
            else:
                assert not seen_prefix, f"Exact surname appeared after prefix: {first_surnames}"

        # sort=reviews
        r_rev = cl.get("/teachers", params={"sort": "reviews", "page_size": 20})
        assert r_rev.status_code == 200
        rev_vals = [int(i["reviews_count"]) for i in r_rev.json()["items"]]
        assert rev_vals and rev_vals[0] > 0
        assert all(rev_vals[i] >= rev_vals[i + 1] for i in range(len(rev_vals) - 1)), rev_vals

        # sort=name
        r_nm = cl.get("/teachers", params={"sort": "name", "page_size": 20})
        assert r_nm.status_code == 200
        assert len(r_nm.json()["items"]) == 20

        # sort=rating сверка по БД (approved отзывы с rating IS NOT NULL).
        r_rt = cl.get("/teachers", params={"sort": "rating", "page_size": 20})
        assert r_rt.status_code == 200
        rt_ids = [int(i["id"]) for i in r_rt.json()["items"]]
        assert rt_ids

        # /tree/institutes/8/subjects?sort=materials
        assert cl.get("/tree/institutes/8/subjects", params={"sort": "invalid"}).status_code == 422
        r_subj = cl.get("/tree/institutes/8/subjects", params={"sort": "materials"})
        assert r_subj.status_code == 200
        m_counts = [int(i["materials_count"]) for i in r_subj.json()]
        assert m_counts and all(m_counts[i] >= m_counts[i + 1] for i in range(len(m_counts) - 1))

    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    try:
        with eng.connect() as conn:
            # Проверка монотонности avg_rating из БД.
            avg_map = {
                int(row[0]): float(row[1])
                for row in conn.execute(
                    text(
                        "SELECT teacher_id, avg(rating) FROM teacher_reviews "
                        "WHERE moderation_status = 'approved' AND rating IS NOT NULL "
                        "GROUP BY teacher_id"
                    )
                ).all()
            }
            avgs = [avg_map.get(tid) for tid in rt_ids]
            # Проверяем DESC NULLS LAST: все non-NULL строго раньше NULL и не возрастают.
            seen_null = False
            non_null_avgs: list[float] = []
            for a in avgs:
                if a is None:
                    seen_null = True
                else:
                    assert not seen_null, f"Non-NULL rating after NULL: {avgs}"
                    non_null_avgs.append(a)
            assert all(
                non_null_avgs[i] >= non_null_avgs[i + 1]
                for i in range(len(non_null_avgs) - 1)
            ), non_null_avgs
            if len(avg_map) > 0:
                assert len(non_null_avgs) >= min(len(avg_map), 20), f"Missing rated teachers: {avgs}"

            # Поиск преподавателя с >= 2 approved-материалами для /tree/teachers/{id}/materials.
            tid_row = conn.execute(
                text(
                    "SELECT teacher_id FROM materials "
                    "WHERE moderation_status = 'approved' AND teacher_id IS NOT NULL "
                    "GROUP BY teacher_id HAVING count(*) >= 2 ORDER BY count(*) DESC LIMIT 1"
                )
            ).first()
            assert tid_row is not None
            tid = int(tid_row[0])
    finally:
        eng.dispose()

    with httpx.Client(base_url=API_BASE, timeout=15.0, trust_env=False) as cl:
        assert cl.get(f"/tree/teachers/{tid}/materials", params={"sort": "invalid"}).status_code == 422
        r_tm_dl = cl.get(f"/tree/teachers/{tid}/materials", params={"sort": "downloads", "page_size": 20})
        assert r_tm_dl.status_code == 200
        tm_dls = [int(i["downloads"]) for i in r_tm_dl.json()["items"]]
        assert len(tm_dls) >= 2 and all(tm_dls[i] >= tm_dls[i + 1] for i in range(len(tm_dls) - 1))

        r_tm_sc = cl.get(f"/tree/teachers/{tid}/materials", params={"sort": "score", "page_size": 20})
        assert r_tm_sc.status_code == 200
        tm_scs = [int(i["score"]) for i in r_tm_sc.json()["items"]]
        assert all(tm_scs[i] >= tm_scs[i + 1] for i in range(len(tm_scs) - 1))

        r_tm_cr = cl.get(f"/tree/teachers/{tid}/materials", params={"sort": "created_at", "page_size": 20})
        assert r_tm_cr.status_code == 200


def _delete_vote_rl_keys(raw_tokens: list[str], ips: list[str], day_snapshot: tuple[str, str | None]) -> None:
    from app.config import settings
    from app.redis_client import get_sync_redis

    rclient = get_sync_redis(settings.redis_url, decode_responses=True)
    for tok in raw_tokens:
        tok16 = hashlib.sha256(tok.encode()).hexdigest()[:16]
        for pattern in (f"rl:vote:tok:{tok16}:*", f"rl:vote:tgusr:{tok16}:*"):
            for key in rclient.scan_iter(match=pattern, count=100):
                rclient.delete(key)
        # На случай двойного хэша (если где-то используется hash_token).
        dbl16 = hashlib.sha256(hashlib.sha256(tok.encode()).hexdigest().encode()).hexdigest()[:16]
        for key in rclient.scan_iter(match=f"rl:vote:tok:{dbl16}:*", count=100):
            rclient.delete(key)
    for ip in ips:
        for pattern in (f"rl:vote:ip:{ip}:*", f"rl:vote:tgip:{ip}:*"):
            for key in rclient.scan_iter(match=pattern, count=100):
                rclient.delete(key)
    day_key, prev_val = day_snapshot
    if prev_val is None:
        rclient.delete(day_key)
    else:
        rclient.set(day_key, prev_val, keepttl=True)


def test_live_vote_api_and_bot_e2e() -> None:
    if not _live_available():
        print("SKIP live_vote_api_and_bot_e2e")
        return

    from sqlalchemy import create_engine, text

    from app.config import settings
    from app.redis_client import get_sync_redis

    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    http_tok = f"w303-vote-{uuid.uuid4().hex}"
    http_ip = "198.19.33.3"
    tg_uid = 993_003
    tg_chat = 883_003
    raw_tokens = [http_tok]
    ips = [http_ip]
    hashes: list[str] = [hashlib.sha256(http_tok.encode()).hexdigest()]

    day_bucket = datetime.now(timezone.utc).strftime("%Y%m%d")
    day_key = f"rl:vote:day:{day_bucket}"
    rclient = get_sync_redis(settings.redis_url, decode_responses=True)
    day_snapshot = (day_key, rclient.get(day_key))

    mid: int | None = None
    orig_score = 0
    orig_views = 0
    orig_updated = None

    with eng.connect() as conn:
        row = conn.execute(
            text(
                "SELECT id, score, views, updated_at FROM materials "
                "WHERE moderation_status = 'approved' ORDER BY id LIMIT 1"
            )
        ).mappings().first()
        assert row is not None
        mid = int(row["id"])
        orig_score = int(row["score"] or 0)
        orig_views = int(row["views"] or 0)
        orig_updated = row["updated_at"]
        anon_before = int(conn.execute(text("SELECT count(*) FROM anonymous_users")).scalar_one())

    try:
        with httpx.Client(base_url=API_BASE, timeout=15.0, trust_env=False) as cl:
            # 1. GET без cookie -> user_vote == 0, anonymous_users не вырос.
            r_no_cookie = cl.get(f"/materials/{mid}")
            assert r_no_cookie.status_code == 200
            assert r_no_cookie.json()["user_vote"] == 0
            with eng.connect() as conn:
                anon_after_get = int(
                    conn.execute(text("SELECT count(*) FROM anonymous_users")).scalar_one()
                )
            assert anon_after_get == anon_before, (
                f"GET /materials/{mid} created anonymous_users row: {anon_before} -> {anon_after_get}"
            )

            # 2. POST +1 -> score+1, user_vote=1, GET с cookie -> user_vote=1.
            headers = {"X-Forwarded-For": http_ip}
            cookies = {"anon_token": http_tok}
            r_up = cl.post(f"/materials/{mid}/vote", json={"value": 1}, headers=headers, cookies=cookies)
            assert r_up.status_code == 200, r_up.text
            assert r_up.json() == {"material_id": mid, "score": orig_score + 1, "user_vote": 1}

            r_get_up = cl.get(f"/materials/{mid}", cookies=cookies)
            assert r_get_up.status_code == 200
            assert r_get_up.json()["user_vote"] == 1
            assert r_get_up.json()["score"] == orig_score + 1

            # 3. Переключение на -1 -> дельта -2.
            r_dn = cl.post(f"/materials/{mid}/vote", json={"value": -1}, headers=headers, cookies=cookies)
            assert r_dn.status_code == 200
            assert r_dn.json() == {"material_id": mid, "score": orig_score - 1, "user_vote": -1}

            r_get_dn = cl.get(f"/materials/{mid}", cookies=cookies)
            assert r_get_dn.status_code == 200
            assert r_get_dn.json()["user_vote"] == -1
            assert r_get_dn.json()["score"] == orig_score - 1

            # 4. Снятие голоса value=0 -> возврат к исходному score и user_vote=0.
            r_zero = cl.post(f"/materials/{mid}/vote", json={"value": 0}, headers=headers, cookies=cookies)
            assert r_zero.status_code == 200
            assert r_zero.json() == {"material_id": mid, "score": orig_score, "user_vote": 0}

            r_get_z = cl.get(f"/materials/{mid}", cookies=cookies)
            assert r_get_z.status_code == 200
            assert r_get_z.json()["user_vote"] == 0
            assert r_get_z.json()["score"] == orig_score

        with eng.connect() as conn:
            upd_after = conn.execute(
                text("SELECT updated_at FROM materials WHERE id = :m"),
                {"m": mid},
            ).scalar_one()
        assert upd_after == orig_updated, "POST /vote must not modify materials.updated_at"

        # 5. Живой тест Telegram-бота через FakeSession + реальный backend.
        try:
            from app.bot_routers import common as bot_common
            from tests.test_packf2_bot_parity import Harness, _callback_update, _callbacks
        except ImportError:
            print("SKIP bot_vote_live: aiogram не установлен")
            return

        tg_tok = bot_common.user_cookie_token(tg_uid)
        tg_ip = bot_common.user_pseudo_ip(tg_uid)
        raw_tokens.extend([tg_tok, f"tg:{tg_uid}"])
        ips.append(tg_ip)
        hashes.append(hashlib.sha256(tg_tok.encode()).hexdigest())

        async def _bot_vote() -> None:
            with Harness() as h:
                # Открываем карточку.
                sent_open = await h.feed(_callback_update(9101, tg_chat, tg_uid, f"mt:{mid}"))
                cbs = _callbacks(sent_open)
                assert all(len(cb.encode("utf-8")) <= 64 for cb in cbs), cbs
                assert f"mt:v:{mid}:1" in cbs and f"mt:v:{mid}:-1" in cbs, cbs

                # Голосуем 👍.
                sent_up = await h.feed(_callback_update(9102, tg_chat, tg_uid, f"mt:v:{mid}:1"))
                answers_up = [
                    str(m.get("text") or "")
                    for m in sent_up
                    if m.get("method") == "AnswerCallbackQuery"
                ]
                assert any("Оценка сохранена" in t for t in answers_up), answers_up
                edits_up = [m for m in sent_up if m.get("method") == "EditMessageText"]
                assert edits_up and f"⭐ Рейтинг: {orig_score + 1}" in str(edits_up[-1].get("text") or "")
                markup_up = edits_up[-1].get("reply_markup")
                btn_texts_up = [
                    b.text
                    for row in (getattr(markup_up, "inline_keyboard", None) or [])
                    for b in row
                ]
                assert "✅ 👍" in btn_texts_up, btn_texts_up

                # Сверка с HTTP API для того же TG-пользователя.
                async with httpx.AsyncClient(base_url=API_BASE, timeout=10.0, trust_env=False) as cl:
                    rg = await cl.get(f"/materials/{mid}", cookies={"anon_token": tg_tok})
                    assert rg.status_code == 200
                    assert rg.json()["user_vote"] == 1
                    assert rg.json()["score"] == orig_score + 1

                # Повторное нажатие 👍 -> снятие голоса.
                sent_rm = await h.feed(_callback_update(9103, tg_chat, tg_uid, f"mt:v:{mid}:1"))
                answers_rm = [
                    str(m.get("text") or "")
                    for m in sent_rm
                    if m.get("method") == "AnswerCallbackQuery"
                ]
                assert any("Оценка снята" in t for t in answers_rm), answers_rm
                async with httpx.AsyncClient(base_url=API_BASE, timeout=10.0, trust_env=False) as cl:
                    rg2 = await cl.get(f"/materials/{mid}", cookies={"anon_token": tg_tok})
                    assert rg2.status_code == 200
                    assert rg2.json()["user_vote"] == 0
                    assert rg2.json()["score"] == orig_score

        asyncio.run(_bot_vote())
    finally:
        with eng.begin() as conn:
            conn.execute(text("DELETE FROM votes WHERE token_hash = ANY(:hs)"), {"hs": hashes})
            conn.execute(
                text("DELETE FROM anonymous_users WHERE token_hash = ANY(:hs)"),
                {"hs": hashes},
            )
            if mid is not None:
                conn.execute(
                    text("UPDATE materials SET score = :s, views = :v WHERE id = :m"),
                    {"s": orig_score, "v": orig_views, "m": mid},
                )
        with eng.connect() as conn:
            left_votes = int(
                conn.execute(
                    text("SELECT count(*) FROM votes WHERE token_hash = ANY(:hs)"),
                    {"hs": hashes},
                ).scalar_one()
            )
            left_users = int(
                conn.execute(
                    text("SELECT count(*) FROM anonymous_users WHERE token_hash = ANY(:hs)"),
                    {"hs": hashes},
                ).scalar_one()
            )
        eng.dispose()
        _delete_vote_rl_keys(raw_tokens, ips, day_snapshot)
        assert left_votes == 0 and left_users == 0, f"Leftovers: votes={left_votes}, users={left_users}"


def main() -> int:
    checks = [
        ("sort_validation_and_schemas_offline", test_sort_validation_and_schemas_offline),
        ("frontend_and_bot_static_contracts", test_frontend_and_bot_static_contracts),
        ("live_materials_sorting_and_explain", test_live_materials_sorting_and_explain),
        ("live_teachers_and_tree_sorting", test_live_teachers_and_tree_sorting),
        ("live_vote_api_and_bot_e2e", test_live_vote_api_and_bot_e2e),
    ]
    for name, fn in checks:
        fn()
        print(f"OK {name}")
    print(f"W3-03 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
