"""Тесты Milestone 3B: LLM-синтез и кэш, качество заголовков, закрытый реестр МАИ и admin_subjects.

Автономный сьют без обязательной живой БД, сети, LLM и torch.
Запуск: `docker compose exec -T backend python -m tests.test_m3_b_naming_and_subjects`
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

from mai_common.subject_slang import MAI_SLANG_SEED  # noqa: E402
from mai_common.title_quality import (  # noqa: E402
    is_broken_title,
    is_garbage_or_broken_title,
    normalize_homoglyphs_and_nfkc,
)
from app import rag_prompts, worker_indexing_llm  # noqa: E402
from app.services import material_naming, ugc_audit, vision  # noqa: E402
from app.services.applicability_core import (  # noqa: E402
    MaterialApplicabilityInput,
    MaterialApplicabilityUpdater,
    ProgramSubjectEmbedding,
    SubjectApplicabilityContext,
)
from app.services.subject_normalizer import normalize_alias_key  # noqa: E402
from app.services.subject_resolution import (  # noqa: E402
    SubjectResolutionService,
    resolve_narrow_section_targets,
)


def test_homoglyphs_and_title_quality_rules() -> None:
    assert normalize_homoglyphs_and_nfkc("э\u0138замен по тecту") == "экзамен по тесту"
    assert normalize_homoglyphs_and_nfkc("Pеферат") == "Реферат"
    assert normalize_homoglyphs_and_nfkc("Учебное пособиe") == "Учебное пособие"
    norm_dijkstra = normalize_homoglyphs_and_nfkc("Лабораторная работa №3: Алгоритм Дейкстры на C++")
    assert norm_dijkstra == "Лабораторная работа №3: Алгоритм Дейкстры на C++", norm_dijkstra
    assert not is_broken_title(norm_dijkstra) and not material_naming.is_noise_title(norm_dijkstra)
    assert not is_broken_title("Лабораторная работа №3: Алгоритм Дейкстры на C++")
    assert not material_naming.is_noise_title("Лабораторная работа №3: Алгоритм Дейкстры на C++")
    assert normalize_homoglyphs_and_nfkc("Программирование на C++ и M8O-211B HTTP SQL A. B.") == (
        "Программирование на C++ и M8O-211B HTTP SQL A. B."
    )
    assert normalize_alias_key("э\u0138замен") == "экзамен"
    assert normalize_alias_key("Pеферат") == "реферат"

    empty_work_types = (
        "Контрольная работа",
        "Экзаменационные билеты",
        "Учебное пособие",
        "Лабораторная работа",
        "Домашнее задание",
        "Курсовая работа",
        "Расчётно-графическая работа",
        "Типовой расчёт",
        "Экзамен",
        "Отчёт по лабораторной работе",
        "Пояснительная записка к курсовому проекту",
    )
    for title in empty_work_types:
        assert material_naming.is_generic_title(title), f"must reject generic: {title!r}"
        assert material_naming.needs_naming(title, "описание"), title
        assert is_broken_title(title), f"is_broken_title must reject bare: {title!r}"
        assert is_garbage_or_broken_title(title), f"is_garbage_or_broken_title must reject bare: {title!r}"

    bad_titles = (
        "Отчёт должен содержать следующие разделы",
        "Введение в предмет. и характер",
        "Глава 3. Интегралы......26",
        "Раздел 2……..14",
        "лекции по физике с маленькой буквы",
        "Котики, держите лабу по питону",
        "Ребята, делюсь решением ДЗ",
        "размер для справок",
        "инв. № 12345 подп. и дата",
        "По физике и математике",
        "Скачать методичку",
        "Для подготовки к зачёту",
    )
    for bad in bad_titles:
        assert (
            is_broken_title(bad)
            or material_naming.is_noise_title(bad)
            or is_garbage_or_broken_title(bad)
        ), f"must reject bad title: {bad!r}"
        if bad in ("По физике и математике", "Скачать методичку", "Для подготовки к зачёту"):
            assert is_broken_title(bad) and is_garbage_or_broken_title(bad), bad

    # Запрет генерации `Учебные материалы (№N)` при наличии текста
    fb_with_text = material_naming.fallback_title(
        discipline="",
        material_type="other",
        filename="doc.pdf",
        material_id=777,
        has_text=True,
    )
    assert "№777" not in fb_with_text, fb_with_text


def test_prompts_and_vision_updates() -> None:
    assert "до 350 символов" in vision.VISION_SYSTEM
    assert "приказов, положений, уставов, ФГОС" in vision.VISION_SYSTEM
    assert "is_educational=true" in vision.VISION_SYSTEM
    assert "ФГОС" in ugc_audit._AUDIT_SYSTEM
    assert "исходного кода" in rag_prompts.ASK_LLM_SYSTEM_PROMPT
    assert not hasattr(rag_prompts, "ALLOWED_DISCIPLINES")
    assert "discipline_raw" in rag_prompts._METADATA_JSON_SYSTEM_PROMPT
    assert "code_language" in rag_prompts.CODE_ANALYZER_SYSTEM


def test_single_call_llm_and_cache() -> None:
    store: dict[str, str] = {}

    class _FakeCacheRedis:
        def get(self, key: str):
            return store.get(key)

        def set(self, key: str, val: str, ex: int = 0):
            store[key] = val

    calls = {"n": 0}

    def fake_extract(text: str, *, provider=None, is_code=False, context_hint=""):
        calls["n"] += 1
        return {
            "title": "Лабораторная работа №1: Сортировка слиянием на Python",
            "description": "Реализован алгоритм merge sort.",
            "discipline_raw": "Алгоритмы и структуры данных",
            "material_type": "lab",
            "code_language": "python",
            "course": 1,
            "semester": 2,
            "is_educational": True,
        }

    with patch.object(worker_indexing_llm, "get_sync_cache_redis", return_value=_FakeCacheRedis()):
        meta1, ok1 = worker_indexing_llm.synthesize_metadata_with_cache(
            extracted_text="def merge_sort(arr): return arr",
            kind="code",
            skip_metadata_llm=False,
            vision_meta=None,
            provider="deepseek",
            extract_fn=fake_extract,
        )
        meta2, ok2 = worker_indexing_llm.synthesize_metadata_with_cache(
            extracted_text="def merge_sort(arr): return arr",
            kind="code",
            skip_metadata_llm=False,
            vision_meta=None,
            provider="deepseek",
            extract_fn=fake_extract,
        )
    assert ok1 is True and ok2 is True
    assert calls["n"] == 1, "второй вызов должен читаться из redis-cache"
    assert meta1 == meta2 and meta1["code_language"] == "python"


def test_slang_seed_and_narrow_sections_and_applicability_semesters() -> None:
    assert len(MAI_SLANG_SEED) >= 60, f"expected >=60 slang groups, got {len(MAI_SLANG_SEED)}"
    targets = {t for t, _ in MAI_SLANG_SEED}
    for required in (
        "введение в авиационную и ракетно космическую технику",
        "электротехника",
        "аэродинамика",
        "экономика",
        "материаловедение",
    ):
        assert required in targets, required

    assert resolve_narrow_section_targets("кинематика", semester=1) == (
        "физика",
        "теоретическая механика",
    )
    assert resolve_narrow_section_targets("кинематика", semester=3) == (
        "теоретическая механика",
        "физика",
    )
    assert resolve_narrow_section_targets("оптика") == ("физика",)
    assert resolve_narrow_section_targets("деталь е") == ("инженерная графика",)
    assert resolve_narrow_section_targets("эпюр") == ("начертательная геометрия",)

    # Applicability: фильтр по semesters
    vec = (1.0,) + (0.0,) * 1023
    updater = MaterialApplicabilityUpdater()
    ctx = SubjectApplicabilityContext(
        program_subjects=(
            ProgramSubjectEmbedding(program_id=10, institute_id=1, embedding=vec, semesters=(1,)),
            ProgramSubjectEmbedding(program_id=20, institute_id=8, embedding=vec, semesters=(5,)),
        ),
        confirmed_institutes=frozenset({1, 8}),
    )
    item = MaterialApplicabilityInput(
        material_id=1,
        moderation_status="approved",
        subject_id=77,
        scope_kind="multi_institute",
        origin_institute_id=None,
        origin_department_id=None,
        origin_teacher_id=None,
        centroid=vec,
        semester=1,
    )
    rows = updater.compute_rows(item, ctx)
    prog_ids = {r.program_id for r in rows if r.scope_type == "program"}
    assert prog_ids == {10}, f"ожидался только 1-й семестр, получено: {prog_ids}"


def test_subject_resolution_miss_never_creates_subject() -> None:
    executed_sql: list[str] = []

    class _DummyRes:
        def first(self):
            return None

        def all(self):
            return []

        def scalar(self):
            return None

    class _FakeNested:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _FakeConn:
        def begin_nested(self):
            return _FakeNested()

        def execute(self, stmt, params=None):
            executed_sql.append(str(stmt))
            return _DummyRes()

    res = SubjectResolutionService.resolve_sync(
        _FakeConn(),
        "Квантовая космодинамика несуществующая",
        institute_id=1,
        semester=1,
        source_kind="llm",
        sample_material_id=42,
    )
    assert res.subject_id is None
    assert res.mode == "unmapped"
    assert res.candidate_recorded is True
    assert not any("INSERT INTO subjects" in sql for sql in executed_sql)
    assert any("INSERT INTO unmapped_subject_candidates" in sql for sql in executed_sql)


def test_admin_subjects_routes_and_service() -> None:
    from fastapi.testclient import TestClient
    from app import main as main_mod
    from app.db import get_db
    from app.deps import require_admin
    from app.repositories import subjects_admin_repo
    from app.schemas_subjects import MapUnmappedSubjectOut

    async def _fake_db():
        yield object()

    main_mod.app.dependency_overrides[require_admin] = lambda: None
    main_mod.app.dependency_overrides[get_db] = _fake_db
    try:
        with (
            patch.object(
                subjects_admin_repo,
                "list_unmapped_candidates",
                return_value=(
                    [
                        {
                            "id": 7,
                            "raw_name": "Теормех спецкурс",
                            "norm_key": "теормех спецкурс",
                            "source_kind": "llm",
                            "sample_material_id": 11,
                            "occurrences": 3,
                            "suggested_subject_id": 9,
                            "suggested_subject_name": "Теоретическая механика",
                            "status": "pending",
                            "created_at": None,
                            "updated_at": None,
                        }
                    ],
                    1,
                ),
            ),
            patch(
                "app.services.subjects_admin_service.map_unmapped",
                return_value=MapUnmappedSubjectOut(
                    ok=True,
                    candidate_id=7,
                    subject_id=9,
                    alias_added=True,
                    materials_updated=2,
                ),
            ),
            patch(
                "app.services.subjects_admin_service.ignore_unmapped",
                return_value={"ok": True, "candidate_id": 7, "status": "ignored"},
            ),
        ):
            client = TestClient(main_mod.app)
            r1 = client.get("/admin/subjects/unmapped?status=pending&limit=50")
            assert r1.status_code == 200, r1.text
            assert r1.json()["total"] == 1
            assert r1.json()["items"][0]["raw_name"] == "Теормех спецкурс"

            r2 = client.post(
                "/admin/subjects/unmapped/7/map",
                json={"subject_id": 9, "add_alias": True, "alias_type": "slang"},
            )
            assert r2.status_code == 200, r2.text
            assert r2.json()["materials_updated"] == 2

            r3 = client.post("/admin/subjects/unmapped/7/ignore")
            assert r3.status_code == 200, r3.text
            assert r3.json()["status"] == "ignored"
    finally:
        main_mod.app.dependency_overrides.pop(require_admin, None)
        main_mod.app.dependency_overrides.pop(get_db, None)


def test_sync_slang_aliases_and_vark_fallback() -> None:
    from app.seeds.sync_slang_aliases import sync_slang_aliases_sync
    from app.services import subject_resolution

    class _FakeSyncConn:
        def __init__(self) -> None:
            self.inserts: list[tuple[str, int]] = []

        def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
            sql = str(stmt)
            class _R:
                def __init__(self, rows, rowcount=0):
                    self._rows = rows
                    self.rowcount = rowcount
                def all(self):
                    return self._rows
                def fetchall(self):
                    return self._rows
                def first(self):
                    return self._rows[0] if self._rows else None
            if "FROM subjects" in sql:
                return _R([
                    (26, "Введение в авиационную и ракетно-космическую технику"),
                    (14, "Электротехника"),
                ])
            if "FROM subject_redirects" in sql:
                return _R([])
            if "INSERT INTO subject_aliases" in sql:
                items = params if isinstance(params, list) else ([params] if params else [])
                for item in items:
                    self.inserts.append((str(item.get("alias_norm")), int(item.get("sid"))))
                return _R([], rowcount=len(items))
            return _R([])

    fake_conn = _FakeSyncConn()
    stats = sync_slang_aliases_sync(fake_conn)
    assert stats["inserted"] > 0 and ("варкт", 26) in fake_conn.inserts, (stats, fake_conn.inserts[:5])
    assert ("оэт", 14) in fake_conn.inserts, fake_conn.inserts[:10]
    assert subject_resolution._SLANG_ALIAS_TO_TARGET.get("варкт") == (
        "введение в авиационную и ракетно космическую технику"
    )


def main() -> int:
    checks = [
        ("homoglyphs_and_title_quality_rules", test_homoglyphs_and_title_quality_rules),
        ("prompts_and_vision_updates", test_prompts_and_vision_updates),
        ("single_call_llm_and_cache", test_single_call_llm_and_cache),
        ("slang_seed_and_narrow_sections_and_applicability_semesters", test_slang_seed_and_narrow_sections_and_applicability_semesters),
        ("subject_resolution_miss_never_creates_subject", test_subject_resolution_miss_never_creates_subject),
        ("admin_subjects_routes_and_service", test_admin_subjects_routes_and_service),
        ("sync_slang_aliases_and_vark_fallback", test_sync_slang_aliases_and_vark_fallback),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks) - failed}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
