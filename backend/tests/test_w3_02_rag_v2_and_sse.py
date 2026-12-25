"""Тесты Пакета W3-02: RAG v2, Confidence Gate, Contextual Retrieval, citation_guard, SSE и AND в GET /search.

Работают в двух режимах:
- без БД и без `torch`/`celery`/`fitz` (GitHub Actions CI);
- с живой БД (проверка `GET /search` AND и `material_applicability` для И14 в `chunk_filters`).
Бюджет DeepSeek = 0 (все LLM/ML вызовы строго на стабах/моках).
"""
from __future__ import annotations

import asyncio
import json
import os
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

# Лёгкий стаб `app.ai_service` до любых импортов `routers.search`, чтобы не грузить PyTorch.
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
        if fn is not None:
            return fn(pairs)
        return [0.9] * len(pairs)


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
from app.services import chunk_filters, extractors  # noqa: E402
from app.services.citation_guard import validate_citations  # noqa: E402
from app.services.query_expansion import SHORT_ACADEMIC_TERMS, expand_search_query  # noqa: E402
from app.services.subject_normalizer import AliasEntry  # noqa: E402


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


def _sample_alias_map() -> dict[str, AliasEntry]:
    entries = [
        AliasEntry("математический анализ", 1, "Математический анализ", "official_variant", 1000),
        AliasEntry("матан", 1, "Математический анализ", "slang", 800),
        AliasEntry("базы данных", 8, "Базы данных", "official_variant", 1000),
        AliasEntry("бд", 8, "Базы данных", "abbr", 700),
    ]
    return {e.alias_norm: e for e in entries}


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    cur_data: list[str] = []
    for line in body.splitlines():
        if not line.strip():
            if cur_event and cur_data:
                events.append((cur_event, json.loads("\n".join(cur_data))))
            cur_event = ""
            cur_data = []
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


def test_query_expansion_b4_1() -> None:
    amap = _sample_alias_map()
    exp = expand_search_query("матан лабы с++ бд", amap)
    assert exp.subject_id == 1, exp
    assert exp.canonical_subject == "Математический анализ", exp
    assert exp.used_synonyms is True, exp
    for term in ("c++", "бд", "лабораторн", "математический", "анализ"):
        assert term in exp.fts_terms, f"{term!r} отсутствует в {exp.fts_terms}"
    assert " OR " in exp.fts_query
    for must_have in (
        "бд", "ос", "вм", "ио", "оу", "тф", "эвм", "ооп", "умф",
        "c++", "c#", "и8", "лр", "дз", "кр", "ргр", "ду", "дм",
        "нг", "иг", "чм", "тмм", "тфкп", "маи",
    ):
        assert must_have in SHORT_ACADEMIC_TERMS, f"{must_have!r} missing from SHORT_ACADEMIC_TERMS"

    # Не ловим ложное совпадение префикса «лаб» в «лабиринт».
    exp_labirint = expand_search_query("лабиринт алгоритмов", {})
    assert "лабораторн" not in exp_labirint.fts_terms

    # Cache-miss /search/ai делает 0 вызовов extract_search_keywords и ровно 1 ask_llm.
    from app.routers import search as search_router
    from app.services import ai_search_service
    from app.services import subject_alias_cache

    _reset_stub()
    fake_redis = _FakeRedis()
    chunk_row = SimpleNamespace(
        chunk_id=11,
        material_id=101,
        title="Конспект по матанализу",
        content="[Предмет: Математический анализ | Тип: Лекции | Документ: Конспект по матанализу | Стр. 3]\nОпределение предела по Коши.",
        page_number=3,
        section_heading="Предел функции",
        score=0.03,
    )

    class _FakeDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            sql = str(stmt)
            if "document_chunks" in sql:
                return _FakeRowsResult([chunk_row])
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _fake_open(_req):
        yield _FakeDb()

    async def _fake_sf(_k, fn, **_kw):
        return await fn()

    orig_fb = settings.ai_llm_keyword_fallback
    try:
        settings.ai_llm_keyword_fallback = False
        with (
            patch.object(search_router, "guard_ai_query", return_value=None),
            patch.object(
                search_router.ai_rate_limiter,
                "check",
                AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
            ),
            patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
            patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
            patch.object(ai_search_service, "redis_client", fake_redis),
            patch.object(ai_search_service, "_open_search_db", _fake_open),
            patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value=amap),
            patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "run_singleflight", _fake_sf),
            patch.object(ai_search_service, "provider_used", return_value="deepseek"),
        ):
            res = asyncio.run(
                search_router.ai_search(
                    request=_make_fake_req(),
                    q="Непонятный редкий вопрос по физике",
                    institute_id=None,
                    subject_id=None,
                    teacher_id=None,
                    material_type=None,
                )
            )
    finally:
        settings.ai_llm_keyword_fallback = orig_fb

    assert _STUB_STATE["keywords_calls"] == 0, f"keywords LLM вызван: {_STUB_STATE['keywords_calls']}"
    assert len(_STUB_STATE["ask_calls"]) == 1, f"ожидался 1 вызов ask_llm: {len(_STUB_STATE['ask_calls'])}"
    assert res["citations_valid"] == [1], res
    assert res["citations_stripped"] == [99], res
    assert "[99]" not in res["answer"] and "[1]" in res["answer"], res["answer"]

    # Однократный заголовок документа в реранкере и в контексте LLM.
    assert len(_STUB_STATE["rerank_pairs"]) == 1
    rerank_text = _STUB_STATE["rerank_pairs"][0][1]
    assert rerank_text.count("Конспект по матанализу") == 1, rerank_text
    llm_chunk = _STUB_STATE["ask_calls"][0]["context_chunks"][0]
    assert llm_chunk.startswith("[1] Документ: Конспект по матанализу (стр. 3, раздел: Предел функции)"), llm_chunk
    assert llm_chunk.count("Конспект по матанализу") == 1, llm_chunk

    # Опциональный fallback на LLM-ключевые слова при flag=True и 0 принятых чанках.
    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.05] * len(pairs)
    try:
        settings.ai_llm_keyword_fallback = True
        with (
            patch.object(search_router, "guard_ai_query", return_value=None),
            patch.object(
                search_router.ai_rate_limiter,
                "check",
                AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
            ),
            patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
            patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
            patch.object(ai_search_service, "redis_client", _FakeRedis()),
            patch.object(ai_search_service, "_open_search_db", _fake_open),
            patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value=amap),
            patch.object(ai_search_service, "detect_teachers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
            patch.object(ai_search_service, "run_singleflight", _fake_sf),
        ):
            res_fb = asyncio.run(
                search_router.ai_search(
                    request=_make_fake_req(),
                    q="Редкий вопрос без совпадений",
                    institute_id=None,
                    subject_id=None,
                    teacher_id=None,
                    material_type=None,
                )
            )
    finally:
        settings.ai_llm_keyword_fallback = orig_fb

    assert _STUB_STATE["keywords_calls"] == 1
    assert len(_STUB_STATE["ask_calls"]) == 0
    assert res_fb["context_fallback"] == "no_confident_context"


def test_confidence_gate_and_smart_ladder_b0_4() -> None:
    from app.routers import search as search_router
    from app.services import ai_search_service
    from app.services import subject_alias_cache

    # 1) SQL chunk_filters: RRF pool (>=40), окно реранкера (AI_RERANK_CANDIDATES),
    #    page_number, section_heading, material_applicability.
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

    # 2) Confidence gate: 0 принятых чанков, нет досье и статей → 0 вызовов LLM.
    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.05] * len(pairs)
    noisy_row = SimpleNamespace(
        chunk_id=1,
        material_id=10,
        title="Шумный конспект",
        content="Случайный текст по другой теме.",
        page_number=1,
        section_heading=None,
        score=0.01,
    )
    good_row = SimpleNamespace(
        chunk_id=2,
        material_id=20,
        title="Релевантная лекция",
        content="Точный ответ про ряд Тейлора и разложение функций.",
        page_number=5,
        section_heading="Ряды Тейлора",
        score=0.04,
    )

    class _NoisyDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            if "document_chunks" in str(stmt):
                return _FakeRowsResult([noisy_row])
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _open_noisy(_req):
        yield _NoisyDb()

    async def _fake_sf(_k, fn, **_kw):
        return await fn()

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(
            search_router.ai_rate_limiter,
            "check",
            AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
        ),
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
                request=_make_fake_req(),
                q="Кто такой светлый джедай?",
                institute_id=None,
                subject_id=None,
                teacher_id=None,
                material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 0, "Confidence gate обязан не вызывать DeepSeek"
    assert res_gate["llm_provider"] is None
    assert res_gate["sources"] == [] and res_gate["source_items"] == []
    assert res_gate["context_fallback"] == "no_confident_context"
    assert res_gate["answer"] == search_router.NO_CONFIDENT_CONTEXT_ANSWER

    # 3) Узкий фильтр с шумным чанком (0.05) не останавливается, а расширяется до `global` (0.85)
    #    и НЕ пересчитывает повторно скор уже оценённого chunk_id=1.
    _reset_stub()

    def _ladder_rerank(pairs):
        return [0.85 if "Ряды Тейлора" in p[1] else 0.05 for p in pairs]

    _STUB_STATE["rerank_fn"] = _ladder_rerank

    class _LadderDb:
        async def execute(self, stmt, params=None):
            sql = str(stmt)
            if "document_chunks" in sql:
                # Шумный чанк на всех фильтрованных ступенях; релевантный — только в global.
                if params and any(
                    params.get(k) is not None
                    for k in ("institute_id", "subject_id", "teacher_id", "material_type")
                ):
                    return _FakeRowsResult([noisy_row])
                return _FakeRowsResult([noisy_row, good_row])
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _open_ladder(_req):
        yield _LadderDb()

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(
            search_router.ai_rate_limiter,
            "check",
            AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
        ),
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
                request=_make_fake_req(),
                q="Ряды Тейлора формула",
                institute_id=3,
                subject_id=1,
                teacher_id=None,
                material_type="lab",
            )
        )
    assert res_ladder["context_fallback"] == "global", res_ladder
    assert res_ladder["sources"] == ["Релевантная лекция"], res_ladder
    assert len(_STUB_STATE["ask_calls"]) == 1
    noisy_scored = sum(1 for p in _STUB_STATE["rerank_pairs"] if "Шумный конспект" in p[1])
    assert noisy_scored == 1, f"noisy_row пересчитан {noisy_scored} раз вместо 1"

    # 4) Нет чанков, но есть досье преподавателя → ask_llm вызывается.
    _reset_stub()
    _STUB_STATE["ask_response"] = "Преподаватель любит доказательства."

    class _EmptyDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            return _FakeRowsResult([])

    @asynccontextmanager
    async def _open_empty(_req):
        yield _EmptyDb()

    fake_dossier = {
        "id": 42,
        "full_name": "Афонин А.А.",
        "aliases": [],
        "department_code": "806",
        "teaching_style": "строгий",
    }
    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(
            search_router.ai_rate_limiter,
            "check",
            AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
        ),
        patch.object(ai_search_service, "get_content_versions", AsyncMock(return_value=("1", "1", "1"))),
        patch.object(ai_search_service, "get_cached_student_profile", AsyncMock(return_value=None)),
        patch.object(ai_search_service, "redis_client", _FakeRedis()),
        patch.object(ai_search_service, "_open_search_db", _open_empty),
        patch.object(subject_alias_cache, "get_cached_alias_map_if_fresh", return_value={}),
        patch.object(ai_search_service, "detect_teachers",
            AsyncMock(return_value=[SimpleNamespace(id=42)]),
        ),
        patch.object(ai_search_service, "load_dossiers", AsyncMock(return_value=[fake_dossier])),
        patch.object(ai_search_service, "get_articles_for", AsyncMock(return_value=[])),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
        patch.object(ai_search_service, "provider_used", return_value="deepseek"),
    ):
        res_teacher = asyncio.run(
            search_router.ai_search(
                request=_make_fake_req(),
                q="Что спрашивает Афонин на экзамене?",
                institute_id=None,
                subject_id=None,
                teacher_id=None,
                material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 1
    assert res_teacher["llm_provider"] == "deepseek"

    # 5) W3-04: шумная статья knowledge_articles (< threshold) отсеивается реранкером
    #    и срабатывает Confidence Gate (0 LLM); релевантная статья (>= threshold) проходит.
    _reset_stub()
    noisy_art = {"id": 1, "title": "Официальный сайт МАИ", "url": "https://mai.ru", "snippet": "Приёмная комиссия."}
    good_art = {"id": 2, "title": "Правила пересдачи экзаменов", "url": "https://mai.ru/retake", "snippet": "Порядок пересдач."}
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.85 if "пересдач" in p[1] else 0.05 for p in pairs]

    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(
            search_router.ai_rate_limiter,
            "check",
            AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
        ),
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
                request=_make_fake_req(),
                q="Расписание поездов РЖД",
                institute_id=None,
                subject_id=None,
                teacher_id=None,
                material_type=None,
            )
        )
    assert res_art_noise["context_fallback"] == "no_confident_context", res_art_noise
    assert res_art_noise["knowledge_articles"] == [], res_art_noise
    assert len(_STUB_STATE["ask_calls"]) == 0

    _reset_stub()
    _STUB_STATE["rerank_fn"] = lambda pairs: [0.85 if "пересдач" in p[1] else 0.05 for p in pairs]
    with (
        patch.object(search_router, "guard_ai_query", return_value=None),
        patch.object(
            search_router.ai_rate_limiter,
            "check",
            AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
        ),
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
                request=_make_fake_req(),
                q="Как проходит пересдача экзамена в МАИ?",
                institute_id=None,
                subject_id=None,
                teacher_id=None,
                material_type=None,
            )
        )
    assert len(_STUB_STATE["ask_calls"]) == 1, res_art_good
    assert [a["id"] for a in res_art_good["knowledge_articles"]] == [2], res_art_good


def test_contextual_retrieval_v2_b4_2() -> None:
    # 1) Реальный overlap между обычными абзацами (len <= chunk_size).
    p1 = "Первый абзац про предел функции по Коши. Здесь важное определение эпсилон-дельта критерия."
    p2 = "Второй абзац про замечательные пределы и бесконечно малые величины первого порядка."
    p3 = "Третий абзац про непрерывность функции на отрезке и теорему Больцано-Коши."
    doc = "\n\n".join([p1, p2, p3])
    chunks = extractors.split_text(doc, chunk_size=140, overlap=50)
    assert len(chunks) >= 3, chunks
    assert all(len(c) <= 140 for c in chunks), [len(c) for c in chunks]
    assert "эпсилон-дельта критерия." in chunks[1], f"нет overlap между p1 и p2: {chunks}"

    # 2) Короткий fenced code block и $$...$$ не рвутся посередине.
    code_block = "```python\ndef f(x):\n\n    return x * x + 1\n```"
    math_block = "$$\n\\int_0^1 x^2\\,dx = \\frac{1}{3}\n$$"
    structured = (
        "--- Страница 2 ---\n\n"
        "# Глава 1. Численное интегрирование\n\n"
        "Вводный абзац для формулы и кода.\n\n"
        f"{code_block}\n\n"
        f"{math_block}\n\n"
        "--- Слайд 5 ---\n\n"
        "1.2. Метод Симпсона\n\n"
        "Описание параболической аппроксимации."
    )
    pieces = extractors.split_text_with_meta(structured, chunk_size=220, overlap=40)
    assert any(code_block in p.text for p in pieces), f"code block разорван: {pieces}"
    assert any(math_block in p.text for p in pieces), f"math block разорван: {pieces}"
    assert any(p.page_number == 2 and p.section_heading == "Глава 1. Численное интегрирование" for p in pieces), pieces
    assert any(p.page_number == 5 and p.section_heading == "1.2. Метод Симпсона" for p in pieces), pieces

    # 3) Шапки чанков (новая и legacy) чисто снимаются.
    hdr = extractors.build_chunk_header(
        discipline="Физика",
        material_type_label="Лекции",
        title="Механика",
        section_heading="Законы Ньютона",
        page_number=4,
    )
    assert hdr == "[Предмет: Физика | Тип: Лекции | Документ: Механика | Раздел: Законы Ньютона | Стр. 4]\n", hdr
    assert extractors.strip_chunk_header(hdr + "Тело чанка.") == "Тело чанка."
    assert extractors.strip_chunk_header("Предмет: Физика. Документ: Механика.\n\nТело.") == "Тело."

    # 4) Статика ml_embed.py и worker.py.
    ml_embed_src = (BACKEND_DIR / "app" / "ml_embed.py").read_text(encoding="utf-8")
    assert ml_embed_src.count("normalize_embeddings=True") >= 2
    worker_src = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted((BACKEND_DIR / "app").glob("worker*.py"))
    )
    assert "section_heading" in worker_src
    assert "split_text_with_meta" in worker_src
    assert "build_chunk_header" in worker_src


def test_citation_guard_b4_5() -> None:
    r1 = validate_citations(
        "Ответ [1], ещё [1, стр. 3], [2, p. 5], [1, 2]. Выдуманные [0], [3], [99].",
        max_source_index=2,
    )
    assert r1.valid_indices == (1, 2), r1
    assert r1.invalid_indices == (0, 3, 99), r1
    assert "[1]" in r1.cleaned_answer
    assert "[1, стр. 3]" in r1.cleaned_answer
    assert "[2, p. 5]" in r1.cleaned_answer
    assert "[1, 2]" in r1.cleaned_answer
    for bad in ("[0]", "[3]", "[99]"):
        assert bad not in r1.cleaned_answer, r1.cleaned_answer
    assert "  " not in r1.cleaned_answer

    # Частичная фильтрация внутри одной группы.
    r2 = validate_citations("Факт [1, 99] подтверждён.", max_source_index=2)
    assert r2.cleaned_answer == "Факт [1] подтверждён.", r2

    # При max_source_index=0 вырезаются даже [1].
    r3 = validate_citations("Без источников [1] текст.", max_source_index=0)
    assert r3.cleaned_answer == "Без источников текст.", r3
    assert r3.invalid_indices == (1,)

    # Не трогаем [***], [скрыто], markdown-ссылки и математические скобки [a, b].
    preserved = "Мат [***], контакт [скрыто], [ссылка](https://mai.ru), [1](https://mai.ru), отрезок [a, b]."
    r4 = validate_citations(preserved, max_source_index=0)
    assert r4.cleaned_answer == preserved, r4
    assert r4.valid_indices == () and r4.invalid_indices == ()


def test_sse_search_ai_stream_b4_5() -> None:
    from app.routers import search as search_router
    from app.services import ai_search_service
    from app.services import subject_alias_cache

    _reset_stub()
    _STUB_STATE["stream_chunks"] = ["Ответ по ", "источнику [1] ", "и фейку [99]."]
    open_db = 0
    open_db_during_stream: list[int] = []
    _STUB_STATE["on_stream_check"] = lambda: open_db_during_stream.append(open_db)
    fake_redis = _FakeRedis()

    chunk_row = SimpleNamespace(
        chunk_id=5,
        material_id=55,
        title="Лекция по БД",
        content="[Предмет: Базы данных | Документ: Лекция по БД | Стр. 2]\nНормализация таблиц.",
        page_number=2,
        section_heading="Третья нормальная форма",
        score=0.05,
    )

    class _FakeDb:
        async def execute(self, stmt, params=None):  # noqa: ARG002
            if "document_chunks" in str(stmt):
                return _FakeRowsResult([chunk_row])
            return _FakeRowsResult([])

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
            patch.object(
                search_router.ai_rate_limiter,
                "check",
                AsyncMock(return_value=SimpleNamespace(allowed=True, retry_after=0)),
            ),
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

                # Повторный запрос отдаётся из Redis-кэша без вызова LLM.
                r2 = await client.get("/search/ai/stream", params={"q": "Что такое 3НФ в БД?"})
                assert r2.status_code == 200
                ev2 = _parse_sse(r2.text)
                assert ev2[0][0] == "meta" and ev2[0][1]["cached"] is True
                assert ev2[-1][0] == "done" and ev2[-1][1]["answer"] == ev1[-1][1]["answer"]
                assert _STUB_STATE["stream_calls"] == 1

        # Guard-отказ в /search/ai/stream → 0 вызовов LLM.
        refused_payload = {
            "answer": "Отказ цензуры",
            "llm_provider": None,
            "sources": [],
            "source_items": [],
            "teachers": [],
            "knowledge_articles": [],
            "applied_context": {},
            "requested_context": {},
            "context_fallback": "censored",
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


def _live_db_available() -> bool:
    if os.getenv("SKIP_LIVE_DB") == "1":
        return False
    try:
        from sqlalchemy import create_engine, text

        eng = create_engine(
            settings.database_url.replace("+asyncpg", "+psycopg2"),
            connect_args={"connect_timeout": 2},
        )
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        return True
    except Exception:
        return False


def test_get_search_and_filters_b4_5() -> None:
    search_src = (BACKEND_DIR / "app" / "routers" / "search.py").read_text(encoding="utf-8") + "\n" + (
        BACKEND_DIR / "app" / "repositories" / "search_repo.py"
    ).read_text(encoding="utf-8")
    assert "and_(*filter_conditions)" in search_src
    assert "or_(*filter_conditions)" not in search_src

    if not _live_db_available():
        print("SKIP live_db_checks")
        return

    from sqlalchemy import create_engine, text

    base = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
    with httpx.Client(base_url=base, timeout=15.0) as client:
        # 1) Пересечение Физика AND 2 курс = 0 (раньше при OR возвращалось 99!).
        r_zero = client.get("/search", params={"discipline": "Физика", "course": 2})
        assert r_zero.status_code == 200, r_zero.text
        assert r_zero.json()["total"] == 0, f"Ожидалось 0 при AND, получено {r_zero.json()['total']}"

        # 2) Пересечение Математический анализ AND 1 курс > 0 и строго соответствует обоим фильтрам.
        r_and = client.get(
            "/search",
            params={"discipline": "Математический анализ", "course": 1, "page_size": 50},
        )
        assert r_and.status_code == 200, r_and.text
        body = r_and.json()
        assert body["total"] > 0, body
        for item in body["items"]:
            assert item["course"] == 1, item
            assert "математический анализ" in (item["discipline"] or "").lower(), item

    # 3) chunk_filters с institute_id=13 (И14) находит применимые чанки через material_applicability.
    eng = create_engine(settings.database_url.replace("+asyncpg", "+psycopg2"))
    with eng.connect() as conn:
        vec_txt = conn.execute(
            text("SELECT embedding::text FROM document_chunks WHERE embedding IS NOT NULL LIMIT 1")
        ).scalar_one()
        sql_i14, params_i14 = chunk_filters.build_chunk_search_sql(
            chunk_filters.SearchFilters(institute_id=13),
            enable_applicability_scope=True,
        )
        rows = conn.execute(
            text(sql_i14),
            {**params_i14, "vec": vec_txt, "fts_q": "физика OR анализ"},
        ).all()
        assert len(rows) > 0, "И14 (id=13) не нашёл чанки через material_applicability"
    eng.dispose()


def test_no_ml_imports() -> None:
    heavy = [
        name
        for name in ("torch", "sentence_transformers", "transformers")
        if name in sys.modules
    ]
    assert not heavy, f"тест не должен тянуть ML-библиотеки: {heavy}"


def main() -> int:
    checks = [
        ("query_expansion_b4_1", test_query_expansion_b4_1),
        ("confidence_gate_and_smart_ladder_b0_4", test_confidence_gate_and_smart_ladder_b0_4),
        ("contextual_retrieval_v2_b4_2", test_contextual_retrieval_v2_b4_2),
        ("citation_guard_b4_5", test_citation_guard_b4_5),
        ("sse_search_ai_stream_b4_5", test_sse_search_ai_stream_b4_5),
        ("get_search_and_filters_b4_5", test_get_search_and_filters_b4_5),
        ("no_ml_imports", test_no_ml_imports),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"W3-02 tests passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
