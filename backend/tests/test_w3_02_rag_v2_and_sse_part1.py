"""Тесты Пакета W3-02 (часть 1/2): query expansion, contextual retrieval, citation_guard и GET /search AND."""
from __future__ import annotations

import asyncio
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

_STUB_STATE: dict = {
    "keywords_calls": 0,
    "embed_calls": [],
    "rerank_pairs": [],
    "rerank_fn": None,
    "ask_calls": [],
    "ask_response": "Факт из документа [1] и выдуманная ссылка [99].",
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


async def _stub_ask_llm_stream(*_a, **_k):
    if False:
        yield ""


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


def _sample_alias_map() -> dict[str, AliasEntry]:
    entries = [
        AliasEntry("математический анализ", 1, "Математический анализ", "official_variant", 1000),
        AliasEntry("матан", 1, "Математический анализ", "slang", 800),
        AliasEntry("базы данных", 8, "Базы данных", "official_variant", 1000),
        AliasEntry("бд", 8, "Базы данных", "abbr", 700),
    ]
    return {e.alias_norm: e for e in entries}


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

    exp_labirint = expand_search_query("лабиринт алгоритмов", {})
    assert "лабораторн" not in exp_labirint.fts_terms

    from app.routers import search as search_router
    from app.services import ai_search_service, subject_alias_cache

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
            if "document_chunks" in str(stmt):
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

    assert len(_STUB_STATE["rerank_pairs"]) == 1
    rerank_text = _STUB_STATE["rerank_pairs"][0][1]
    assert rerank_text.count("Конспект по матанализу") == 1, rerank_text
    llm_chunk = _STUB_STATE["ask_calls"][0]["context_chunks"][0]
    assert llm_chunk.startswith("[1] Документ: Конспект по матанализу (стр. 3, раздел: Предел функции)"), llm_chunk
    assert llm_chunk.count("Конспект по матанализу") == 1, llm_chunk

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


def test_contextual_retrieval_v2_b4_2() -> None:
    p1 = "Первый абзац про предел функции по Коши. Здесь важное определение эпсилон-дельта критерия."
    p2 = "Второй абзац про замечательные пределы и бесконечно малые величины первого порядка."
    p3 = "Третий абзац про непрерывность функции на отрезке и теорему Больцано-Коши."
    doc = "\n\n".join([p1, p2, p3])
    chunks = extractors.split_text(doc, chunk_size=140, overlap=50)
    assert len(chunks) >= 3, chunks
    assert all(len(c) <= 140 for c in chunks), [len(c) for c in chunks]
    assert "эпсилон-дельта критерия." in chunks[1], f"нет overlap между p1 и p2: {chunks}"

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

    r2 = validate_citations("Факт [1, 99] подтверждён.", max_source_index=2)
    assert r2.cleaned_answer == "Факт [1] подтверждён.", r2

    r3 = validate_citations("Без источников [1] текст.", max_source_index=0)
    assert r3.cleaned_answer == "Без источников текст.", r3
    assert r3.invalid_indices == (1,)

    preserved = "Мат [***], контакт [скрыто], [ссылка](https://mai.ru), [1](https://mai.ru), отрезок [a, b]."
    r4 = validate_citations(preserved, max_source_index=0)
    assert r4.cleaned_answer == preserved, r4
    assert r4.valid_indices == () and r4.invalid_indices == ()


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
        r_zero = client.get("/search", params={"discipline": "Физика", "course": 2})
        assert r_zero.status_code == 200, r_zero.text
        assert r_zero.json()["total"] == 0, f"Ожидалось 0 при AND, получено {r_zero.json()['total']}"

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
        ("contextual_retrieval_v2_b4_2", test_contextual_retrieval_v2_b4_2),
        ("citation_guard_b4_5", test_citation_guard_b4_5),
        ("get_search_and_filters_b4_5", test_get_search_and_filters_b4_5),
        ("no_ml_imports", test_no_ml_imports),
    ]
    for name, fn in checks:
        fn()
        print(f"OK   {name}")
    print(f"W3-02 part1 passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
