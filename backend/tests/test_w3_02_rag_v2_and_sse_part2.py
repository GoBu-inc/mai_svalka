"""Тесты Пакета W3-02 (часть 2/2): Confidence Gate, умная лестница и SSE /search/ai/stream."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT / "shared") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "shared"))

_STUB_STATE: dict = {
    "keywords_calls": 0,
    "embed_calls": [],
    "rerank_pairs": [],
    "rerank_fn": None,
    "ask_calls": [],
    "ask_response": "Факт из документа [1] и выдуманная ссылка [99].",
    "stream_calls": 0,
    "stream_chunks": [],
    "on_stream_check": None,
}


class _StubReranker:
    def predict(self, pairs):
        _STUB_STATE["rerank_pairs"].extend(list(pairs))
        fn = _STUB_STATE["rerank_fn"]
        return fn(pairs) if fn is not None else [0.9] * len(pairs)


async def _stub_extract_keywords(q: str) -> str:
    _STUB_STATE["keywords_calls"] += 1
    return q


def _stub_get_embedding(text: str) -> list[float]:
    _STUB_STATE["embed_calls"].append(text)
    return [0.01] * 1024


async def _stub_ask_llm(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
) -> str:
    _STUB_STATE["ask_calls"].append(
        {
            "question": question,
            "context_chunks": list(context_chunks),
            "extra_instructions": extra_instructions,
            "student_context": student_context,
        }
    )
    return str(_STUB_STATE["ask_response"])


async def _stub_ask_llm_stream(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
):
    _STUB_STATE["stream_calls"] += 1
    cb = _STUB_STATE["on_stream_check"]
    if cb is not None:
        cb()
    for piece in _STUB_STATE["stream_chunks"]:
        yield piece


if "app.ai_service" not in sys.modules:
    _ai_stub = types.ModuleType("app.ai_service")
    _ai_stub.extract_search_keywords = _stub_extract_keywords  # type: ignore[attr-defined]
    _ai_stub.get_embedding = _stub_get_embedding  # type: ignore[attr-defined]
    _ai_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _ai_stub.ask_llm = _stub_ask_llm  # type: ignore[attr-defined]
    _ai_stub.ask_llm_stream = _stub_ask_llm_stream  # type: ignore[attr-defined]
    _ai_stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
    _ai_stub.reranker_model = _StubReranker()  # type: ignore[attr-defined]
    sys.modules["app.ai_service"] = _ai_stub

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from app.config import settings  # noqa: E402
from app.services import chunk_filters  # noqa: E402


def _reset_stub() -> None:
    _STUB_STATE["keywords_calls"] = 0
    _STUB_STATE["embed_calls"] = []
    _STUB_STATE["rerank_pairs"] = []
    _STUB_STATE["rerank_fn"] = None
    _STUB_STATE["ask_calls"] = []
    _STUB_STATE["ask_response"] = "Факт из документа [1] и выдуманная ссылка [99]."
    _STUB_STATE["stream_calls"] = 0
    _STUB_STATE["stream_chunks"] = []
    _STUB_STATE["on_stream_check"] = None


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    cur_data: list[str] = []
    for line in body.splitlines():
        if not line.strip():
            if cur_event and cur_data:
                events.append((cur_event, json.loads("\n".join(cur_data))))
            cur_event, cur_data = "", []
            continue
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            cur_data.append(line.split(":", 1)[1].strip())
    if cur_event and cur_data:
        events.append((cur_event, json.loads("\n".join(cur_data))))
    return events


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self.store:
            return False
        self.store[key] = str(value)
        return True

    async def delete(self, *keys: str):
        for k in keys:
            self.store.pop(k, None)
        return len(keys)

    async def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    async def eval(self, *_args):
        return 1


class _FakeRowsResult:
    def __init__(self, rows: list):
        self._rows = rows

    def all(self):
        return list(self._rows)

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return None


def _make_fake_req() -> SimpleNamespace:
    return SimpleNamespace(
        cookies={},
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        app=SimpleNamespace(dependency_overrides={}),
    )


def test_confidence_gate_and_smart_ladder_b0_4() -> None:
    from app.routers import search as search_router
    from app.services import ai_search_service, subject_alias_cache

    sql_on, _ = chunk_filters.build_chunk_search_sql(
        chunk_filters.SearchFilters(institute_id=13),
        enable_applicability_scope=True,
    )
    sql_off, _ = chunk_filters.build_chunk_search_sql(
        chunk_filters.SearchFilters(institute_id=13),
        enable_applicability_scope=False,
    )
    cand_limit = int(settings.ai_rerank_candidates)
    pool_limit = max(40, cand_limit)
    assert sql_on.count(f"LIMIT {pool_limit}") >= 2
    assert sql_on.count(f"LIMIT {cand_limit}") >= 2
    sql_40, _ = chunk_filters.build_chunk_search_sql(
        chunk_filters.SearchFilters(institute_id=13),
        enable_applicability_scope=True,
        candidate_limit=40,
    )
    assert sql_40.count("LIMIT 40") == 4
    assert "c.page_number" in sql_on and "c.section_heading" in sql_on
    assert "material_applicability" in sql_on and "origin_institute_id" in sql_on
    assert "material_applicability" not in sql_off

    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.05] * len(pairs)
    noisy_row = SimpleNamespace(
        chunk_id=1, material_id=10, title="Шумный конспект",
        content="Случайный текст по другой теме.", page_number=1, section_heading=None, score=0.01,
    )
    good_row = SimpleNamespace(
        chunk_id=2, material_id=20, title="Релевантная лекция",
        content="Точный ответ про ряд Тейлора и разложение функций.", page_number=5, section_heading="Ряды Тейлора", score=0.04,
    )

    class _NoisyDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            return _FakeRowsResult([noisy_row]) if "document_chunks" in str(stmt) else _FakeRowsResult([])

    @asynccontextmanager
    async def _open_noisy(_req):
        yield _NoisyDb()

    async def _fake_sf(_k, fn, **_kw):
        return await fn()

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_noisy),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
    ):
        res_gate = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(), q="Кто такой светлый джедай?",
                institute_id=None, subject_id=None, teacher_id=None, material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 0, "Confidence gate обязан не вызывать DeepSeek"
    assert res_gate["llm_provider"] is None
    assert res_gate["sources"] == [] and res_gate["source_items"] == []
    assert res_gate["context_fallback"] == "no_confident_context"
    assert res_gate["answer"] == search_router.NO_CONFIDENT_CONTEXT_ANSWER

    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.85 if "Ряды Тейлора" in p[1] else 0.05 for p in pairs]

    class _LadderDb:
        async def execute(self, stmt, params=None):
            if "document_chunks" in str(stmt):
                if params and any(params.get(k) is not None for k in ("institute_id", "subject_id", "teacher_id", "material_type")):
                    return _FakeRowsResult([noisy_row])
                return _FakeRowsResult([noisy_row, good_row])
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _open_ladder(_req):
        yield _LadderDb()

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_ladder),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
        patch.object(ai_search_service, "provider_used", return_value="deepseek"),
    ):
        res_ladder = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(), q="Ряды Тейлора формула",
                institute_id=3, subject_id=1, teacher_id=None, material_type="lab",
            )
        )
    assert res_ladder["context_fallback"] == "global", res_ladder
    assert res_ladder["sources"] == ["Релевантная лекция"], res_ladder
    assert len(_STUB_STATE["ask_calls"]) == 1
    noisy_scored = sum(1 for p in _STUB_STATE["rerank_pairs"] if "Шумный конспект" in p[1])
    assert noisy_scored == 1, f"noisy_row пересчитан {noisy_scored} раз вместо 1"

    _reset_stub()
    _STUB_STATE["ask_response"] = "Преподаватель любит доказательства."

    class _EmptyDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _open_empty(_req):
        yield _EmptyDb()

    fake_dossier = {"id": 42, "full_name": "Афонин А.А.", "aliases": [], "department_code": "806", "teaching_style": "строгий"}
    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_empty),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[SimpleNamespace(id=42)])),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[fake_dossier])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
        patch.object(ai_search_service, "provider_used", return_value="deepseek"),
    ):
        res_teacher = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(), q="Что спрашивает Афонин на экзамене?",
                institute_id=None, subject_id=None, teacher_id=None, material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 1
    assert res_teacher["llm_provider"] == "deepseek"

    _reset_stub()
    noisy_art = {"id": 1, "title": "Официальный сайт МАИ", "url": "https://mai.ru", "snippet": "Приёмная комиссия."}
    good_art = {"id": 2, "title": "Правила пересдачи экзаменов", "url": "https://mai.ru/retake", "snippet": "Порядок пересдач."}
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.85 if "пересдач" in p[1] else 0.05 for p in pairs]

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_empty),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[noisy_art])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
    ):
        res_art_noise = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(), q="Расписание поездов РЖД",
                institute_id=None, subject_id=None, teacher_id=None, material_type=None,
            )
        )
    assert res_art_noise["context_fallback"] == "no_confident_context", res_art_noise
    assert res_art_noise["knowledge_articles"] == [], res_art_noise
    assert len(_STUB_STATE["ask_calls"]) == 0

    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.85 if "пересдач" in p[1] else 0.05 for p in pairs]
    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_empty),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[noisy_art, good_art])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
        patch.object(ai_search_service, "provider_used", return_value="deepseek"),
    ):
        res_art_good = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(), q="Как проходит пересдача экзамена в МАИ?",
                institute_id=None, subject_id=None, teacher_id=None, material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 1, res_art_good
    assert [a["id"] for a in res_art_good["knowledge_articles"]] == [2], res_art_good


def test_sse_search_ai_stream_b4_5() -> None:
    from app.routers import search as search_router
    from app.services import ai_search_service, subject_alias_cache

    _reset_stub()
    _STUB_STATE["stream_chunks"] = ["Ответ по ", "источнику [1] ", "и фейку [99]."]
    open_db = 0
    open_db_during_stream: list[int] = []
    _STUB_STATE["on_stream_check"] = lambda: open_db_during_stream.append(open_db)
    fake_redis = _FakeRedis()

    chunk_row = SimpleNamespace(
        chunk_id=5, material_id=55, title="Лекция по БД",
        content="[Предмет: Базы данных | Документ: Лекция по БД | Стр. 2]\nНормализация таблиц.",
        page_number=2, section_heading="Третья нормальная форма", score=0.05,
    )

    class _FakeDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            return _FakeRowsResult([chunk_row]) if "document_chunks" in str(stmt) else _FakeRowsResult([])

    @asynccontextmanager
    async def _counting_open(_req):
        nonlocal open_db
        open_db += 1
        try:
            yield _FakeDb()
        finally:
            open_db -= 1

    mini = FastAPI()
    mini.include_router(search_router.router)

    async def _run() -> None:
        with (
            patch.object(search_router, "guard_ai_query", return_value=None),
            patch.object(search_router.ai_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0))),
            patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
            patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
            patch.object(ai_search_service, "redis_client", fake_redis),
            patch.object(ai_search_service, "_open_search_db", _counting_open),
            patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
            patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "provider_used", return_value="deepseek"),
        ):
            transport = httpx.ASGITransport(app=mini)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.get("/search/ai/stream", params={"q": "Что такое 3НФ в БД?"})
                assert r1.status_code == 200, r1.text
                assert "text/event-stream" in r1.headers.get("content-type", "")
                assert r1.headers.get("cache-control") == "no-cache"
                assert r1.headers.get("x-accel-buffering") == "no"
                ev1 = _parse_sse(r1.text)
                names1 = [n for n, _ in ev1]
                assert names1[0] == "meta" and names1[-1] == "done" and "delta" in names1, names1
                assert ev1[0][1]["cached"] is False
                assert ev1[0][1]["source_items"] == [{"id": 55, "title": "Лекция по БД", "index": 1}]
                assert ev1[-1][1]["citations_valid"] == [1]
                assert ev1[-1][1]["citations_stripped"] == [99]
                assert "[99]" not in ev1[-1][1]["answer"]
                assert open_db_during_stream == [0], f"БД была открыта во время стриминга: {open_db_during_stream}"
                assert _STUB_STATE["stream_calls"] == 1

                r2 = await client.get("/search/ai/stream", params={"q": "Что такое 3НФ в БД?"})
                assert r2.status_code == 200
                ev2 = _parse_sse(r2.text)
                assert ev2[0][0] == "meta" and ev2[0][1]["cached"] is True
                assert ev2[-1][0] == "done" and ev2[-1][1]["answer"] == ev1[-1][1]["answer"]
                assert _STUB_STATE["stream_calls"] == 1

        refused_payload = {
            "answer": "Отказ цензуры", "llm_provider": None, "sources": [], "source_items": [],
            "teachers": [], "knowledge_articles": [], "applied_context": {},
            "requested_context": {}, "context_fallback": "censored",
        }
        with patch.object(search_router, "guard_ai_query", return_value=refused_payload):
            transport = httpx.ASGITransport(app=mini)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                rg = await client.get("/search/ai/stream", params={"q": "плохой запрос"})
                assert rg.status_code == 200
                evg = _parse_sse(rg.text)
                assert [n for n, _ in evg] == ["meta", "delta", "done"]
                assert evg[0][1]["context_fallback"] == "censored"
                assert _STUB_STATE["stream_calls"] == 1

    asyncio.run(_run())


def main() -> int:
    checks = [
        ("confidence_gate_and_smart_ladder_b0_4", test_confidence_gate_and_smart_ladder_b0_4),
        ("sse_search_ai_stream_b4_5", test_sse_search_ai_stream_b4_5),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"W3-02 part2 passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
